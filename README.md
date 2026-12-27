# LexGraph India — SPEC v1.0 Starter Package (Phase 1 Pilot Ready)

This starter kit contains the audit-verified database schema, shared canonical ID validators, hardened query contracts, and agent guardrails for building the **8-node read-only LexGraph India pilot** (Indian Contract Act, 1872).

## Package Contents
* `AGENTS.md` — Mandatory legal, UI, SEO, and Cloudflare D1/R2 guardrails for AI coding agents.
* `SPEC.md` — Self-contained v1.0 technical specification closing all audit findings from the pre-release drafts.
* `wrangler.jsonc` — Unified Cloudflare Workers + Static Assets + D1 + R2 config (`@astrojs/cloudflare@^14`).
* `migrations/0001_initial_schema.sql` — Verified D1 SQLite schema with bitemporal versioning, full release isolation, append-only activation history, strict ID checks, and lease-safe enrichment tables.
* `sql/queries_search_history.sql` — Release-isolated FTS5 search, point-in-time history, and public `ReviewState` edge filter queries.
* `sql/queries_enrichment_lease.sql` — Guarded lease acquisition, active-revision completion, failure backoff, and final-attempt `EXHAUSTED` sweep queries.
* `src/lib/ids.ts` & `pipelines/common/ids.py` — Mirrored TypeScript and Python canonical identifier validators.
* `tests/verify_v1.py` — Executable local SQLite + Python verification test suite proving all v1.0 safeguards pass.

## Run Local Verification Right Now
```bash
python3 tests/verify_v1.py
```

## Phase 1 Kickoff Prompt for Claude Code
1. Initialize your Astro workspace (`npm create astro@latest lexgraph-india -- --template minimal --typescript strict`).
2. Copy all files from this package into the repository root.
3. Paste the prompt below into Claude Code:

> Read `AGENTS.md`, `SPEC.md`, `wrangler.jsonc`, `migrations/0001_initial_schema.sql`, `sql/queries_search_history.sql`, and `src/lib/ids.ts` completely before writing any code.
>
> We are executing **Phase 1 — 8-Node Read-Only Pilot** for LexGraph India (marked explicitly as partial coverage; public AI enrichment remains disabled).
>
> 1. Install and pin `@astrojs/cloudflare@^14`, `@astrojs/react`, `@astrojs/tailwind`, `hono`, `cytoscape`, `wrangler`, and `@playwright/test`.
> 2. Apply `migrations/0001_initial_schema.sql` to local D1 (`--local`) and run `python3 tests/verify_v1.py` plus a mirrored TypeScript unit test for `src/lib/ids.ts`.
> 3. Scaffold `src/pages/api/[...path].ts` (Hono using `import { env } from "cloudflare:workers"`), exact-identifier search routing ahead of release-isolated FTS5, and a minimal SSR smoke route.
> 4. Run `npm run check`, local D1 migration, and all tests. Stop and report outputs before starting Phase 2 (the 8-node ICA 1872 pilot fixtures).
