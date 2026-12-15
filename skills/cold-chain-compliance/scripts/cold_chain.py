#!/usr/bin/env python3
"""Reference evaluator for the cold-chain-compliance skill.

Standard library only. Implements the rules described in ``skill.yaml``:

* temperature / humidity excursion detection with a grace period,
* sensor-health checks (reading gaps),
* Mean Kinetic Temperature (MKT),
* chain-of-custody continuity checks,
* a SHA-256 hash-chained (tamper-evident) audit log,
* CSV export of findings for regulatory reports.

Usage::

    python3 cold_chain.py --config profile.json --readings readings.json [--csv out.csv]

``--config`` may also point at ``skill.yaml`` when PyYAML is installed; use
``--profile`` to pick one of its ``profiles``.
"""

import argparse
import csv
import hashlib
import json
import math
import sys
from datetime import datetime

GAS_CONSTANT_J_PER_MOL_K = 8.314462618
DEFAULT_ACTIVATION_ENERGY_KJ_PER_MOL = 83.144
GENESIS_HASH = "0" * 64
SEVERITY_ORDER = {"warning": 1, "major": 2, "critical": 3}

CSV_COLUMNS = [
    "sensor_id",
    "kind",
    "classification",
    "severity",
    "escalation_level",
    "start",
    "end",
    "duration_minutes",
    "resolved",
    "limit_low",
    "limit_high",
    "peak_value",
    "max_deviation",
]


def parse_timestamp(value):
    """Parse an ISO-8601 timestamp. A UTC offset is mandatory."""
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"timestamp must include a UTC offset: {value!r}")
    return dt


def _number(value, field):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{field} must be finite, got {value!r}")
    return value


def mean_kinetic_temperature(temps_c, activation_energy_kj=DEFAULT_ACTIVATION_ENERGY_KJ_PER_MOL):
    """Mean Kinetic Temperature in deg C (Haynes equation, equally spaced samples)."""
    temps = [_number(t, "temperature_c") for t in temps_c]
    if not temps:
        raise ValueError("MKT needs at least one temperature")
    ratio = activation_energy_kj * 1000.0 / GAS_CONSTANT_J_PER_MOL_K
    mean_exp = sum(math.exp(-ratio / (t + 273.15)) for t in temps) / len(temps)
    return ratio / -math.log(mean_exp) - 273.15


def normalize_readings(readings):
    """Validate readings and return them sorted by (sensor_id, timestamp)."""
    seen = set()
    rows = []
    for raw in readings:
        sensor_id = raw.get("sensor_id")
        if not isinstance(sensor_id, str) or not sensor_id:
            raise ValueError(f"reading without sensor_id: {raw!r}")
        ts = parse_timestamp(raw.get("timestamp"))
        key = (sensor_id, ts)
        if key in seen:
            raise ValueError(f"duplicate reading for {sensor_id} at {ts.isoformat()}")
        seen.add(key)
        humidity = _number(raw.get("humidity_pct"), "humidity_pct")
        if humidity is not None and not 0.0 <= humidity <= 100.0:
            raise ValueError(f"humidity_pct out of physical range: {humidity}")
        rows.append({
            "sensor_id": sensor_id,
            "timestamp": ts,
            "temperature_c": _number(raw.get("temperature_c"), "temperature_c"),
            "humidity_pct": humidity,
        })
    rows.sort(key=lambda r: (r["sensor_id"], r["timestamp"]))
    return rows


def _deviation(value, low, high):
    if low is not None and value < low:
        return low - value
    if high is not None and value > high:
        return value - high
    return 0.0


