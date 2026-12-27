# ICA 1872 statutory reference — proposed, not approved

This versioned engineering comparison covers the root (preamble and complete Section 1), seven divisions, 75 provisions, and the 43 specified child pages. It is not a legal review or publication approval. No reviewer, approval date, or approval evidence is asserted. The Phase 5A and pilot builders do not read this file.

## Independent evidence and verification

- `build_reference_manifest.py` is a proposal tool, not a production extractor. Its table indexes the numbered **actual body** lines of the frozen page snapshot, not the table of contents, parsed production output, or candidate-declared boundaries. It independently computes both hashes for every body. The separate production span splicer and validator consume the read-only, SHA-256-pinned proposal. `--propose` only creates a new file outside this directory and cannot assign approval; `--check` does not write.
- `statutory_v2.load_reference()` independently validates the source PDF, page JSON, India Code item, extraction metadata and specified children against code-pinned file digests. The India Code item identifies `CENTRAL`, Act No. 9 of 1872, handle `123456789/496413`, identifier `AC_CEN_3_20_00035_187209_1523268996428`. The item's history names the Council of the Governor General of India as the passing legislature. The primary byte/extraction check is separate from editorial or legal review.
- The reference stores 1-based physical PDF pages and 0-based half-open Unicode character offsets into the pinned PDF page JSON. The `segments` locate raw text including source line breaks; read them in order without separators. Every source range has an exact raw digest and every node has a first and exclusive last boundary with contextual text, line and offset. A repeated word such as `Illustrations` is not a unique identifier by itself. Child boundary selection must find one match within its exact parent, then bind the result to specific physical offsets and a parent raw digest. For S28 Exception 2 the reference ends before the p.19 opening marker of Exception 3, so its body is on p.18 only. The omission marks for S27 Exceptions 2 and 3 remain in the parent, not the Exception 1 child.
- For body display only line-end horizontal padding and outer blank lines are trimmed. Equality folds runs of ASCII layout whitespace; it does not discard punctuation, legal omission stars, case, brackets, letters, digits or words. Recorded edits remove only exact footnote/insertion artifacts, each tied to its source characters and footnote range. The body excludes running page labels and footer notes. Topic headings such as `Void agreements` are recorded separately on the following provision rather than treated as the preceding provision's operative wording. Source peculiarities are retained rather than silently corrected.
- The Uttar Pradesh Section 5 and 55 blocks are separate `IN_UP` evidence with raw range, digest and amending instrument; they are not central text, public evidence payloads or additional nodes. Section 55's inline superscript `2` is recorded as a separate source edit. Amendment footnotes and jurisdictional evidence are not exported by `apply_statutory_source`.

## Dates and approval

Original enactment (`1872-04-25`) and original commencement (`1872-09-01`) are source metadata, not defaults for current revisions or edges. Document retrieval, extraction and editorial publication are separate fields; the original extraction timestamp is not in the source metadata. S19A's footnote on PDF p.15 identifies insertion by Act 6 of 1899, s. 3; that note does **not** give its commencement day. S28 footnotes give component dates for Act 1 of 1997 and Act 4 of 2013. Those dates are not legal effective intervals for the complete current wording. Current consolidated intervals are unknown, excluded from historical claims, and need primary amending instruments and commencement evidence before historical use. State commencement dates likewise remain unknown. Do not write an invented value to work around `legal_revisions.effective_from NOT NULL`; retain unresolved intervals in review evidence or use a compatible schema change.

Human review must separately compare the exact proposal against the pinned source: approve or correct boundaries and the curated annotation edits, check the jurisdictional annexes and obtain missing commencement authority. Bind any future approval to the exact reference and source digests, authorized reviewer and actual time. Making the proposal reproducible does not perform that review.

## Build and validation contract

```python
from pipelines.seed import statutory_v2 as statute

reference = statute.load_reference()
projected_cards = statute.apply_statutory_source(existing_cards, reference=reference)
# Assign new immutable revisions and serialize every dependent artifact here.
issues = statute.validate_statutory_nodes(cards_read_back_from_r2, reference=reference)
# For a release gate, also pass require_approved=True. Even with this flag the
# semantic checks run, and the current proposal produces REFERENCE_NOT_APPROVED.
```

`derive_source_nodes(reference=reference)` exposes the internal draft `temporal` fields by ID; `apply_statutory_source` does not publish them. Set candidate statutory editorial state to `UNREVIEWED`; the source projection removes the old editorial, clause, explanation and illustration overlays while keeping the complete operative parent body. Never apply the projection to an already published object or use this gate to revalidate historic byte formats. `StatutoryIssue` exposes `code`, `node_id`, and `detail`; treat any issue as fatal for the applicable gate.

```sh
python3 pipelines/seed/build_reference_manifest.py --check
python3 tests/verify_statutory_v2.py
# Produce the corrected, non-activatable current-text candidate (requires a
# separately built, unchanged Phase 5A artifact for stable IDs/slugs):
python3 pipelines/seed/statutory_review_store.py --phase5a build/seed --out-dir "$TMPDIR/ica-review"
# Direct primary PDF verification using the existing PyMuPDF 2.3 environment:
.venv/bin/python -c 'from pipelines.seed.statutory_v2 import verify_pdf_extraction; print(verify_pdf_extraction())'
```

The review store exports a distinct, corrected local statutory candidate and verifies the actual written card bytes. It stores unknown interval evidence in `temporal-evidence.json`. Its SQL is for a fresh SQLite review database, never for a D1 release. The mutation suite uses the same serializer in a fresh directory per run. It rebuilds node bytes, content-addressed paths, revisions, link endpoints, R2 index, manifest and pointer, and executes the generated SQL including an FTS5 index before checking the semantic error. Historical pilot and Phase 5A builders/validators run as separate controls; the review store does not imply approval or public release eligibility.
