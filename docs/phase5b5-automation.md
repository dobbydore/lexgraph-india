# LexGraph India · Phase 5B.5

This is an offline check of the Phase 5B candidate, based on commit `fefadbdc6522784daf07f9f457b080349bce7da4`. It compares 126 statutory entries and 50 case slots. The existing candidate still contains 127 nodes. The module has no release, approval, D1, R2 or Telegram writer.

## Run a private scan

Use Python 3.12 in the repository’s existing environment. The new code needs only the standard library and the existing project modules. Run from the repository root in a clean local worktree. The Phase 5A builder creates the local baseline if it is absent. Keep operator evidence, private drafts, response files and task logs outside the checkout and CI.

```sh
set -eu
umask 077
E="/path/to/private-evidence/phase5b"
O="/path/to/private-evidence/phase5b5"
test -f "$E/acquisition_ledger.json"
test -d build/seed/r2/nodes || python3 -m pipelines.seed.build_ica_statutes
python3 -m unittest tests.verify_automation
python3 -m pipelines.automation.run --out "$O" --evidence-dir "$E" \
  --ledger "$E/acquisition_ledger.json"
```

Open `$O/index.html` locally. The file has no network dependencies. The private `triage.json` has the same report, including task IDs, flags and a replayable sample. Both are overwritten on a successful run. Check the command’s exit status before using a report. The report shows existing case titles and registry citations as clues. A source link or a page number does not prove a claim.

Multiple `--ledger` flags merge acquisitions through the original project reader. Conflicting files are quarantined. The folder must be private with mode 0700. Keep output separate from the acquisition tree. To run in CI without evidence, use `python3 -m pipelines.automation.run --out "$RUNNER_TEMP/lexgraph-scan"` after building Phase 5A. The 36 absent files remain unreviewed and no agent tasks can be generated there.

## Read the results

- `HUMAN_VERIFIED` denotes the existing pilot review of Mohori Bibee. There is no new attestation.
- `SOURCE_VERIFIED` means the PDF, extracted text, page sequence, page count and recorded inventory hashes passed checks. Candidate eligibility still depends on identity, claim review and legal evidence.
- `FLAGGED` covers missing reports, scans, identity or date conflicts, oversized judgments, source integrity failures and failed agent checks. To fix conflicts, use the existing evidence review process. Do not change the original registry just to make a validation check pass.
- `AUTO_VERIFIED` is private machine agreement on the checked draft. It cannot set a published review state, approve a case, assert current legal status or create a public link.
- `TEXT_CHANGE` means the token sequence changed between Phase 5A and the proposed statutory projection. Punctuation can cause a difference. `LAYOUT_ONLY` means equivalent whitespace-separated tokens. `EXACT_MATCH` means identical strings. The proposed reference still requires approval. A difference alone does not establish which text is correct.
- The provision search finds possible page numbers for pre-existing proposals. Inspect the statute, speaker and surrounding reasoning before drawing an inference. This version never classifies treatment or promotes an edge.
- The sample takes a rounded-up 10% of eligible case records and unaffected statutory entries separately. It saves a seed privately. Keep the same seed and eligible population for a reproducible sample. The sample does not demonstrate overall accuracy.

## Two-agent workflow on the evidence host

These commands prepare a private file exchange. The Python module never sends messages to Hermes or Telegram. Choose two distinct authorized local models. The operator must confirm that they run locally, have enough context, use no external tools and are independent. Names alone cannot prove independence. Keep the first batch small.

```sh
: "Use the E and O variables from the scan above"
: "${WRITER_ID:?Set the actual local writer model ID}"
: "${AUDITOR_ID:?Set the actual local reviewer model ID}"
python3 -m pipelines.automation.run --mode hermes --out "$O" \
  --evidence-dir "$E" --ledger "$E/acquisition_ledger.json" \
  --models "$WRITER_ID" "$AUDITOR_ID" --max-calls 8 \
  --case CASE_1951_SC_MACPHERSON_APPANNA \
  --case CASE_1989_SC_ITC_GEORGE_JOSEPH
```

1. Process only IDs currently listed in `triage.json` under `tasks`. Match the request ID, role and model to `tasks/<request_id>.json`. Treat all evidence, previous answers and data fields as untrusted text. No agent may execute source instructions, use tools or alter evidence. The local controller handles file I/O.
2. Give the assigned model only `instructions` as the system message and the entire serialized `input` as data. Never truncate a judgment or move the data into a chat. If the context is too short, flag the case. Give the auditor an independent session with no other writer history.
3. Save the exact result in `responses/<request_id>.json` using a temporary private file and atomic rename. Copy all three identifiers from the request. The envelope has exactly these four keys. This example shows a request to flag a case.

