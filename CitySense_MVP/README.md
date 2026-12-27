# CitySense MVP

CitySense is a local System Analysis and Design course project for Xuhui district. It demonstrates city-condition queries, citizen reports, rule-triggered events, evidence review, human approval, work-order receipts, onsite verification, and citizen tracking.

See [SRS coverage and acceptance](../docs/srs-implementation.md) for supported workflows and outstanding data and deployment dependencies.
See [Pilot release](../docs/pilot-release.md) for staff account enrollment, the local planner, mobile installation, and acceptance runs.
The [course delivery and walkthrough](../docs/course-delivery.md) describes the Chinese-language demonstration and verification results.

## Run locally

Requirements: Python 3.10 or newer. The application uses only the Python standard library.

Double-click `启动网站.bat` or run `powershell -ExecutionPolicy Bypass -File .\start.ps1`. Open <http://127.0.0.1:8000/>. Public queries are available to visitors. Reports, tracking and staff workspaces require a local account. Use `python .\staff_accounts.py set <username> <role>` in this directory to create an account. Valid roles are `citizen`, `operator`, `reviewer`, and `admin`.

To run with the pilot data settings, use:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
./start.ps1 -Staff
```

Open <http://127.0.0.1:8000>. The SQLite database is created at `instance/city_sense.sqlite3` relative to the current working directory. To use another path or port:

```powershell
$env:CITYSENSE_DB_PATH = "$PWD\instance\citysense.sqlite3"
$env:CITYSENSE_PORT = "8002"
./start.ps1 -Staff
```

For a classroom walkthrough using the role selector, double-click `启动课程演示.bat` or run `./start.ps1 -CourseDemo`. This loopback-only mode uses `instance/course/city_sense.sqlite3` by default. Account-based operation keeps new reports tied to the citizen who submitted them. Earlier reports can still be tracked with the original code after signing in as a citizen.

The server refreshes the external sources every 10 minutes. Set `CITYSENSE_POLL_SECONDS=0` to disable polling. Positive values are clamped to at least 60 seconds. The dashboard checks for updates once a minute while its page is visible. Manual refresh remains available.

## Demo flows

- Query air quality, weather, traffic, and public-resource observations.
- Subscribe to in-app city alerts by topic in this browser.
- Request a travel advisory based on available city observations.
- Submit a facility report, confirm it, then look it up by its tracking code.
- As an operator, review monitoring trends and investigations queued by rules or citizen reports and claim escalations. As a reviewer, approve, modify, or reject pending plans.
- Execute an approved plan to create an internal work order where applicable. Record a field-verification note before closure. A citizen can follow the linked work order using the original tracking code.
- As an administrator, adjust bounded rule thresholds, enable or disable data sources and action tools, and review versioned strategy changes.

The citizen air quality summary uses the category and time published for Xuhui District. The source is a public report page. CitySense displays that an update is unavailable when the report cannot be read or its data is stale. [Shanghai district air quality report](https://link.sthj.sh.gov.cn/aqi/subarea/subarea.jsp)

AMap supplies district current weather when configured. The fallback and forecast use Open-Meteo estimates near Xujiahui (31.1883° N, 121.4365° E). The operations console also retains CAMS-based air quality model estimates. [Open-Meteo weather](https://open-meteo.com/en/docs) · [Air quality model](https://open-meteo.com/en/docs/air-quality-api) · [CAMS](https://atmosphere.copernicus.eu/) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

Citizen traffic and parking searches use AMap when `CITYSENSE_AMAP_KEY` is configured. The classroom demo links to Shanghai Parking for live spaces, Jiushi Sports for bookings, and Suishenxing for real-time transit arrivals. The operator exercise includes simulated traffic and facility events. [Configuration](使用说明.md#实时路况和设施空位)

Air and weather refresh independently. Operations views retain the last successful observation in history when a source fails. Citizen views show unavailable or estimated data as appropriate. An unchanged observation is stored once per source time and metric. Rules require a newer, recent observation before triggering again. In the operator view, **刷新数据源** reports whether sources were reached and whether any observations were added.

Evidence is limited to the same district or a broader matching area and observation-specific freshness windows. Action receipts are local simulations and require a separate operator note to close an event.

Citizen alert preferences are stored in the current browser. Eligible current, genuine observations can produce an in-app notice after human approval and execution. Travel advice requests route and time estimates from AMap for named public locations. The route estimates and district-level environmental information have separate sources.

Use `CITYSENSE_MOCK_SERIES=1` to include simulated resource time series in scheduled and manual operations refreshes. `GET /api/open/v1` lists the shareable hourly series and their attribution.

## Tests

Run the service and HTTP tests from this directory:

```powershell
./test.ps1
```

## Prototype boundaries

The local pilot has managed accounts and a durable investigation queue. The optional local Qwen planner selects a read-only follow-up for eligible investigations. Staff retain approval and execution authority. The pilot still needs an institutional deployment environment and authorization for municipal work-order integration. Report tracking codes are HMAC-derived and stored as keyed digests, with the local secret key kept beside the SQLite database.
