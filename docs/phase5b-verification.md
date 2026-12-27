# LexGraph India — Phase 5B final verification report

**Date:** 2026-12-27  
**Phase:** 5B (stops before 5C)  
**Baseline:** `b3db30dff6fd542f81054b7ecd8f25b7c620a45c` (Phase 5A)  
**Implementation commit:** `e20d5b65c91dd5214573cb4becc3d9ac1e0858c9`  
**Repository:** `dobbydore/lexgraph-india` (`main`)

## 1. Outcome

**LOCAL CANDIDATE — REVIEW PENDING.**

- The active staging release is still `REL_PILOT_1`. Read-only verification at
  `2026-12-27T14:18:57Z` returned HTTP 200, Worker version
  `4fa4cd6e-246e-4bc4-b4af-1e8e27555567`, active release `REL_PILOT_1`, last action
  `ROLLBACK`, and 3 activation-history events. No remote writes or deployments were
  performed in Phase 5B.
- A local-only candidate `REL_SEED_5B_CANDIDATE_1` was built from the frozen Phase 5A
  baseline: 127 public nodes (1 instrument, 7 divisions, 75 provisions, 43 sub-clauses,
  1 case). Full release `REL_SEED_1` stays blocked at 176 internal records / 50 reviewed
  cases.
- Why it is not eligible: only 1 of 50 cases is reviewed (`CASE_1903_PC_MOHORI_BIBEE`);
  the 126-node statutory reference is **PROPOSED / NOT APPROVED** and needs independent
  statutory acceptance plus a historical-revision plan; and production/staging storage
  isolation could not be established from the observed configuration
  (`FEWER_THAN_50_REVIEWED_CASES`,
  `INDEPENDENT_STATUTORY_ACCEPTANCE_AND_HISTORICAL_REVISION_PLAN_REQUIRED`).

## 2. Audit closure

| Previous finding / requirement | Fix | Regression test | Remaining limitation |
|---|---|---|---|
| Reference was derived by the same transformation functions under audit | `pipelines/seed/build_reference_manifest.py` is now an independent page/line-coordinate audit recipe with no builder imports; it only proposes or checks | `tests/verify_reference_audit.py`: byte-identical reproduction from independent coordinates; unapproved state | Engineering transcription reference, not human legal review (`approved: false`) |
| Root footnote rule ordering made the second rule unreachable | Explicit per-occurrence edit table: `India 2[ 3***]` → `India ***` (footnotes 2, 3) and `Saving—4***` → `Saving—***` (footnote 4) | `tests/verify_statutory_v2.py::test_root_footnotes_and_state_amendments_keep_explicit_provenance` | Still needs reviewer acceptance |
| Footnote cleanup could silently skip markers | `edits_for()` raises unless the exact occurrence count matches; `_render()` requires every annotation to be applied and both line-preserved and normalized SHA-256 to match; footnote spans must start `<n>. ` and match their SHA | Statutory mutation suite (50 offline tests in CI) | — |
| State amendment extraction and unknown effective dates | S5/S55 Uttar Pradesh blocks are separate `jurisdictional_evidence` (`IN_UP`, amending instrument, `effective_from: null`, `effective_date_status: UNKNOWN`); loader requires annexes for exactly S5 and S55 | Merge-state-block rejection tests (raw and quote-only); temporal tests | Reviewer must confirm jurisdiction text and dates |
| Page/offset arithmetic edge cases | Replaced by explicit page/line coordinates from the frozen extraction; `_span` bounds-checks every slice; page ranges asserted (S28 Exception 2 ends p.18) | `test_candidate_remains_unapproved_and_preserves_omissions`, statutory suite | — |
| Destructive manifest write and combinable CLI modes | CLI is mutually exclusive `--propose` (exclusive create, refuses `reference/`) or default `--check`; no overwrite mode | `test_propose_refuses_the_pinned_directory`, `test_propose_never_overwrites_an_existing_proposal`, `test_check_and_propose_are_mutually_exclusive`, `test_check_mode_never_mutates_the_pinned_reference` | — |
| Reference digest was not independently validated | Reference bytes pinned by SHA-256 `492f1f2c…d1342e`; load rejects any mutation even if `review.approved` is forged | `test_pin_rejects_mutated_reference_even_if_marked_approved` | Reference remains unapproved |
| Required validator mutation matrix (brief §3.2) | All eight mutation classes plus positive controls implemented; each mutation rebuilds the full R2/SQLite chain before the semantic validator runs | `tests/verify_statutory_v2.py`: 20 tests, including 10 separate Section 2 clause removals | — |
| Case identity and review rules | `pipelines/cases/review.py` binds source, identity and editorial attestations to SHA-256 digests; unauthorized/mismatched reviews stay blocked; collisions quarantine; only Mohori is eligible | `tests/verify_case_review.py` | 0 new human attestations exist |