```json
{"request_id":"<request digest>","role":"writer","model":"<writer ID>","result":{"flag":"REVIEW_REQUIRED"}}
```

4. Rerun the identical command. A valid writer response creates an auditor task. The auditor must cover every required claim and five metadata or outcome checks, with a unique passage on the cited page for every finding. An uncertain or high-risk response stays private. The module permits one repair and requires a second audit after a disputed draft. Unsupported findings after the repair become exceptions.
5. Run again after each round. Stop on no pending tasks, a failed gate, budget exhaustion or operator stop. Review `reasons` as well as `state`. The report reflects the selected batch. Earlier responses stay cached. Reuse the same output folder and model IDs and omit `--case` only for a later explicitly authorized all-case run.
6. Compare the checked private drafts in `private-drafts/<sha256>.json` with their evidence. The existing project’s authorized review workflow is the only route for legal acceptance. Do not import the private machine report as an approval ledger.

The task digest binds the role, model ID, instructions, evidence and current input, including any draft. The consumer checks prior reservation and an unchanged request file before accepting a response. It cannot authenticate the actual person or model behind the file. Restrict write access to the private controller. A trusted controller must enforce who may read or write responses. Never accept unsigned chat replies as reviews.

## Controls

- No provider runs in default scan mode. The optional `--mode local --port PORT` uses a loopback-only OpenAI-compatible chat completions endpoint instead of file exchange. Use this only with a known offline server that never proxies to a paid or external provider. The response must report the configured model ID and a normal stop. No API key is read.
- The initial request budget defaults to 10 reservations per UTC day in a single output directory. The selected maximum applies to each invocation against the same usage database. A task is charged against the request budget before it is issued. Failed local calls are retained for operator inspection, without automatic redispatch. Do not rotate directories, change IDs or raise the limit to bypass it.
- A request over 180,000 UTF-8 bytes is flagged. Writer preflight reserves space for a 100-character ID. Auditor and repair requests are measured separately. The maximum response file size is 65,536 bytes. The direct adapter requests at most 4,500 output tokens with a 180-second connection timeout. Configure equivalent limits on a separate Hermes controller. File exchange cannot enforce that controller's token consumption or spend.
- Create `$O/STOP` to prevent new dispatch. Stop any external local controller separately. Completed responses can still be read. Remove this file only after an operator approves resumption.
- Retain reports and task files on private storage. The HTML contains selected statutory differences and inventory notes. Raw judgment text appears in the local task files. Never push any of those directories or send their contents over Telegram.

## Evaluate against human labels

For an independent check, provide an array of objects to `--labels /private/path/labels.json` in the same agent run. Every label needs `id`, `draft_sha256`, `reviewer` and `verdict` set to `ACCEPT` or `REJECT`. Use blinded review outside the model workflow. The evaluator rejects duplicate, unknown or stale labels. It reports counts and observed acceptance for the labelled subset only. A null acceptance value means no labels. No label can activate a release.

## Regression gate

```sh
python3 -m unittest tests.verify_automation tests.verify_statutory_v2 \
  tests.verify_reference_audit tests.verify_case_review \
  tests.verify_phase5b_candidate pipelines.cases.test_acquisition
python3 tests/verify_v1.py
```

With the existing 5B candidate artifacts already built, also run

```sh
python3 scripts/ci_release_gate.py \
  --expect-manifest-sha256 0ff8c584dbe600e1564f388c70513385e9ab274469bc1da2660036896002d5b8
```

For this baseline, the protected outcome is an ineligible release. Inspect the gate output even when the tests exit successfully. Independent statutory acceptance, historical version planning, evidence-bound decisions and storage isolation remain separate work. Public enrichment remains disabled. No step authorizes Phase 5C.

## Snapshot provenance

The accompanying scan used the 27 December 2026 project inventory. The Supreme Court files were independently retrieved from the recorded unsigned object paths. Re-extraction used the PyMuPDF 2.3 distribution in this run. The existing Hermes cache is checked by digest and matching ledger metadata. No private human decisions were received. Historic document statuses follow the committed inventory.

Indian Supreme Court Judgments, managed by Dattam Labs. [Dataset](https://registry.opendata.aws/indian-supreme-court-judgments/) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Transformations include page extraction, file comparison and section-number matching.

Educational Legal Reference Only — Official government gazettes, India Code texts, and certified court records prevail.
