# LexGraph India — Phase 1 Pilot Pipeline

Deterministic 8-node read-only pilot for **The Indian Contract Act, 1872**
(Act No. 9 of 1872, India Code handle `123456789/496413`,
`AC_CEN_3_20_00035_187209_1523268996428`).

## Frozen source snapshot (`sources/`)
- `a1872-9.pdf` — official English India Code text (53 pages), SHA-256 recorded in `source_metadata.json`.
- `a1872-9.pages.json` — frozen per-page text extracted with PyMuPDF (venv).
- `H1872-09.pdf` — official Hindi text (frozen alongside English).
- `india_code_item.json` — raw India Code item metadata (used for Basic Legislative History).
- `mohori_manupatra.pdf` + `mohori_manupatra.txt` — historic archive copy of
  *Mohori Bibee v. Dharmodas Ghose*, MANU/PR/0049/1903, (1903) 30 IA 114.

Bare Act text is never typed by hand: `build_pilot_8.py` extracts Sections 1, 2,
11 and 25 from the frozen page text via anchors, and the validator verifies
completeness markers + span hashes against the frozen snapshot.

## Build
```bash
python3 pipelines/pilot/build_pilot_8.py
```
Emits into `build/pilot/`:
- `r2/` — immutable, content-addressed R2 JSON objects + per-release Act manifests
- `sql/REL_PILOT_1.sql`, `sql/REL_PILOT_2.sql` — chunked D1 load scripts
  (largest INSERT tuple: 19 values, well below the 90-param D1 budget)
- `sql/activate_rel_pilot_1.sql`, `activate_rel_pilot_2.sql`, `rollback_rel_pilot_1.sql`
- `corpus.json`, `build_report.json`

## Validate
```bash
python3 pipelines/validate_corpus.py
```
Runs the corpus integrity gate, the two-run idempotency test, and the negative
test that strips illustration `(g)` from Section 25 and fails validation even
after all hashes are recomputed.

## Load local D1 + R2
```bash
bash pipelines/pilot/load_local.sh --reset
```
Loads both releases into local D1 and local R2 (both `lexgraph-content` and the
dev preview bucket `lexgraph-content-preview`), then performs
`activate REL_PILOT_1 -> activate REL_PILOT_2 -> rollback REL_PILOT_1`.
The activation triggers append three rows to `release_activation_history`.

## Verify
```bash
npm run dev
curl -s http://127.0.0.1:4321/api/search?q=Section%201%20ICA
curl -s http://127.0.0.1:4321/api/node/IN_CEN_1872_09:S25
curl -s http://127.0.0.1:4321/api/acts/IN_CEN_1872_09/manifest
```
