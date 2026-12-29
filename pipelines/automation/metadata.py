#!/usr/bin/env python3
"""Verified case-metadata architecture and fail-closed citation checks.

The seed manifest is a discovery registry, not primary evidence.  This module
keeps the immutable canonical case ID separate from display title, historical
title aliases, decision date/year, reporter year, primary/parallel/neutral
citations, source partition, metadata evidence and verification state.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "pipelines/seed/manifests/ica_50_cases.json"
ADDENDUM = ROOT / "pipelines/cases/sources/phase5b_acquisition_addendum.json"
CORRECTIONS = ROOT / "pipelines/cases/sources/phase5b_primary_source_corrections.json"
REQUIRED_FIELDS = (
    "canonical_case_id", "canonical_display_title", "historical_title_aliases",
    "decision_date", "decision_year", "reporter_year", "primary_citation",
    "parallel_citations", "neutral_citation", "source_partition",
    "metadata_evidence", "verification_state",
)
VERIFIED_STATES = {"VERIFIED_PRIMARY_SOURCE", "SOURCE_INDEX_RECONCILED",
                   "DECISION_YEAR_VERIFIED_FROZEN_DOCUMENT"}


def citation_key(value: str) -> str:
    return re.sub("[^0-9a-z]+", "", unicodedata.normalize("NFKC", str(value or "")).casefold())


REPORTER_TOKENS = ("AIR", "SCR", "SCC", "SCALE", "JT", "INSC")
_YEAR = r"(?:1[89]\d{2}|20\d{2})"
_OTHER_REPORTER = r"(?:AIR|SCR|SCC|SCALE|JT|INSC)"


def _normalised_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).upper()
    for dotted, compact in (
        (r"S\.\s*C\.\s*R\.?", "SCR"),
        (r"S\.\s*C\.\s*C\.?", "SCC"),
        (r"S\.\s*C\.\s*A\.\s*L\.\s*E\.?", "SCALE"),
        (r"I\.\s*N\.\s*S\.\s*C\.?", "INSC"),
        (r"A\.\s*I\.\s*R\.?", "AIR"),
        (r"J\.\s*T\.?", "JT"),
    ):
        text = re.sub(dotted, compact, text)
    text = re.sub(r"[^A-Z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _citation_tokens(value: str):
    return [token for token in _normalised_text(value).split(" ") if token]


_AIR_PATTERNS = (
    re.compile(rf"\bAIR\s+({_YEAR})\s+(?:(?!(?:{_OTHER_REPORTER})\b)([A-Z]{{2,5}})\s+)?(\d{{1,5}})\b"),
    re.compile(rf"\b({_YEAR})\s+AIR\s+(?:(?!(?:{_OTHER_REPORTER})\b)([A-Z]{{2,5}})\s+)?(\d{{1,5}})\b"),
)
_SCR_PATTERNS = (
    # Supplement SCR: [1999] Supp (1) SCR 412 / [1959] Supp (2) SCR 406
    re.compile(rf"\b({_YEAR})\s+SUPP(?:LEMENT)?\s*\(?\s*(\d{{1,2}})?\s*\)?\s+SCR\s+(\d{{1,5}})\b"),
    # Ordinary SCR: [1999] 1 SCR 412 / (1969) 2 SCC 343
    re.compile(rf"\b({_YEAR})\s+(\d{{1,2}})\s+SCR\s+(\d{{1,5}})\b"),
    # Ordinary SCR: 1998 SCR (1) 456
    re.compile(rf"\b({_YEAR})\s+SCR\s*\(?\s*(\d{{1,2}})\s*\)?\s+(\d{{1,5}})\b"),
    # Alternate order: SCR (1) 1998 456
    re.compile(rf"\bSCR\s*\(?\s*(\d{{1,2}})\s*\)?\s+({_YEAR})\s+(\d{{1,5}})\b"),
)
_SCC_PATTERNS = (
    re.compile(rf"\b({_YEAR})\s+(\d{{1,2}})\s+SCC\s+(\d{{1,5}})\b"),
    re.compile(rf"\b({_YEAR})\s+SCC\s*\(?\s*(\d{{1,2}})\s*\)?\s+(\d{{1,5}})\b"),
    re.compile(rf"\bSCC\s*\(?\s*(\d{{1,2}})\s*\)?\s+({_YEAR})\s+(\d{{1,5}})\b"),
)
_JT_PATTERNS = (
    re.compile(rf"\bJT\s+({_YEAR})\s*\(?\s*(\d{{1,2}})\s*\)?\s+(\d{{1,5}})\b"),
    re.compile(rf"\b({_YEAR})\s+JT\s*\(?\s*(\d{{1,2}})\s*\)?\s+(\d{{1,5}})\b"),
)
_SCALE_PATTERNS = (
    re.compile(rf"\b({_YEAR})\s+SCALE\s*\(?\s*(\d{{1,2}})\s*\)?\s+(\d{{1,5}})\b"),
    re.compile(rf"\bSCALE\s+({_YEAR})\s+(\d{{1,2}})\s+(\d{{1,5}})\b"),
)
_INSC_PATTERNS = (
    re.compile(rf"\b({_YEAR})INSC(\d{{1,5}})\b"),
    re.compile(rf"\b({_YEAR})\s+INSC\s+(\d{{1,5}})\b"),
)


def _extract_signatures(value: str):
    """Extract citation signatures without crossing reporter boundaries.

    Signature: (reporter, year, volume, page, court, supplement).
    AIR court codes are retained; an omitted court is a wildcard when matching
    a normalised headline such as "1989 AIR 839". SCR supplement numbers are
    distinct from ordinary SCR volumes.
    """
    text = _normalised_text(value)
    signatures = set()
    for pattern in _AIR_PATTERNS:
        for match in pattern.finditer(text):
            year, court, page = match.groups()
            signatures.add(("AIR", int(year), None, int(page),
                            court.upper() if court else None, None))
    for pattern in _SCR_PATTERNS:
        for match in pattern.finditer(text):
            first, second, third = match.groups()
            if pattern is _SCR_PATTERNS[0]:
                year, supplement, page = int(first), int(second) if second else None, int(third)
                signatures.add(("SCR", year, None, page, None, supplement))
            elif pattern is _SCR_PATTERNS[3]:
                volume, year, page = int(first), int(second), int(third)
                signatures.add(("SCR", year, volume, page, None, None))
            else:
                year, volume, page = int(first), int(second), int(third)
                signatures.add(("SCR", year, volume, page, None, None))
    for patterns, reporter in ((_SCC_PATTERNS, "SCC"), (_JT_PATTERNS, "JT"),
                               (_SCALE_PATTERNS, "SCALE")):
        for index, pattern in enumerate(patterns):
            for match in pattern.finditer(text):
                first, second, third = match.groups()
                if index == 2:
                    volume, year, page = int(first), int(second), int(third)
                elif reporter == "JT" and index == 0:
                    year, volume, page = int(first), int(second), int(third)
                elif reporter == "SCALE" and index == 1:
                    year, volume, page = int(first), int(second), int(third)
                else:
                    year, volume, page = int(first), int(second), int(third)
                signatures.add((reporter, year, volume, page, None, None))
    for pattern in _INSC_PATTERNS:
        for match in pattern.finditer(text):
            year, page = match.groups()
            signatures.add(("INSC", int(year), None, int(page), None, None))
    return signatures


def signature_matches(left, right) -> bool:
    if left is None or right is None:
        return False
    if left[0] != right[0] or left[1] != right[1] or left[2] != right[2]:
        return False
    if left[3] != right[3] or left[5] != right[5]:
        return False
    left_court, right_court = left[4], right[4]
    return left_court is None or right_court is None or left_court == right_court


def citation_signature(value: str):
    signatures = _extract_signatures(value)
    if len(signatures) == 1:
        return next(iter(signatures))
    return None


def _citation_year(value: str):
    match = re.search(r"\b(1[89]\d{2}|20\d{2})\b", str(value or ""))
    return int(match.group(1)) if match else None


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


@lru_cache(maxsize=8)
def _load_catalog_cached(manifest_s: str, addendum_s: str, corrections_s: str):
    manifest = _read_json(Path(manifest_s))
    addendum = _read_json(Path(addendum_s))
    corrections = _read_json(Path(corrections_s)) if Path(corrections_s).is_file() else {"cases": {}}
    plans = {item["id"]: item for item in manifest.get("cases", [])}
    specs = {item.get("case_id"): item for item in addendum.get("cases", [])}
    corrections_cases = corrections.get("cases", {})
    date_notes = {}
    for note in addendum.get("source_metadata_notes") or []:
        if isinstance(note, dict) and note.get("field") == "decision_date":
            date_notes[note.get("case_id")] = note
    catalog = {}
    for case_id, plan in plans.items():
        spec = specs.get(case_id) or {}
        idx = spec.get("index_metadata") or {}
        override = corrections_cases.get(case_id) or {}
        reconciled = spec.get("status") == "ACQUIRED_BASELINE_RECONCILED"
        original_index_date = idx.get("decision_date")
        decision_date = override.get("decision_date") or (original_index_date if reconciled else None)
        decision_year = override.get("decision_year")
        if decision_year is None and reconciled:
            decision_year = idx.get("decision_year")
        if decision_year is None:
            decision_year = plan.get("decision_year")
        if override.get("primary_citation"):
            primary_citation = override["primary_citation"]
        elif reconciled and idx.get("sc_citation"):
            # The frozen AWS/SCR index record supports the printed SCR citation;
            # the registry AIR citation remains an unverified discovery clue.
            primary_citation = idx["sc_citation"]
        else:
            primary_citation = None
        reporter_year = override.get("reporter_year") or _citation_year(primary_citation)
        canonical_title = override.get("canonical_display_title") or plan.get("title")
        aliases = list(override.get("historical_title_aliases") or [])
        if plan.get("title") and plan.get("title") != canonical_title and plan.get("title") not in aliases:
            aliases.append(plan.get("title"))
        parallel = list(override.get("parallel_citations") or [])
        for candidate in (idx.get("sc_citation"), idx.get("neutral_citation")):
            if candidate and candidate not in parallel:
                parallel.append(candidate)
        neutral = override.get("neutral_citation") or idx.get("neutral_citation") or None
        registry_conflicts = list(override.get("registry_conflicts") or [])
        if (reconciled and idx.get("decision_year") is not None
                and plan.get("decision_year") != idx.get("decision_year")
                and not any(c.get("field") == "decision_year" for c in registry_conflicts)):
            registry_conflicts.append({
                "field": "decision_year", "registry": plan.get("decision_year"),
                "verified": idx.get("decision_year"), "resolution": "FROZEN_JUDGMENT_INDEX",
            })
        evidence = list(override.get("metadata_evidence") or [])
        if reconciled:
            frozen_citation = idx.get("sc_citation") or None
            observed = (
                f"Frozen judgment acquisition record; decision date {decision_date}; "
                f"index title {idx.get('index_title') or plan.get('title')}; "
                f"printed citation {frozen_citation or 'not extracted'}; "
                f"index neutral citation {neutral or 'none'}"
            )
            generic_citations = [value for value in (frozen_citation, neutral) if value]
            evidence.append({
                "case_id": case_id,
                "citation": frozen_citation,
                "citations": generic_citations,
                "source": spec.get("source_url"),
                "source_url": spec.get("source_url"),
                "source_sha256": spec.get("document_sha256"),
                "source_location": f"{spec.get('source_url')} (PDF page 1 / acquisition index record)",
                "page": 1,
                "text_sha256": spec.get("text_sha256"),
                "observed": observed,
                "index_metadata": idx,
                "source_note": spec.get("source_notes"),
                "note": "Frozen judgment acquisition record; registry metadata is an unverified discovery clue.",
            })
        state = override.get("verification_state")
        if not state:
            state = ("SOURCE_INDEX_RECONCILED" if reconciled and decision_date
                     else "UNVERIFIED_SOURCE")
        unresolved = []
        if not decision_date or not decision_year:
            unresolved.append("MISSING_DECISION_DATE_OR_YEAR")
        if not primary_citation:
            unresolved.append("PRIMARY_CITATION_REQUIRES_PRIMARY_SOURCE")
        if state == "UNVERIFIED_SOURCE":
            unresolved.append("SOURCE_NOT_RECONCILED")
        resolution = override.get("decision_date_resolution")
        note = date_notes.get(case_id)
        if (note and original_index_date
                and note.get("observed") and note.get("observed") != original_index_date):
            if (decision_date == note.get("observed") and isinstance(resolution, dict)
                    and resolution.get("status") in {"SIGNATURE_PAGE_VERIFIED", "FROZEN_JUDGMENT_VERIFIED"}
                    and resolution.get("original_index_decision_date") == original_index_date):
                registry_conflicts.append({
                    "field": "decision_date", "registry": original_index_date,
                    "verified": decision_date, "resolution": resolution["status"],
                })
            else:
                unresolved.append("REPORTED_DATE_CONFLICT")
        sources = list(spec.get("partitions") or [])
        if spec.get("original_object_key") and spec["original_object_key"] not in sources:
            sources.append(spec["original_object_key"])
        record = {
            "canonical_case_id": case_id,
            "canonical_display_title": canonical_title,
            "historical_title_aliases": aliases,
            "decision_date": decision_date,
            "decision_year": decision_year,
            "reporter_year": reporter_year,
            "primary_citation": primary_citation,
            "parallel_citations": parallel,
            "neutral_citation": neutral,
            "source_partition": sources,
            "metadata_evidence": evidence,
            "verification_state": state,
            "index_decision_date": original_index_date,
            "decision_date_resolution": resolution,
            "registry_title": plan.get("title"),
            "registry_citation": plan.get("citation"),
            "registry_decision_year": plan.get("decision_year"),
            "registry_conflicts": registry_conflicts,
            "unresolved_conflicts": unresolved,
        }
        catalog[case_id] = record
    return catalog


def load_catalog(manifest_path=None, addendum_path=None, corrections_path=None):
    return _load_catalog_cached(
        str(Path(manifest_path or MANIFEST).resolve()),
        str(Path(addendum_path or ADDENDUM).resolve()),
        str(Path(corrections_path or CORRECTIONS).resolve()),
    )


_TEST_FIXTURES = {}


def register_test_fixture(record: dict):
    """Register an explicit synthetic metadata fixture for isolated tests only.

    Production callers never invoke this; unknown IDs still fail closed.
    """
    if not isinstance(record, dict) or not record.get("canonical_case_id"):
        raise ValueError("INVALID_METADATA_FIXTURE")
    required = set(REQUIRED_FIELDS) | {"unresolved_conflicts", "metadata_evidence"}
    if not required.issubset(record):
        raise ValueError("INVALID_METADATA_FIXTURE")
    _TEST_FIXTURES[record["canonical_case_id"]] = record
    return record


def clear_test_fixtures():
    _TEST_FIXTURES.clear()


def record_for(case_id: str, catalog=None):
    if catalog is not None:
        return catalog.get(case_id)
    known = load_catalog().get(case_id)
    if known is not None:
        return known
    return _TEST_FIXTURES.get(case_id)


def registry_inspection(catalog=None):
    catalog = catalog or load_catalog()
    year_conflicts = []
    confirmed = []
    for case_id, record in catalog.items():
        registry_year = record.get("registry_decision_year")
        verified_year = record.get("decision_year")
        if registry_year is not None and verified_year is not None and registry_year != verified_year:
            year_conflicts.append({
                "canonical_case_id": case_id,
                "registry_title": record.get("registry_title"),
                "registry_decision_year": registry_year,
                "verified_decision_year": verified_year,
                "verified_decision_date": record.get("decision_date"),
                "verification_state": record.get("verification_state"),
            })
            if record.get("verification_state") in VERIFIED_STATES:
                confirmed.append(case_id)
    unresolved = [cid for cid, r in catalog.items() if r.get("unresolved_conflicts")]
    return {
        "registry_cases_inspected": len(catalog),
        "reconciled_sc_cases": sum(
            1 for r in catalog.values()
            if any("Frozen judgment acquisition record" in str(e.get("note")) for e in r.get("metadata_evidence", []))
        ),
        "year_conflict_count": len(year_conflicts),
        "year_conflicts": year_conflicts,
        "confirmed_year_corrections": len(confirmed),
        "confirmed_year_correction_ids": confirmed,
        "unresolved_conflict_count": len(unresolved),
        "unresolved_conflict_ids": unresolved,
    }


def approved_citation_keys(record):
    keys = set()
    for value in [record.get("primary_citation"), record.get("neutral_citation"),
                  *(record.get("parallel_citations") or [])]:
        if isinstance(value, str) and value.strip():
            keys.add(citation_key(value))
    return keys


def approved_citation_signatures(record):
    signatures = set()
    for value in [record.get("primary_citation"), record.get("neutral_citation"),
                  *(record.get("parallel_citations") or [])]:
        signature = citation_signature(value)
        if signature:
            signatures.add(signature)
    return signatures


def citation_in_text(citation: str, text: str) -> bool:
    if not isinstance(citation, str) or not citation.strip() or not isinstance(text, str):
        return False
    wanted = citation_signature(citation)
    if not wanted:
        return False
    return any(signature_matches(wanted, candidate)
               for candidate in _extract_signatures(text))


def _validated_metadata_proof(record, citation: str):
    """Return an independent record proof with case, hash, location and citation."""
    if not record or record.get("verification_state") not in VERIFIED_STATES:
        return None
    case_id = record.get("canonical_case_id")
    if not case_id:
        return None
    wanted = citation_signature(citation)
    if not wanted:
        return None
    approved = [signature for signature in approved_citation_signatures(record)
                if signature_matches(wanted, signature)]
    if not approved:
        return None
    for entry in record.get("metadata_evidence") or []:
        if not isinstance(entry, dict) or entry.get("case_id") != case_id:
            continue
        digest = entry.get("source_sha256")
        location = entry.get("source_location")
        if not (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
            continue
        if not (isinstance(location, str) and location.strip()):
            continue
        exact = entry.get("citation")
        exact_match = False
        if isinstance(exact, str):
            exact_signature = citation_signature(exact)
            exact_match = bool(exact_signature and signature_matches(wanted, exact_signature))
        if not exact_match:
            for candidate in entry.get("citations") or []:
                candidate_signature = citation_signature(candidate)
                if candidate_signature and signature_matches(wanted, candidate_signature):
                    exact_match = True
                    break
        if not exact_match:
            observed = entry.get("observed") or ""
            exact_match = isinstance(observed, str) and citation_in_text(citation, observed)
        if exact_match:
            return {
                "method": "validated_record",
                "citation": citation,
                "case_id": case_id,
                "source_sha256": digest,
                "source_location": location,
                "metadata_evidence": entry,
            }
    return None


def citation_proof(record, citation: str, *, evidence_text: str = "",
                   citation_evidence_ids=()):
    """Trace citation to resolved evidence or a validated independent record.

    Returns proof details (method preserved) or None. A nonempty ID and a
    matching catalogue value alone never suffice.
    """
    if not citation or not citation_evidence_ids:
        return None
    if not isinstance(citation, str) or len(citation.strip()) < 6:
        return None
    wanted = citation_signature(citation)
    if not wanted:
        return None
    seen = _extract_signatures(evidence_text or "")
    for candidate in seen:
        if signature_matches(wanted, candidate):
            return {
                "method": "resolved_evidence",
                "citation": citation,
                "evidence_ids": list(citation_evidence_ids),
                "signature": list(candidate),
            }
    # An explicitly contradictory citation for the reviewer's citation (same
    # reporter/year with a different page, supplement, volume or court) blocks
    # use of the record fallback.
    for candidate in seen:
        if (candidate[0] == wanted[0] and candidate[1] == wanted[1]
                and not signature_matches(wanted, candidate)
                and (candidate[2] != wanted[2] or candidate[3] != wanted[3]
                     or candidate[4] != wanted[4] or candidate[5] != wanted[5])):
            return None
    return _validated_metadata_proof(record, citation)


def citation_supported(record, citation: str, *, evidence_text: str = "",
                       citation_evidence_ids=(), ) -> bool:
    """Exact-report verification; registry matches and empty evidence never suffice."""
    return citation_proof(record, citation, evidence_text=evidence_text,
                          citation_evidence_ids=citation_evidence_ids) is not None


def validate_citations(record, citations, *, evidence_text: str = "",
                       citation_evidence_ids=()):
    if not citation_evidence_ids:
        raise ValueError("CITATION_EVIDENCE_MISSING")
    if not citations:
        raise ValueError("CITATION_UNSUPPORTED")
    proofs = []
    for citation in citations:
        proof = citation_proof(record, citation, evidence_text=evidence_text,
                               citation_evidence_ids=citation_evidence_ids)
        if proof is None:
            raise ValueError(f"CITATION_UNSUPPORTED:{citation}")
        proofs.append(proof)
    return proofs


def assert_pre_generation_ready(record, spec=None, case=None):
    """Fail before any generation call when metadata conflicts are unresolved."""
    if not record:
        raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:UNKNOWN_CASE")
    problems = list(record.get("unresolved_conflicts") or [])
    if problems:
        raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:" + ",".join(problems))
    if record.get("verification_state") not in VERIFIED_STATES:
        raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:UNVERIFIED_METADATA")
    spec_meta = (spec or {}).get("index_metadata") or {}
    if spec_meta.get("decision_date") and spec_meta.get("decision_date") != record.get("decision_date"):
        resolution = record.get("decision_date_resolution")
        verified = (
            isinstance(resolution, dict)
            and resolution.get("original_index_decision_date") == spec_meta.get("decision_date")
            and resolution.get("status") in {"SIGNATURE_PAGE_VERIFIED", "FROZEN_JUDGMENT_VERIFIED"}
        )
        if not verified:
            raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:DECISION_DATE")
    if (spec_meta.get("decision_year") is not None
            and spec_meta.get("decision_year") != record.get("decision_year")):
        raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:DECISION_YEAR")
    case = case or {}
    if case.get("citation"):
        metadata_citation = case["citation"]
        same_reporter = (
            citation_key(metadata_citation) == citation_key(record.get("primary_citation"))
            or citation_signature(metadata_citation) in approved_citation_signatures(record)
        )
        # Allow registered pre-verified parallel citations/reporters only; a
        # conflicting registry page/citation is a review blocker.
        if not same_reporter:
            if citation_key(metadata_citation) not in approved_citation_keys(record):
                raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:CITATION")
    if case.get("title") and case["title"] != record.get("canonical_display_title"):
        if case["title"] not in (record.get("historical_title_aliases") or []):
            raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:TITLE")
    if case.get("decision_year") not in (None, record.get("decision_year")):
        raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:DECISION_YEAR")
    return True


def preflight_job(job, case_id=None):
    """One fail-closed readiness check for a live job before any model dispatch."""
    if not isinstance(job, (tuple, list)) or len(job) != 3:
        raise ValueError("EVIDENCE_IDENTITY_MISMATCH:JOB")
    case, spec, cache = job
    if not isinstance(case, dict) or not isinstance(spec, dict) or not isinstance(cache, dict):
        raise ValueError("EVIDENCE_IDENTITY_MISMATCH:JOB")
    requested = case_id or case.get("id")
    if case.get("id") != requested:
        raise ValueError("METADATA_CONFLICT_REVIEW_REQUIRED:JOB_CASE_ID_MISMATCH")
    record = record_for(requested)
    assert_pre_generation_ready(record, spec, case)
    for cache_key, spec_key in (("source_sha256", "document_sha256"),
                                ("text_sha256", "text_sha256")):
        expected = spec.get(spec_key)
        actual = cache.get(cache_key)
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError(f"EVIDENCE_IDENTITY_MISMATCH:MISSING_EXPECTED_{cache_key}")
        if not isinstance(actual, str) or not re.fullmatch(r"[0-9a-f]{64}", actual):
            raise ValueError(f"EVIDENCE_IDENTITY_MISMATCH:{cache_key}")
        if actual != expected:
            raise ValueError(f"EVIDENCE_IDENTITY_MISMATCH:{cache_key}")
    return record


def publication_eligible(record, *, audit_accepted: bool, human_verified: bool,
                         material_omission: bool = False, published_shape: bool = True) -> bool:
    if not audit_accepted or not human_verified or material_omission or not published_shape:
        return False
    if not record or record.get("verification_state") not in VERIFIED_STATES:
        return False
    if record.get("unresolved_conflicts"):
        return False
    return True