## 3. Case ledger

Reconciliation of the original 1 + 49 target cases (private ledger and queue, not
committed: `/data/home/.lexgraph-evidence/phase5b/acquisition_ledger.json`,
`review_queue.v2.json`):

| Stage | Count |
|---|---:|
| Preexisting Phase 5A source and reviewed case (Mohori Bibee) | 1 |
| Acquired and hash-reconciled Supreme Court PDFs (AWS open data) | 36 |
| Acquired historic report facsimiles awaiting visual/legal review (OCR not authoritative) | 5 |
| Pending identity conflict | 2 |
| Pending primary source (exact report not located/frozen) | 6 |
| **Total** | **50** |

Planned source authority in `pipelines/seed/manifests/ica_50_cases.json`:
`AWS_OPEN_DATA` 32, `COURT_PORTAL` 9, `HISTORIC_ARCHIVE` 9 (including Mohori).

Review stage: **1 VERIFIED / 49 UNREVIEWED** (0 new human verifications). Queue
blockers: `EVIDENCE_BOUND_CASE_DRAFT_MISSING` 36, `PRIMARY_JUDGMENT_NOT_FROZEN` 13
(8 unavailable + 5 scans awaiting review). Proposed treatments: 63 — 62 UNREVIEWED and
only the existing Mohori → `S11` `INTERPRETS` edge VERIFIED.

Unresolved conflicts and gaps:

- `CASE_2007_SC_FCI_MAZDOOR` — candidate PDF is Food Corporation of India & Ors. v.
  Vikas Majdoor Sangh; party/parallel-citation conflict.
- `CASE_2017_SC_VEDANTA_EMIRATES` — no exact party or citation match in the 2017 index.
- Six cases need the exact historic report before any draft can be evidence-bound:
  `CASE_1880_ALL_DURGA_PRASAD` (1880 ILR 3 All 221),
  `CASE_1882_MAD_CHINNAYA` (1882 ILR 4 Mad 137),
  `CASE_1886_CAL_KEDAR_NATH` (1886 ILR 14 Cal 64),
  `CASE_1900_CAL_RAJLUKHY_DABEE` (1900 4 CWN 488),
  `CASE_1917_MAD_RAGHAVA_CHARIAR` (1917 40 Mad 308),
  `CASE_1924_PC_RAGHUNATH_PRASAD` (AIR 1924 PC 60).

Decisions needed: resolve the 2 identity conflicts; obtain the 6 missing reports; review
the 5 scan bundles; supply source/identity/editorial attestations for the 41 acquired
cases; confirm or reject each of the 63 proposed relationship treatments; accept or
reject the statutory reference. Metadata discrepancies found against primary pages are
recorded in `pipelines/cases/sources/phase5b_attempts.json` (e.g. Satyabrata Ghose,
Bhagwandas Kedia, Hakam Singh v. Gammon, three 2025 dates) and were not promoted.

## 4. Corpus

