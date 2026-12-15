"""Tests for the cold-chain-compliance reference evaluator (stdlib unittest)."""

import contextlib
import copy
import csv
import io
import json
import math
import os
import sys
import tempfile
import unittest

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SKILL_DIR, "scripts"))

import cold_chain as cc  # noqa: E402

PROFILE = {
    "min_temp_c": 2.0,
    "max_temp_c": 8.0,
    "temp_grace_minutes": 15,
    "temp_critical_minutes": 60,
    "temp_critical_delta_c": 3.0,
    "mkt_max_c": 8.0,
    "min_humidity_pct": None,
    "max_humidity_pct": 75.0,
    "humidity_grace_minutes": 30,
    "humidity_critical_minutes": 240,
    "humidity_critical_delta_pct": 15.0,
}

RULES = [
    {"level": 1, "severities": ["warning"]},
    {"level": 2, "severities": ["major"]},
    {"level": 3, "severities": ["critical"]},
]


def series(sensor, start_minute, temps, step=5, humidity=None):
    out = []
    for i, t in enumerate(temps):
        minute = start_minute + i * step
        row = {
            "sensor_id": sensor,
            "timestamp": f"2026-01-10T{8 + minute // 60:02d}:{minute % 60:02d}:00Z",
            "temperature_c": t,
        }
        if humidity is not None:
            row["humidity_pct"] = humidity[i]
        out.append(row)
    return out


def kinds(result, kind):
    return [f for f in result["findings"] if f["kind"] == kind]


class MktTests(unittest.TestCase):
    def test_constant_temperature_mkt_equals_temperature(self):
        self.assertAlmostEqual(cc.mean_kinetic_temperature([5.0] * 10), 5.0, places=6)

    def test_mkt_weights_warm_readings_above_arithmetic_mean(self):
        mkt = cc.mean_kinetic_temperature([2.0, 8.0])
        self.assertGreater(mkt, 5.0)
        self.assertLess(mkt, 8.0)

    def test_mkt_rejects_empty(self):
        with self.assertRaises(ValueError):
            cc.mean_kinetic_temperature([])


class ExcursionTests(unittest.TestCase):
    def test_in_range_is_compliant(self):
        result = cc.evaluate(series("s1", 0, [4, 5, 6, 5]), PROFILE)
        self.assertTrue(result["compliant"])
        self.assertEqual(result["findings"], [])

    def test_short_breach_within_grace_is_transient_warning(self):
        result = cc.evaluate(series("s1", 0, [5, 8.5, 5]), PROFILE)
        (f,) = kinds(result, "temperature")
        self.assertEqual((f["classification"], f["severity"]), ("transient", "warning"))
        self.assertEqual(f["duration_minutes"], 5.0)
        self.assertTrue(f["resolved"])
        self.assertTrue(result["compliant"])

    def test_breach_longer_than_grace_is_major(self):
        # out of range at 5,10,15,20 ; back in range at 25 -> 20 minutes
        result = cc.evaluate(series("s1", 0, [5, 9, 9, 9, 9, 6]), PROFILE)
        (f,) = kinds(result, "temperature")
        self.assertEqual((f["classification"], f["severity"]), ("excursion", "major"))
        self.assertEqual(f["duration_minutes"], 20.0)
        self.assertEqual(f["peak_value"], 9.0)
        self.assertFalse(result["compliant"])

    def test_exactly_grace_is_still_transient(self):
        result = cc.evaluate(series("s1", 0, [5, 9, 9, 9, 6]), PROFILE)  # 15 min
        self.assertEqual(kinds(result, "temperature")[0]["severity"], "warning")

    def test_long_breach_is_critical(self):
        temps = [5] + [9] * 14 + [5]  # 70 minutes out of range
        result = cc.evaluate(series("s1", 0, temps), PROFILE)
        self.assertEqual(kinds(result, "temperature")[0]["severity"], "critical")

    def test_large_deviation_is_critical_even_if_short(self):
        result = cc.evaluate(series("s1", 0, [5, 12, 5]), PROFILE)
        self.assertEqual(kinds(result, "temperature")[0]["severity"], "critical")

    def test_low_breach_freezing(self):
        result = cc.evaluate(series("s1", 0, [5, 1.0, 1.0, 1.0, 1.0, 4]), PROFILE)
        (f,) = kinds(result, "temperature")
        self.assertEqual(f["severity"], "major")
        self.assertEqual(f["max_deviation"], 1.0)

    def test_unresolved_breach_is_reported_open(self):
        result = cc.evaluate(series("s1", 0, [5, 9, 9]), PROFILE)
        (f,) = kinds(result, "temperature")
        self.assertFalse(f["resolved"])
        self.assertEqual(f["end"], "2026-01-10T08:10:00+00:00")

    def test_sensors_are_evaluated_independently(self):
        readings = series("a", 0, [5, 9, 5]) + series("b", 0, [5, 5, 5])
        result = cc.evaluate(readings, PROFILE)
        self.assertEqual([f["sensor_id"] for f in result["findings"]], ["a"])

    def test_mixed_utc_offsets_are_ordered_correctly(self):
        readings = [
            {"sensor_id": "s", "timestamp": "2026-01-10T10:10:00+02:00", "temperature_c": 5},
            {"sensor_id": "s", "timestamp": "2026-01-10T08:00:00Z", "temperature_c": 5},
            {"sensor_id": "s", "timestamp": "2026-01-10T08:05:00Z", "temperature_c": 9},
        ]
        (f,) = kinds(cc.evaluate(readings, PROFILE), "temperature")
        self.assertEqual(f["duration_minutes"], 5.0)

    def test_humidity_breach(self):
        readings = series("s1", 0, [5] * 9, humidity=[60, 80, 80, 80, 80, 80, 80, 80, 60])
        (f,) = kinds(cc.evaluate(readings, PROFILE), "humidity")
        self.assertEqual(f["severity"], "major")  # 35 min > 30 min grace
        self.assertEqual(f["duration_minutes"], 35.0)

    def test_mkt_limit_finding(self):
        profile = dict(PROFILE, mkt_max_c=5.0)
        result = cc.evaluate(series("s1", 0, [6, 6, 6]), profile)
        self.assertEqual(len(kinds(result, "mkt")), 1)
        self.assertAlmostEqual(result["mkt_c"]["s1"], 6.0, places=3)


