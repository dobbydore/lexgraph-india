"""Evidence-ID contract for Gemini writer and auditor responses.

The model selects evidence block IDs and never reproduces quotations or page
numbers. Python resolves every ID against the local evidence index, derives
exact unique quotations, normalizes authoritative metadata and applies the
existing deterministic case validators.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pipelines import host_io
import re
import unicodedata

from pipelines.cases import review

from . import agents, audit_sources, coverage_review, evidence_index as ei, metadata, model_router, privacy

RESERVED_CHECKS = ("identity", "decision_date", "coram", "citations", "disposition")
METADATA_FIELDS = {
    "observed_court",
    "decision_date",
    "bench",
    "identity_evidence_ids",
    "coram_evidence_ids",
    "citation_evidence_ids",
}
BENCH_RE = re.compile(r"^.{1,120}$")
CLAIM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")


def _norm(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def normalize_court(expected: str, observed: str) -> str:
    if not isinstance(observed, str) or not observed.strip():
        raise ValueError("COURT_CONFLICT")
    if _norm(expected).casefold() != _norm(observed).casefold():
        raise ValueError("COURT_CONFLICT")
    return _norm(expected)


def citation_supported(value: str, blocks) -> bool:
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        return False
    runs = ei.contiguous_texts(blocks)
    parts = [
        token for token in re.findall(
            r"[a-z]+|[0-9]+",
            unicodedata.normalize("NFKC", value).casefold(),
        )
    ]
    if not parts or len(parts) > 25:
        return False
    pattern = re.compile(
        r"(?<![a-z0-9])" + r"[^a-z0-9]*".join(re.escape(part) for part in parts) + r"(?![a-z0-9])"
    )
    return any(pattern.search(unicodedata.normalize("NFKC", run).casefold()) for run in runs)


def _resolve(index, ids, cache, field):
    try:
        return ei.resolution(
            index,
            ids,
            case_id=index["case_id"],
            source_sha256=cache["source_sha256"],
            text_sha256=cache["text_sha256"],
        )
    except ei.EvidenceError as exc:
        raise ValueError(f"{exc}:{field}") from exc


def validate_writer(case, spec, cache, index, answer, *, quote_binding_version=2):
    """Validate an evidence-ID writer response and build the canonical draft."""
    if not isinstance(answer, dict) or set(answer) != {"metadata", "boxes"}:
        raise ValueError("UNEXPECTED_DRAFT_FIELDS")
    meta = answer["metadata"]
    if not isinstance(meta, dict) or set(meta) != METADATA_FIELDS:
        raise ValueError("UNEXPECTED_METADATA")
    observed_court = meta["observed_court"]
    court = normalize_court(case["court"], observed_court)

    record = metadata.record_for(case["id"])
    if record:
        metadata.assert_pre_generation_ready(record, spec, case)
        if not record.get("decision_date"):
            raise ValueError("MISSING_METADATA")
        try:
            expected_date = dt.date.fromisoformat(record["decision_date"])
        except ValueError as exc:
            raise ValueError("DATE_CONFLICT") from exc
        if expected_date.year != case.get("decision_year", expected_date.year):
            raise ValueError("DATE_CONFLICT")
    else:
        spec_date = spec.get("index_metadata", {}).get("decision_date")
        if not isinstance(spec_date, str):
            raise ValueError("MISSING_INDEX_DATE")
        try:
            expected_date = dt.date.fromisoformat(spec_date)
        except ValueError as exc:
            raise ValueError("DATE_CONFLICT") from exc
        if expected_date.year != case.get("decision_year", expected_date.year):
            raise ValueError("DATE_CONFLICT")
    observed_date = meta["decision_date"]
    if not isinstance(observed_date, str):
        raise ValueError("DATE_CONFLICT")
    try:
        parsed_observed = dt.date.fromisoformat(observed_date)
    except ValueError as exc:
        raise ValueError("DATE_CONFLICT") from exc
    if parsed_observed != expected_date:
        raise ValueError("DATE_CONFLICT")
    decision_date = expected_date.isoformat()
    decision_year = expected_date.year

    bench = meta["bench"]
    if (
        not isinstance(bench, list)
        or not bench
        or any(not isinstance(name, str) or not BENCH_RE.fullmatch(name.strip()) for name in bench)
        or len({_norm(name).casefold() for name in bench}) != len(bench)
    ):
        raise ValueError("INCOMPLETE_OR_DUPLICATED_CORAM")
    bench = [name.strip() for name in bench]

    if record:
        if not record.get("primary_citation"):
            raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:PRIMARY_CITATION")
        primary = record["primary_citation"].strip()
        reporter_year = record.get("reporter_year") or decision_year
        if reporter_year < decision_year:
            raise ValueError("CITATION_CONFLICT")
        reporters = [{"value": primary, "year": int(reporter_year)}]
        neutral = record.get("neutral_citation")
        approved_citations = [
            value for value in [record.get("primary_citation"), record.get("neutral_citation"),
                                *(record.get("parallel_citations") or [])]
            if isinstance(value, str) and value.strip()
        ]
    else:
        registry_citation = case.get("citation")
        if not isinstance(registry_citation, str) or not registry_citation.strip():
            raise ValueError("MISSING_METADATA")
        year_match = re.search(r"\b(1[89]\d{2}|20\d{2})\b", registry_citation)
        citation_year = int(year_match.group(1)) if year_match else decision_year
        if str(citation_year) not in registry_citation or citation_year < decision_year:
            raise ValueError("CITATION_CONFLICT")
        primary = registry_citation.strip()
        reporters = [{"value": primary, "year": citation_year}]
        neutral = None
        approved_citations = []
    citation_ids = meta["citation_evidence_ids"]
    if not isinstance(citation_ids, list):
        raise ValueError("INVALID_EVIDENCE_IDS")
    citation_blocks = _resolve(index, citation_ids, cache, "citations") if citation_ids else []
    citation_runs = ei.contiguous_texts(citation_blocks)
    asserted_citations = [r["value"] for r in reporters]
    if neutral is not None:
        asserted_citations.append(neutral)
    citation_proofs = metadata.validate_citations(
        record if record else {
            "primary_citation": primary, "parallel_citations": [],
            "neutral_citation": None, "verification_state": "UNVERIFIED",
        },
        asserted_citations,
        evidence_runs=citation_runs,
        citation_evidence_ids=citation_ids,
    )

    identity_quote, identity_block, _ = ei.select_block_quote(
        index, meta["identity_evidence_ids"], minimum=40,
        contract_version=quote_binding_version,
    )

    date_quote, date_ids, date_page = ei.select_date_evidence(index, decision_date)

    coram_quote, coram_ids, coram_page = ei.select_coram(
        index, meta["coram_evidence_ids"], bench
    )
    used: set[str] = set()

    boxes = answer["boxes"]
    if not isinstance(boxes, dict) or set(boxes) != set(review.CASE_BOXES):
        raise ValueError("CASE_SECTION_CONTRACT")
    legacy_boxes = {}
    claims_binding = []
    seen_claim_ids = set()
    check_ids = list(RESERVED_CHECKS)
    for box_name in review.CASE_BOXES:
        claims = boxes[box_name]
        if not isinstance(claims, list) or not claims:
            raise ValueError("EMPTY_CASE_SECTION")
        legacy_claims = []
        for claim in claims:
            if not isinstance(claim, dict) or set(claim) != {"claim_id", "summary", "evidence_ids"}:
                raise ValueError("INVALID_CLAIM")
            claim_id = claim["claim_id"]
            if not isinstance(claim_id, str) or not CLAIM_ID_RE.fullmatch(claim_id):
                raise ValueError("INVALID_CLAIM_ID")
            if claim_id in seen_claim_ids or claim_id in RESERVED_CHECKS:
                raise ValueError("DUPLICATE_CLAIM_ID")
            seen_claim_ids.add(claim_id)
            summary = claim["summary"]
            if not isinstance(summary, str) or not summary.strip() or len(summary) > 900:
                raise ValueError("INVALID_CLAIM")
            required_span = None
            if "cost" in summary.casefold():
                direction = audit_sources.costs_direction(index, audit_sources.boundary_info(index))
                selected_match = next((item for item in direction.get("matches", [])
                                       if item.get("evidence_id") in set(claim["evidence_ids"])), None)
                if selected_match:
                    required_span = (selected_match["start"], selected_match["end"])
            quote, primary_block, resolved = ei.select_block_quote(
                index, claim["evidence_ids"], minimum=40, avoid=used,
                required_span=required_span, contract_version=quote_binding_version,
            )
            key = ei._norm_space(quote).casefold()
            if key in used:
                raise ValueError("EVIDENCE_PASSAGE_NOT_DISTINCT")
            used.add(key)
            page_text = next(p["text"] for p in index["pages"] if p["page"] == primary_block["page"])
            local_quote_start = page_text.find(quote, primary_block["page_start"], primary_block["page_end"])
            if local_quote_start < 0 or page_text[local_quote_start:local_quote_start + len(quote)] != quote:
                raise ValueError("EVIDENCE_PASSAGE_OFFSETS_UNVERIFIED")
            doc_quote_start = primary_block["start"] + local_quote_start - primary_block["page_start"]
            doc_quote_end = doc_quote_start + len(quote)
            legacy_claims.append({"summary": summary, "pinpoint": {"page": primary_block["page"], "quote": quote}})
            claims_binding.append(
                {
                    "claim_id": claim_id,
                    "box": box_name,
                    "summary": summary,
                    "evidence_ids": list(claim["evidence_ids"]),
                    "resolved_evidence_ids": [
                        {
                            "evidence_id": block["evidence_id"],
                            "page": block["page"],
                            "start": block["start"],
                            "end": block["end"],
                        }
                        for block in resolved
                    ],
                    "quote_page": primary_block["page"],
                    "quote_offsets": ([primary_block["start"], primary_block["end"]]
                                      if quote_binding_version == 1
                                      else [doc_quote_start, doc_quote_end]),
                    "quote": quote,
                }
            )
            check_ids.append(claim_id)
        legacy_boxes[box_name] = legacy_claims

    draft_case = dict(case)
    if record:
        draft_case["title"] = record["canonical_display_title"]
        draft_case["citation"] = primary
        draft_case["decision_year"] = decision_year
    legacy_answer = {
        "metadata": {
            "title": draft_case["title"],
            "court": court,
            "decision_date": decision_date,
            "decision_year": decision_year,
            "slug": case["slug"],
            "primary_citation": primary,
            "reporter_citations": reporters,
            "neutral_citation": neutral,
            "bench": bench,
            "status": {"value": "UNKNOWN", "as_of": None},
            "pinpoints": {
                "identity": {"page": identity_block["page"], "quote": identity_quote},
                "decision_date": {"page": date_page, "quote": date_quote},
                "coram": {"page": coram_page, "quote": coram_quote},
            },
        },
        "boxes": legacy_boxes,
    }
    draft_obj, ids = agents.draft(
        draft_case, legacy_answer, cache,
        approved_citations=approved_citations,
    )
    if ids != ["identity", "decision_date", "coram", "citations", "disposition"] + [
        f"{box}.{i}" for box in review.CASE_BOXES for i in range(len(legacy_boxes[box]))
    ]:
        raise ValueError("CHECK_ID_MISMATCH")
    binding = {
        "index_sha256": index["index_sha256"],
        "blocks": len(index["blocks"]),
        "document_chars": index["document_chars"],
        "page_count": index["page_count"],
        "observed": {
            "court": observed_court,
            "decision_date": observed_date,
            "bench": bench,
            "registry_citation": primary,
        },
        "normalized_court": court,
        "decision_date_evidence_ids": date_ids,
        "coram_evidence_ids": coram_ids,
        "identity_evidence_ids": list(meta["identity_evidence_ids"]),
        "citation_evidence_ids": list(meta["citation_evidence_ids"]),
        "citation_proofs": citation_proofs,
        "metadata_record": {
            "canonical_case_id": record["canonical_case_id"],
            "canonical_display_title": record["canonical_display_title"],
            "historical_title_aliases": list(record["historical_title_aliases"]),
            "decision_date": record["decision_date"],
            "decision_year": record["decision_year"],
            "reporter_year": record["reporter_year"],
            "primary_citation": record["primary_citation"],
            "parallel_citations": list(record["parallel_citations"]),
            "neutral_citation": record["neutral_citation"],
            "verification_state": record["verification_state"],
        } if record else None,
        "claims": claims_binding,
        "check_ids": check_ids,
    }
    return draft_obj, check_ids, binding


def _resolve_optional(index, ids, cache, field):
    if ids is None:
        raise ValueError("INVALID_EVIDENCE_IDS")
    if not isinstance(ids, list):
        raise ValueError("INVALID_EVIDENCE_IDS")
    if not ids:
        return []
    return _resolve(index, ids, cache, field)


def validate_audit(answer, check_ids, index, cache, *, binding=None):
    """All newly generated indexed answers must supply a coverage assessment."""
    if not isinstance(answer, dict) or "coverage" not in answer:
        raise ValueError("INCOMPLETE_TOPIC_COVERAGE")
    core = {key: value for key, value in answer.items() if key != "coverage"}
    feedback, stats = _validate_core(core, check_ids, index, cache)
    omitted, nrefs = coverage_review.verify(
        answer, set(check_ids).difference(RESERVED_CHECKS),
        lambda ids, field: _resolve(index, ids, cache, field),
        {x["claim_id"]: x["box"] for x in binding["claims"]} if binding is not None else None)
    if omitted:
        feedback[-1]["topics"] = omitted
    # Preserve historical claim/metadata accounting, including omission IDs.
    stats["coverage"] = {"version": 1, "topics": len(coverage_review.TOPICS),
                         "evidence_references": nrefs, "omitted": [x["topic"] for x in omitted]}
    return feedback, stats


def _validate_core(answer, check_ids, index, cache):
    if not isinstance(answer, dict) or set(answer) != {
        "checks", "material_omission", "high_risk", "omission_evidence_ids"
    }:
        raise ValueError("BAD_AUDIT_SCHEMA")
    if answer["high_risk"] is not False:
        raise ValueError("HIGH_RISK")
    if type(answer["material_omission"]) is not bool:
        raise ValueError("BAD_AUDIT_SCHEMA")
    omission_ids = _resolve_optional(
        index, answer["omission_evidence_ids"], cache, "omission_evidence_ids"
    )
    if answer["material_omission"] and not omission_ids:
        raise ValueError("MATERIAL_OMISSION_EVIDENCE_MISSING")
    if not answer["material_omission"] and answer["omission_evidence_ids"]:
        raise ValueError("BAD_AUDIT_SCHEMA")
    if not isinstance(answer["checks"], list):
        raise ValueError("BAD_AUDIT_SCHEMA")
    seen = set()
    feedback = []
    verdicts = {"SUPPORTED": 0, "CONTRADICTED": 0, "INSUFFICIENT": 0}
    resolved_count = len(omission_ids)
    requested_count = len(answer["omission_evidence_ids"])
    for check in answer["checks"]:
        if not isinstance(check, dict) or set(check) != {
            "id", "verdict", "evidence_ids", "contrary_evidence_ids", "reason"
        }:
            raise ValueError("BAD_AUDIT_SCHEMA")
        check_id = check["id"]
        if not isinstance(check_id, str) or check_id in seen:
            raise ValueError("INCOMPLETE_AUDIT")
        seen.add(check_id)
        supporting = _resolve_optional(index, check["evidence_ids"], cache, f"{check_id}.evidence_ids")
        contrary = _resolve_optional(
            index, check["contrary_evidence_ids"], cache, f"{check_id}.contrary_evidence_ids"
        )
        requested_count += len(check["evidence_ids"]) + len(check["contrary_evidence_ids"])
        resolved_count += len(supporting) + len(contrary)
        if not supporting and not contrary:
            raise ValueError("AUDIT_EVIDENCE_MISSING")
        raw_verdict = check["verdict"]
        verdict = "INSUFFICIENT" if raw_verdict == "INSUFFICIENT_EVIDENCE" else raw_verdict
        if not isinstance(verdict, str) or verdict not in verdicts:
            raise ValueError("UNKNOWN_VERDICT")
        verdicts[verdict] += 1
        if verdict == "SUPPORTED" and not supporting:
            raise ValueError("AUDIT_EVIDENCE_MISSING")
        if verdict == "CONTRADICTED" and not contrary:
            raise ValueError("AUDIT_EVIDENCE_MISSING")
        if verdict == "SUPPORTED" and contrary:
            raise ValueError("UNRESOLVED_CONTRARY_EVIDENCE")
        reason = check["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("BAD_AUDIT_REASON")
        if verdict != "SUPPORTED":
            feedback.append(
                {
                    "claim": check_id,
                    "finding": verdict,
                    "reason": reason[:300],
                    "evidence_ids": list(check["evidence_ids"]),
                    "contrary_evidence_ids": list(check["contrary_evidence_ids"]),
                }
            )
    if seen != set(check_ids):
        raise ValueError("INCOMPLETE_AUDIT")
    if answer["material_omission"]:
        feedback.append({"finding": "MATERIAL_OMISSION", "evidence_ids": list(answer["omission_evidence_ids"])})
    stats = {
        "checks": len(seen),
        "verdicts": verdicts,
        "evidence_requested": requested_count,
        "evidence_resolved": resolved_count,
        "evidence_resolution_rate": (resolved_count / requested_count) if requested_count else 1.0,
    }
    return feedback, stats


def _remaining_budget(agents_tasks) -> int:
    """Remaining budget from the shared quota manager (never a local-only view)."""
    quota = getattr(getattr(agents_tasks, "budget", None), "quota", None)
    if quota is not None:
        return int(quota.remaining()["requests_remaining_today"])
    import sqlite3

    path = agents_tasks.budget.path
    if not path.is_file():
        return agents_tasks.budget.limit
    today = dt.datetime.now(dt.UTC).date().isoformat()
    db = sqlite3.connect(path)
    try:
        used = db.execute("SELECT count(*) FROM calls WHERE day=?", (today,)).fetchone()[0]
    finally:
        db.close()
    return max(0, agents_tasks.budget.limit - used)


def _audit_log(folder, entry):
    path = folder / "evidence-audit.jsonl"
    data = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        host_io.private_fd(fd, path)
        os.write(fd, data)
    finally:
        os.close(fd)


def _audit_history(folder, case_id, entry):
    """Append-only audit history: adverse findings remain after later reviews."""
    path = folder / "audit-history" / f"{case_id}.jsonl"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = dict(entry, case_id=case_id,
                 recorded_utc=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"))
    data = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        host_io.private_fd(fd, path)
        os.write(fd, data)
    finally:
        os.close(fd)


def _audit_draft(draft_obj, check_ids, binding):
    return {
        "metadata": draft_obj["metadata"],
        "claims": [
            {
                "claim_id": entry["claim_id"],
                "box": entry["box"],
                "summary": entry["summary"],
                "evidence_ids": entry["evidence_ids"],
                "page": entry["quote_page"],
                "quote": entry["quote"],
            }
            for entry in binding["claims"]
        ],
        "check_ids": check_ids,
    }


def _claims_by_id(binding):
    return {entry["claim_id"]: entry for entry in binding["claims"]}


def validate_targeted_correction(old_draft, new_draft, old_binding, new_binding, disputes):
    """Deterministically enforce one dispute-scoped corrective edit.

    Unaffected claims, claim IDs, box placement, evidence IDs and metadata
    must remain byte-for-byte equivalent after normalization. Every disputed
    claim must receive a substantive summary or evidence change. Material
    omission repairs may only add claims without altering existing ones.
    """
    old_claims = _claims_by_id(old_binding)
    new_claims = _claims_by_id(new_binding)
    disputes = list(disputes or [])
    disputed = {d.get("claim") for d in disputes if isinstance(d, dict) and d.get("claim")}
    disputed_claims = {claim for claim in disputed if claim in old_claims}
    material_omission = any(
        not isinstance(d, dict) or not d.get("claim")
        or d.get("finding") == "MATERIAL_OMISSION"
        for d in disputes
    )
    metadata_targeted = any(claim in RESERVED_CHECKS for claim in disputed)
    old_meta = old_draft.get("metadata")
    new_meta = new_draft.get("metadata")
    if old_meta != new_meta and not metadata_targeted:
        raise ValueError("UNAUTHORIZED_METADATA_CHANGE")
    old_ids = list(old_claims)
    new_ids = list(new_claims)
    if not material_omission:
        if old_ids != new_ids:
            raise ValueError("UNAUTHORIZED_CLAIM_ID_CHANGE")
    elif not set(old_claims).issubset(set(new_claims)):
        raise ValueError("UNAUTHORIZED_CLAIM_ID_CHANGE")
    substantive = False
    for claim_id, old in old_claims.items():
        new = new_claims.get(claim_id)
        if new is None:
            raise ValueError("UNAUTHORIZED_CLAIM_ID_CHANGE")
        if old.get("box") != new.get("box"):
            raise ValueError("UNAUTHORIZED_BOX_ASSIGNMENT")
        summary_changed = _norm(old["summary"]).casefold() != _norm(new["summary"]).casefold()
        evidence_changed = set(old["evidence_ids"]) != set(new["evidence_ids"])
        if claim_id in disputed_claims:
            if not (summary_changed or evidence_changed):
                raise ValueError("UNCHANGED_DISPUTED_CLAIM")
            substantive = True
        elif (
            _norm(old["summary"]) != _norm(new["summary"])
            or list(old["evidence_ids"]) != list(new["evidence_ids"])
        ):
            raise ValueError("UNAUTHORIZED_UNAFFECTED_CLAIM_CHANGE")
    if metadata_targeted:
        if old_meta == new_meta:
            raise ValueError("UNCHANGED_DISPUTED_DRAFT")
        substantive = True
    if material_omission:
        additions = [claim_id for claim_id in new_claims if claim_id not in old_claims]
        if not additions:
            raise ValueError("TARGETED_CORRECTION_SCOPE_MISMATCH")
        substantive = True
    if not disputed_claims and not metadata_targeted and not material_omission:
        raise ValueError("TARGETED_CORRECTION_SCOPE_MISMATCH")
    if not substantive:
        raise ValueError("UNCHANGED_DISPUTED_DRAFT")
    return True


def indexed_source(job, screen, metadata_record):
    case, spec, cache = job
    index = ei.build_index(case["id"], cache["source_sha256"], cache["text_sha256"], cache["pages"])
    ei.validate_index(index, case["id"], cache["source_sha256"], cache["text_sha256"])
    registry_hint = {
        "id": case["id"], "title": case["title"], "court": case["court"],
        "slug": case["slug"], "citation": case.get("citation"),
        "decision_year": metadata_record["decision_year"] if metadata_record else case.get("decision_year"),
    }
    index_meta = dict(spec.get("index_metadata") or {})
    if metadata_record and metadata_record.get("decision_date"):
        index_meta["decision_date"] = metadata_record["decision_date"]
        index_meta["decision_year"] = metadata_record["decision_year"]
    index_hint = {
        key: index_meta.get(key)
        for key in ("decision_date", "decision_year", "case_title", "court", "citation")
        if index_meta.get(key) is not None
    }
    view = ei.model_view(index, screen, registry_hint, index_hint)
    if screen is not None:
        # A redaction that straddles block boundaries must never pass through.
        rebuilt = [{"page": page["page"], "text": "".join(b["text"] for b in page["blocks"])}
                   for page in view["pages"]]
        if rebuilt != screen.screened_packet["pages"]:
            raise privacy.ScreenBlocked(["SCREENED_VIEW_MISMATCH"])
        for field in ("registry_hint", "index_hint"):
            view[field] = screen.scrub(view[field])
    return index, view


def writer_input(view, attempt, feedback, *, policy=None):
    data = {"source": view, "attempt": attempt, "feedback": feedback}
    if policy is not None:
        data["citation_policy"] = policy
    return data


def reference_errors(answer, policy):
    """Return only locations. Never invent replacements or echo invalid references."""
    boxes = answer.get("boxes") if isinstance(answer, dict) else None
    if not isinstance(boxes, dict):
        return []
    allowed = set(policy["allowed_evidence_ids"])
    errors = []
    for box in review.CASE_BOXES:
        rows = boxes.get(box)
        if not isinstance(rows, list):
            continue
        for i, row in enumerate(rows):
            ids = row.get("evidence_ids") if isinstance(row, dict) else None
            if not isinstance(ids, list) or not ids:
                errors.append(f"{box}[{i}].evidence_ids")
                continue
            errors.extend(f"{box}[{i}].evidence_ids[{j}]" for j, eid in enumerate(ids)
                          if not isinstance(eid, str) or eid not in allowed)
    return errors


def require_writer_references(answer, policy):
    if reference_errors(answer, policy):
        raise ValueError("INELIGIBLE_NARRATIVE_REFERENCE")


def auditor_input(view, draft, check_ids, attempt):
    return {"source": view, "draft": draft, "check_ids": check_ids, "attempt": attempt,
            "coverage_topics": list(coverage_review.TOPICS), "coverage_version": 1}


def size_plan(view, document_chars, *, policy=None):
    """Exact writer sizes and labelled planning scenarios. No credentials or I/O."""
    from .gemini import Gemini
    requests = {}
    for model in model_router.WRITER_CHAIN:
        req = agents.task_request("writer", model, writer_input(view, 1, [], policy=policy), Gemini)
        requests[model] = {
            "request_bytes": agents.request_bytes(req),
            "body_bytes": agents.request_bytes(Gemini.provider_payload(model, "writer", req)),
        }
    writer = max(v["request_bytes"] for v in requests.values())
    count = max(8, round(document_chars / 4571))
    plan = {"writer_measured": requests, "limit_bytes": agents.MAX_INPUT,
            "writer_headroom": agents.MAX_INPUT - writer}
    # Include both copies of check_ids used by _audit_draft and auditor_input.
    # Allowances cover draft metadata and repair feedback. Neither estimate
    # is an upper bound, so Tasks.ask sizes each actual request independently.
    for label, n, audit_bytes, repair_bytes in (
        ("baseline", count, 900, 300), ("stress", count * 2, 1600, 900)
    ):
        ids = list(RESERVED_CHECKS) + ["CLAIM_%04d" % j for j in range(n)]
        draft = {"metadata": {}, "claims": [], "check_ids": ids}
        data = auditor_input(view, draft, ids, 1)
        audit = max(agents.request_bytes(agents.task_request("auditor", m, data, Gemini))
                    for m in model_router.AUDITOR_CHAIN) + 1800 + n * audit_bytes
        feedback = {"previous_draft": {}, "disputes": [], "checks": ""}
        data = writer_input(view, 2, feedback, policy=policy)
        repair = max(agents.request_bytes(agents.task_request("writer", m, data, Gemini))
                     for m in model_router.WRITER_CHAIN) + 2600 + n * repair_bytes
        plan[label] = {"assumed_claims": n, "audit_estimate": audit,
                       "repair_estimate": repair,
                       "estimated_headroom": agents.MAX_INPUT - max(audit, repair)}
    return plan


def enforce_size_plan(plan):
    if plan["writer_headroom"] < 0:
        raise ValueError("CONTEXT_TOO_LONG")
    if plan["baseline"]["estimated_headroom"] < 0:
        raise ValueError("PROJECTED_CONTEXT_TOO_LONG")


def process_indexed(job, agents_tasks, screen, folder, case_id, router=None, progress=None):
    router = router or model_router.ModelRouter(folder)
    if not isinstance(job, (tuple, list)) or len(job) != 3:
        raise ValueError("EVIDENCE_IDENTITY_MISMATCH:JOB")
    case, spec, cache = job
    if (isinstance(case, dict) and case.get("id") == case_id and isinstance(case_id, str)
            and re.fullmatch(r"CASE_[A-Z0-9_]+", case_id)):
        saved_path = folder / "validated-writers" / f"{case_id}.json"
        if saved_path.is_file():
            try:
                stored_identity = json.loads(saved_path.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_CHECKPOINT") from exc
            if not isinstance(stored_identity, dict) or stored_identity.get("case_id") != case_id:
                raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:CHECKPOINT_IDENTITY")
    metadata_record = metadata.preflight_job(job, case_id)

    def notify(state, checkpoint=None):
        if progress is not None:
            progress(state, checkpoint)

    def ask(role, payload, model=None):
        try:
            return agents_tasks.ask(role, payload, model=model)
        except agents.Pending as exc:
            # A previous reservation with no recoverable response is ambiguous.
            # Preserve the logical request key and require reconciliation.
            if str(exc) == "MODEL_CALL_FAILED":
                _audit_log(folder, {"case_id": case_id, "role": role,
                                    "event": "MODEL_CALL_FAILED",
                                    "detail": getattr(agents_tasks, "last_error", "")})
            raise

    def ask_writer(payload, attempt):
        tried = set()
        while True:
            model = router.next_model("writer", tried=tried)
            if model is None:
                raise agents.Pending("NO_ELIGIBLE_WRITER")
            tried.add(model)
            try:
                response = ask("writer", payload, model=model)
                router.record_success(model)
                return response, model
            except agents.Pending as exc:
                detail = getattr(agents_tasks, "last_error", "") or str(exc)
                if str(exc) == "MODEL_CALL_FAILED" and model_router.is_temporary_failure(detail):
                    entry = router.record_failure(model, detail)
                    _audit_log(folder, {
                        "case_id": case_id, "attempt": attempt, "role": "writer",
                        "event": "MODEL_FAILOVER", "model": model,
                        "detail": detail[:120],
                        "consecutive_failures": entry.get("consecutive_failures"),
                        "unavailable_until": entry.get("unavailable_until"),
                    })
                    continue
                raise

    def ask_auditor(payload, attempt, excluded_models=None, preferred_model=None):
        tried = set()
        while True:
            model = router.next_model(
                "auditor", tried=tried, writer_model=None,
                excluded_models=excluded_models,
                preferred_model=(preferred_model if preferred_model not in tried else None),
                case_id=case_id,
            )
            if model is None:
                raise agents.Pending("NO_ELIGIBLE_AUDITOR")
            tried.add(model)
            try:
                response = ask("auditor", payload, model=model)
                router.record_success(model)
                return response, model
            except agents.Pending as exc:
                detail = getattr(agents_tasks, "last_error", "") or str(exc)
                if str(exc) == "MODEL_CALL_FAILED" and model_router.is_temporary_failure(detail):
                    entry = router.record_failure(model, detail)
                    _audit_log(folder, {
                        "case_id": case_id, "attempt": attempt, "role": "auditor",
                        "event": "MODEL_FAILOVER", "model": model,
                        "detail": detail[:120],
                        "consecutive_failures": entry.get("consecutive_failures"),
                        "unavailable_until": entry.get("unavailable_until"),
                    })
                    continue
                if str(exc) in ("MODEL_DAILY_LIMIT", "PROJECT_DAILY_LIMIT",
                                "DAILY_LIMIT", "RATE_LIMIT_RPM",
                                "MODEL_RATE_LIMIT_RPM", "QUOTA_EXHAUSTED"):
                    raise
                raise

    def validated_path():
        return folder / "validated-writers" / f"{case_id}.json"

    def pending_path():
        return folder / "pending-audit-disputes" / f"{case_id}.json"

    def repair_state_path():
        return folder / "repair-state" / f"{case_id}.json"

    def load_repair_state():
        path = repair_state_path()
        if not path.is_file():
            return {"case_id": case_id, "correction_attempts": 0, "terminal": False}
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {"case_id": case_id, "correction_attempts": 0, "terminal": True,
                    "terminal_reason": "CORRUPT_REPAIR_STATE"}
        if not isinstance(saved, dict) or saved.get("case_id") != case_id:
            return {"case_id": case_id, "correction_attempts": 0, "terminal": True,
                    "terminal_reason": "INVALID_REPAIR_STATE"}
        saved.setdefault("correction_attempts", 0)
        saved.setdefault("terminal", False)
        return saved

    def save_repair_state(state):
        state = dict(state)
        state["case_id"] = case_id
        state["updated_utc"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        agents.write_private(repair_state_path(),
                             json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n")

    def writer_contract(provenance):
        client = getattr(agents_tasks, "client", None)
        contract = getattr(client, "contract_digest", None)
        if not callable(contract):
            return None
        authors = provenance.get("repair_models") or provenance.get("generator_models")
        if not isinstance(authors, list) or not authors or not isinstance(authors[-1], str):
            raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_PROVENANCE")
        effective = getattr(client, "request_contract", None)
        if policy is not None and callable(effective):
            return effective(authors[-1], "writer", writer_input(view, 1, [], policy=policy))
        return contract(authors[-1], "writer")

    def checkpoint(raw_answer, provenance):
        obj = {"case_id": case_id, "index_sha256": index["index_sha256"],
               "answer": raw_answer, "provenance": provenance,
               "quote_binding_version": 2}
        digest = writer_contract(provenance)
        if digest is not None:
            obj["writer_contract_sha256"] = digest
        return obj

    def save_validated(raw_answer, provenance):
        agents.write_private(
            validated_path(),
            json.dumps(checkpoint(raw_answer, provenance), ensure_ascii=False) + "\n",
        )

    def load_validated():
        path = validated_path()
        if not path.is_file():
            return None
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_CHECKPOINT") from exc
        if (not isinstance(saved, dict) or saved.get("case_id") != case_id
                or saved.get("index_sha256") != index["index_sha256"]):
            raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:CHECKPOINT_IDENTITY")
        try:
            draft_obj, check_ids, binding = validate_writer(
                case, spec, cache, index, saved["answer"],
                quote_binding_version=saved.get("quote_binding_version", 1),
            )
            provenance = saved.get("provenance") or {}
            if not isinstance(provenance, dict):
                raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_PROVENANCE")
            # Legacy drafts were written under the previous single-writer
            # routing (gemini-3.5-flash-lite); treat that as provenance.
            if not provenance.get("generator_models"):
                provenance["generator_models"] = ["gemini-3.5-flash-lite"]
            provenance.setdefault("repair_models", [])
            if writer_contract(provenance) != saved.get("writer_contract_sha256"):
                raise ValueError("WRITER_CONTRACT_REVIEW_REQUIRED")
            return draft_obj, check_ids, binding, saved["answer"], provenance
        except ValueError as exc:
            raise ValueError(f"REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_CHECKPOINT:{exc}") from exc
        except (OSError, KeyError, TypeError) as exc:
            raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_CHECKPOINT") from exc

    def build_audit_input(draft_obj, check_ids, binding):
        data = _audit_draft(draft_obj, check_ids, binding)
        return screen.scrub(data) if screen is not None else data

    def receipt(draft_obj, binding, audit_answer):
        # The display draft alone omits the claim ID -> block ID mapping.
        return {
            "receipt_version": 1, "source_sha256": cache["source_sha256"],
            "text_sha256": cache["text_sha256"], "draft_sha256": review.digest(draft_obj),
            "audit_sha256": review.digest(audit_answer), "binding_sha256": review.digest(binding),
            "writer_checkpoint_sha256": review.digest(json.loads(validated_path().read_text(encoding="utf-8"))),
        }

    def accepted(draft_obj, audit_answer, check_ids, binding, auditor_model, attempt_number,
                 stats, provenance):
        writer_model = (
            (provenance.get("repair_models") or provenance.get("generator_models")
             or [agents_tasks.models["writer"]])[-1]
        )
        draft_file = folder / "private-drafts" / (review.digest(draft_obj) + ".json")
        if draft_file.exists():
            if review.read_json(draft_file) != draft_obj:
                raise ValueError("PRIVATE_DRAFT_DIGEST_CONFLICT")
        else:
            agents.dump(draft_file, draft_obj)
        _audit_log(folder, {
            **receipt(draft_obj, binding, audit_answer),
            "case_id": case_id, "attempt": attempt_number, "role": "completed", "event": "ACCEPTED",
            "auditor_model": auditor_model, "writer_model": writer_model,
            "writer_provenance": provenance,
            "index_sha256": index["index_sha256"], "blocks": len(index["blocks"]),
            "document_chars": index["document_chars"], "page_count": index["page_count"],
            "observed": binding["observed"], "normalized_court": binding["normalized_court"],
            "decision_date_evidence_ids": binding["decision_date_evidence_ids"],
            "coram_evidence_ids": binding["coram_evidence_ids"],
            "identity_evidence_ids": binding["identity_evidence_ids"],
            "citation_evidence_ids": binding["citation_evidence_ids"],
            "citation_proofs": binding.get("citation_proofs"),
            "claims": [
                {
                    "claim_id": c["claim_id"], "box": c["box"], "summary": c["summary"],
                    "evidence_ids": c["evidence_ids"],
                    "resolved_evidence_ids": c["resolved_evidence_ids"],
                    "quote_page": c["quote_page"], "quote": c["quote"],
                }
                for c in binding["claims"]
            ],
            "audit": stats,
        })
        pending_path().unlink(missing_ok=True)
        metrics = {
            "draft_sha256": review.digest(draft_obj),
            "audit_sha256": review.digest(audit_answer),
            "claims_checked": len(check_ids) - len(RESERVED_CHECKS),
            "attempts": attempt_number,
            "audit": stats,
            "auditor_model": auditor_model,
            "writer_model": writer_model,
            "writer_provenance": provenance,
            "evidence_index": {
                "blocks": len(index["blocks"]),
                "page_count": index["page_count"],
                "document_chars": index["document_chars"],
            },
        }
        return draft_obj, metrics, stats

    if screen is None and callable(getattr(getattr(agents_tasks, "client", None), "contract_digest", None)):
        from .evidence import packet
        screen = privacy.screen_packet(packet(job))
    index, view = indexed_source(job, screen, metadata_record)

    repair_state = load_repair_state()
    if repair_state.get("terminal"):
        raise ValueError(
            "REPAIR_LIMIT_EXHAUSTED_HUMAN_REVIEW:"
            + str(repair_state.get("terminal_reason") or "TERMINAL")
        )
    correction_round = repair_state["correction_attempts"]
    if type(correction_round) is not int or not 0 <= correction_round <= agents.REPAIR_LIMIT:
        raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:BAD_COUNT")
    # Missing markers still get an independent size diagnosis before the hold.
    policy = audit_sources.writer_policy(index) if audit_sources.boundary_info(index)["ok"] else None
    resume = load_validated()
    pending = pending_path()
    if resume is None and (correction_round or repair_state.get("last_dispute")
                           or pending.exists()):
        # A fresh writer request could load the previously rejected response
        # from cache and send it for a second audit without a correction.
        raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:MISSING_DRAFT")
    pending_feedback = None
    previous_answer = None
    preferred_auditor = repair_state.get("last_auditor")
    if resume is not None:
        draft_obj, check_ids, binding, resume_raw, provenance = resume
        previous_answer = resume_raw
        current_sha = review.digest(draft_obj)
        if correction_round:
            # Only resume a fully saved, validated correction. The projected
            # draft alone does not cover all evidence IDs or author identities.
            expected = repair_state.get("corrected_snapshot_sha256")
            if (repair_state.get("current_draft_sha256") != current_sha
                    or not provenance.get("repair_models")
                    or expected != review.digest(checkpoint(resume_raw, provenance))):
                raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INCOMPLETE_OR_CHANGED")
            # A crash just before pending_path().unlink() can leave the old
            # dispute beside a valid correction. Only its re-audit is pending.
        elif provenance.get("repair_models") or repair_state.get("corrected_snapshot_sha256"):
            raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:MISSING_REPAIR_STATE")
        elif pending.exists():
            # Pre-upgrade disputes can have a pending file without repair state.
            try:
                saved = json.loads(pending.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_DISPUTE") from exc
            if (not isinstance(saved, dict) or saved.get("case_id", case_id) != case_id
                    or saved.get("draft_sha256") != current_sha
                    or saved.get("check_ids") != check_ids
                    or not isinstance(saved.get("disputes"), list) or not saved["disputes"]
                    or (repair_state.get("last_dispute")
                        and repair_state["last_dispute"] != saved["disputes"])):
                raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:INVALID_DISPUTE")
            pending_feedback = saved["disputes"]
            preferred_auditor = saved.get("auditor_model") or preferred_auditor
        elif repair_state.get("last_dispute"):
            raise ValueError("REPAIR_CHECKPOINT_REVIEW_REQUIRED:MISSING_DISPUTE")
    else:
        # Only a fresh start is subject to projections. An existing checkpoint
        # resumes with its real payload and the exact per-request guard.
        enforce_size_plan(size_plan(view, index["document_chars"], policy=policy))
        audit_sources.require_boundary(index)
        provenance = {"generator_models": [], "repair_models": []}
        feedback = []
        for attempt in range(agents.REPAIR_LIMIT + 1):
            if _remaining_budget(agents_tasks) < 2:
                raise agents.Pending("BUDGET_RESERVED_FOR_AUDITOR")
            notify("WRITING", {"stage": "writer", "attempt": attempt + 1})
            received, writer_model = ask_writer(
                writer_input(view, attempt + 1, feedback, policy=policy), attempt + 1
            )
            provenance["generator_models"].append(writer_model)
            raw = screen.restore(received) if screen is not None else received
            try:
                notify("VALIDATING", {"stage": "writer_validation", "attempt": attempt + 1})
                require_writer_references(raw, policy)
                draft_obj, check_ids, binding = validate_writer(case, spec, cache, index, raw)
                audit_sources.require_body_quotes(index, binding)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
                _audit_log(folder, {
                    "case_id": case_id, "attempt": attempt + 1, "role": "writer", "event": "REJECTED",
                    "error": str(error)[:160], "index_sha256": index["index_sha256"],
                    "blocks": len(index["blocks"]), "writer_model": writer_model,
                })
                if attempt == agents.REPAIR_LIMIT:
                    raise
                locations = reference_errors(raw, policy)
                if locations:
                    feedback = {
                        "issue": "INELIGIBLE_NARRATIVE_REFERENCE",
                        "invalid_locations": locations[:48],
                        "total_invalid": len(locations),
                        "checks": "Re-read the source. Rebuild all boxes using only "
                                  "allowed_evidence_ids. Never infer a missing ID or "
                                  "substitute a nearby block without reading it.",
                    }
                    continue
                feedback = {
                    "issue": "WRITER_VALIDATION",
                    "failed_validation": str(error)[:160],
                    "previous_response": received,
                }
                continue
            save_validated(raw, provenance)
            resume_raw = raw
            previous_answer = raw
            break

    # A missing or ambiguous boundary must hold before any audit or repair
    # generation, including when a prior writer checkpoint is resumed.
    audit_sources.require_boundary(index)
    pending_disputes = pending_feedback
    while True:
        if pending_disputes is not None:
            if correction_round >= agents.REPAIR_LIMIT:
                repair_state.update(terminal=True, terminal_reason="REPAIR_LIMIT_EXHAUSTED")
                save_repair_state(repair_state)
                raise ValueError("REPAIR_LIMIT_EXHAUSTED_HUMAN_REVIEW")
            if _remaining_budget(agents_tasks) < 2:
                raise agents.Pending("BUDGET_RESERVED_FOR_AUDITOR")
            old_draft_obj = draft_obj
            old_binding = binding
            old_draft_sha = review.digest(old_draft_obj)
            prior = (
                screen.scrub(previous_answer)
                if screen is not None and previous_answer is not None
                else previous_answer
            )
            feedback = {
                "disputes": pending_disputes,
                "checks": (
                    "Apply one targeted correction only to the disputed claim(s). "
                    "Locate support in the substantive judgment body; headnotes are "
                    "not admissible as sole factual authority. Correct or narrow the "
                    "disputed claim without inventing facts. Preserve every unaffected "
                    "claim, claim_id, box and evidence ID from previous_draft unchanged "
                    "unless required by validation."
                ),
                "previous_draft": prior,
            }
            if screen is not None:
                feedback = screen.scrub(feedback)
            correction_attempt = 2 + correction_round - (1 if correction_round else 0)
            notify("REPAIRING", {"stage": "writer_correction", "attempt": correction_attempt})
            received, correction_model = ask_writer(
                writer_input(view, correction_attempt, feedback, policy=policy),
                correction_attempt,
            )
            # Persist the consumed correction allowance as soon as a real
            # correction generation returns, before validation/crash windows.
            repair_state["correction_attempts"] = correction_round + 1
            repair_state["last_correction_model"] = correction_model
            repair_state["last_auditor"] = preferred_auditor
            repair_state["disputed_draft_sha256"] = old_draft_sha
            save_repair_state(repair_state)
            raw = screen.restore(received) if screen is not None else received
            try:
                notify("VALIDATING", {"stage": "writer_correction_validation",
                                      "attempt": correction_attempt})
                require_writer_references(raw, policy)
                draft_obj, check_ids, binding = validate_writer(case, spec, cache, index, raw)
                audit_sources.require_body_quotes(index, binding)
                validate_targeted_correction(
                    old_draft_obj, draft_obj, old_binding, binding, pending_disputes
                )
            except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
                _audit_log(folder, {
                    "case_id": case_id, "attempt": correction_attempt, "role": "writer",
                    "event": "REJECTED", "error": str(error)[:160],
                    "index_sha256": index["index_sha256"], "blocks": len(index["blocks"]),
                    "writer_model": correction_model,
                })
                repair_state.update(
                    terminal=True,
                    terminal_reason="INVALID_OR_UNAUTHORIZED_CORRECTION:"
                                    + str(error)[:100],
                )
                save_repair_state(repair_state)
                raise
            if correction_model not in provenance["repair_models"]:
                provenance["repair_models"].append(correction_model)
            repair_state["current_draft_sha256"] = review.digest(draft_obj)
            repair_state["corrected_snapshot_sha256"] = review.digest(checkpoint(raw, provenance))
            repair_state["last_dispute"] = pending_disputes
            save_repair_state(repair_state)
            save_validated(raw, provenance)
            pending_path().unlink(missing_ok=True)
            resume_raw = raw
            previous_answer = raw
            correction_round += 1
            pending_disputes = None
        attempt_number = 1 + correction_round
        if _remaining_budget(agents_tasks) < 1:
            raise agents.Pending("BUDGET_RESERVED_FOR_AUDITOR")
        audit_sources.require_body_quotes(index, binding)
        audit_input = build_audit_input(draft_obj, check_ids, binding)
        notify("AUDITING", {"stage": "auditor", "attempt": attempt_number})
        excluded_models = sorted(set(
            provenance.get("generator_models", []) + provenance.get("repair_models", [])
        ))
        received_answer, auditor_model = ask_auditor(
            auditor_input(view, audit_input, check_ids, attempt_number),
            attempt_number,
            excluded_models=excluded_models,
            preferred_model=preferred_auditor,
        )
        audit_answer = screen.restore(received_answer) if screen is not None else received_answer
        try:
            failed, stats = validate_audit(audit_answer, check_ids, index, cache, binding=binding)
            # Keep genuine disputes on their existing path. Historical replay is read-only.
            if not failed:
                audit_sources.guard(index, binding, audit_answer)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            _audit_log(folder, {
                "case_id": case_id, "attempt": attempt_number, "role": "auditor",
                "event": "REJECTED", "error": str(error)[:160],
                "index_sha256": index["index_sha256"], "blocks": len(index["blocks"]),
                "auditor_model": auditor_model,
            })
            raise
        notify("VALIDATING", {"stage": "audit_persistence", "attempt": attempt_number})
        _audit_history(folder, case_id, {
            **receipt(draft_obj, binding, audit_answer),
            "attempt": attempt_number,
            "auditor_model": auditor_model,
            "draft_provenance": provenance,
            "index_sha256": index["index_sha256"],
            "answer": audit_answer,
            "stats": stats,
            "disputes": failed,
            "accepted": not failed,
        })
        if not failed:
            return accepted(draft_obj, audit_answer, check_ids, binding, auditor_model,
                            attempt_number, stats, provenance)
        preferred_auditor = auditor_model
        repair_state.update(
            last_auditor=auditor_model,
            disputed_draft_sha256=review.digest(draft_obj),
            current_draft_sha256=review.digest(draft_obj),
            last_dispute=failed,
        )
        if correction_round >= agents.REPAIR_LIMIT:
            repair_state.update(
                terminal=True,
                terminal_reason="UNRESOLVED_DISPUTE_AFTER_AUTHORISED_CORRECTION",
                correction_attempts=correction_round,
            )
        save_repair_state(repair_state)
        agents.write_private(
            pending_path(),
            json.dumps({"case_id": case_id, "draft_sha256": review.digest(draft_obj),
                        "check_ids": check_ids, "disputes": failed,
                        "auditor_model": auditor_model,
                        "draft_provenance": provenance}, ensure_ascii=False) + "\n",
        )
        _audit_log(folder, {
            "case_id": case_id, "attempt": attempt_number, "role": "auditor", "event": "DISPUTED",
            "auditor_model": auditor_model,
            "feedback": failed, "index_sha256": index["index_sha256"],
        })
        if correction_round >= agents.REPAIR_LIMIT:
            raise ValueError("UNRESOLVED_DISPUTE")
        pending_disputes = failed
