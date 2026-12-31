"""Read-only reconstruction of evidence-bound case checks. No provider or DB access."""
from __future__ import annotations

import json
import re
from pathlib import Path

from pipelines.cases import review
from . import evidence_index as ei, indexed, metadata, model_router


def require(condition, code):
    if not condition:
        raise ValueError(code)


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "DUPLICATE_JSON_FIELD")
    return obj


def _read(root: Path, name: str, *, lines=False):
    path = root / name
    require(path.resolve().is_relative_to(root.resolve()) and not path.is_symlink()
            and path.is_file(), "RECORD_UNAVAILABLE")
    raw = path.read_text(encoding="utf-8")
    if lines:
        records = [json.loads(line, object_pairs_hook=_unique)
                   for line in raw.splitlines() if line.strip()]
        require(records and all(isinstance(row, dict) for row in records), "INVALID_AUDIT_LOG")
        return records
    obj = json.loads(raw, object_pairs_hook=_unique)
    require(isinstance(obj, dict), "INVALID_AUDIT_RECORD")
    return obj


def _bind_receipts(row, expected, *, versioned):
    if versioned:
        require(row.get("receipt_version") == 1, "RECEIPT_REQUIRED")
    for k, v in expected.items():
        if versioned or k in row:
            require(v == row.get(k), "RECEIPT_MISMATCH")


def _match_log(row, binding, provenance, history):
    require(row.get("role") == "completed" and
            row.get("auditor_model") == history["auditor_model"] and
            row.get("writer_provenance") == provenance and
            row.get("writer_model") == (provenance["repair_models"] or provenance["generator_models"])[-1]
            and row.get("attempt") == history["attempt"]
            and row.get("audit") == history["stats"], "ACCEPTANCE_MISMATCH")
    for key in ("index_sha256", "blocks", "page_count", "document_chars", "observed",
                "normalized_court", "decision_date_evidence_ids", "coram_evidence_ids",
                "identity_evidence_ids", "citation_evidence_ids", "citation_proofs"):
        require(row.get(key) == binding[key], "ACCEPTANCE_BINDING_MISMATCH")
    originals = {c["claim_id"]: {k: v for k, v in c.items() if k != "quote_offsets"}
                 for c in binding["claims"]}
    logged = {c["claim_id"]: c for c in row["claims"]}
    require(len(logged) == len(row["claims"]) and logged == originals, "CLAIM_BINDING_MISMATCH")


