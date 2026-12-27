# SPEC.md — LexGraph India Technical Specification (v1.0 — Pilot Ready)

> **Pilot v1.0 — incorporates all post-audit v2.0–v2.2 safeguards**

**Version:** 1.0 (Incorporates all audit & verification fixes from the pre-release v2.x drafts)  
**Target Stack:** Astro (`@astrojs/cloudflare@^14`) · React Islands · Tailwind CSS 4 (via `@tailwindcss/vite`) · Cytoscape.js · Hono · Cloudflare Workers · Node.js 24 LTS (`>=22.23.4`) · Cloudflare D1 (`fts5`) · Cloudflare R2 · Python 3.12 ETL · Playwright  
**Current Milestone:** Read-only **8-node Indian Contract Act, 1872 Pilot** (marked explicitly as partial coverage; public AI generation disabled).

---

## 1. Architecture & Rollout Plan
1. **Milestone 0 — 8-Node Read-Only Pilot (Current Focus):**
   * **2 Structural Divisions:** `IN_CEN_1872_09:PRELIM` (Preliminary), `IN_CEN_1872_09:CH2` (Chapter II).
   * **6 Content Nodes:** `IN_CEN_1872_09` (Root `ICA, 1872` with History + Section 1, verified India Code handle `123456789/496413` / `AC_CEN_3_20_00035_187209_1523268996428`), `IN_CEN_1872_09:S2`, `IN_CEN_1872_09:S11`, `IN_CEN_1872_09:S25` (including all 3 clauses, 2 explanations, and **all 7 illustrations `(a)`–`(g)`**), `IN_CEN_1872_09:S2:CL_D` (`2(d)` Consideration), and `CASE_1903_PC_MOHORI_BIBEE` (explicit `HISTORIC_ARCHIVE` provenance, zero `Ratio Decidendi`).
2. **Milestone 1 — 176-Node ICA Seed:** `1 Act + 7 divisions (Preliminary + Chapters I–VI; Ch. VII repealed) + 75 provisions (2–75 + 19A) + 43 frozen child pages + 50 curated landmarks`, explicitly badged as partial coverage (excluding Chapters VIII onward).
3. **Milestone 2 — Wave 1 & National Rollout:** Core 25–30 Central Acts + deduplicated AWS Open Data Supreme Court judgments (global cross-year path deduplication across all 77 partitions, verified decision dates & coram, CC BY 4.0 attribution to Dattam Labs, narrow partial statutory mappings such as `IPC §302 ↔ BNS §103(1)` excluding `§103(2)`).

---

## 2. Database & Versioning Contract (`migrations/0001_initial_schema.sql`)
* **Strict Canonical IDs:** Shared regexes in `src/lib/ids.ts`, `pipelines/common/ids.py`, and SQLite `CHECK` constraints enforce uppercase trimmed IDs, valid instrument prefixes, rejection of `:S1`, `:S01`, `:ART01`, `:S1:CL_A`, `X:S25`, `INVALID`, and unknown `node_type`.
* **Bitemporal Legal Revisions (`legal_revisions`):**
  * Legal applicability timeline: `[effective_from, effective_to)` (non-overlapping among non-superseded revisions).
  * Editorial visibility timeline: `[published_at, superseded_at)` allowing editorial corrections covering the exact same legal interval without destroying immutable history.
  * Snapshot immutability trigger prevents mutating `source_hash`, `r2_key`, `source_evidence_id`, `extraction_version`, or closed intervals.
* **Complete Release Isolation:**
  * `releases` (`STAGED` → `VERIFIED` → `PUBLISHED` → `ROLLED_BACK`), singleton `active_release`, append-only `release_activation_history`, `release_nodes`, `release_edges`, `release_manifests`, and `release_search_index` (`fts5` with `release_id UNINDEXED`).
  * Composite foreign keys ensure every `release_nodes` row references its own node's revision and every `release_edges` endpoint exists in the same release.
  * Freeze triggers lock snapshot tables once a release leaves `STAGED`; activation triggers reject `STAGED`, `VERIFIED`, `ROLLED_BACK`, or empty releases.