def _range_findings(sensor_id, rows, key, kind, low, high, grace, critical_minutes, critical_delta):
    if low is None and high is None:
        return []
    findings = []
    run = None

    def close(end, resolved):
        minutes = (end - run["start"]).total_seconds() / 60.0
        if minutes > critical_minutes or run["max_dev"] >= critical_delta:
            severity = "critical"
        elif minutes > grace:
            severity = "major"
        else:
            severity = "warning"
        findings.append({
            "sensor_id": sensor_id,
            "kind": kind,
            "classification": "transient" if severity == "warning" else "excursion",
            "severity": severity,
            "start": run["start"].isoformat(),
            "end": end.isoformat(),
            "duration_minutes": round(minutes, 2),
            "resolved": resolved,
            "limit_low": low,
            "limit_high": high,
            "peak_value": run["peak"],
            "max_deviation": round(run["max_dev"], 3),
        })

    for row in rows:
        value = row[key]
        if value is None:
            continue
        dev = _deviation(value, low, high)
        if dev > 0:
            if run is None:
                run = {"start": row["timestamp"], "peak": value, "max_dev": dev}
            elif dev > run["max_dev"]:
                run["peak"], run["max_dev"] = value, dev
            run["last"] = row["timestamp"]
        elif run is not None:
            # Conservative: the excursion lasts until the first in-range reading.
            close(row["timestamp"], True)
            run = None
    if run is not None:
        close(run["last"], False)
    return findings


def evaluate(readings, profile, max_gap_minutes=15.0):
    """Evaluate readings against a profile. Returns a summary dict."""
    rows = normalize_readings(readings)
    by_sensor = {}
    for row in rows:
        by_sensor.setdefault(row["sensor_id"], []).append(row)

    findings = []
    mkt = {}
    for sensor_id, sensor_rows in by_sensor.items():
        findings += _range_findings(
            sensor_id, sensor_rows, "temperature_c", "temperature",
            profile.get("min_temp_c"), profile.get("max_temp_c"),
            float(profile.get("temp_grace_minutes", 0)),
            float(profile.get("temp_critical_minutes", math.inf)),
            float(profile.get("temp_critical_delta_c", math.inf)),
        )
        findings += _range_findings(
            sensor_id, sensor_rows, "humidity_pct", "humidity",
            profile.get("min_humidity_pct"), profile.get("max_humidity_pct"),
            float(profile.get("humidity_grace_minutes", 0)),
            float(profile.get("humidity_critical_minutes", math.inf)),
            float(profile.get("humidity_critical_delta_pct", math.inf)),
        )
        for prev, cur in zip(sensor_rows, sensor_rows[1:]):
            gap = (cur["timestamp"] - prev["timestamp"]).total_seconds() / 60.0
            if gap > max_gap_minutes:
                findings.append({
                    "sensor_id": sensor_id,
                    "kind": "sensor_gap",
                    "classification": "data_gap",
                    "severity": "major",
                    "start": prev["timestamp"].isoformat(),
                    "end": cur["timestamp"].isoformat(),
                    "duration_minutes": round(gap, 2),
                    "resolved": True,
                    "limit_low": None,
                    "limit_high": max_gap_minutes,
                    "peak_value": None,
                    "max_deviation": round(gap - max_gap_minutes, 2),
                })
        temps = [r["temperature_c"] for r in sensor_rows if r["temperature_c"] is not None]
        if temps:
            value = mean_kinetic_temperature(temps)
            mkt[sensor_id] = round(value, 3)
            mkt_max = profile.get("mkt_max_c")
            if mkt_max is not None and value > mkt_max:
                findings.append({
                    "sensor_id": sensor_id,
                    "kind": "mkt",
                    "classification": "mkt_exceeded",
                    "severity": "major",
                    "start": sensor_rows[0]["timestamp"].isoformat(),
                    "end": sensor_rows[-1]["timestamp"].isoformat(),
                    "duration_minutes": None,
                    "resolved": False,
                    "limit_low": None,
                    "limit_high": mkt_max,
                    "peak_value": round(value, 3),
                    "max_deviation": round(value - mkt_max, 3),
                })

    compliant = not any(SEVERITY_ORDER[f["severity"]] >= SEVERITY_ORDER["major"] for f in findings)
    return {"compliant": compliant, "findings": findings, "mkt_c": mkt}


def escalation_level(severity, rules):
    """Return the escalation rule (dict) configured for a severity, or None."""
    for rule in rules:
        if severity in rule.get("severities", []):
            return rule
    return None