def recover(job, folder: Path, case_id: str, *, terminal=False):
    """Return validated claims and checks keyed by their original IDs.

    A reduced display draft does not bind claim IDs. Re-derive the full binding
    from the retained answer and reconcile it with independently saved records.
    Never select a favourable older audit over a later dispute.
    """
    require(re.fullmatch(r"CASE_[0-9A-Z_]+", case_id), "INVALID_CASE_ID")
    metadata.preflight_job(job, case_id)
    case, spec, cache = job
    idx = ei.build_index(case_id, cache["source_sha256"], cache["text_sha256"], cache["pages"])
    ei.validate_index(idx, case_id, cache["source_sha256"], cache["text_sha256"])
    writer = _read(folder, f"validated-writers/{case_id}.json")
    require(writer.get("case_id") == case_id and writer.get("index_sha256") == idx["index_sha256"],
            "WRITER_IDENTITY_MISMATCH")
    draft, ids, binding = indexed.validate_writer(
        case, spec, cache, idx, writer["answer"],
        quote_binding_version=writer.get("quote_binding_version", 1),
    )
    digest = review.digest(draft)
    provenance = writer["provenance"]
    history = _read(folder, f"audit-history/{case_id}.jsonl", lines=True)
    require(all(h.get("case_id") == case_id for h in history), "CROSS_CASE_HISTORY")
    h = history[-1]
    require(h["draft_sha256"] == digest and h["index_sha256"] == idx["index_sha256"]
            and h["draft_provenance"] == provenance, "STALE_AUDIT")
    require(all(isinstance(provenance.get(k), list) for k in ("generator_models", "repair_models"))
            and provenance["generator_models"], "WRITER_PROVENANCE_REQUIRED")
    models = provenance["generator_models"] + provenance["repair_models"]
    require(all(isinstance(m, str) and m.strip() for m in [*models, h["auditor_model"]]),
            "MISSING_MODEL")
    auditor = model_router.canonical_model_id(h["auditor_model"])
    require(auditor and auditor not in {model_router.canonical_model_id(m) for m in models},
            "AUDITOR_INDEPENDENCE_REQUIRED")
    # Legacy history remains inspectable. Never issue new approvals from this path.
    historical_only = "coverage" not in h["answer"] and "coverage" not in h["stats"]
    if historical_only:
        failed, stats = indexed._validate_core(h["answer"], ids, idx, cache)
    else:
        failed, stats = indexed.validate_audit(h["answer"], ids, idx, cache, binding=binding)
    require(h["accepted"] is (not failed) and h["disputes"] == failed and h["stats"] == stats,
            "AUDIT_STATS_MISMATCH")
    expected = {
        "draft_sha256": digest, "audit_sha256": review.digest(h["answer"]),
        "binding_sha256": review.digest(binding), "writer_checkpoint_sha256": review.digest(writer),
        "source_sha256": cache["source_sha256"], "text_sha256": cache["text_sha256"],
    }
    versioned = "receipt_version" in h
    _bind_receipts(h, expected, versioned=versioned)
    pending = f"pending-audit-disputes/{case_id}.json"
    repair = f"repair-state/{case_id}.json"
    if terminal:
        require(case_id == "CASE_1951_SC_MACPHERSON_APPANNA" and failed and len(history) == 2
                and all(item.get("accepted") is False for item in history), "TERMINAL_HISTORY_REQUIRED")
        state = _read(folder, repair)
        dispute = _read(folder, pending)
        require(state.get("terminal") is True and state["current_draft_sha256"] == digest
                and state["correction_attempts"] == 1 and dispute["draft_sha256"] == digest
                and dispute["case_id"] == case_id and dispute["disputes"] == failed
                and dispute["auditor_model"] == h["auditor_model"]
                and dispute["draft_provenance"] == provenance and dispute["check_ids"] == ids,
                "TERMINAL_DISPUTE_MISMATCH")
    else:
        require(not failed and not (folder / pending).exists(), "PENDING_DISPUTE")
        if (folder / repair).exists():
            state = _read(folder, repair)
            require(not state.get("terminal") and state.get("current_draft_sha256") == digest,
                    "REPAIR_REVIEW_REQUIRED")
        require(_read(folder, f"private-drafts/{digest}.json") == draft, "PRIVATE_DRAFT_MISMATCH")
        events = _read(folder, "evidence-audit.jsonl", lines=True)
        completed = [r for r in events if r.get("case_id") == case_id
                     and r.get("event") == "ACCEPTED" and r.get("index_sha256") == idx["index_sha256"]]
        # Byte-equivalent replays of a cached answer carry no extra information.
        require(len({review.digest(row) for row in completed}) == 1, "AMBIGUOUS_OR_MISSING_LOG")
        row = completed[0]
        _bind_receipts(row, expected, versioned=versioned or "receipt_version" in row)
        require(("receipt_version" in row) == versioned, "RECEIPT_VERSION_CONFLICT")
        _match_log(row, binding, provenance, h)
    return {"case_id": case_id, "claims": binding["claims"], "blocks": ei.block_map(idx),
            "checks": {check["id"]: check for check in h["answer"]["checks"]},
            "binding": binding, "stats": stats, "draft": draft, "receipt": expected,
            "provenance": provenance, "auditor": h["auditor_model"],
            "mode": "HASH_BOUND" if versioned else "LEGACY_CORROBORATED",
            "coverage_recorded": not historical_only,
            "terminal": terminal, "publication_eligible": False}
