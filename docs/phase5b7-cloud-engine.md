# Phase 5B.7 — Cloud-only legal processing engine

Status: offline infrastructure implemented and tested; live legal processing
unchanged by strict boundaries and still awaiting the unfinished Phase 5B.6.2
MacPherson correction + re-audit window.

## Components

- `pipelines/automation/quota.py` — configurable quota manager: shared and
  per-model requests/min, input tokens/min, requests/day, provider reset
  schedule, expenditure ceiling, adaptive concurrency settings, 80% target
  when a quota is confirmed. Default `quota-config.json` keeps the existing
  **8 requests/UTC-day** ceiling with `"confirmed": false` until AI Studio
  per-project quotas are verified and a higher ceiling is approved.
- `pipelines/automation/worker.py` — standalone SQLite + asyncio worker with a
  pooled connection set, durable job table, atomic leasing, lease expiry
  recovery, delayed retries, checkpoints, global `STOP` switch, graceful
  shutdown, priority ordering and dependency gating. Processing states are
  separate from `review_state` / `publish_state`.
- `pipelines/automation/cache.py` — dependency-based stage cache keyed by
  content hashes plus extraction/prompt/schema/model versions.
- `pipelines/automation/legal_aliases.py` — deterministic Act aliases, reporter
  dictionary, citation detection, section identification, court normalisation,
  metadata extraction and duplicate candidates.
- `gemini.py` — adds multiplicative random jitter to Retry-After/exponential
  backoff; `model_router.py` retains persistent 30-minute circuit breakers
  and Google-only model chains.

## Priorities (high → low)

- `repair` / `re-audit` (100): resolve an existing disputed audit first.
- pilot order: MacPherson (95), then ITC depends on MacPherson completing (90).
- source-verified cases (50); oversized/deferred cases lower.
- Jobs process FIFO within priority; pilot dependency prevents ITC starting
  before MacPherson completes.

## Quota status

Google AI Studio's per-project quota dashboard requires an authorised account
session; no Cloud project/OAuth credentials are present on the host, so actual
free-tier limits were not inferred from successful calls. Public Gemini rate
limit documentation was inspected; it states limits are shown per project in
AI Studio. The operator-approved configuration is supplied privately at runtime
and is not committed to the repository; repository defaults remain fail-closed.
## Priority policy and starvation prevention

- P0 interrupted audits with validated drafts (600)
- P1 short judgments with complete evidence (500)
- P2 high-authority landmark judgments (400)
- P3 long and complex judgments (300)
- P4 OCR and historical documents (200)
- P5 missing sources and identity conflicts (100)
- Waiting jobs gain up to +1000 priority at the default 50/hour aging rate,
  so low-priority work cannot starve behind continuous high-priority arrivals.

## Deterministic lane

Jobs carry `lane=deterministic|inference`. A deterministic worker runs with
`--lane deterministic` while Gemini is unavailable and never touches quota or
network. Deterministic source, scan, identity, date, oversized-work and statute
checks can complete through this worker without inference.

## Dashboard and benchmarks

`operations.snapshot()` feeds the private `index.html` operations panel:
queue/workers, job counts, latency, throughput, cache/retry rates, token use,
quota, model/breaker state, VPS CPU/RAM/disk and ETA. `benchmarks.py` runs
synthetic 10/50/100/500/2,000-job queue benchmarks at concurrency 1/2/4 plus
fault scenarios; these are simulated and separate from live Gemini results.
