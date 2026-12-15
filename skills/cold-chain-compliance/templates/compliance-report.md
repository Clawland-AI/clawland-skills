# Cold Chain Compliance Report

<!-- PDF-ready: render with any Markdown-to-PDF tool (e.g. pandoc). -->

| Field | Value |
|-------|-------|
| Report ID | {{report_id}} |
| Site / Vehicle | {{site_or_vehicle_id}} |
| Shipment / Lot | {{shipment_id}} / {{lot_number}} |
| Profile | {{profile_name}} ({{min_temp_c}} to {{max_temp_c}} °C) |
| Period | {{period_start}} – {{period_end}} (ISO-8601, UTC offset) |
| Sensors | {{sensor_ids}} |
| Calibration certificates | {{calibration_refs}} |
| Overall result | {{COMPLIANT / NON-COMPLIANT}} |

## 1. Temperature summary

| Sensor | Min °C | Max °C | MKT °C | Readings | Gaps |
|--------|--------|--------|--------|----------|------|
| {{sensor_id}} | {{min}} | {{max}} | {{mkt_c}} | {{count}} | {{gap_count}} |

## 2. Findings (excursions, humidity, sensor gaps, MKT)

Same columns as the CSV export (`reports.csv_columns` in `skill.yaml`).

| Sensor | Kind | Severity | Escalation | Start | End | Duration (min) | Resolved | Peak | Max deviation |
|--------|------|----------|------------|-------|-----|----------------|----------|------|---------------|
| {{sensor_id}} | {{kind}} | {{severity}} | {{escalation_level}} | {{start}} | {{end}} | {{duration_minutes}} | {{resolved}} | {{peak_value}} | {{max_deviation}} |

## 3. Chain of custody

| Event ID | Time | Type | From | To | Signed by |
|----------|------|------|------|----|-----------|
| {{event_id}} | {{timestamp}} | {{type}} | {{from_party}} | {{to_party}} | {{signed_by}} |

Custody issues: {{custody_issues or "none"}}

## 4. Corrective actions

| Finding | Action taken | By | Time | Deviation record |
|---------|--------------|----|------|------------------|
| {{finding_ref}} | {{action}} | {{operator}} | {{timestamp}} | {{deviation_id}} |

## 5. Audit trail integrity

| Field | Value |
|-------|-------|
| Audit entries | {{entry_count}} |
| Chain verification | {{PASS / FAIL at seq N}} |
| Head hash (SHA-256) | {{head_hash}} |
| CSV file SHA-256 | {{csv_sha256}} |

## 6. Sign-off

| Role | Name | Signature | Date |
|------|------|-----------|------|
| Prepared by (operator) | | | |
| Reviewed by (QA) | | | |
| Approved by (Responsible Person) | | | |
