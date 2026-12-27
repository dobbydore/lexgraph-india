# LexGraph India — Staging Runbook

This runbook covers the read-only 8-node Indian Contract Act, 1872 pilot. Staging is
a non-public verification environment: `PUBLIC_ENRICHMENT_ENABLED = "false"` and the
partial-coverage badge are always on.

## Credentials

Export Cloudflare credentials in your shell only. Never write the token into a
tracked file, report, or commit.

```bash
export CLOUDFLARE_API_TOKEN="<your-api-token>"
export CLOUDFLARE_ACCOUNT_ID="42622b235bf5c5287737a1bbec9a4482"
npx wrangler whoami
```

Target resources (already provisioned, APAC):

- D1: `lexgraph-index` — `27fcd122-3cd6-438b-b849-ce28f846f98f`
- R2 content: `lexgraph-content`
- R2 preview: `lexgraph-content-preview`
- Worker: `lexgraph-india` (`*.workers.dev` URL printed by `wrangler deploy`)

## Local verification (no Cloudflare account needed)

```bash
npm ci
npm run check && npm run build && npx vitest run
python3 tests/verify_v1.py
python3 pipelines/validate_corpus.py
python3 tests/verify_double_import.py
bash pipelines/pilot/load_local.sh --reset
npm run dev -- --host 127.0.0.1 --port 4321 &
python3 tests/verify_phase2_api.py
python3 scripts/verify_staging.py --base-url http://127.0.0.1:4321 --expected-release REL_PILOT_1
npx playwright test
```

`scripts/verify_staging.py` verifies the active release across SSR HTML, node API,
manifest API, exact search and FTS search. It checks the manifest key is
content-addressed under `acts/IN_CEN_1872_09/manifests/<hash>.json`, that
`Cache-Control` revalidates for dynamic responses, and that Section 25 includes
illustration `(g)`.

## Remote staging deploy and data load

```bash
npm run build
npx wrangler deploy                # capture the printed https://<worker>.workers.dev URL
npx wrangler d1 migrations apply lexgraph-index --remote
python3 scripts/verify_staging.py --base-url https://<worker>.workers.dev --lifecycle-remote
```

`--lifecycle-remote` performs the full repeatable sequence using the credentials in
the environment:

1. Applies remote D1 migrations.
2. Uploads all immutable, content-addressed R2 objects for `REL_PILOT_1` and
   `REL_PILOT_2` to `lexgraph-content` with
   `Cache-Control: public, max-age=31536000, immutable`.
3. Loads both releases into remote D1 if they are absent.
4. Activates `REL_PILOT_1` and verifies SSR `/acts/indian-contract-act-1872/section-25`
   (including illustration `(g)`), `/api/node/IN_CEN_1872_09:S25`,
   `/api/acts/IN_CEN_1872_09/manifest`, `/api/search` exact + FTS, and
   `release_activation_history` matches `active_release`.
5. Promotes `REL_PILOT_2` and re-verifies all four surfaces (corrected Section 25
   revision `REV_S25_2` and new manifest hash) with no stale cache.
6. Rolls back to `REL_PILOT_1`, re-verifies all four surfaces and confirms the
   latest `release_activation_history` event matches `active_release`.

Remote active release must be left on `REL_PILOT_1`.

### Manual equivalents

```bash
# Apply remote migrations
npx wrangler d1 migrations apply lexgraph-index --remote

# Upload one immutable object (repeat for every file under build/pilot/r2/)
key="nodes/IN_CEN_1872_09_S25/5e55d5f342a282a3cd81f6ea3da2c68e173b7ec0a2255ba605fb07db95aae3d0.json"
npx wrangler r2 object put "lexgraph-content/$key" \
  --file "build/pilot/r2/$key" --remote \
  --content-type application/json \
  --cache-control "public, max-age=31536000, immutable" --force

# Load deterministic corpus SQL (only when releases are absent)
npx wrangler d1 execute lexgraph-index --remote --file=build/pilot/sql/REL_PILOT_1.sql
npx wrangler d1 execute lexgraph-index --remote --file=build/pilot/sql/REL_PILOT_2.sql

# Activation lifecycle
npx wrangler d1 execute lexgraph-index --remote --file=build/pilot/sql/activate_rel_pilot_1.sql
npx wrangler d1 execute lexgraph-index --remote --file=build/pilot/sql/activate_rel_pilot_2.sql
npx wrangler d1 execute lexgraph-index --remote --file=build/pilot/sql/rollback_rel_pilot_1.sql
```

## Benchmarks

```bash
python3 scripts/verify_staging.py --base-url https://<worker>.workers.dev \
  --expected-release REL_PILOT_1 --benchmark-only --cold-runs 5 --warm-runs 15
```

