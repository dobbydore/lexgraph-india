# LexGraph India · Phase 5B.6 — Gemini adapter

Adds `--mode gemini` to the private Phase 5B automation tool without changing the
existing `scan`, `hermes` or `local` modes. No release, approval, D1, R2 or Telegram
writer is added, and nothing is committed by this phase.

## Pre-flight (2026-12-27)

- Credential: supply `GEMINI_API_KEY` or `GOOGLE_API_KEY` through the process
  environment. The adapter never reads a credential file, logs the key, caches it
  or writes it to reports; it sends the key in the `x-goog-api-key` header.
- The official model catalogue returned both preferred models:
  - Writer: `gemini-3.5-flash-lite` — 1,048,576 input tokens / 65,536 output tokens.
  - Auditor: `gemini-3.8-flash` — 1,048,576 input tokens / 65,536 output tokens.
- `countTokens` accepts user parts only (no `systemInstruction` field in v1beta), so the
  system prompt and the JSON input are counted as two user parts. Token usage is also
  recorded from each response's `usageMetadata` (`promptTokenCount`,
  `candidatesTokenCount`, `thoughtsTokenCount`, `totalTokenCount`).
- Free-tier/billing state is not exposed by the API. No billing account was activated.
  Every call in the pilot returned HTTP 200.

## Controls implemented

- REST-only adapter (`pipelines/automation/gemini.py`) over `http.client.HTTPSConnection`:
  no proxy, no redirects, no tools, no Google Search grounding. Structured output uses
  `responseMimeType: application/json` and an explicit `responseSchema` per role.
- Temperature `0`, `maxOutputTokens: 16384`; responses with `finishReason != STOP` are
  rejected (`MODEL_TRUNCATED` for `MAX_TOKENS`) and never silently shortened. The
  application input cap remains 180,000 UTF-8 bytes.
- Separate writer and auditor sessions: every request carries a single user message with
  the screened packet (or source + draft for the auditor), and a fresh system prompt.
- Persistent content-addressed caching through the existing `tasks/` + `responses/`
  digest store: identical requests are never sent twice. Budget reservations happen
  before dispatch in `usage.sqlite`; the repository example ceiling is **8 per UTC
  day**, while operator-approved runtime configuration is supplied privately.
- Exponential backoff (1 s, 2 s, 4 s, capped by `Retry-After` ≤ 10 s) for transient
  HTTP 429/5xx and transport errors inside the same reservation. Quota exhaustion or a
  persistent 429 stops the run immediately (`QUOTA_EXHAUSTED`); the `STOP` file blocks
  dispatch before any request.
- Privacy screening (`pipelines/automation/privacy.py`) replaces emails, phone numbers,
  government IDs, long account numbers and dates of birth with stable local placeholders
  mapped back before deterministic validation. Documents with sealed/confidential or
  especially sensitive markers are flagged instead of transmitted. `screen` reports
  only counts; the original evidence stays local.
- Deterministic validation still does all substantive checks: source SHA-256, exact and
  unique quotations on the stated physical page, citation support, metadata contract,
  prohibited terms, complete box coverage, duplicate identities, model binding and
  review-state isolation. Gemini's `INSUFFICIENT_EVIDENCE` verdict maps to the existing
  `INSUFFICIENT` feedback; `AUTO_VERIFIED` is private machine agreement only and never
  becomes public `VERIFIED`.
- One repair attempt per case followed by a mandatory re-audit, as in Phase 5B.5.

## Run

```bash
set -eu
umask 077
E="/path/to/private-evidence/phase5b"
O="/path/to/private-evidence/phase5b5"
: "${GEMINI_API_KEY:?Set GEMINI_API_KEY in the process environment}"
python3 -m pipelines.automation.run --mode gemini --out "$O" \
  --evidence-dir "$E" --ledger "$E/acquisition_ledger.json" \
  --models gemini-3.5-flash-lite gemini-3.8-flash --max-calls 8 \
  --case CASE_1951_SC_MACPHERSON_APPANNA --case CASE_1989_SC_ITC_GEORGE_JOSEPH
```

Private output includes `triage.json`, `index.html`, `responses/`, `tasks/`,
`private-drafts/`, `usage.sqlite` and `gemini-usage.jsonl` (token ledger, mode 0600).

## Pilot outcome (2026-12-27)

The 8-request daily budget was exhausted during the first pilot attempt:

- First 4 requests: the initial writer schema did not make `boxes` required; the model
  returned metadata only, validation rejected every draft (`UNEXPECTED_DRAFT_FIELDS`).
  The schema and writer prompt were tightened (both top-level keys and all four boxes
  required; exact court string, physical page numbers, quote length/unique rules).
- Next 4 requests: writer returned complete metadata + boxes, but deterministic
  validation rejected both drafts:
  - MacPherson: `REVIEW_STATUS_OR_COURT` (court returned uppercase instead of the exact
    registry string) plus two pinpoint failures (short date quote, repeated coram phrase).
  - ITC: `INVALID_PINPOINT` (short date quote, printed reporter page numbers such as
    501/496 used instead of physical pages 1–33, repeated headnote quotations).
- No auditor request could be made because the budget was spent on writer attempts.
  Both cases remain `FLAGGED`; no private drafts were accepted; no `AUTO_VERIFIED` state
  was produced. Writer instructions were strengthened after the run, for the next
  authorized UTC day.

## Tests

```bash
python3 -m unittest tests.verify_gemini tests.verify_automation \
  tests.verify_statutory_v2 tests.verify_reference_audit tests.verify_case_review \
  tests.verify_phase5b_candidate pipelines.cases.test_acquisition
python3 tests/verify_v1.py
```

`tests/verify_gemini.py` uses fake HTTP connections only (no network or key).
