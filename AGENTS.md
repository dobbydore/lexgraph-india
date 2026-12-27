# AGENTS.md — LexGraph India Engineering & Legal Guardrails (SPEC v1.0)

You are building **LexGraph India**, starting with a **read-only 8-node Indian Contract Act, 1872 pilot** (explicitly badged as partial coverage) before expanding to the 176-node ICA seed and All-India statutes & precedents.

Read this file alongside `SPEC.md` and `migrations/0001_initial_schema.sql` before writing any code.

---

## 1. Locked Technology Stack
* **Frontend & SEO:** Astro (`@astrojs/cloudflare@^14`) + React Islands (`@astrojs/react`) + Tailwind CSS 4 via `@tailwindcss/vite` (not `@astrojs/tailwind`; that adapter supports Astro 3–5 only).
* **Graph Engine:** Cytoscape.js (never hand-roll raw `<canvas>` physics).
* **API Layer:** Hono (TypeScript) mounted via `src/pages/api/[...path].ts`; access bindings via `import { env } from "cloudflare:workers"` (never `Astro.locals.runtime`).
* **Database & Storage:** Cloudflare D1 (SQLite + lowercase `fts5`) for release-isolated graph metadata/search; Cloudflare R2 for immutable content-addressed JSON documents.
* **Runtime & Toolchain:** Node.js 24 LTS (`>=22.23.4`) with `.nvmrc` and `package.json` engines; Python 3.12 (`pipelines/`).
* **Offline Pipelines:** Python 3.12 (`pipelines/`).
* **Automated QA:** `tests/verify_v1.py`, `pipelines/validate_corpus.py`, and Playwright (`tests/e2e.spec.ts`).

---

## 2. Non-Negotiable Legal & Data Integrity Rules
1. **No Standalone Section 1 Node:** Never create `*:S1` (or `*:S1:*` sub-clauses). Fold **Basic Legislative History** and **Section 1** into the parent `INSTRUMENT` root node (`IN_CEN_1872_09` / `ICA, 1872`). Omit "Statutory Essence" and "Key Legal Takeaways" on `INSTRUMENT` root nodes while keeping **Connected Nodes**.
2. **Verified Central Act Identity & Full Completeness:** Match Central Acts strictly by legislature, Act number, year, and verified handle (`123456789/496413` / `AC_CEN_3_20_00035_187209_1523268996428`). Preserve **all illustrations** (e.g., `(a)`–`(g)` on Section 25) verbatim on parent provisions even when fewer child pages exist.
3. **Zero LLM-Authored Bare Acts:** Every `bareAct` field must come deterministically from official government texts with preserved `
` formatting (`white-space: pre-line`). Never summarize or invent statutory text.
4. **Exact Headings & Prohibited Terms:**
   * Always use **`Simple Language`** (never append `"(Non-Law Student Guide)"`).
   * Strictly prohibit **`Ratio Decidendi`** (and any `ratio` / `ratioDecidendi` JSON field) everywhere.
   * Case nodes use exclusively: **Metadata Grid** (`citation`, `neutralCitation`, `court`, `year`, `bench`, `status`) + 5 drop boxes (**Facts in Summary**, **Legal Issues Discussed**, **Judgment**, **Key Legal Takeaways**, **Connected Nodes**).
5. **ReviewState Publication Gate:** Public SSR pages and API endpoints may render editorial explanations, case summaries, and judicial treatment labels (`INTERPRETS`, `FOLLOWS`, `DISTINGUISHES`, `OVERRULES`, `STRUCK_DOWN`) **ONLY** when `review_state = 'VERIFIED'` (with verified pinpoint evidence for treatments). Automated citation extraction emits `CITES` only.
6. **Bitemporal Immutability & Release Isolation:** Never overwrite published R2 objects or mutate `legal_revisions.source_hash`. Editorial corrections supersede the prior revision and stage a new release; activation/rollback flips `active_release` atomically and logs to append-only `release_activation_history`.
7. **Public AI Enrichment Disabled for Pilot/v1:** Keep `PUBLIC_ENRICHMENT_ENABLED = "false"` and serve reviewed offline explanations only until lease recovery, auth, spend caps, and cache consistency pass staging tests.

---

## 3. Search, Graph & UI Rules
* **Exact Identifier Router First:** Parse Act aliases and exact section/article/sub-clause IDs before hitting FTS5 so `"Section 1 ICA"` resolves directly to `IN_CEN_1872_09` (1 row read).
* **FTS5 Safety & Release Isolation:** Always filter with `WHERE f.release_id = ?1 AND release_search_index MATCH ?2` (`release_id` is `UNINDEXED`), use `bm25(release_search_index, 0, 0, 0, 0, 0, 10, 6, 8, 2)`, and skip `MATCH` when zero tokens survive sanitization (punctuation-only or unsupported script input).
* **Graph Cap & Mobile UX:** Cap `/api/graph/*` at **60 nodes** (counting center once; reserve expansion slots or clearly indicate paged-out neighbors when blooming sub-clauses). At `390px` mobile width, provide a labelled **Graph / Reader** switch, a persistent control to reopen the active node, a keyboard-accessible node list, and focus restoration.
* **Obsidian UI:** Canvas `#111624`, Panel `#1A2135`, Drop Box `#141B2D`, Ivory `#F5F0E8`, Champagne Gold `#C9A96E`, Violet Sub-Clauses `#A78BFA`, Amber Cases `#F59E0B`, Crimson `#EF4444`. Native `<details class="rp-dropbox">` collapsed by default with **Expand All / Collapse All**, **Copy Bare Act**, draggable `#rp-resizer` (`300px`–`82vw`, default `460px`, double-click reset, `localStorage` in `try/catch`), and quick width toggle (`⇔`/`⇥`).
* **D1 Guardrails:** Use `env.DB.batch([...])` (no raw `BEGIN`/`COMMIT`), `< 100` bound parameters per SQL statement, strict `LIMIT`, and precompute high-degree neighborhoods in R2 to protect the 5M daily row-read allowance.
