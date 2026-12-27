# LexGraph India

A read-only legal knowledge graph for Indian statutes and case law, starting with a deliberately small, verified pilot of **The Indian Contract Act, 1872**. The pilot publishes **8 nodes** and is explicitly badged as partial coverage.

> Educational reference only. Not legal advice. Public AI enrichment is disabled.

## Pilot coverage

| Node | Type | Scope |
|---|---|---|
| `IN_CEN_1872_09` | `INSTRUMENT` | *Indian Contract Act, 1872* — Basic Legislative History + Section 1 folded into the root (no standalone `:S1` node) |
| `IN_CEN_1872_09:PRELIM` | `DIVISION` | Preliminary |
| `IN_CEN_1872_09:CH2` | `DIVISION` | Chapter II — Of Contracts, Voidable Contracts and Void Agreements |
| `IN_CEN_1872_09:S2` | `PROVISION` | Interpretation-clause, clauses `(a)`–`(j)` |
| `IN_CEN_1872_09:S11` | `PROVISION` | Who are competent to contract |
| `IN_CEN_1872_09:S25` | `PROVISION` | Agreement without consideration — clauses `(1)`–`(3)`, Explanations `1`–`2`, illustrations `(a)`–`(g)` |
| `IN_CEN_1872_09:S2:CL_D` | `SUB_CLAUSE` | `2(d)` Consideration |
| `CASE_1903_PC_MOHORI_BIBEE` | `CASE` | *Mohori Bibee v. Dharmodas Ghose*, (1903) 30 IA 114 — historic archive provenance |

Chapters VIII onward of the Act are not covered by this pilot.

## Stack

- **Frontend:** Astro 7 SSR (`@astrojs/cloudflare@^14`), React 19 islands, Tailwind CSS 4 via `@tailwindcss/vite`
- **Graph:** Cytoscape.js
- **API:** Hono (TypeScript)
- **Data:** Cloudflare D1 (`fts5`) + Cloudflare R2 (immutable content-addressed JSON)
- **Pipelines:** Python 3.12 (standard library for build/validation; PyMuPDF only for one-time PDF extraction)
- **QA:** Vitest, Python validation suites, Playwright

## Frozen source

The official English and Hindi texts of the Act were retrieved from India Code (handle `123456789/496413`, identifier `AC_CEN_3_20_00035_187209_1523268996428`) and frozen under `pipelines/pilot/sources/` with retrieval metadata, SHA-256 hashes, and per-page text.

Bare Act text is extracted deterministically from the frozen PDF snapshot. No Bare Act text is authored or paraphrased. Case summaries are original reviewed summaries of the public-domain 1903 Privy Council judgment; no proprietary headnotes are reproduced.

## Quick start

Prerequisites: Node.js 24 LTS (`>=22.23.4`, see `.nvmrc`), Python 3.12+ (or 3.13), and `uv` for the optional PDF-extraction environment.

```bash
npm install
npm run db:migrate:local
python3 pipelines/pilot/build_pilot_8.py
python3 pipelines/validate_corpus.py
bash pipelines/pilot/load_local.sh --reset
npm run dev
```

The development server starts on `http://127.0.0.1:4321`.

`load_local.sh` applies migrations, imports `REL_PILOT_1` and `REL_PILOT_2` into local D1, uploads the R2 objects, and runs the activation lifecycle `REL_PILOT_1 → REL_PILOT_2 → rollback REL_PILOT_1`.

## Verification

```bash
python3 tests/verify_v1.py            # schema + canonical ID checks (37 assertions)
python3 pipelines/validate_corpus.py  # corpus integrity, idempotency, negative illustration test
npx vitest run                        # TypeScript unit tests
npx playwright test                   # Playwright E2E (desktop + mobile)
python3 tests/verify_double_import.py # deterministic double-import hash comparison
npm run check                         # Astro/TypeScript diagnostics
npm run build                         # Astro + Cloudflare build
```

With `npm run dev` running:

```bash
python3 tests/verify_phase2_api.py    # API smoke + local D1 integration (31 checks)
```

## API

All API routes are served from `src/pages/api/[...path].ts` through the Hono app in `src/server/api.ts`.

| Endpoint | Behaviour |
|---|---|
| `GET /api/health` | Service and pilot status |
| `GET /api/search?q=…` | Exact-identifier router first, then release-isolated FTS5 search |
| `GET /api/graph/ego/:nodeId` | One-hop ego graph, capped at 60 nodes, verified-only treatment edges |
| `GET /api/node/:nodeId` | Active-release node document, gated on `editorial_review_state = 'VERIFIED'` |
| `GET /api/acts/:instrumentId/manifest` | Active-release Act manifest |
| `POST /api/enrich/:nodeId` | Disabled for the pilot (`503`) |

Search examples:

```bash
curl -s 'http://127.0.0.1:4321/api/search?q=Section%201%20ICA'   # resolves to IN_CEN_1872_09
curl -s 'http://127.0.0.1:4321/api/search?q=consideration'
curl -s 'http://127.0.0.1:4321/api/node/IN_CEN_1872_09:S25'
```

## Release model

- **`REL_PILOT_1`** — baseline 8-node pilot.
- **`REL_PILOT_2`** — bitemporal editorial correction to Section 25 over the same legal interval `[1872-09-01, NULL)`, with a new immutable `r2_key` superseding `REV_S25_1`.
- Release activation and rollback are recorded in append-only `release_activation_history`; FTS search is isolated per release.
- Content that is not `VERIFIED` is suppressed from public API and SSR responses.

## Project layout

```text
migrations/                  D1 schema (bitemporal revisions, release isolation, FTS5)
sql/                         Canonical read and enrichment-lease queries
pipelines/
  common/ids.py              Canonical ID validator (Python mirror)
  pilot/
    sources/                 Frozen official source snapshot + hashes
    build_pilot_8.py         Deterministic builder for both releases
    load_local.sh            Local D1/R2 loader + activation lifecycle
  validate_corpus.py         Integrity gate, idempotency test, negative test
src/
  lib/                       Shared types, canonical IDs, search router, server loaders
  server/api.ts              Hono API
  pages/api/[...path].ts     Astro API catch-all
tests/                       Unit, integration, validation, and E2E suites
build/pilot/                 Generated corpus, R2 objects, SQL, build report
```

## Guardrails

- Canonical IDs are enforced by mirrored TypeScript/Python validators and SQLite `CHECK` constraints.
- No standalone Section 1 node; zero `Ratio Decidendi`; no `(Non-Law Student Guide)` labels.
- Completeness markers and span hashes are verified against the frozen source snapshot; stripping illustration `(g)` fails validation even with recomputed hashes.
- Published R2 objects are immutable and content-addressed; editorial corrections supersede revisions and stage a new release.
- Public enrichment remains disabled (`PUBLIC_ENRICHMENT_ENABLED="false"`).

## Status

- **Phase 1** — workspace, tooling, and strict TypeScript setup: complete.
- **Phase 2** — 8-node pilot corpus, validator, local D1/R2 load, and API verification: complete.
- **Phase 3** — Astro SSR pages, Obsidian reading panel, Cytoscape explorer, search/directory, and Playwright E2E: complete.

See [`SPEC.md`](SPEC.md) for the technical specification and [`AGENTS.md`](AGENTS.md) for engineering and legal guardrails.