def check_custody(events):
    """Check chain-of-custody continuity. Returns a list of issue strings."""
    issues = []
    holder = None
    last_ts = None
    seen = set()
    for index, event in enumerate(events):
        event_id = event.get("event_id")
        if not event_id:
            issues.append(f"event #{index}: missing event_id")
        elif event_id in seen:
            issues.append(f"{event_id}: duplicate event_id")
        seen.add(event_id)
        try:
            ts = parse_timestamp(event.get("timestamp"))
        except ValueError:
            issues.append(f"{event_id}: missing or invalid timestamp")
            ts = None
        if ts is not None:
            if last_ts is not None and ts < last_ts:
                issues.append(f"{event_id}: timestamp earlier than previous event")
            last_ts = ts
        etype = event.get("type")
        if index == 0 and etype != "dispatch":
            issues.append(f"{event_id}: custody chain must start with dispatch")
        if etype in ("handoff", "receipt"):
            if event.get("from_party") != holder:
                issues.append(
                    f"{event_id}: custody break, from_party {event.get('from_party')!r} "
                    f"but holder is {holder!r}"
                )
            if not event.get("signed_by"):
                issues.append(f"{event_id}: {etype} not signed")
        if etype in ("dispatch", "handoff", "receipt"):
            holder = event.get("to_party")
        if etype == "receipt" and index != len(events) - 1:
            issues.append(f"{event_id}: events recorded after receipt")
    if not events or events[-1].get("type") != "receipt":
        issues.append("shipment has no receipt event")
    return issues


def _entry_hash(entry):
    body = {k: v for k, v in entry.items() if k != "hash"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def append_audit_entry(log, event_type, actor, payload, timestamp):
    """Append a hash-chained entry to ``log`` (a list) and return it."""
    entry = {
        "seq": len(log) + 1,
        "timestamp": parse_timestamp(timestamp).isoformat(),
        "event_type": event_type,
        "actor": actor,
        "payload": payload,
        "prev_hash": log[-1]["hash"] if log else GENESIS_HASH,
    }
    entry["hash"] = _entry_hash(entry)
    log.append(entry)
    return entry


def verify_audit_log(log, trusted_head=None):
    """Return (ok, index_of_first_bad_entry). Truncation needs ``trusted_head``."""
    prev = GENESIS_HASH
    for index, entry in enumerate(log):
        if (
            entry.get("seq") != index + 1
            or entry.get("prev_hash") != prev
            or entry.get("hash") != _entry_hash(entry)
        ):
            return False, index
        prev = entry["hash"]
    if trusted_head is not None and prev != trusted_head:
        return False, len(log)
    return True, None


def _csv_safe(value):
    # Neutralise spreadsheet formula injection in text cells.
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    if value is None:
        return ""
    return value


def write_findings_csv(findings, fh, rules=None):
    writer = csv.writer(fh, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for finding in findings:
        row = dict(finding)
        rule = escalation_level(finding["severity"], rules or [])
        row["escalation_level"] = rule.get("level") if rule else None
        writer.writerow([_csv_safe(row.get(col)) for col in CSV_COLUMNS])


def _load_config(path, profile_name):
    with open(path, encoding="utf-8") as fh:
        if path.endswith((".yaml", ".yml")):
            import yaml  # optional dependency, only for reading skill.yaml directly

            data = yaml.safe_load(fh)
        else:
            data = json.load(fh)
    if "profiles" in data:
        name = profile_name or data.get("thresholds", {}).get("active_profile")
        profile = data["profiles"][name]
        max_gap = data.get("sensor_health", {}).get("max_reading_gap_minutes", 15)
        rules = data.get("escalation", [])
        return profile, max_gap, rules
    return data, data.get("max_reading_gap_minutes", 15), data.get("escalation", [])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", required=True, help="profile JSON, or skill.yaml")
    parser.add_argument("--profile", help="profile name when --config has 'profiles'")
    parser.add_argument("--readings", required=True, help="JSON list of readings")
    parser.add_argument("--csv", help="write findings CSV to this path")
    args = parser.parse_args(argv)

    profile, max_gap, rules = _load_config(args.config, args.profile)
    with open(args.readings, encoding="utf-8") as fh:
        readings = json.load(fh)
    result = evaluate(readings, profile, max_gap_minutes=float(max_gap))
    if args.csv:
        with open(args.csv, "w", encoding="utf-8", newline="") as fh:
            write_findings_csv(result["findings"], fh, rules)
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if result["compliant"] else 2


if __name__ == "__main__":
    sys.exit(main())
