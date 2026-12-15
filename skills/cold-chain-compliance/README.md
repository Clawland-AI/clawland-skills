# cold-chain-compliance

GSP/HACCP-oriented cold chain monitoring for cold storage, refrigerated transport and
receiving checks.

| File | Purpose |
|------|---------|
| `skill.yaml` | Skill definition: profiles, sensor health, custody, audit log, reports, escalation |
| `scripts/cold_chain.py` | Reference evaluator (Python 3 standard library only) |
| `templates/compliance-report.md` | PDF-ready regulatory report template |
| `examples/sample-readings.json` | Synthetic readings with a transient breach, an excursion and a gap |
| `tests/test_cold_chain.py` | Unit tests |

## Configuration

Select a profile with `thresholds.active_profile`:

| Profile | Range °C | Grace | Critical after | Humidity % |
|---------|----------|-------|----------------|------------|
| `pharma_refrigerated` | 2 – 8 | 15 min | 60 min or ±3 °C | ≤ 75 |
| `pharma_frozen` | −25 – −15 | 10 min | 30 min or ±5 °C | – |
| `chilled_food_haccp` | −1 – 5 | 20 min | 120 min or ±3 °C | 80 – 95 |

These numbers are **defaults, not regulatory values**. Site QA must confirm them against the
product label, the stability data and the regulation that applies (EU GDP/GSP, local HACCP plan).

## Rules

- **Excursion**: a run of consecutive out-of-range readings for one sensor. It counts from the
  first out-of-range reading to the first in-range reading after it, so time without data
  counts as out of range.
  - duration ≤ grace → `transient` / `warning`
  - duration > grace → `excursion` / `major`
  - duration > critical minutes, or deviation ≥ critical delta → `excursion` / `critical`
  - no in-range reading yet → `resolved: false`. Severity is based on the duration so far, so
    a breach that has just started is only a warning until the grace period ends.
- **Humidity**: same rules, using the `humidity_*` settings.
- **Sensor health**: a gap between readings longer than `sensor_health.max_reading_gap_minutes`
  gives a `sensor_gap` / `major` finding.
- **MKT**: Mean Kinetic Temperature (Haynes equation, ΔH = 83.144 kJ/mol) per sensor. A
  `mkt` / `major` finding is raised if it is above `mkt_max_c`. The calculation assumes readings
  are equally spaced.
- **Compliant** means there are no `major` or `critical` findings.
- **Input validation**: timestamps must be ISO-8601 with a UTC offset. Readings for the same
  sensor at the same timestamp, values that are NaN, infinite or not numbers, and humidity
  outside 0–100 are rejected.
- **Chain of custody**: starts with `dispatch` and ends with `receipt`. Each `handoff`/`receipt`
  must be signed, and its `from_party` must be the previous `to_party`. Event IDs must be
  unique and timestamps must not go backwards. A missing timestamp, or one without a UTC offset,
  is reported as an issue rather than stopping the check.

## Escalation

| Level | Severity | Notify | Within |
|-------|----------|--------|--------|
| 1 | warning | shift operator | 15 min |
| 2 | major | + QA manager | 30 min |
| 3 | critical | + Responsible Person | 60 min |

## Tamper-evident audit log

Each entry has `seq, timestamp, event_type, actor, payload, prev_hash, hash`.
`hash = SHA-256(canonical JSON of the entry without "hash")`. The first entry uses a genesis
`prev_hash` of 64 zeros. `verify_audit_log` finds edited, deleted or reordered entries.
A hash chain cannot detect entries removed from the **end** of the log, so publish the latest
hash outside the device (for example in the signed daily report) and pass it as `trusted_head`.
The log shows tampering but does not stop it. Access control and backups are still needed.

## Reports

- CSV columns (also listed in `reports.csv_columns`): `sensor_id, kind, classification,
  severity, escalation_level, start, end, duration_minutes, resolved, limit_low, limit_high,
  peak_value, max_deviation`. If a text cell starts with `= + - @`, a `'` is added in front so
  spreadsheets don't run it as a formula.
- PDF-ready: fill in `templates/compliance-report.md` and convert it with any Markdown-to-PDF
  tool. The skill does not include a PDF renderer.

## Usage and validation

```bash
cd skills/cold-chain-compliance
python3 scripts/cold_chain.py --config skill.yaml --readings examples/sample-readings.json --csv report.csv
# exit code 0 = compliant, 2 = non-compliant
python3 -m unittest discover -s tests -v
```

`--config skill.yaml` needs PyYAML. A flat JSON profile (the keys of one `profiles` entry, with an
optional `escalation` list) works without it.

Sample output fields for `examples/sample-readings.json` (profile `pharma_refrigerated`):

| kind | severity | duration_minutes |
|------|----------|------------------|
| temperature | warning | 5.0 |
| temperature | major | 25.0 |
| sensor_gap | major | 30.0 |

## Assumptions

- Tool names in `skill.yaml` (`read_sensor`, `send_alert`, `log_data`, `exec`) follow the example
  in the repository README. The host agent must provide them.
- Readings are already converted to °C and %RH. Calibration certificates, battery levels and
  e-signatures come from outside this skill. They are recorded in custody and audit payloads,
  not checked.
- The skill helps with compliance but does not certify it. It has not been validated under
  21 CFR Part 11 or EU GDP.