- Internal registry target: **176** records (126 statutory + 50 cases).
- Eligible public candidate: **127** nodes — instrument 1, divisions 7, provisions 75,
  sub-clauses 43, cases 1. Pending cases have no R2 asset, search row, edge or D1 row.
- Edges: 141 — `PART_OF` 82, `SUB_CLAUSE` 43, `CROSS_REF` 15, `INTERPRETS` 1.
- Editorial states: 122 UNREVIEWED, 5 VERIFIED (the five Phase 5A reviewed rows:
  `S2`, `S11`, `S25`, `S2:CL_D`, Mohori Bibee); no unreviewed commentary promoted.
- Manifest: `acts/IN_CEN_1872_09/manifests/0ff8c584dbe600e1564f388c70513385e9ab274469bc1da2660036896002d5b8.json`
  (digest matches bytes, filename, pointer and build report).
- R2: 128 objects, 463,844 bytes total, largest 69,116 bytes (limit 2 MB).
- SQL: 397 INSERT statements, max 19 values per statement (limit 90), 263,805 bytes
  total, `sql_sha256` `e22f82ab2435c5dd76f778ab6ea7e3f4c7306b4ae0ba6f5b697bfb53a1161081`;
  `d1_size_bytes` is `null` in the offline artifact (measured only on import).
- Reproducibility: two clean candidate builds are byte-identical (test); Phase 5A tree
  hash `b616a60a682f546860b24f97fc5debb1727ff2638d6458555a43bbaf9ada93ab` and manifest
  `5803563e…` preserved; local D1 remains on `REL_SEED_STATUTES_1` (3 releases, 143
  release nodes) and the 350 MB D1 budget is asserted by local import tests.

## 5. Verification

Local (Node `24.24.0` via npx, Python `3.12.15` venv), all on the committed tree:

- `npm run check` — 0 errors / 0 warnings / 0 hints; `npm run build` — complete.
- `./node_modules/.bin/vitest run` — 3 files, **37/37 passed** (search, ids, 100-neighbour
  graph-stress fixture with 60-node cap, 10-child bloom and pagination).
- `python -m unittest tests.verify_statutory_v2 tests.verify_reference_audit
  tests.verify_case_review tests.verify_phase5b_candidate pipelines.cases.test_acquisition`
  — **50/50 passed**. Negative rejections include `ROOT_TEXT_INCOMPLETE`,
  `MISSING_ILLUSTRATION`, `MISSING_SECTION_2_CLAUSE`, `FULL_TEXT_MISMATCH`,
  `MISSING_REQUIRED_PROVISION`, `INVALID_CHILD_BOUNDARY`, `INVALID_CHILD_HIERARCHY`,
  `JURISDICTION_MISMATCH`, `REFERENCE_NOT_APPROVED`.
- `python tests/verify_v1.py` — all 37 assertions passed.
- `python pipelines/seed/build_reference_manifest.py --check` — 126 nodes reproduced,
  digest `492f1f2cc2c7b3dc14e0f1511e26b1e9cbd7e6018f210efd0da63cc0d2d1342e`,
  PROPOSED / NOT APPROVED; the pinned file is never rewritten.
- `python scripts/ci_release_gate.py --expect-manifest-sha256 0ff8…` — eligibility
  report: eligible 1/50, 127 nodes, blockers listed, `RELEASE INELIGIBLE`, exit 0.
- `build_ica_seed_176.py --require-full` — refuses with
  `FEWER_THAN_50_REVIEWED_CASES` and leaves only `eligibility.json`.
- Local release lifecycle (`tests/verify_phase5b_candidate.py`): pilot-only dual import,
  activation, rollback to `REL_PILOT_1`, idempotent replay, stale-pointer rejection,
  interrupted import rollback, tampered-artifact rejection, Phase 5A upgrade path and
  `TERMINAL_RELEASE_ID` refusal all passed in disposable SQLite.

