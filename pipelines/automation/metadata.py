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


def _citation_tokens(value: str):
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
    return [token for token in text.split() if token]


def _is_year(token: str) -> bool:
    return bool(re.fullmatch(r"(?:1[89]\d{2}|20\d{2})", token))


def _signatures_from_tokens(tokens):
    """Reporter signature: (reporter, year, volume_or_None, page).

    Handles normal citation ordering variants such as AIR 1989 SC 839 and
    1989 AIR 839, SCC (1969) volume/page reversals, and SCR bracket variants.
    """
    signatures = set()
    for index, token in enumerate(tokens):
        if token not in REPORTER_TOKENS:
            continue
        before = tokens[max(0, index - 4):index]
        after = tokens[index + 1:index + 5]
        year = None
        for candidate in reversed(before):
            if _is_year(candidate):
                year = int(candidate)
                break
        if year is None:
            for candidate in after:
                if _is_year(candidate):
                    year = int(candidate)
                    break
        if year is None:
            continue
        before_nums = [int(x) for x in before if x.isdigit() and not _is_year(x)]
        after_nums = [int(x) for x in after if x.isdigit() and not _is_year(x)]
        if token == "AIR":
            page = after_nums[0] if after_nums else (before_nums[-1] if before_nums else None)
            if page is not None:
                signatures.add(("AIR", year, None, page))
        elif token == "INSC":
            page = after_nums[0] if after_nums else (before_nums[-1] if before_nums else None)
            if page is not None:
                signatures.add(("INSC", year, None, page))
        else:
            if after_nums:
                page = after_nums[-1]
                volume = before_nums[-1] if before_nums else (after_nums[0] if len(after_nums) > 1 else None)
            elif before_nums:
                page = before_nums[-1]
                volume = before_nums[0] if len(before_nums) > 1 else None
            else:
                continue
            signatures.add((token, year, volume, page))
    return signatures


def citation_signature(value: str):
    tokens = _citation_tokens(value)
    signatures = _signatures_from_tokens(tokens)
    if len(signatures) == 1:
        return next(iter(signatures))
    # A bare neutral citation such as 1989INSC43 is one token.
    joined = " ".join(tokens)
    match = re.search(r"(?<![A-Z0-9])(1[89]\d{2}|20\d{2})INSC(\d{1,5})(?![A-Z0-9])", joined)
    if match:
        return ("INSC", int(match.group(1)), None, int(match.group(2)))
    match = re.fullmatch(r"(1[89]\d{2}|20\d{2})\s*INSC\s*(\d{1,5})", joined)
    if match:
        return ("INSC", int(match.group(1)), None, int(match.group(2)))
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
    catalog = {}
    for case_id, plan in plans.items():
        spec = specs.get(case_id) or {}
        idx = spec.get("index_metadata") or {}
        override = corrections_cases.get(case_id) or {}
        reconciled = spec.get("status") == "ACQUIRED_BASELINE_RECONCILED"
        decision_date = override.get("decision_date") or (idx.get("decision_date") if reconciled else None)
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
            evidence.append({
                "source": spec.get("source_url"),
                "index_metadata": idx,
                "source_note": spec.get("source_notes"),
                "note": "Frozen judgment acquisition record; registry decision year treated as unverified discovery clue.",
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


def record_for(case_id: str, catalog=None):
    return (catalog or load_catalog()).get(case_id)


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
    return wanted in _signatures_from_tokens(_citation_tokens(text))


def citation_supported(record, citation: str, *, evidence_text: str = "",
                       citation_evidence_ids=(), ) -> bool:
    """Exact-report verification; registry matches and empty evidence never suffice."""
    if not citation or not citation_evidence_ids:
        return False
    if not isinstance(citation, str) or len(citation.strip()) < 6:
        return False
    if citation_in_text(citation, evidence_text or ""):
        return True
    if not record:
        return False
    if record.get("verification_state") not in VERIFIED_STATES:
        return False
    return citation_signature(citation) in approved_citation_signatures(record)


def validate_citations(record, citations, *, evidence_text: str = "",
                       citation_evidence_ids=()):
    if not citation_evidence_ids:
        raise ValueError("CITATION_EVIDENCE_MISSING")
    if not citations:
        raise ValueError("CITATION_UNSUPPORTED")
    for citation in citations:
        if not citation_supported(record, citation, evidence_text=evidence_text,
                                  citation_evidence_ids=citation_evidence_ids):
            raise ValueError(f"CITATION_UNSUPPORTED:{citation}")
    return True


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


def publication_eligible(record, *, audit_accepted: bool, human_verified: bool,
                         material_omission: bool = False, published_shape: bool = True) -> bool:
    if not audit_accepted or not human_verified or material_omission or not published_shape:
        return False
    if not record or record.get("verification_state") not in VERIFIED_STATES:
        return False
    if record.get("unresolved_conflicts"):
        return False
    return True