class SensorHealthTests(unittest.TestCase):
    def test_reading_gap_is_reported(self):
        result = cc.evaluate(series("s1", 0, [5, 5], step=20), PROFILE, max_gap_minutes=15)
        (f,) = kinds(result, "sensor_gap")
        self.assertEqual(f["duration_minutes"], 20.0)
        self.assertFalse(result["compliant"])

    def test_gap_at_limit_is_not_reported(self):
        result = cc.evaluate(series("s1", 0, [5, 5], step=15), PROFILE, max_gap_minutes=15)
        self.assertEqual(kinds(result, "sensor_gap"), [])


class InputValidationTests(unittest.TestCase):
    def test_duplicate_reading_rejected(self):
        readings = series("s1", 0, [5]) * 2
        with self.assertRaises(ValueError):
            cc.evaluate(readings, PROFILE)

    def test_naive_timestamp_rejected(self):
        with self.assertRaises(ValueError):
            cc.evaluate([{"sensor_id": "s", "timestamp": "2026-01-10T08:00:00", "temperature_c": 5}], PROFILE)

    def test_non_finite_and_non_numeric_values_rejected(self):
        for bad in (float("nan"), math.inf, "5", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cc.evaluate([{"sensor_id": "s", "timestamp": "2026-01-10T08:00:00Z", "temperature_c": bad}], PROFILE)

    def test_impossible_humidity_rejected(self):
        with self.assertRaises(ValueError):
            cc.evaluate(series("s1", 0, [5], humidity=[120]), PROFILE)


class CustodyTests(unittest.TestCase):
    EVENTS = [
        {"event_id": "e1", "timestamp": "2026-01-10T08:00:00Z", "type": "dispatch",
         "from_party": "warehouse", "to_party": "carrier-A", "signed_by": "w.op"},
        {"event_id": "e2", "timestamp": "2026-01-10T12:00:00Z", "type": "handoff",
         "from_party": "carrier-A", "to_party": "carrier-B", "signed_by": "a.driver"},
        {"event_id": "e3", "timestamp": "2026-01-10T18:00:00Z", "type": "receipt",
         "from_party": "carrier-B", "to_party": "pharmacy", "signed_by": "p.clerk"},
    ]

    def test_clean_chain_has_no_issues(self):
        self.assertEqual(cc.check_custody(self.EVENTS), [])

    def test_custody_break_detected(self):
        events = copy.deepcopy(self.EVENTS)
        events[2]["from_party"] = "carrier-X"
        issues = cc.check_custody(events)
        self.assertTrue(any("custody break" in i for i in issues), issues)

    def test_unsigned_duplicate_out_of_order_and_missing_receipt(self):
        events = copy.deepcopy(self.EVENTS[:2])
        events[1]["signed_by"] = ""
        events[1]["event_id"] = "e1"
        events[1]["timestamp"] = "2026-01-10T07:00:00Z"
        text = " | ".join(cc.check_custody(events))
        for needle in ("not signed", "duplicate event_id", "earlier than previous", "no receipt"):
            self.assertIn(needle, text)

    def test_bad_timestamp_is_reported_not_raised(self):
        events = copy.deepcopy(self.EVENTS)
        events[1]["timestamp"] = "2026-01-10T12:00:00"  # no UTC offset
        del events[2]["timestamp"]
        issues = cc.check_custody(events)
        self.assertEqual(
            issues,
            ["e2: missing or invalid timestamp", "e3: missing or invalid timestamp"],
        )


class AuditLogTests(unittest.TestCase):
    def build(self):
        log = []
        cc.append_audit_entry(log, "reading", "fridge-01", {"temperature_c": 5.0}, "2026-01-10T08:00:00Z")
        cc.append_audit_entry(log, "excursion", "agent", {"severity": "major"}, "2026-01-10T08:20:00Z")
        cc.append_audit_entry(log, "corrective_action", "op.jane", {"note": "door closed"}, "2026-01-10T08:25:00Z")
        return log

    def test_untampered_log_verifies(self):
        log = self.build()
        self.assertEqual(cc.verify_audit_log(log, trusted_head=log[-1]["hash"]), (True, None))
        self.assertEqual(log[0]["prev_hash"], cc.GENESIS_HASH)

    def test_edited_payload_detected(self):
        log = self.build()
        log[0]["payload"]["temperature_c"] = 4.0
        self.assertEqual(cc.verify_audit_log(log), (False, 0))

    def test_edit_with_recomputed_hash_breaks_next_link(self):
        log = self.build()
        log[1]["payload"]["severity"] = "warning"
        log[1]["hash"] = cc._entry_hash(log[1])
        self.assertEqual(cc.verify_audit_log(log), (False, 2))

    def test_deleted_entry_detected(self):
        log = self.build()
        del log[1]
        self.assertEqual(cc.verify_audit_log(log), (False, 1))

    def test_truncation_needs_trusted_head(self):
        log = self.build()
        head = log[-1]["hash"]
        log.pop()
        self.assertEqual(cc.verify_audit_log(log), (True, None))
        self.assertEqual(cc.verify_audit_log(log, trusted_head=head), (False, 2))


class CsvTests(unittest.TestCase):
    def test_columns_escalation_and_formula_injection(self):
        readings = series("=HYPERLINK(1)", 0, [5, 9, 9, 9, 9, 6]) + series("-cold", 0, [1.5, 5])
        result = cc.evaluate(readings, PROFILE)
        buf = io.StringIO()
        cc.write_findings_csv(result["findings"], buf, RULES)
        rows = list(csv.DictReader(io.StringIO(buf.getvalue())))
        self.assertEqual(list(rows[0].keys()), cc.CSV_COLUMNS)
        by_sensor = {r["sensor_id"]: r for r in rows}
        self.assertIn("'=HYPERLINK(1)", by_sensor)
        self.assertIn("'-cold", by_sensor)
        self.assertEqual(by_sensor["'=HYPERLINK(1)"]["escalation_level"], "2")
        self.assertEqual(by_sensor["'-cold"]["max_deviation"], "0.5")
        self.assertEqual(by_sensor["'-cold"]["limit_high"], "8.0")


class SkillPackageTests(unittest.TestCase):
    def test_skill_yaml_has_required_sections(self):
        with open(os.path.join(SKILL_DIR, "skill.yaml"), encoding="utf-8") as fh:
            top = {line.split(":", 1)[0] for line in fh if line[:1].isalpha()}
        for key in ("name", "version", "description", "agent", "triggers", "tools",
                    "thresholds", "profiles", "sensor_health", "custody", "audit_log",
                    "reports", "escalation", "actions"):
            self.assertIn(key, top)

    def test_skill_yaml_profiles_and_csv_columns(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        with open(os.path.join(SKILL_DIR, "skill.yaml"), encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        self.assertEqual(data["name"], "cold-chain-compliance")
        self.assertIn(data["thresholds"]["active_profile"], data["profiles"])
        self.assertEqual(data["reports"]["csv_columns"], cc.CSV_COLUMNS)
        for name, profile in data["profiles"].items():
            with self.subTest(profile=name):
                self.assertLess(profile["min_temp_c"], profile["max_temp_c"])
                cc.evaluate(series("s", 0, [profile["min_temp_c"]]), profile)
        severities = {s for rule in data["escalation"] for s in rule["severities"]}
        self.assertEqual(severities, set(cc.SEVERITY_ORDER))

    def test_cli_on_sample_readings(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, "profile.json")
            out_csv = os.path.join(tmp, "out.csv")
            with open(config, "w", encoding="utf-8") as fh:
                json.dump(dict(PROFILE, escalation=RULES), fh)
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = cc.main([
                    "--config", config,
                    "--readings", os.path.join(SKILL_DIR, "examples", "sample-readings.json"),
                    "--csv", out_csv,
                ])
            self.assertEqual(code, 2)  # sample is deliberately non-compliant
            with open(out_csv, encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
        got = [(r["kind"], r["severity"], r["duration_minutes"]) for r in rows]
        self.assertEqual(got, [
            ("temperature", "warning", "5.0"),
            ("temperature", "major", "25.0"),
            ("sensor_gap", "major", "30.0"),
        ])


if __name__ == "__main__":
    unittest.main()