CI (`run 52130083589`, Node 24 + Python 3.12):
`pilot-gate` and `seed-regression` both green (frozen fixture hashes checked, API suites,
D1 double-import hashes, corpus validation, desktop/mobile Playwright including the
Section 2 ten-clause bloom); `release-gate` ran the 50 offline tests (`Ran 50 tests …
OK`) and reported `RELEASE INELIGIBLE`. No remote checks were claimed.

Note: a non-project instruction payload had overwritten the working-tree `AGENTS.md`
during the run; it was treated as untrusted data, restored from `HEAD` before commit,
and never pushed.

## 6. CI and deployment

- Commit: `e20d5b65c91dd5214573cb4becc3d9ac1e0858c9` — pushed to `main`.
- CI run: https://github.com/dobbydore/lexgraph-india/actions/runs/52130083589
  (success).

| Job | Result | Duration | Start (UTC) |
|---|---|---|---:|---:|
| `pilot-gate` | success | 1m47s | 15:27:08 |
| `seed-regression` | success | 2m57s | 15:27:07 |
| `release-gate` (needs both) | success | 26s | 15:30:07 |

Run wall time: 3m29s (15:27:04 → 15:30:33). Runner-minutes: 5m10s total across three
jobs (two regression jobs in parallel plus the sequential release gate). The previous
Phase 5A single job ran 11m34s (run 52100586813: 11m44s wall). No deployment occurred;
Worker version and active release are unchanged from the baseline observation. A
documentation-only commit follows this report; the tested code SHA is `e20d5b65…`.

## 7. Benchmark

Pilot-only staging benchmark (read-only, `docs/staging-pilot-phase5b.md`), generated
`2026-12-27T14:26:21Z` against `REL_PILOT_1` at
`https://lexgraph-india.aviii.workers.dev`: 5 cache-busting probes (unique query nonce;
not a proven cold start or cache miss) and 50 warm samples per route, client in the
run host, serving region APAC. No 176-node comparison exists because deployment was
blocked; the planned seed benchmark is **unrun**.

| Route | Warm p50 | Warm p95 | rows_read | D1 dur (ms) |
|---|---:|---:|---:|---:|
| SSR Section 25 | 296.7 ms | 336.9 ms | 30 | 0.89 |
| Search `Section 1 ICA` | 292.4 ms | 349.7 ms | 2 | 0.23 |
| Search `consideration` | 291.9 ms | 329.5 ms | 13 | 0.49 |
| Graph ego S25 | 287.4 ms | 326.3 ms | 11 | 0.49 |
| Node S25 | 296.3 ms | 322.0 ms | 22 | 0.68 |
| Manifest | 293.0 ms | 319.2 ms | 2 | 0.17 |

All rows returned HTTP 200; no activation or rollback was triggered. D1/R2 storage
deltas before/after a seed import are not available without a permitted staging write.

## 8. Remaining work

1. Human legal review: resolve 2 identity conflicts, obtain 6 missing reports, review
   the 5 historic scans, supply attestations for the 41 acquired cases, and decide the
   63 proposed relationship treatments.
2. Statutory acceptance: an authorized reviewer must accept or amend the 126-node
   reference and confirm the historical-revision plan (no effective dates are asserted;
   all `effective_from` values are NULL until evidence exists).
3. Staging isolation: the observed production configuration points at the same D1
   database ID and R2 bucket as staging; distinct storage must be established before any
   remote write.
4. After 1–3, rerun `scripts/ci_release_gate.py` (update its pinned digest when inputs
   legitimately change), then follow `docs/staging-runbook.md`: build `REL_SEED_1`,
   deploy, smoke-test, benchmark against the pilot, and keep the rollback path to
   `REL_PILOT_1`.
5. Phase 5C editorial work (explanations, unreviewed commentary) remains deferred and
   is explicitly out of scope; partial coverage of the ICA (Sections 1–75 incl. 19A;
   Chapter VII repealed; Chapters VIII onward excluded) must stay visible.
