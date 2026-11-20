# Part II — Supplementary Design Models

These PlantUML sources supplement, and do not overwrite, the original Part I
models in `/models`. They turn the project from a concept/SRS into a candidate
implementation blueprint. Every operational number below is an assumption for
the Part III prototype or proof of concept (PoC), not a measured result or a
claim of production readiness.

## Model index

| File | View | What it makes explicit |
|---|---|---|
| `logical_architecture.puml` | Logical/system | Citizen and operator tasks, API and worker responsibilities, source adapters, bounded investigation, persistence and human approval boundary |
| `deployment.puml` | Deployment candidate | One-region pilot node placement, public/private network boundaries, outbound dependencies, backup target and single-host failure domain |
| `domain_class.puml` | Domain and persistence | Observation provenance, evidence snapshots, immutable plan versions, approvals, action receipts, worker leases and audit trail |
| `approval_sequence.puml` | UML interaction for UC-05/UC-12 | Exact-version approval, atomic approval/job creation, worker lease, idempotent dispatch and `UNKNOWN` reconciliation |

The selected important interaction is operator review of a cross-domain
incident and approval of a proposed, non-physical action. A changed plan or
stale evidence requires a new version and another decision. Worker delivery is
at least once; no exactly-once claim is made for an external side effect.

## Pilot envelope and transparent calculations

- **Scope:** one regional/course pilot; 100 logical observation locations, 3
  metrics per location, one sample every 5 minutes. This deliberately avoids
  representing a whole-city or national production deployment.
- **Write volume:** `100 × 3 × (24 × 60 / 5) = 86,400 observations/day`, or an
  average of `1 observation/second`. Batching and real provider request count
  depend on source API contracts; API quota and coverage remain unknown until
  access is checked.
- **API load:** assume 100 active viewers polling an already-materialized
  dashboard every 20 seconds: `100 / 20 = 5 requests/second`. A `10×` burst
  gives a **test target** of 50 mixed business API requests/second, including
  action writes and investigation-status polling (candidate 95% read / 5%
  write workload). Static assets are additional. The mix and retry budget must
  be validated; this is not a measured production load.
- **30-day storage estimate:** use 512 bytes per observation and a 3× row/index
  planning factor: `86,400 × 512 × 30 × 3 = 3,981,312,000 bytes`, approximately
  **3.98 GB** (decimal). Add the project estimates of **0.66 GB for events**,
  **1.84 GB for audit records**, and **1.40 GB for logs**. Exact total is
  7.888064 GB; round the total once to **7.89 GB** (do not sum rounded display
  values).
  These are sizing estimates, not measured footprints. They exclude uncertainty
  such as OS/container image allocation, WAL bursts, filesystem overhead,
  backups, and free-space reserve; measure the actual schema and restore/backups
  separately in the PoC.
- **Starting VM candidate:** one VM, 4 vCPU, 8 GB RAM, 80 GB SSD in one region.
  The 7.89 GB estimated pilot data/log total is about 9.9% of the nominal disk
  capacity, before OS/container images, WAL, backups, and free-space reserve;
  confirm the remaining budget against the actual VM image and retention policy.
  The node layout is:
  Caddy exposes HTTPS 443, while FastAPI API, a separately restartable Worker
  process, and PostgreSQL remain on a private container network. This is a
  load-test starting point, not a capacity guarantee. It intentionally accepts
  a shared host/database failure domain; it is not HA.
- **Recovery targets:** encrypted daily off-host backup; proposed RPO 24 hours
  and RTO 4 hours, both to be tested with a timed restore. These are objectives,
  not demonstrated recovery performance.
- **Agent/work bounds:** rules trigger events and ordinary queries bypass the
  LLM. Only multi-source investigation may call an external LLM; candidate
  limits are 2 LLM calls, 6 read-only tool calls, 30 seconds execution budget,
  and 30 seconds queue wait. Exceeding a limit yields an explicit pending or
  human-review state. Tune the limits with latency, cost, evidence-quality, and
  load tests.

