# Phase 5B.8 — Benchmarking, quota arbitration and private-pilot routing

This phase adds offline-testable benchmark and routing machinery only. It does
not commit private evidence, benchmark outputs, credential fingerprints, usage
ledgers or review records. All tests use fake HTTP transports and synthetic
fixtures.

## Components

- `pipelines/benchmark/discover_models.py` — paginated catalogue walk and
  classification; records exact model IDs, methods, limits, thinking flags and
  dashboard-quota evidence supplied by the operator. Unknown or unverified
  capabilities are never invented.
- `pipelines/benchmark/benchmark_models.py` — checkpointed, content-addressed,
  quota-reserved runner. It records availability, schema compatibility, token
  accounting, latency and error classes; temporary HTTP 503s are classified as
  temporary, not permanent unavailability.
- `pipelines/benchmark/evaluate_models.py` — deterministic rubric scoring,
  separate availability/schema/reliability/reasoning fields, `UNSCORED` for
  models without valid responses, writer/auditor independence checks and
  standalone HTML/Markdown/CSV exports.
- `pipelines/benchmark/long_context.py` — synthetic long-document recall and
  omission scoring. Calibration uses the official `countTokens` endpoint to
  keep measured inputs within ±5% of each target tier and fails closed outside
  tolerance.
- `pipelines/benchmark/reliability.py` — repeat-trial harness with sample-size
  reporting; no p95 claim is made from a single request.
- `pipelines/benchmark/reconcile.py` — immutable-ledger reconciliation across
  benchmark and production usage; explains every reservation, retries,
  timeouts, orphan reservations and duplicate report reuse.
- `pipelines/automation/model_router.py` — Google-only three-model private-pilot
  routing with dynamic auditor independence, alias collision handling,
  persistent circuit breakers and explicit experimental inventory.
- `pipelines/automation/quota.py` — atomic shared-ledger quota manager with
  per-model 80% limits, separate UTC and Pacific reset accounting, concurrency
  controls, ₹0 expenditure ceiling, paid-fallback disabled and optional
  SHA-256 credential binding. A changed or conflicting credential falls back to
  the conservative ceiling until reconfirmed.
- `pipelines/automation/worker.py`, `cache.py`, `operations.py`,
  `workstreams.py` — durable lease recovery, dependency-aware queueing,
  content-addressed stage caching, legal alias dictionaries and private
  operations snapshots.

## Safe local configuration

Copy `pipelines/automation/quota-config.example.json` to a private output
folder outside the checkout and edit placeholders there. Never commit a
populated quota configuration, API credential, fingerprint, usage database or
private evidence folder.

## Tests

```bash
python3 -m unittest tests.verify_automation tests.verify_evidence_index \
  tests.verify_gemini tests.verify_model_router tests.verify_gemma \
  tests.verify_phase5b7 tests.verify_phase5b8 tests.verify_phase5b8_2 \
  tests.verify_benchmark
python3 tests/verify_v1.py
```

These tests are offline only: fake HTTP connections, temporary directories,
synthetic fixtures and no live provider request. Release eligibility remains
fail-closed and separate from machine checks.