`--benchmark-only` is strictly read-only: it verifies the active release surfaces,
the Obsidian `404` page, staging `noindex` headers and `/robots.txt`, then writes
`docs/staging-benchmark.md` with cold/warm p50 and p95 latency and real remote D1
`rows_read` / `rows_written` / `duration` / `d1_queries` / `served_by_region` from the
staging-only `X-Lexgraph-Telemetry` response header. It never reactivates a release,
so a terminal `ROLLED_BACK` release is never touched. `--lifecycle-remote` also checks
release status and skips reactivation of `REL_PILOT_2` once it is `ROLLED_BACK`.

## Telemetry and cache policy

- Telemetry is emitted only when `ENVIRONMENT` is `pilot` or `staging`: SSR page and
  API responses include `X-Lexgraph-Telemetry`, `Server-Timing` and
  `X-Lexgraph-Release`; structured JSON is also logged as `lexgraph.telemetry`.
- Dynamic SSR HTML, `/api/node/:nodeId`, `/api/acts/:instrumentId/manifest`, graph
  and search APIs send `Cache-Control: no-cache, must-revalidate`; the lightweight
  `active_release` pointer is resolved on every request.
- Staging (`ENVIRONMENT != production` or any `*.workers.dev` host) sends
  `X-Robots-Tag: noindex, nofollow` on all SSR/API responses and serves
  `User-agent: * / Disallow: /` at `/robots.txt`. `env.production` sets
  `ENVIRONMENT = "production"` explicitly.
- `wrangler.jsonc` uses `"placement": { "mode": "smart" }`; immutable R2 objects are
  cached in a bounded 200-entry in-isolate `Map` (working on `*.workers.dev`) plus
  `caches.default` as an additive layer.
- Only immutable R2 objects are long-lived cached. Every object key is
  content-addressed (`nodes/.../<sha256>.json`,
  `acts/IN_CEN_1872_09/manifests/<sha256>.json`) and uploaded with
  `Cache-Control: public, max-age=31536000, immutable`.
- No release ever references a mutable fixed manifest path; manifest resolution is
  `active_release -> release_manifests -> r2_key`.

## Phase 5B local candidate (never a staging change)

```bash
# Independent page/line audit of the pinned statutory reference (read-only)
python3 pipelines/seed/build_reference_manifest.py --check
# Deterministic offline candidate from the frozen Phase 5A seed; no private evidence needed
python3 pipelines/seed/build_ica_seed_176.py --out-dir /tmp/lexgraph-5b-candidate
# Fail-closed eligibility and exact artifact digest (the same check CI runs)
python3 scripts/ci_release_gate.py \
  --expect-manifest-sha256 0ff8c584dbe600e1564f388c70513385e9ab274469bc1da2660036896002d5b8
# Focused offline tests: statutory mutation gates, review controls, candidate lifecycle
python3 -m unittest tests.verify_statutory_v2 tests.verify_reference_audit \
  tests.verify_case_review tests.verify_phase5b_candidate
```

`build_ica_seed_176.py --require-full` refuses while fewer than 50 cases are reviewed;
pending cases get no R2 asset, search row, edge or D1 row. Private acquisition evidence
and the review queue live outside the checkout (`~/.lexgraph-evidence/phase5b/`) and are
never committed. `pipelines/seed/local_candidate.py` activates and rolls back the
candidate only in a disposable SQLite directory; it accepts no Cloudflare credentials.

## GitHub Actions CI

`.github/workflows/ci.yml` runs on push and pull requests to `main` on Node.js 24 LTS
(`node-version: "24"`, matching `.nvmrc` and the `>=22.23.4` engine floor Astro 7
requires) and Python 3.12, using local Wrangler only (no Cloudflare secrets):

- `pilot-gate` and `seed-regression` run in parallel, each rebuilding and hash-checking
  its own disposable fixture (`scripts/ci_fixture.py`) and running the API, D1/R2,
  corpus and Playwright checks. Playwright reports are uploaded on failure.
- `release-gate` needs both jobs, runs the offline statutory/review/candidate tests and
  `scripts/ci_release_gate.py`. It checks the 176-record target, the 50-case review
  threshold and the exact artifact digest, reports the release ineligible and never
  deploys. Green regression jobs do not authorize deployment.

## Troubleshooting

- `You are not authenticated`: export `CLOUDFLARE_API_TOKEN` (and
  `CLOUDFLARE_ACCOUNT_ID`) in the shell; never commit them.
- Stale-looking manifest after publish/rollback: confirm
  `/api/acts/IN_CEN_1872_09/manifest` returns the new `release_id` and `meta.r2_key`
  with `Cache-Control: no-cache, must-revalidate`; immutable R2 objects are never
  overwritten.
- Local D1/R2 state reset: `bash pipelines/pilot/load_local.sh --reset`.
- Remote data is intended to be deterministic; `REL_PILOT_1` and `REL_PILOT_2` SQL
  are only applied when their release rows are absent. Activation events are
  append-only by schema trigger.
