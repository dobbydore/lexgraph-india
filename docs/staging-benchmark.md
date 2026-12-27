# LexGraph India — Staging Benchmark

- Generated: `2026-12-27T07:20:40Z`
- Base URL: `https://lexgraph-india.aviii.workers.dev`
- Active release during benchmark: `REL_PILOT_1`
- Samples: 5 cold (unique cache-busting query) + 15 warm sequential requests per route.
- Measurement: wall-clock HTTP latency in ms from the staging run; `rows_read` / `rows_written` / D1 `duration` are medians of real D1 `meta` values from the `X-Lexgraph-Telemetry` response header (staging environment only).

| Route | Cold p50 (ms) | Cold p95 (ms) | Warm p50 (ms) | Warm p95 (ms) | rows_read | rows_written | D1 duration (ms) | Release |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `SSR /acts/indian-contract-act-1872/section-25` | 2784.5 | 2891.8 | 2798.2 | 2865.4 | 54.00 | 0.00 | 2.29 | REL_PILOT_1 |
| `GET /api/search?q=Section 1 ICA` | 296.6 | 316.9 | 294.6 | 306.9 | 2.00 | 0.00 | 0.17 | REL_PILOT_1 |
| `GET /api/search?q=consideration` | 554.4 | 614.4 | 546.5 | 603.1 | 13.00 | 0.00 | 0.52 | REL_PILOT_1 |
| `GET /api/graph/ego/IN_CEN_1872_09:S25` | 1044.1 | 1069.0 | 1039.4 | 1068.3 | 21.00 | 0.00 | 0.67 | REL_PILOT_1 |
| `GET /api/node/IN_CEN_1872_09:S25` | 1801.0 | 1808.0 | 1759.6 | 1830.2 | 44.00 | 0.00 | 1.37 | REL_PILOT_1 |
| `GET /api/acts/IN_CEN_1872_09/manifest` | 785.6 | 812.2 | 749.0 | 774.1 | 19.00 | 0.00 | 0.31 | REL_PILOT_1 |

## Notes

- Cold samples use a unique `lexgraph_cold` query nonce so each request creates a new edge/request key; warm samples repeat the plain route.
- Every row above returned HTTP 200; telemetry was emitted only because `ENVIRONMENT` is `pilot`/`staging`.
- Dynamic SSR HTML, `/api/node/:nodeId`, `/api/acts/:instrumentId/manifest`, and search responses send `Cache-Control: no-cache, must-revalidate` and resolve the lightweight `active_release` pointer on every request; immutable R2 objects are uploaded with `Cache-Control: public, max-age=31536000, immutable` under content-addressed keys.
- Publish (`REL_PILOT_2`) and rollback (`REL_PILOT_1`) were verified live against SSR HTML, node API, manifest API, search API, and `release_activation_history` atomically.
