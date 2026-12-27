# LexGraph India — Staging Benchmark

- Generated: `2026-12-27T14:26:21Z`
- Base URL: `https://lexgraph-india.aviii.workers.dev`
- Active release during benchmark: `REL_PILOT_1`
- Samples: 5 cache-busting probes + 50 warm sequential requests per route.
- Measurement: wall-clock HTTP latency in ms from the staging run; `rows_read` / `rows_written` / D1 `duration` are medians of real D1 `meta` values from the `X-Lexgraph-Telemetry` response header (staging environment only).

| Route | Probe p50 (ms) | Probe p95 (ms) | Warm p50 (ms) | Warm p95 (ms) | rows_read | rows_written | D1 duration (ms) | d1_queries | served_by_region | Release |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `SSR /acts/indian-contract-act-1872/section-25` | 310.4 | 551.9 | 296.7 | 336.9 | 30.00 | 0.00 | 0.89 | 1 | APAC | REL_PILOT_1 |
| `GET /api/search?q=Section 1 ICA` | 286.1 | 295.2 | 292.4 | 349.7 | 2.00 | 0.00 | 0.23 | 1 | APAC | REL_PILOT_1 |
| `GET /api/search?q=consideration` | 304.1 | 324.5 | 291.9 | 329.5 | 13.00 | 0.00 | 0.49 | 1 | APAC | REL_PILOT_1 |
| `GET /api/graph/ego/IN_CEN_1872_09:S25` | 278.9 | 327.6 | 287.4 | 326.3 | 11.00 | 0.00 | 0.49 | 1 | APAC | REL_PILOT_1 |
| `GET /api/node/IN_CEN_1872_09:S25` | 286.0 | 316.1 | 296.3 | 322.0 | 22.00 | 0.00 | 0.68 | 1 | APAC | REL_PILOT_1 |
| `GET /api/acts/IN_CEN_1872_09/manifest` | 282.5 | 314.2 | 293.0 | 319.2 | 2.00 | 0.00 | 0.17 | 1 | APAC | REL_PILOT_1 |

## Notes

- Cache-busting probes use a unique `lexgraph_cold` query nonce. This does not establish a cold start or cache miss; warm samples repeat the plain route.
- Every row above returned HTTP 200; telemetry was emitted only because `ENVIRONMENT` is `pilot`/`staging`.
- Dynamic SSR HTML, `/api/node/:nodeId`, `/api/acts/:instrumentId/manifest`, and search responses send `Cache-Control: no-cache, must-revalidate` and resolve the lightweight `active_release` pointer on every request; immutable R2 objects are uploaded with `Cache-Control: public, max-age=31536000, immutable` under content-addressed keys.
- This benchmark did not activate or roll back a release.
