# LexGraph India — Staging Benchmark

- Generated: `2026-12-27T08:17:51Z`
- Base URL: `https://lexgraph-india.aviii.workers.dev`
- Active release during benchmark: `REL_PILOT_1`
- Samples: 5 cold (unique cache-busting query) + 15 warm sequential requests per route.
- Measurement: wall-clock HTTP latency in ms from the staging run; `rows_read` / `rows_written` / D1 `duration` are medians of real D1 `meta` values from the `X-Lexgraph-Telemetry` response header (staging environment only).

| Route | Cold p50 (ms) | Cold p95 (ms) | Warm p50 (ms) | Warm p95 (ms) | rows_read | rows_written | D1 duration (ms) | d1_queries | served_by_region | Release |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| `SSR /acts/indian-contract-act-1872/section-25` | 310.5 | 315.9 | 308.3 | 421.2 | 30.00 | 0.00 | 0.84 | 1 | APAC | REL_PILOT_1 |
| `GET /api/search?q=Section 1 ICA` | 306.4 | 312.2 | 298.1 | 330.0 | 2.00 | 0.00 | 0.19 | 1 | APAC | REL_PILOT_1 |
| `GET /api/search?q=consideration` | 290.5 | 312.2 | 290.5 | 324.2 | 13.00 | 0.00 | 0.45 | 1 | APAC | REL_PILOT_1 |
| `GET /api/graph/ego/IN_CEN_1872_09:S25` | 317.5 | 411.8 | 294.0 | 332.8 | 11.00 | 0.00 | 0.44 | 1 | APAC | REL_PILOT_1 |
| `GET /api/node/IN_CEN_1872_09:S25` | 295.5 | 327.2 | 295.3 | 391.7 | 22.00 | 0.00 | 0.59 | 1 | APAC | REL_PILOT_1 |
| `GET /api/acts/IN_CEN_1872_09/manifest` | 288.9 | 326.4 | 300.1 | 320.5 | 2.00 | 0.00 | 0.12 | 1 | APAC | REL_PILOT_1 |

## Notes

- Cold samples use a unique `lexgraph_cold` query nonce so each request creates a new edge/request key; warm samples repeat the plain route.
- Every row above returned HTTP 200; telemetry was emitted only because `ENVIRONMENT` is `pilot`/`staging`.
- Dynamic SSR HTML, `/api/node/:nodeId`, `/api/acts/:instrumentId/manifest`, and search responses send `Cache-Control: no-cache, must-revalidate` and resolve the lightweight `active_release` pointer on every request; immutable R2 objects are uploaded with `Cache-Control: public, max-age=31536000, immutable` under content-addressed keys.
- Publish (`REL_PILOT_2`) and rollback (`REL_PILOT_1`) were verified live against SSR HTML, node API, manifest API, search API, and `release_activation_history` atomically.

## Before vs After (Phase 4 → Phase 4.5)

Warm-route comparison from the live `*.workers.dev` staging deployment. "Before" is the
Phase 4 deployment (`b5a2d4b9`, per-request telemetry `queries` / code query sequence);
"After" is the Phase 4.5 batched deployment (`83530a28`, `X-Lexgraph-Telemetry`).

| Route | Warm p50 before (ms) | Warm p50 after (ms) | Warm p95 before (ms) | Warm p95 after (ms) | rows_read before | rows_read after | d1_queries before | d1_queries after |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `SSR /acts/indian-contract-act-1872/section-25` | 2798.2 | 308.3 | 2865.4 | 421.2 | 54 | 30 | 10 | 1 |
| `GET /api/search?q=Section 1 ICA` | 294.6 | 298.1 | 306.9 | 330.0 | 2 | 2 | 1 | 1 |
| `GET /api/search?q=consideration` | 546.5 | 290.5 | 603.1 | 324.2 | 13 | 13 | 2 | 1 |
| `GET /api/graph/ego/IN_CEN_1872_09:S25` | 1039.4 | 294.0 | 1068.3 | 332.8 | 21 | 11 | 4 | 1 |
| `GET /api/node/IN_CEN_1872_09:S25` | 1759.6 | 295.3 | 1830.2 | 391.7 | 44 | 22 | 6 | 1 |
| `GET /api/acts/IN_CEN_1872_09/manifest` | 749.0 | 300.1 | 774.1 | 320.5 | 19 | 2 | 2 | 1 |

### D1 Insights

`npx wrangler d1 insights --sort-by=reads --time-period=7d --json` is available and
reported the historical top queries (including pre-4.5 multi-query shapes). Phase 4.5
replaced those paths with a single `env.DB.batch([...])` per node/SSR/ego request, one
JOIN query for FTS search, and a single manifest row read; live telemetry confirms
`d1_queries = 1` on every benchmarked route.
