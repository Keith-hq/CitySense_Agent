# CitySense MVP

CitySense is a local prototype for a Xuhui District city-service pilot. It demonstrates city-condition queries, citizen reports, rule-triggered operations events, evidence review, human approval, simulated action receipts, and audit history.

## Run locally

Requirements: Python 3.10 or newer. The application uses only the Python standard library.

```powershell
Set-ExecutionPolicy -Scope Process Bypass
./start.ps1
```

Open <http://127.0.0.1:8000>. The SQLite database is created at `instance/city_sense.sqlite3` relative to the current working directory. To use another path or port:

```powershell
$env:CITYSENSE_DB_PATH = "$PWD\instance\citysense.sqlite3"
$env:CITYSENSE_PORT = "8001"
./start.ps1
```

The browser includes three demo roles: citizen, operator, and administrator. The role selector is for classroom demonstration only; it is not account authentication. The server binds to `127.0.0.1` by default.

The server performs a low-frequency Open-Meteo refresh every 10 minutes. Set `CITYSENSE_POLL_SECONDS=0` to disable it; positive values are clamped to at least 60 seconds. The dashboard checks for updates once a minute while its page is visible. Manual refresh remains available.

## Demo flows

- Query air quality, weather, traffic, and public-resource observations.
- Submit a facility report, confirm it, then look it up by its tracking code.
- As an operator, refresh data, simulate an observation, investigate an event, review evidence, and approve, modify, or reject a plan.
- Execute only an approved plan, inspect its simulated receipt, then record a separate field-verification note before closing the event.
- As an administrator, adjust bounded rule thresholds and review source status.

Open-Meteo supplies air-quality and weather estimates for a grid near Xujiahui, including precipitation, humidity, wind and short-term forecasts. These estimates are not on-site measurements and forecasts are predictions. Air and weather refresh independently. Failed refreshes retain earlier values and mark the source unavailable; initial seeded values are labeled demo data. Traffic and resource occupancy remain fixtures. Evidence is limited to the same district or a broader matching area and observation-specific freshness windows. Operations do not connect to real municipal systems; action receipts are local simulations and require a separate operator note to close an event.

## Tests

Run the service and HTTP tests from this directory:

```powershell
./test.ps1
```

## Prototype boundaries

This project is a coursework MVP, not a production deployment. It has no real identity provider, external work-order integration, durable job queue, service-level monitoring, or production security review. The server rejects non-local bind addresses because the demo role selector is not authentication. The citizen query sends the question and public observation snapshot to a configured third-party model service. Investigation and plan generation remain rule- and template-based. See `使用说明.md` for configuration, privacy, and limitations.
