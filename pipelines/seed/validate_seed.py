#!/usr/bin/env python3
"""Full statutory completeness validation for the Phase 5A ICA seed corpus.

Used by pipelines/validate_corpus.py (default gate) and runnable standalone:
    python3 pipelines/seed/validate_seed.py
    python3 pipelines/seed/validate_seed.py --seed-dir /tmp/mutated-seed
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from pipelines.common.ids import assert_canonical_id  # noqa: E402
from pipelines.pilot import common  # noqa: E402
from pipelines.pilot.common import (  # noqa: E402
    SOURCES,
    canonical_json_bytes,
    clean_inline,
    cleaned_pages,
    extract_span,
    load_pages,
    max_values_per_insert,
    normalize_ws,
    sha256_hex,
)

SEED_DIR = ROOT / "pipelines" / "seed"
MANIFEST_DIR = SEED_DIR / "manifests"
DEFAULT_SEED_DIR = ROOT / "build" / "seed"
RELEASE_ID = "REL_SEED_STATUTES_1"
INSTRUMENT_ID = "IN_CEN_1872_09"
CASE_ID = "CASE_1903_PC_MOHORI_BIBEE"
SOURCE_SHA256 = "85a7a066098255c93001d678aeaf483f91d3080918363c03b78d40c3eeb8b386"
MAX_R2_OBJECT_BYTES = 2 * 1024 * 1024
SECTION_NUMS = [str(n) for n in range(2, 76)]
SECTION_NUMS.insert(SECTION_NUMS.index("20"), "19A")
VALID_SECTIONS = set(SECTION_NUMS)
ALLOWED_KINDS = {"SUB_SECTION", "CLAUSE", "PROVISO", "EXCEPTION", "EXPLANATION", "PARAGRAPH"}
REVIEW_STATES = {"UNREVIEWED", "IN_REVIEW", "VERIFIED", "REJECTED", "SUPERSEDED"}
SOURCE_AUTHORITIES = {"AWS_OPEN_DATA", "COURT_PORTAL", "HISTORIC_ARCHIVE"}

EXPECTED_STATIC_MARKERS = {
    "2": [f"({c}) " for c in "abcdefghij"],
    "16": ["(1) A contract is said to be induced", "(2) In particular", "(3) Where a person who is in a position"],
    "17": [
        "(1) the suggestion, as a fact",
        "(2) the active concealment",
        "(3) a promise made without",
        "(4) any other act fitted",
        "(5) any such act or omission",
        "Explanation.—Mere silence",
    ],
    "18": ["(1) the positive assertion", "(2) any breach of duty", "(3) causing, however innocently"],
    "25": [
        "(1) it is expressed in writing",
        "(2) it is a promise to compensate",
        "(3) it is a promise, made in writing",
        "Explanation 1.—Nothing in this section",
        "Explanation 2.—An agreement to which",
        "(a) A promises, for no consideration",
        "(b) A, for natural love and affection",
        "(c) A finds B’s purse",
        "(d) A supports B’s infant son",
        "(e) A owes B Rs. 1,000",
        "(f) A agrees to sell a horse worth Rs. 1,000 for Rs. 10. A’s consent to the agreement was freely given.",
        "(g) A agrees to sell a horse worth Rs. 1,000 for Rs. 10. A denies that his consent",
    ],
    "27": ["Exception 1.—Saving of agreement not to carry on"],
    "28": [
        "(a) by which any party thereto is restricted",
        "(b) which extinguishes the rights",
        "Exception 1.—Saving of contract to refer to arbitration dispute that may arise",
        "Exception 2.—Saving of contract to refer questions that have already arisen",
        "Exception 3.—Saving of a guarantee agreement",
        "Explanation.—(i) In Exception 3",
        "(ii) In Exception 3, the expression “a financial institution”",
    ],
    "56": [
        "Contract to do an act afterwards becoming impossible or unlawful",
        "Compensation for loss through non-performance of act known to be impossible or unlawful",
        "Illustrations",
    ],
    "73": [
        "Such compensation is not to be given for any remote and indirect loss",
        "Compensation for failure to discharge obligation resembling those created by contract",
        "Explanation.—In estimating the loss or damage",
        "Illustrations",
    ],
    "74": [
        "Explanation.—A stipulation for increased interest",
        "Exception.—When any person enters into any bail-bond",
        "Explanation.—A person who enters into a contract with Government",
        "Illustrations",
    ],
}

BANNED_SUBSTRINGS = [
    "ratio decidendi",
    "(non-law student guide)",
    "headnote",
    "headnotes",
    "lorem ipsum",
    "placeholder",
    "todo",
    "tbd",
    "[citation needed]",
]


def walk_strings(obj, path=""):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield f"{path}.{key}" if path else str(key), str(key), False
            yield from walk_strings(value, f"{path}.{key}" if path else str(key))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from walk_strings(value, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj, True


def validate_seed_manifests(manifest_dir: Path = MANIFEST_DIR) -> list[str]:
    errors: list[str] = []
    children_path = manifest_dir / "ica_43_children.json"
    cases_path = manifest_dir / "ica_50_cases.json"
    if not children_path.exists():
        errors.append(f"missing {children_path}")
        return errors
    if not cases_path.exists():
        errors.append(f"missing {cases_path}")
    if errors:
        return errors

    children_manifest = json.loads(children_path.read_text(encoding="utf-8"))
    children = children_manifest.get("children", [])
    if children_manifest.get("count") != 43 or len(children) != 43:
        errors.append(f"ica_43_children.json: expected count 43, got {children_manifest.get('count')} / {len(children)}")
    ids, slugs = [], []
    expected_parents = {f"{INSTRUMENT_ID}:S{n}" for n in ("2", "16", "17", "18", "25", "27", "28", "56", "73", "74")}
    for index, entry in enumerate(children):
        required = ["id", "legal_marker", "kind", "parent_id", "sort_order", "code_label", "title", "slug", "source_span"]
        for key in required:
            if key not in entry:
                errors.append(f"ica_43_children.json[{index}]: missing {key}")
        if not isinstance(entry.get("id"), str):
            errors.append(f"ica_43_children.json[{index}]: id not string")
            continue
        nid = entry["id"]
        ids.append(nid)
        slugs.append(entry.get("slug"))
        try:
            assert_canonical_id("SUB_CLAUSE", nid)
        except ValueError as exc:
            errors.append(f"ica_43_children.json: {exc}")
        if ":S1:" in nid or nid.endswith(":S1"):
            errors.append(f"ica_43_children.json: forbidden S1 child {nid}")
        if entry.get("kind") not in ALLOWED_KINDS:
            errors.append(f"ica_43_children.json: invalid kind for {nid}: {entry.get('kind')}")
        if entry.get("parent_id") not in expected_parents:
            errors.append(f"ica_43_children.json: unexpected parent for {nid}: {entry.get('parent_id')}")
        span = entry.get("source_span", {})
        for key in ("page", "start_anchor", "end_anchor"):
            if key not in span:
                errors.append(f"ica_43_children.json: {nid} source_span missing {key}")
        if span and (not isinstance(span.get("page"), int) or span.get("page") < 10 or span.get("page") > 53):
            errors.append(f"ica_43_children.json: {nid} invalid source page {span.get('page')}")
    if len(set(ids)) != len(ids):
        errors.append("ica_43_children.json: duplicate IDs")
    if len(set(slugs)) != len(slugs):
        errors.append("ica_43_children.json: duplicate slugs")
    if len(children) != 43:
        errors.append(f"ica_43_children.json: expected 43 children, got {len(children)}")

    # Validate child spans actually resolve in the frozen source snapshot.
    try:
        pages, _ = load_pages()
        body = "\n".join(cleaned_pages(pages)[9:])
        for entry in children:
            span = entry.get("source_span", {})
            start_anchor = span.get("start_anchor", "")
            end_anchor = span.get("end_anchor", "")
            start = body.find(start_anchor)
            if start < 0:
                errors.append(f"ica_43_children.json: {entry.get('id')} start_anchor not in frozen snapshot")
                continue
            end = body.find(end_anchor, start + len(start_anchor))
            if end < 0:
                errors.append(f"ica_43_children.json: {entry.get('id')} end_anchor not in frozen snapshot")
            if start >= 0 and end > start:
                span_page = _page_for_offset(pages, start)
                if span_page != span.get("page"):
                    errors.append(
                        f"ica_43_children.json: {entry.get('id')} span page {span.get('page')} != actual {span_page}"
                    )
    except Exception as exc:  # pragma: no cover
        errors.append(f"ica_43_children.json: could not verify spans: {exc}")

    cases_manifest = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = cases_manifest.get("cases", [])
    if cases_manifest.get("count") != 50 or len(cases) != 50:
        errors.append(f"ica_50_cases.json: expected count 50, got {cases_manifest.get('count')} / {len(cases)}")
    case_ids, citations = [], []
    verified_count = 0
    for index, entry in enumerate(cases):
        required = [
            "id", "title", "citation", "decision_year", "court", "source_authority",
            "linked_provisions", "pinpoint_status", "review_state",
        ]
        for key in required:
            if key not in entry:
                errors.append(f"ica_50_cases.json[{index}]: missing {key}")
        cid = entry.get("id", "")
        case_ids.append(cid)
        citations.append(entry.get("citation"))
        try:
            assert_canonical_id("CASE", cid)
        except ValueError as exc:
            errors.append(f"ica_50_cases.json: {exc}")
        if entry.get("source_authority") not in SOURCE_AUTHORITIES:
            errors.append(f"ica_50_cases.json: {cid} invalid source_authority")
        if entry.get("review_state") not in {"VERIFIED", "UNREVIEWED"}:
            errors.append(f"ica_50_cases.json: {cid} invalid review_state")
        if entry.get("review_state") == "VERIFIED":
            verified_count += 1
            if cid != CASE_ID:
                errors.append(f"ica_50_cases.json: only Mohori Bibee may be VERIFIED, found {cid}")
        year = entry.get("decision_year")
        if not isinstance(year, int) or str(year) not in str(entry.get("citation", "")):
            errors.append(f"ica_50_cases.json: {cid} decision_year/citation mismatch")
        if entry.get("slug"):
            years_in_slug = re.findall(r"(?:18|19|20)\d{2}", entry["slug"])
            if years_in_slug and str(year) not in years_in_slug:
                errors.append(f"ica_50_cases.json: {cid} slug year {years_in_slug} != decision_year {year}")
        for provision in entry.get("linked_provisions", []):
            try:
                assert_canonical_id("PROVISION", provision)
            except ValueError as exc:
                errors.append(f"ica_50_cases.json: {cid} bad linked provision {exc}")
            if provision.split(":")[1] not in {f"S{n}" for n in VALID_SECTIONS}:
                errors.append(f"ica_50_cases.json: {cid} linked provision outside seed: {provision}")
        for path, value, is_string in walk_strings(entry):
            if is_string:
                lowered = value.lower()
                for banned in BANNED_SUBSTRINGS:
                    if banned in lowered:
                        errors.append(f"ica_50_cases.json: {cid} banned term {banned!r} at {path}")
    if len(set(case_ids)) != len(case_ids):
        errors.append("ica_50_cases.json: duplicate case IDs")
    if len(set(citations)) != len(citations):
        errors.append("ica_50_cases.json: duplicate citations")
    if verified_count != 1:
        errors.append(f"ica_50_cases.json: expected exactly 1 VERIFIED case, got {verified_count}")
    mohori = next((entry for entry in cases if entry.get("id") == CASE_ID), None)
    if not mohori:
        errors.append("ica_50_cases.json: missing already-verified Mohori Bibee case")
    else:
        if mohori.get("citation") != "(1903) 30 IA 114" or mohori.get("decision_year") != 1903:
            errors.append("ica_50_cases.json: Mohori Bibee citation/year mismatch")
        if mohori.get("review_state") != "VERIFIED":
            errors.append("ica_50_cases.json: Mohori Bibee must be VERIFIED")
    rajlukhy = next((entry for entry in cases if "RAJLUKHY" in entry.get("id", "")), None)
    if rajlukhy and (rajlukhy.get("decision_year") != 1900 or "1881" in json.dumps(rajlukhy)):
        errors.append("ica_50_cases.json: Rajlukhy must be dated 1900 (not 1881)")
    for path, value, is_string in walk_strings(cases_manifest):
        if is_string:
            for banned in ("ratio decidendi", "headnote", "headnotes"):
                if banned in value.lower():
                    errors.append(f"ica_50_cases.json: banned term {banned!r} at {path}")
    return errors


def _page_for_offset(pages: list[str], offset: int) -> int:
    cp = cleaned_pages(pages)
    cursor = 0
    for index, page in enumerate(cp[9:], start=10):
        if offset <= cursor + len(page):
            return index
        cursor += len(page) + 1
    return 53


def _validate_banned(node: dict, errors: list[str]) -> None:
    nid = node.get("node_id", "<unknown>")
    for path, value, is_string in walk_strings(node):
        lowered = value.lower()
        if is_string:
            for banned in BANNED_SUBSTRINGS:
                if banned in lowered:
                    errors.append(f"{nid}: banned content {banned!r} at {path}")
            if node.get("node_type") == "INSTRUMENT" and (
                "statutory essence" in lowered or "key legal takeaways" in lowered
            ):
                errors.append(f"{nid}: prohibited instrument commentary at {path}")
        else:
            key = lowered.replace("_", "")
            if key in {"ratio", "ratiodecidendi"}:
                errors.append(f"{nid}: prohibited ratio key at {path}")
            if node.get("node_type") == "INSTRUMENT" and (
                "takeaway" in key or "statutoryessence" in key
            ):
                errors.append(f"{nid}: prohibited instrument key at {path}")


def validate_seed_corpus(seed_dir: Path = DEFAULT_SEED_DIR) -> list[str]:
    errors: list[str] = []
    corpus_path = seed_dir / "corpus.json"
    if not corpus_path.exists():
        return [f"missing {corpus_path}"]
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    r2_root = seed_dir / "r2"

    errors.extend(validate_seed_manifests(MANIFEST_DIR))

    # Frozen source snapshot integrity.
    metadata = json.loads((SOURCES / "source_metadata.json").read_text(encoding="utf-8"))
    en = metadata["files"][0]
    if en["sha256"] != SOURCE_SHA256:
        errors.append("source metadata PDF SHA-256 mismatch")
    pdf_path = SOURCES / en["file"]
    if not pdf_path.exists() or sha256_hex(pdf_path.read_bytes()) != SOURCE_SHA256:
        errors.append("frozen India Code PDF hash mismatch")
    pages_path = SOURCES / "a1872-9.pages.json"
    if sha256_hex(pages_path.read_bytes()) != metadata["extraction"]["sha256"]:
        errors.append("frozen page text hash mismatch")
    pages, _ = load_pages()
    body = "\n".join(cleaned_pages(pages)[9:])
    case_src = metadata["case_source"]
    if sha256_hex((SOURCES / case_src["file"]).read_bytes()) != case_src["file_sha256"]:
        errors.append("case archive PDF hash mismatch")
    case_text = (SOURCES / case_src["extracted_file"]).read_text(encoding="utf-8")
    if sha256_hex(case_text.encode("utf-8")) != case_src["extracted_sha256"]:
        errors.append("case archive text hash mismatch")

    # Evidence.
    evidence_by_id: dict[str, dict] = {}
    for ev in corpus.get("evidence", []):
        eid = ev.get("evidence_id")
        if eid in evidence_by_id:
            errors.append(f"duplicate evidence_id {eid}")
        evidence_by_id[eid] = ev
        if ev.get("review_state") not in REVIEW_STATES:
            errors.append(f"{eid}: invalid review_state")
        if ev.get("source_authority") not in {"OFFICIAL_GOVERNMENT", "COURT_PORTAL", "AWS_OPEN_DATA", "HISTORIC_ARCHIVE"}:
            errors.append(f"{eid}: invalid source_authority")
        if not str(ev.get("source_url", "")).startswith("https://"):
            errors.append(f"{eid}: source_url must be https")

    # Expected node IDs.
    children_manifest = json.loads((MANIFEST_DIR / "ica_43_children.json").read_text(encoding="utf-8"))
    expected_children = {entry["id"]: entry for entry in children_manifest["children"]}
    expected_provisions = {f"{INSTRUMENT_ID}:S{n}" for n in VALID_SECTIONS}
    expected_divisions = {
        f"{INSTRUMENT_ID}:PRELIM",
        *[f"{INSTRUMENT_ID}:CH{i}" for i in range(1, 7)],
    }
    expected_ids = (
        {INSTRUMENT_ID}
        | expected_divisions
        | expected_provisions
        | set(expected_children)
        | {CASE_ID}
    )
    if len(expected_ids) != 127:
        errors.append(f"internal expected node set is {len(expected_ids)}, not 127")

    # Legal nodes.
    node_types: dict[str, str] = {}
    for node in corpus.get("legal_nodes", []):
        nid, ntype = node.get("id"), node.get("node_type")
        if nid in node_types:
            errors.append(f"duplicate legal node {nid}")
        node_types[nid] = ntype
        if ":S1" == str(nid)[-3:] or ":S1:" in str(nid):
            errors.append(f"standalone Section 1 node forbidden: {nid}")
        try:
            assert_canonical_id(ntype, nid)
        except ValueError as exc:
            errors.append(f"legal_nodes: {exc}")
    if set(node_types) != expected_ids:
        missing = sorted(expected_ids - set(node_types))
        extra = sorted(set(node_types) - expected_ids)
        errors.append(f"legal_nodes set mismatch: missing={missing[:8]} extra={extra[:8]}")

    # Revisions and R2 files.
    revisions: dict[str, dict] = {}
    for rev in corpus.get("revisions", []):
        rid = rev.get("revision_id")
        if rid in revisions:
            errors.append(f"duplicate revision {rid}")
        revisions[rid] = rev
        if rev.get("source_evidence_id") not in evidence_by_id:
            errors.append(f"{rid}: missing evidence")
        if rev.get("editorial_review_state") == "VERIFIED" and (
            not rev.get("editorial_reviewer") or not rev.get("editorial_reviewed_at")
        ):
            errors.append(f"{rid}: VERIFIED revision missing reviewer")
    listed_keys = set(corpus.get("r2_files", {}).keys())
    actual_keys = (
        {str(p.relative_to(r2_root)).replace("\\", "/") for p in r2_root.rglob("*") if p.is_file()}
        if r2_root.exists()
        else set()
    )
    if listed_keys != actual_keys:
        errors.append(f"R2 file index mismatch (missing {len(listed_keys - actual_keys)}, extra {len(actual_keys - listed_keys)})")
    for key, meta in corpus.get("r2_files", {}).items():
        path = r2_root / key
        if not path.exists():
            continue
        data = path.read_bytes()
        if len(data) > MAX_R2_OBJECT_BYTES:
            errors.append(f"{key}: exceeds 2 MB")
        if sha256_hex(data) != meta.get("sha256"):
            errors.append(f"{key}: R2 sha hash mismatch")
        if len(data) != meta.get("bytes"):
            errors.append(f"{key}: R2 byte size mismatch")
    for rid, rev in revisions.items():
        path = r2_root / str(rev.get("r2_key"))
        if not path.exists():
            errors.append(f"{rid}: missing R2 object {rev.get('r2_key')}")
            continue
        data = path.read_bytes()
        if sha256_hex(data) != rev.get("source_hash"):
            errors.append(f"{rid}: source_hash mismatch with R2 bytes")
        try:
            json.loads(data.decode("utf-8"))
        except Exception as exc:
            errors.append(f"{rid}: invalid R2 JSON: {exc}")

    release = corpus.get("releases", {}).get(RELEASE_ID)
    if not release:
        errors.append(f"missing release {RELEASE_ID}")
        return errors
    coverage = release.get("coverage_notice", "")
    if "partial coverage" not in coverage.lower() or "chapter vii" not in coverage.lower() or "repealed" not in coverage.lower():
        errors.append("release coverage_notice must badge partial coverage and Chapter VII repeal")
    nodes_rows = release.get("nodes", [])
    if len(nodes_rows) != 127:
        errors.append(f"release must contain 127 nodes, got {len(nodes_rows)}")
    row_by_id = {row["node_id"]: row for row in nodes_rows}
    if set(row_by_id) != expected_ids:
        errors.append(f"release node IDs mismatch: missing={sorted(expected_ids - set(row_by_id))[:8]} extra={sorted(set(row_by_id) - expected_ids)[:8]}")
    if sum(1 for r in nodes_rows if r["node_type"] == "PROVISION") != 75:
        errors.append("release must contain 75 PROVISION rows")
    if sum(1 for r in nodes_rows if r["node_type"] == "SUB_CLAUSE") != 43:
        errors.append("release must contain 43 SUB_CLAUSE rows")
    if sum(1 for r in nodes_rows if r["node_type"] == "DIVISION") != 7:
        errors.append("release must contain 7 DIVISION rows")
    if sum(1 for r in nodes_rows if r["node_type"] == "INSTRUMENT") != 1:
        errors.append("release must contain 1 INSTRUMENT row")
    if sum(1 for r in nodes_rows if r["node_type"] == "CASE") != 1:
        errors.append("release must contain 1 CASE row")
    if any(":S1" == nid[-3:] or ":S1:" in nid for nid in row_by_id):
        errors.append("standalone :S1 node exists in release")
    for nid, row in row_by_id.items():
        try:
            assert_canonical_id(row["node_type"], nid)
        except ValueError as exc:
            errors.append(f"{nid}: {exc}")
        rev = revisions.get(row["revision_id"])
        if not rev:
            errors.append(f"{nid}: unknown revision {row['revision_id']}")
            continue
        if rev["node_id"] != nid:
            errors.append(f"{nid}: revision node mismatch")
        if rev["r2_key"] != row["r2_key"]:
            errors.append(f"{nid}: r2_key mismatch with revision")
        if row["editorial_review_state"] not in REVIEW_STATES:
            errors.append(f"{nid}: invalid editorial_review_state")
        if row["editorial_review_state"] == "VERIFIED" and (
            not rev.get("editorial_reviewer") or not rev.get("editorial_reviewed_at")
        ):
            errors.append(f"{nid}: VERIFIED editorial state lacks reviewer")

    # Load node payloads.
    nodes_by_id: dict[str, dict] = {}
    for row in nodes_rows:
        path = r2_root / row["r2_key"]
        if not path.exists():
            continue
        node = json.loads(path.read_text(encoding="utf-8"))
        nodes_by_id[row["node_id"]] = node
        _validate_banned(node, errors)
    if len(nodes_by_id) != 127:
        errors.append(f"only {len(nodes_by_id)} node payloads loaded")

    # Structure & per-node completeness against the frozen snapshot.
    parent_by_section = {}
    for num in VALID_SECTIONS:
        value = int(re.sub(r"\D", "", num))
        if num == "2":
            parent_by_section[num] = "PRELIM"
        elif 3 <= value <= 9:
            parent_by_section[num] = "CH1"
        elif 10 <= value <= 30:
            parent_by_section[num] = "CH2"
        elif 31 <= value <= 36:
            parent_by_section[num] = "CH3"
        elif 37 <= value <= 67:
            parent_by_section[num] = "CH4"
        elif 68 <= value <= 72:
            parent_by_section[num] = "CH5"
        elif 73 <= value <= 75:
            parent_by_section[num] = "CH6"
        if num in parent_by_section and row_by_id.get(f"{INSTRUMENT_ID}:S{num}"):
            expected_parent = f"{INSTRUMENT_ID}:{parent_by_section[num]}"
            if row_by_id[f"{INSTRUMENT_ID}:S{num}"]["parent_id"] != expected_parent:
                errors.append(f"S{num}: parent_id must be {expected_parent}")

    root_node = nodes_by_id.get(INSTRUMENT_ID)
    if not root_node:
        errors.append("missing root node payload")
    else:
        if "1. Short title" not in root_node.get("bareAct", ""):
            errors.append("root bareAct must fold Section 1")
        if re.search(r"(^|\n)2\.\s*Interpretation-clause", root_node.get("bareAct", "")):
            errors.append("root bareAct must not contain Section 2")
        if not root_node.get("basicLegislativeHistory"):
            errors.append("root missing basicLegislativeHistory")

    for num in VALID_SECTIONS:
        node = nodes_by_id.get(f"{INSTRUMENT_ID}:S{num}")
        if not node:
            errors.append(f"missing payload for S{num}")
            continue
        text = node.get("bareAct", "")
        for marker in EXPECTED_STATIC_MARKERS.get(num, []):
            if normalize_ws(marker) not in normalize_ws(text):
                errors.append(f"S{num}: expected marker missing from bareAct: {marker[:70]!r}")
        completeness = node.get("completeness")
        if not completeness or completeness.get("kind") != "official_pdf_span":
            errors.append(f"S{num}: missing official_pdf_span completeness")
            continue
        try:
            span = clean_inline(extract_span(pages, completeness["start_anchor"], completeness["end_anchor"]))
        except ValueError as exc:
            errors.append(f"S{num}: anchors not found in frozen snapshot: {exc}")
            continue
        if sha256_hex(normalize_ws(span).encode("utf-8")) != completeness.get("span_sha256"):
            errors.append(f"S{num}: frozen span hash mismatch")
        if normalize_ws(span) != normalize_ws(text):
            errors.append(f"S{num}: bareAct is not verbatim/complete against frozen span")
        if not completeness.get("markers"):
            errors.append(f"S{num}: completeness markers empty")
        for marker in completeness.get("markers", []):
            if normalize_ws(marker) not in normalize_ws(span):
                errors.append(f"S{num}: marker absent from frozen source: {marker[:60]!r}")
            if normalize_ws(marker) not in normalize_ws(text):
                errors.append(f"S{num}: marker absent from bareAct: {marker[:60]!r}")

    # Divisions.
    for div_id in sorted(expected_divisions):
        node = nodes_by_id.get(div_id)
        row = row_by_id.get(div_id)
        if not node or not row:
            errors.append(f"missing division {div_id}")
            continue
        if row["parent_id"] != INSTRUMENT_ID:
            errors.append(f"{div_id}: wrong parent")
        completeness = node.get("completeness") or {}
        if completeness.get("kind") != "official_pdf_span":
            errors.append(f"{div_id}: missing completeness")
            continue
        try:
            span = clean_inline(extract_span(pages, completeness["start_anchor"], completeness["end_anchor"]))
        except ValueError as exc:
            errors.append(f"{div_id}: anchors not found: {exc}")
            continue
        if normalize_ws(span) != normalize_ws(node.get("bareAct", "")):
            errors.append(f"{div_id}: bareAct mismatch against frozen heading")
    ch6 = nodes_by_id.get(f"{INSTRUMENT_ID}:CH6", {})
    ch6_text = json.dumps(ch6, ensure_ascii=False).lower()
    if "chapter vii" not in ch6_text or "repealed" not in ch6_text:
        errors.append("CH6 must explicitly note Chapter VII is repealed")

    # Children.
    for child_id, entry in expected_children.items():
        node = nodes_by_id.get(child_id)
        row = row_by_id.get(child_id)
        if not node or not row:
            errors.append(f"missing child payload/row {child_id}")
            continue
        if row["node_type"] != "SUB_CLAUSE" or node.get("node_type") != "SUB_CLAUSE":
            errors.append(f"{child_id}: wrong node_type")
        if node.get("parent_id") != entry["parent_id"] or row.get("parent_id") != entry["parent_id"]:
            errors.append(f"{child_id}: parent mismatch")
        if node.get("legal_marker") != entry["legal_marker"] or node.get("child_kind") != entry["kind"]:
            errors.append(f"{child_id}: manifest marker/kind mismatch")
        if node.get("code_label") != entry["code_label"] or node.get("title") != entry["title"]:
            errors.append(f"{child_id}: manifest label/title mismatch")
        if row.get("slug") != entry["slug"]:
            errors.append(f"{child_id}: manifest slug mismatch")
        parent_node = nodes_by_id.get(entry["parent_id"])
        if not parent_node:
            errors.append(f"{child_id}: parent payload missing")
        elif normalize_ws(node.get("bareAct", "")) not in normalize_ws(parent_node.get("bareAct", "")):
            errors.append(f"{child_id}: child text is not verbatim inside parent provision")
        completeness = node.get("completeness") or {}
        try:
            span = clean_inline(extract_span(pages, completeness.get("start_anchor", ""), completeness.get("end_anchor", "")))
        except ValueError as exc:
            errors.append(f"{child_id}: anchors not found: {exc}")
            continue
        if normalize_ws(span) != normalize_ws(node.get("bareAct", "")):
            errors.append(f"{child_id}: child bareAct not verbatim from manifest span")
        if completeness.get("span_sha256") != sha256_hex(normalize_ws(span).encode("utf-8")):
            errors.append(f"{child_id}: child span hash mismatch")
        if completeness.get("page_start") != entry["source_span"]["page"]:
            errors.append(f"{child_id}: child page_start mismatch with manifest")
        # prev/next sibling pointers must chain within the parent.
        siblings = sorted(
            [e for e in expected_children.values() if e["parent_id"] == entry["parent_id"]],
            key=lambda e: (e["sort_order"], e["id"]),
        )
        idx = next(i for i, e in enumerate(siblings) if e["id"] == child_id)
        expected_prev = siblings[idx - 1]["id"] if idx > 0 else None
        expected_next = siblings[idx + 1]["id"] if idx + 1 < len(siblings) else None
        prev_id = (node.get("prevSibling") or {}).get("node_id")
        next_id = (node.get("nextSibling") or {}).get("node_id")
        if prev_id != expected_prev:
            errors.append(f"{child_id}: prevSibling {prev_id} != {expected_prev}")
        if next_id != expected_next:
            errors.append(f"{child_id}: nextSibling {next_id} != {expected_next}")

    # Case payload.
    case_node = nodes_by_id.get(CASE_ID)
    if not case_node:
        errors.append("missing Mohori Bibee payload")
    else:
        if case_node.get("citation") != "(1903) 30 IA 114" or case_node.get("decision_year") != 1903:
            errors.append("case: citation/year mismatch")
        if set(case_node.get("dropboxes", {}).keys()) != {
            "factsInSummary", "legalIssuesDiscussed", "judgment", "keyLegalTakeaways", "connectedNodes"
        }:
            errors.append("case: must have the five approved drop boxes")
        if not set(case_node.get("metadataGrid", {}).keys()) >= {
            "citation", "neutralCitation", "court", "year", "bench", "status"
        }:
            errors.append("case: metadata grid incomplete")
        completeness = case_node.get("completeness") or {}
        if completeness.get("kind") != "historic_archive_text":
            errors.append("case: missing historic_archive_text completeness")
        else:
            if completeness.get("file_sha256") != case_src["extracted_sha256"]:
                errors.append("case: archive file hash mismatch")
            if completeness.get("span_sha256") != sha256_hex(normalize_ws(case_text).encode("utf-8")):
                errors.append("case: archive span hash mismatch")
            for marker in completeness.get("markers", []):
                if normalize_ws(marker) not in normalize_ws(case_text):
                    errors.append(f"case: marker missing from archive: {marker}")

    # Edges.
    expected_structural = 0
    edge_keys = set()
    edge_pairs = set()
    for edge in release.get("edges", []):
        key = (edge.get("source_id"), edge.get("target_id"), edge.get("rel_type"))
        if key in edge_keys:
            errors.append(f"duplicate edge {key}")
        edge_keys.add(key)
        edge_pairs.add((edge["source_id"], edge["target_id"], edge["rel_type"]))
        for endpoint in (edge.get("source_id"), edge.get("target_id")):
            if endpoint not in row_by_id:
                errors.append(f"edge endpoint missing: {endpoint}")
        if edge.get("rel_type") not in {
            "ENACTED_BY", "PART_OF", "SUB_CLAUSE", "ISSUED_UNDER", "CROSS_REF", "CITES",
            "INTERPRETS", "FOLLOWS", "DISTINGUISHES", "OVERRULES", "STRUCK_DOWN",
            "REPLACED_BY", "EQUIVALENT_TO", "AMENDED_BY", "REPEALED_BY",
        }:
            errors.append(f"invalid rel_type {edge.get('rel_type')}")
        src_row, tgt_row = row_by_id.get(edge.get("source_id")), row_by_id.get(edge.get("target_id"))
        if src_row and edge.get("source_revision_id") != src_row.get("revision_id"):
            errors.append(f"edge {key}: source revision mismatch")
        if tgt_row and edge.get("target_revision_id") != tgt_row.get("revision_id"):
            errors.append(f"edge {key}: target revision mismatch")
        if edge.get("rel_type") == "PART_OF":
            expected_structural += 1
        if edge.get("review_state") not in REVIEW_STATES:
            errors.append(f"edge {key}: invalid review_state")
        if edge.get("rel_type") in {"INTERPRETS", "FOLLOWS", "DISTINGUISHES", "OVERRULES", "STRUCK_DOWN"} and edge.get("review_state") == "VERIFIED":
            ev = evidence_by_id.get(edge.get("evidence_id"))
            if not ev or ev.get("review_state") != "VERIFIED" or not str(ev.get("page_or_para", "")).strip():
                errors.append(f"edge {key}: VERIFIED treatment lacks verified pinpoint evidence")
    if expected_structural != 82:
        errors.append(f"expected 82 PART_OF edges (7 divisions + 75 provisions), got {expected_structural}")
    if sum(1 for e in release.get("edges", []) if e.get("rel_type") == "SUB_CLAUSE") != 43:
        errors.append("expected 43 SUB_CLAUSE edges")
    for entry in expected_children.values():
        if (entry["id"], entry["parent_id"], "SUB_CLAUSE") not in edge_pairs:
            errors.append(f"missing SUB_CLAUSE edge for {entry['id']}")
    for pair in [
        (f"{INSTRUMENT_ID}:S10", f"{INSTRUMENT_ID}:S11"),
        (f"{INSTRUMENT_ID}:S10", f"{INSTRUMENT_ID}:S14"),
        (f"{INSTRUMENT_ID}:S10", f"{INSTRUMENT_ID}:S23"),
        (f"{INSTRUMENT_ID}:S19", f"{INSTRUMENT_ID}:S15"),
        (f"{INSTRUMENT_ID}:S19", f"{INSTRUMENT_ID}:S17"),
        (f"{INSTRUMENT_ID}:S19", f"{INSTRUMENT_ID}:S18"),
        (f"{INSTRUMENT_ID}:S19A", f"{INSTRUMENT_ID}:S16"),
        (CASE_ID, f"{INSTRUMENT_ID}:S11"),
    ]:
        if (pair[0], pair[1], "CROSS_REF" if pair[0] != CASE_ID else "INTERPRETS") not in edge_pairs:
            errors.append(f"missing required cross-reference/treatment edge {pair}")
    if (CASE_ID, f"{INSTRUMENT_ID}:S11", "INTERPRETS") in edge_pairs:
        case_edge = next(
            e for e in release["edges"]
            if (e["source_id"], e["target_id"], e["rel_type"]) == (CASE_ID, f"{INSTRUMENT_ID}:S11", "INTERPRETS")
        )
        if case_edge.get("review_state") != "VERIFIED" or case_edge.get("evidence_id") != "EV_MOHORI_1903_TREATS_S11":
            errors.append("CASE->S11 treatment edge must be VERIFIED with treatment evidence")

    # Manifest.
    man = release.get("manifest", {})
    manifest_key = man.get("r2_key", "")
    if "manifest.json" in manifest_key or not manifest_key.startswith(f"acts/{INSTRUMENT_ID}/manifests/"):
        errors.append("manifest must use immutable content-addressed R2 key")
    if manifest_key != f"acts/{INSTRUMENT_ID}/manifests/{man.get('manifest_hash')}.json":
        errors.append("manifest R2 key does not match manifest_hash")
    man_path = r2_root / manifest_key
    if not man_path.exists():
        errors.append("manifest R2 object missing")
    else:
        man_bytes = man_path.read_bytes()
        if sha256_hex(man_bytes) != man.get("manifest_hash"):
            errors.append("manifest hash mismatch")
        manifest = json.loads(man_bytes.decode("utf-8"))
        if manifest.get("release_id") != RELEASE_ID:
            errors.append("manifest release_id mismatch")
        counts = manifest.get("counts", {})
        if counts != {
            "instrument": 1, "divisions": 7, "provisions": 75, "sub_clauses": 43,
            "cases": 1, "statutory": 126, "total": 127,
        }:
            errors.append(f"manifest counts mismatch: {counts}")
        if "partial coverage" not in str(manifest.get("coverage_notice", "")).lower():
            errors.append("manifest missing partial coverage notice")
        if not manifest.get("chapter_vii_repealed"):
            errors.append("manifest must note Chapter VII repeal")
        m_nodes = {n["node_id"]: n for n in manifest.get("nodes", [])}
        if set(m_nodes) != expected_ids:
            errors.append("manifest node list mismatch")
        for nid, entry in m_nodes.items():
            row = row_by_id.get(nid)
            if not row:
                continue
            if entry.get("r2_key") != row["r2_key"] or entry.get("revision_id") != row["revision_id"]:
                errors.append(f"manifest entry mismatch for {nid}")
            rev = revisions.get(row["revision_id"])
            if rev and entry.get("source_hash") != rev.get("source_hash"):
                errors.append(f"manifest source hash mismatch for {nid}")
    if len(release.get("search_rows", [])) != 127:
        errors.append("release must have 127 search rows")
    for row in release.get("search_rows", []):
        if row.get("node_id") not in row_by_id:
            errors.append(f"search row for unknown node {row.get('node_id')}")

    # SQL budget and guards.
    sql_path = seed_dir / "sql" / f"{RELEASE_ID}.sql"
    if not sql_path.exists():
        errors.append(f"missing SQL script {sql_path}")
    else:
        sql_text = sql_path.read_text(encoding="utf-8")
        if re.search(r"\bBEGIN\b|\bCOMMIT\b", sql_text, re.I):
            errors.append(f"{RELEASE_ID}.sql: raw BEGIN/COMMIT forbidden")
        maximum = max_values_per_insert(sql_text)
        # Also count INSERT OR IGNORE tuples, which the legacy regex does not match.
        for match in re.finditer(r"INSERT\s+OR\s+IGNORE\s+INTO\s+\w+\s*\([^)]*\)\s*VALUES\s*\((.*?)\);", sql_text, re.S):
            values = match.group(1)
            count = 1
            depth = 0
            in_quote = False
            i = 0
            while i < len(values):
                ch = values[i]
                if ch == "'":
                    if in_quote and i + 1 < len(values) and values[i + 1] == "'":
                        i += 2
                        continue
                    in_quote = not in_quote
                elif not in_quote:
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                    elif ch == "," and depth == 0:
                        count += 1
                i += 1
            maximum = max(maximum, count)
        if maximum >= 90:
            errors.append(f"{RELEASE_ID}.sql: INSERT tuple has {maximum} values (>=90 bound-param budget)")
        if maximum == 0:
            errors.append(f"{RELEASE_ID}.sql: no INSERT statements found")

    return errors


def self_test_seed_idempotency() -> tuple[bool, str]:
    builder = SEED_DIR / "build_ica_statutes.py"
    with tempfile.TemporaryDirectory() as td:
        out1 = Path(td) / "one"
        out2 = Path(td) / "two"
        for out in (out1, out2):
            result = subprocess.run(
                [sys.executable, str(builder), "--out-dir", str(out)],
                capture_output=True, text=True, cwd=ROOT,
            )
            if result.returncode != 0:
                return False, f"seed builder failed: {result.stderr[-1200:]}"
        report1 = json.loads((out1 / "build_report.json").read_text())
        report2 = json.loads((out2 / "build_report.json").read_text())
        if report1["tree_sha256"] != report2["tree_sha256"]:
            return False, "seed tree hashes differ between two builder runs"
        if report1["files"] != report2["files"]:
            return False, "seed file hashes differ between two builder runs"
        return True, f"seed tree sha256={report1['tree_sha256'][:16]} ({len(report1['files'])} files identical)"


def _reseal_seed_corpus(work: Path, corpus: dict, node: dict, old_r2_key: str) -> None:
    """Rewrite a mutated node and re-seal dependent hashes (for negative tests)."""
    r2_key = old_r2_key
    node_bytes = canonical_json_bytes(node)
    digest = sha256_hex(node_bytes)
    # Keep the same path for simplicity but update bytes/hash; the validator also
    # checks source spans and markers independently of content hashes.
    (work / "r2" / r2_key).write_bytes(node_bytes)
    corpus["r2_files"][r2_key] = {"sha256": digest, "bytes": len(node_bytes)}
    release = corpus["releases"][RELEASE_ID]
    row = next(r for r in release["nodes"] if r["node_id"] == node["node_id"])
    revision = next(r for r in corpus["revisions"] if r["revision_id"] == row["revision_id"])
    revision["source_hash"] = digest
    man = release["manifest"]
    man_path = work / "r2" / man["r2_key"]
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    for entry in manifest["nodes"]:
        if entry["node_id"] == node["node_id"]:
            entry["source_hash"] = digest
    man_bytes = canonical_json_bytes(manifest)
    new_man_hash = sha256_hex(man_bytes)
    man_path.write_bytes(man_bytes)
    corpus["r2_files"][man["r2_key"]] = {"sha256": new_man_hash, "bytes": len(man_bytes)}
    man["manifest_hash"] = new_man_hash


def self_test_seed_negative_drops(base_dir: Path | None = None) -> tuple[bool, str]:
    src_dir = base_dir or DEFAULT_SEED_DIR
    if not (src_dir / "corpus.json").exists():
        return False, f"missing seed corpus at {src_dir}"
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        for letter in "abcdefghij":
            work = Path(td) / f"drop_s2_{letter}"
            shutil.copytree(src_dir, work)
            corpus_path = work / "corpus.json"
            corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
            release = corpus["releases"][RELEASE_ID]
            row = next(r for r in release["nodes"] if r["node_id"] == f"{INSTRUMENT_ID}:S2")
            node_path = work / "r2" / row["r2_key"]
            node = json.loads(node_path.read_text(encoding="utf-8"))
            bare = node["bareAct"]
            start = bare.find(f"\n({letter}) ")
            if start < 0:
                start = bare.find(f"({letter}) ")
            if start < 0:
                failures.append(f"could not locate clause ({letter})")
                continue
            nxt = None
            for later in "abcdefghij":
                pos = bare.find(f"\n({later}) ", start + 2)
                if pos > start:
                    nxt = pos
                    break
            if nxt is None:
                nxt = len(bare)
            node["bareAct"] = (bare[:start] + bare[nxt:]).strip()
            _reseal_seed_corpus(work, corpus, node, row["r2_key"])
            corpus_path.write_text(json.dumps(corpus, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            errors = validate_seed_corpus(work)
            if not errors:
                failures.append(f"dropping S2 clause ({letter}) unexpectedly passed")
        # Drop S19A entirely from the release (and its manifest/search rows).
        work = Path(td) / "drop_s19a"
        shutil.copytree(src_dir, work)
        corpus_path = work / "corpus.json"
        corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
        release = corpus["releases"][RELEASE_ID]
        s19a_id = f"{INSTRUMENT_ID}:S19A"
        release["nodes"] = [r for r in release["nodes"] if r["node_id"] != s19a_id]
        release["search_rows"] = [r for r in release["search_rows"] if r["node_id"] != s19a_id]
        release["edges"] = [
            e for e in release["edges"]
            if e["source_id"] != s19a_id and e["target_id"] != s19a_id
        ]
        man = release["manifest"]
        man_path = work / "r2" / man["r2_key"]
        manifest = json.loads(man_path.read_text(encoding="utf-8"))
        manifest["nodes"] = [n for n in manifest["nodes"] if n["node_id"] != s19a_id]
        manifest["edges"] = [
            e for e in manifest["edges"]
            if e["source_id"] != s19a_id and e["target_id"] != s19a_id
        ]
        manifest["counts"]["provisions"] = 74
        manifest["counts"]["statutory"] = 125
        manifest["counts"]["total"] = 126
        man_bytes = canonical_json_bytes(manifest)
        new_man_hash = sha256_hex(man_bytes)
        man_path.write_bytes(man_bytes)
        corpus["r2_files"][man["r2_key"]] = {"sha256": new_man_hash, "bytes": len(man_bytes)}
        man["manifest_hash"] = new_man_hash
        corpus_path.write_text(json.dumps(corpus, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        errors = validate_seed_corpus(work)
        if not errors:
            failures.append("dropping S19A unexpectedly passed")
    if failures:
        return False, "; ".join(failures[:4])
    return True, "all 10 Section 2 clause drops and S19A drop rejected with recomputed hashes"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed-dir", default=str(DEFAULT_SEED_DIR))
    parser.add_argument("--no-self-test", action="store_true")
    args = parser.parse_args()
    errors = validate_seed_corpus(Path(args.seed_dir))
    if errors:
        print(f"SEED VALIDATION FAILED ({len(errors)} errors):")
        for err in errors[:80]:
            print(f"  - {err}")
        return 1
    print("SEED VALIDATION PASSED")
    if not args.no_self_test:
        ok, msg = self_test_seed_idempotency()
        print(f"SEED IDEMPOTENCY TEST {'PASSED' if ok else 'FAILED'}: {msg}")
        if not ok:
            return 1
        ok2, msg2 = self_test_seed_negative_drops(Path(args.seed_dir))
        print(f"SEED NEGATIVE TEST (drop S2 clause / S19A, recomputed hashes) {'PASSED' if ok2 else 'FAILED'}: {msg2}")
        if not ok2:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