## Design constraints encoded in the diagrams

1. **Authorization:** enforce role, region, and citizen ownership in the API and
   again at the action boundary. UI hiding is not an access-control measure.
2. **Approval binding:** approval stores the immutable plan version and hash;
   each version has at most one terminal decision. Candidate validity is 10
   minutes. Changed actions or evidence references require a new version. New
   observations alone do not invalidate approval: retain the approved snapshot
   alongside the latest value, and request review only when the snapshot exceeds
   the freshness threshold, quality is revoked, or a substantive-change rule
   fires. The 10-minute freshness threshold and substantive-change rules remain
   PoC candidates.
3. **Task processing:** PostgreSQL stores jobs alongside the records whose
   consistency matters. Claim/lease work in short transactions; release database
   locks before network calls; check the lease token before writes. Consider a
   separate broker only if measured queue delay/throughput justifies it.
4. **External actions:** an automatically dispatched `EXECUTE` adapter must
   support both a stable idempotency key and status query. A timeout or an
   expired lease on `DISPATCHING` first moves the action to `UNKNOWN`; query by
   key/reference before considering any retry. If either capability is absent,
   stop automatic replay and escalate to human reconciliation. There remains a
   network race after the last lease check, so adapter-side idempotency is
   essential. Real physical controls are outside this pilot; work-order,
   notification and signal actions are simulated and marked `MOCK`.
5. **Storage evolution:** begin with PostgreSQL for normalized observations,
   incidents, evidence, plan/approval/action, jobs, and audit. Consider time
   partitioning, a dedicated time-series store, or a queue only after observed
   retention/query/queue evidence; avoid an unvalidated multi-store stack.

## Validation status

- Source contents were reviewed against the Part I SRS use cases and the Part
  II assignment rubric. Multiplicities, state labels, and authorization / retry
  notes were inspected for consistency with the proposal.
- Capacity figures match `CitySense_项目设计方案_PartII.md`: exact total
  7.888064 GB, rounded once to 7.89 GB.
- All four sources passed `-checkonly` and were rendered to PNG and SVG using
  official PlantUML **1.2026.10** (Java 21; Graphviz 2.44.1 reported by
  PlantUML). Chinese font rendering, clipping and renderer error pages were
  visually checked. All outputs use Microsoft YaHei and no network include.
  The domain model is wide: use a large landscape appendix page or the SVG
  rather than reducing it to a small portrait page.
- The sequence specifies a lease-expiry injection between the final recheck
  and send. This is a design-level test case, not an executed adapter test.
- No deployment benchmark, API quota check, restore drill, external-action
  idempotency test, LLM cost measurement, or security test is claimed here.

### Reproduction commands

Run from the repository root in PowerShell. The official jar was downloaded
from Maven Central at
`https://repo.maven.apache.org/maven2/net/sourceforge/plantuml/plantuml/1.2026.10/plantuml-1.2026.10.jar`.
Its size is 28,037,129 bytes and the ZIP header is `50-4B-03-04`;
`java -jar $jar -version` successfully reports version 1.2026.10.

```powershell
$jar = 'output\tools\plantuml-1.2026.10.jar'
$models = Get-ChildItem 'docs\part-ii\models' -Filter '*.puml'
foreach ($model in $models) {
    java -jar $jar -charset UTF-8 -checkonly $model.FullName
    if ($LASTEXITCODE -ne 0) { throw "Syntax check failed: $($model.Name)" }
    java -jar $jar -charset UTF-8 -tpng $model.FullName
    if ($LASTEXITCODE -ne 0) { throw "PNG failed: $($model.Name)" }
    java -jar $jar -charset UTF-8 -tsvg $model.FullName
    if ($LASTEXITCODE -ne 0) { throw "SVG failed: $($model.Name)" }
}
```