* **ReviewState Enforcement:** `UNREVIEWED | IN_REVIEW | VERIFIED | REJECTED | SUPERSEDED` on evidence, editorial commentary, and edges. `VERIFIED` judicial treatment edges (`INTERPRETS`, `FOLLOWS`, `DISTINGUISHES`, `OVERRULES`, `STRUCK_DOWN`) require a `VERIFIED` `source_evidence` record with non-empty `page_or_para` pinpoint.

---

## 3. Search, API & Cost Engineering
* **Search Pipeline (`GET /api/search`):**
  1. Deterministic exact-identifier router resolves Act aliases + exact section/article/sub-clause IDs first (`1` D1 row read; `"Section 1 ICA"` routes to `IN_CEN_1872_09`; ambiguous `"Section 1"` prompts for Act scope).
  2. Sanitize free-text query; if zero tokens survive (punctuation-only or unsupported scripts), skip `MATCH` and return a documented empty result.
  3. Execute release-isolated FTS5 query (`sql/queries_search_history.sql`) with corrected weights `bm25(release_search_index, 0, 0, 0, 0, 0, 10, 6, 8, 2)`.
  4. Rank order: exact ID → citations/identifiers → BM25 → authority tie-breaker → stable `node_id`.
* **Graph & Node Endpoints:**
  * `GET /api/graph/ego/:nodeId`: Hard cap `60` nodes (center counted once); return `400` on negative offsets or invalid filter parameters; serve precomputed R2 snapshots for high-degree parents to protect D1's 5M daily free row-read cap.
  * `GET /api/node/:nodeId` & `GET /api/acts/:instrumentId/manifest`: Every release manifest is an immutable content-addressed R2 object at `acts/<instrumentId>/manifests/<sha256>.json`, resolved dynamically through `active_release -> release_manifests`; no release ever depends on a mutable fixed manifest path. Immutable R2 objects carry long-lived edge cache headers while active-release lookups and dynamic SSR/JSON/manifest responses revalidate so publish and rollback never serve stale content across PoPs.
  * `POST /api/enrich/:nodeId`: **Disabled publicly for pilot/v1.** Uses `sql/queries_enrichment_lease.sql` (guarded completion requiring matching `owner_token`, unexpired lease, active `revision_id` in `active_release`, retry backoff, and `EXHAUSTED` sweep) once gated behind auth, spend caps, and a kill switch.
* **Benchmarking Gate:** Measure real staging `rows_read`, `rows_written`, 10 ms Worker CPU usage, and warm/cold p50/p95 India latency before publishing cost or performance claims.

---

## 4. UI, SEO & Acceptance Gates
* **Server-First Astro SSR:** Raw HTML without JS must contain verbatim Bare Act text, canonical URL, escaped JSON-LD (`Legislation` + `BreadcrumbList`), `<a href>` links for Connected Nodes, provenance badge, and educational disclaimer.
* **Obsidian Interactive Islands:** Cytoscape.js graph, draggable `#rp-resizer` (`300px`–`82vw`, default `460px`, double-click reset, `localStorage` in `try/catch`, `⇔`/`⇥` toggle), native `<details class="rp-dropbox">` collapsed by default with **Expand All / Collapse All** and **Copy Bare Act**, and `390px` mobile **Graph / Reader** switch with keyboard-accessible list and focus restoration.
* **Mandatory Pilot Acceptance Tests:**
  1. Removing illustration `(g)` from Section 25 fails corpus validation even with a recomputed hash.
  2. Publishing an editorial correction for Section 25 (Release 2) and rolling back to Release 1 atomically reverts SSR text, graph edges, manifest, `release_search_index`, and `release_activation_history` point-in-time queries.
  3. `"Section 1 ICA"` returns `IN_CEN_1872_09` first; `25`, `250`, and `25A` pass precision tests; punctuation/Hindi-only queries return clean empty responses.
  4. Unreviewed editorial commentary and judicial treatment edges stay hidden from public SSR/API responses.
  5. Playwright E2E suite passes with zero `console.error` / `pageerror` on desktop (`1440x900`) and mobile (`390x844`).
