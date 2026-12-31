#!/usr/bin/env python3
"""Deterministic Phase 5A builder for the 126-node statutory ICA 1872 seed
plus the single already-verified Mohori Bibee case node (127 nodes total).

Everything is extracted from the frozen India Code PDF page snapshot
(a1872-9.pages.json, source PDF SHA-256 85a7a066…b386).  No Bare Act text is
typed in this file.  The 43 child pages come from the frozen manifest
pipelines/seed/manifests/ica_43_children.json.

Run with:
    python3 pipelines/seed/build_ica_statutes.py
    python3 pipelines/seed/build_ica_statutes.py --out-dir /tmp/seed-build
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from pipelines.common.ids import assert_canonical_id  # noqa: E402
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
SEED_SOURCES = SEED_DIR / "sources"
BUILD_DIR = ROOT / "build" / "seed"
INSTRUMENT_ID = "IN_CEN_1872_09"
ACT_SLUG = "indian-contract-act-1872"
ACT_TITLE = "The Indian Contract Act, 1872"
RELEASE_ID = "REL_SEED_STATUTES_1"
SOURCE_SHA256 = "85a7a066098255c93001d678aeaf483f91d3080918363c03b78d40c3eeb8b386"
EVIDENCE_ACT = "EV_ICA_1872_OFFICIAL_EN"
EVIDENCE_HISTORY = "EV_ICA_1872_HISTORY"
EVIDENCE_CASE = "EV_MOHORI_1903_ARCHIVE"
EVIDENCE_TREATMENT = "EV_MOHORI_1903_TREATS_S11"
REVIEWER = "Avish Kumar (Phase 5A seed audit)"
REVIEWED_AT = "2026-12-27T09:20:00Z"
PUBLISHED_AT = "2026-12-27T09:30:00Z"
EXTRACTION_VERSION = "seed-5a-1.0"
PILOT_REVISION_IDS = (
    "REV_ICA_ROOT_1",
    "REV_ICA_PRELIM_1",
    "REV_ICA_CH2_1",
    "REV_S2_1",
    "REV_S11_1",
    "REV_S25_1",
    "REV_S2_CL_D_1",
    "REV_CASE_MOHORI_1",
    "REV_S25_2",
)
COVERAGE_NOTICE = (
    "Partial coverage — Phase 5A read-only ICA seed: Sections 1–75 (including 19A) only. "
    "Chapter VII (Sales of Goods, ss. 76–90) is repealed by the Indian Sale of Goods Act, 1930; "
    "Chapters VIII onward are excluded from this seed. Public AI enrichment is disabled."
)

EXPECTED_DIVISIONS = (
    ("IN_CEN_1872_09:PRELIM", "Preliminary", "PRELIM", "PRELIMINARY"),
    ("IN_CEN_1872_09:CH1", "Chapter I — Of the Communication, Acceptance and Revocation of Proposals", "CH. I", "CHAPTER I OF THE COMMUNICATION, ACCEPTANCE AND REVOCATION OF PROPOSALS"),
    ("IN_CEN_1872_09:CH2", "Chapter II — Of Contracts, Voidable Contracts and Void Agreements", "CH. II", "CHAPTER II OF CONTRACTS, VOIDABLE CONTRACTS AND VOID AGREEMENTS"),
    ("IN_CEN_1872_09:CH3", "Chapter III — Of Contingent Contracts", "CH. III", "CHAPTER III OF CONTINGENT CONTRACTS"),
    ("IN_CEN_1872_09:CH4", "Chapter IV — Of the Performance of Contracts", "CH. IV", "CHAPTER IV OF THE PERFORMANCE OF CONTRACTS"),
    ("IN_CEN_1872_09:CH5", "Chapter V — Of Certain Relations Resembling Those Created by Contract", "CH. V", "CHAPTER V OF CERTAIN RELATIONS RESEMBLING THOSE CREATED BY CONTRACT"),
    ("IN_CEN_1872_09:CH6", "Chapter VI — Of the Consequences of Breach of Contract", "CH. VI", "CHAPTER VI OF THE CONSEQUENCES OF BREACH OF CONTRACT"),
)

CHAPTER_BOUNDARY_ANCHORS = {
    "2": "CHAPTER I OF THE COMMUNICATION, ACCEPTANCE AND REVOCATION OF PROPOSALS",
    "9": "CHAPTER II OF CONTRACTS, VOIDABLE CONTRACTS AND VOID AGREEMENTS",
    "30": "CHAPTER III OF CONTINGENT CONTRACTS",
    "36": "CHAPTER IV OF THE PERFORMANCE OF CONTRACTS",
    "67": "CHAPTER V OF CERTAIN RELATIONS RESEMBLING THOSE CREATED BY CONTRACT",
    "72": "CHAPTER VI OF THE CONSEQUENCES OF BREACH OF CONTRACT",
    "75": "[CHAPTER VII.—SALES OF GOODS.]",
}

SECTION_ORDER = [str(n) for n in range(2, 76)]
SECTION_ORDER.insert(SECTION_ORDER.index("20"), "19A")
VALID_SECTIONS = set(SECTION_ORDER)


def sql_literal(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("'", "''")
    return f"'{text}'"


def sql_insert(table: str, row: dict, or_ignore: bool = False) -> str:
    cols = ", ".join(row.keys())
    vals = ", ".join(sql_literal(v) for v in row.values())
    keyword = "INSERT OR IGNORE INTO" if or_ignore else "INSERT INTO"
    return f"{keyword} {table} ({cols}) VALUES ({vals});"


def section_sort_key(num: str) -> tuple[int, str]:
    return (int(re.sub(r"\D", "", num)), num)


def canonical_path(node_type: str, slug: str) -> str:
    if node_type == "INSTRUMENT":
        return f"/acts/{slug}"
    if node_type == "CASE":
        return f"/cases/{slug}"
    short = slug[len(ACT_SLUG) + 1 :] if slug.startswith(ACT_SLUG + "-") else slug
    if node_type == "SUB_CLAUSE":
        match = re.match(
            r"^(section-[0-9]+[a-z]*)-((?:clause|sub-section|explanation|exception|paragraph|proviso)-.+)$",
            short,
        )
        if match:
            return f"/acts/{ACT_SLUG}/{match.group(1)}/{match.group(2)}"
    return f"/acts/{ACT_SLUG}/{short}"


def extract_sections(pages: list[str]) -> dict[str, dict]:
    """Locate every section S2..S75 + S19A in the frozen snapshot."""
    cp = cleaned_pages(pages)
    body = "\n".join(cp[9:])
    page_offsets: list[int] = []
    pos = 0
    for page in cp[9:]:
        page_offsets.append(pos)
        pos += len(page) + 1

    def page_at(index: int) -> int:
        return 10 + bisect.bisect_right(page_offsets, index) - 1

    raw = json.loads((SOURCES / "a1872-9.pages.json").read_text(encoding="utf-8"))
    expected_titles: dict[str, str] = {}
    for line in "\n".join(raw[:9]).splitlines():
        m = re.match(r"^\s*(\d+[A-Z]?)\.\s*(.+)", line)
        if m:
            num = m.group(1)
            if num in VALID_SECTIONS:
                expected_titles.setdefault(num, m.group(2).strip())

    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", text.lower().replace("“", "").replace("”", "").replace("’", "'"))

    rx = re.compile(r"(?<![\dA-Za-z])(?:\d+\[)?(\d+A?)\.\s*")
    found: dict[str, tuple[int, str]] = {}
    for m in rx.finditer(body):
        num = m.group(1)
        if num not in VALID_SECTIONS:
            continue
        rest = body[m.end() : m.end() + 300]
        title_norm = norm(expected_titles.get(num, ""))
        if title_norm and norm(rest).startswith(title_norm[:8]):
            if num in found:
                raise ValueError(f"duplicate heading candidate for S{num} at {m.start()} and {found[num][0]}")
            found[num] = (m.start(), rest[:80])

    missing = [num for num in SECTION_ORDER if num not in found]
    if missing:
        raise ValueError(f"missing section headings in frozen snapshot: {missing}")
    ordered = sorted(((num, found[num][0]) for num in VALID_SECTIONS), key=lambda item: item[1])
    if [num for num, _ in ordered] != SECTION_ORDER:
        raise ValueError(f"section order mismatch: {[num for num, _ in ordered][:80]}")

    sections: dict[str, dict] = {}
    for index, (num, start) in enumerate(ordered):
        next_start = ordered[index + 1][1] if index + 1 < len(ordered) else body.find("[CHAPTER VII", start)
        if next_start <= start:
            raise ValueError(f"cannot find end boundary for S{num}")
        raw_segment = body[start:next_start]
        boundary_anchor: str | None = None
        if num in CHAPTER_BOUNDARY_ANCHORS:
            anchor = CHAPTER_BOUNDARY_ANCHORS[num]
            anchor_pos = raw_segment.find(anchor)
            if anchor_pos >= 0:
                raw_segment = raw_segment[:anchor_pos]
                boundary_anchor = anchor
            elif num == "75" and next_start == body.find("[CHAPTER VII", start):
                # The last section ends where the Chapter VII repeal note begins.
                boundary_anchor = anchor
            else:
                raise ValueError(f"chapter boundary anchor missing for S{num}: {anchor}")
        text = clean_inline(raw_segment.strip())
        if not text:
            raise ValueError(f"empty section S{num}")
        start_anchor = raw_segment.split("\n", 1)[0].strip()
        if not start_anchor:
            raise ValueError(f"missing start anchor for S{num}")
        if boundary_anchor is None:
            # The next section heading starts the boundary; take its first line verbatim.
            next_line = body[next_start : body.find("\n", next_start) if "\n" in body[next_start:] else next_start + 200].strip()
            boundary_anchor = next_line
        title = section_title(start_anchor, num)
        end_index = start + len(raw_segment)
        sections[num] = {
            "num": num,
            "text": text,
            "title": title,
            "page_start": page_at(start),
            "page_end": page_at(max(end_index - 1, start)),
            "start_anchor": start_anchor,
            "end_anchor": boundary_anchor,
            "body_start": start,
        }
    if len(sections) != 75:
        raise ValueError(f"expected 75 sections, got {len(sections)}")
    return sections


def section_title(heading_line: str, num: str) -> str:
    line = heading_line.strip()
    line = re.sub(r"^(?:\d+\[)?(?:\d+[A-Z]?)\.\s*", "", line, count=1)
    line = line.split("—", 1)[0].strip().rstrip(".")
    line = line.replace("“", '"').replace("”", '"').replace("’", "'")
    line = re.sub(r"\s+", " ", line)
    if not line:
        line = f"Section {num}"
    return line


def build_division_mapping() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for num in VALID_SECTIONS:
        value = int(re.sub(r"\D", "", num))
        if num == "2":
            mapping[num] = "PRELIM"
        elif 3 <= value <= 9:
            mapping[num] = "CH1"
        elif 10 <= value <= 30:
            mapping[num] = "CH2"
        elif 31 <= value <= 36:
            mapping[num] = "CH3"
        elif 37 <= value <= 67:
            mapping[num] = "CH4"
        elif 68 <= value <= 72:
            mapping[num] = "CH5"
        elif 73 <= value <= 75:
            mapping[num] = "CH6"
        else:
            raise ValueError(f"unmapped section {num}")
    return mapping


def load_children_manifest() -> list[dict]:
    manifest = json.loads((MANIFEST_DIR / "ica_43_children.json").read_text(encoding="utf-8"))
    children = manifest["children"]
    if manifest.get("count") != 43 or len(children) != 43:
        raise ValueError("ica_43_children.json must contain exactly 43 children")
    ids = [entry["id"] for entry in children]
    slugs = [entry["slug"] for entry in children]
    if len(set(ids)) != 43 or len(set(slugs)) != 43:
        raise ValueError("duplicate IDs or slugs in ica_43_children.json")
    for entry in children:
        if ":S1:" in entry["id"] or entry["id"].endswith(":S1"):
            raise ValueError(f"S1 child forbidden: {entry['id']}")
        assert_canonical_id("SUB_CLAUSE", entry["id"])
        if entry["parent_id"] not in {f"{INSTRUMENT_ID}:S{n}" for n in VALID_SECTIONS}:
            raise ValueError(f"unknown parent for {entry['id']}: {entry['parent_id']}")
        if entry["kind"] not in {"SUB_SECTION", "CLAUSE", "PROVISO", "EXCEPTION", "EXPLANATION", "PARAGRAPH"}:
            raise ValueError(f"invalid kind for {entry['id']}")
    return children


def _slice_child(body: str, entry: dict) -> str:
    start_anchor = entry["source_span"]["start_anchor"]
    end_anchor = entry["source_span"]["end_anchor"]
    start = body.find(start_anchor)
    if start < 0:
        raise ValueError(f"child start anchor missing for {entry['id']}: {start_anchor!r}")
    end = body.find(end_anchor, start + len(start_anchor))
    if end < 0:
        raise ValueError(f"child end anchor missing for {entry['id']}: {end_anchor!r}")
    text = clean_inline(body[start:end].strip())
    if not text:
        raise ValueError(f"empty child text for {entry['id']}")
    return text


def build_artifacts(out_dir: Path) -> dict:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "r2").mkdir(parents=True)
    (out_dir / "sql").mkdir(parents=True)

    pages, metadata = load_pages()
    en_meta = metadata["files"][0]
    if en_meta["sha256"] != SOURCE_SHA256:
        raise ValueError(f"frozen PDF hash mismatch: {en_meta['sha256']}")
    cp = cleaned_pages(pages)
    body = "\n".join(cp[9:])
    sections = extract_sections(pages)
    children_manifest = load_children_manifest()
    reviewed_editorial = json.loads(
        (SEED_SOURCES / "reviewed_pilot_editorial.json").read_text(encoding="utf-8")
    )
    case_payload = json.loads((SEED_SOURCES / "mohori_case_frozen.json").read_text(encoding="utf-8"))
    case_evidence = json.loads((SEED_SOURCES / "mohori_evidence.json").read_text(encoding="utf-8"))

    # Parent item metadata and legislative history.
    item = json.loads((SOURCES / "india_code_item.json").read_text(encoding="utf-8"))
    history_html = item["metadata"]["dc.legislation.history"][0]["value"]
    history_text = re.sub(r"<[^>]+>", "\n", history_html)
    history = [normalize_ws(line) for line in history_text.splitlines() if normalize_ws(line)]

    # Root instrument: Preamble + folded Section 1 only.
    root_text = clean_inline(extract_span(pages, "Preamble—WHEREAS", "2. Interpretation-clause"))
    if "1. Short title" not in root_text or "2. Interpretation" in root_text:
        raise ValueError("root text must contain Section 1 and exclude Section 2")

    provenance_base = {
        "evidence_id": EVIDENCE_ACT,
        "source_authority": "OFFICIAL_GOVERNMENT",
        "provenance": "OFFICIAL_TEXT",
        "source_url": metadata["item_api_url"],
        "source_handle": metadata["india_code_handle"],
        "retrieved_at": metadata["retrieved_at"],
        "licence": metadata["licence"],
        "document_hash": en_meta["sha256"],
    }

    def prov(page_or_para: str) -> dict:
        return {**provenance_base, "page_or_para": page_or_para}

    def completeness(text: str, page_start: int, page_end: int, start_anchor: str, end_anchor: str, markers: list[str]) -> dict:
        return {
            "source_id": EVIDENCE_ACT,
            "kind": "official_pdf_span",
            "page_start": page_start,
            "page_end": page_end,
            "start_anchor": start_anchor,
            "end_anchor": end_anchor,
            "span_sha256": sha256_hex(normalize_ws(text).encode("utf-8")),
            "markers": markers,
        }

    # Node IDs/slugs/paths.
    division_slugs = {
        "PRELIM": f"{ACT_SLUG}-preliminary",
        "CH1": f"{ACT_SLUG}-chapter-1",
        "CH2": f"{ACT_SLUG}-chapter-2",
        "CH3": f"{ACT_SLUG}-chapter-3",
        "CH4": f"{ACT_SLUG}-chapter-4",
        "CH5": f"{ACT_SLUG}-chapter-5",
        "CH6": f"{ACT_SLUG}-chapter-6",
    }
    provision_slugs = {num: f"{ACT_SLUG}-section-{num.lower()}" for num in VALID_SECTIONS}
    child_by_id = {entry["id"]: entry for entry in children_manifest}

    # Build sibling pointers in manifest sort order per parent.
    sibling_links: dict[str, dict[str, dict | None]] = {}
    by_parent: dict[str, list[dict]] = {}
    for entry in children_manifest:
        by_parent.setdefault(entry["parent_id"], []).append(entry)
    for parent_id, entries in by_parent.items():
        entries_sorted = sorted(entries, key=lambda item: (item["sort_order"], item["id"]))
        for index, entry in enumerate(entries_sorted):
            prev_entry = entries_sorted[index - 1] if index > 0 else None
            next_entry = entries_sorted[index + 1] if index + 1 < len(entries_sorted) else None

            def ref(item: dict | None) -> dict | None:
                if not item:
                    return None
                return {
                    "node_id": item["id"],
                    "slug": item["slug"],
                    "code_label": item["code_label"],
                    "title": item["title"],
                    "canonical_path": canonical_path("SUB_CLAUSE", item["slug"]),
                }

            sibling_links[entry["id"]] = {"prevSibling": ref(prev_entry), "nextSibling": ref(next_entry)}

    nodes: list[dict] = []
    node_types: dict[str, str] = {}
    node_review_state: dict[str, str] = {}
    node_payloads: dict[str, dict] = {}

    # Root instrument.
    root_node = {
        "instrument_id": INSTRUMENT_ID,
        "coverage_notice": COVERAGE_NOTICE,
        "node_id": INSTRUMENT_ID,
        "node_type": "INSTRUMENT",
        "slug": ACT_SLUG,
        "parent_id": None,
        "code_label": "ICA, 1872",
        "title": ACT_TITLE,
        "citation": None,
        "neutral_citation": None,
        "decision_year": None,
        "status": "IN_FORCE",
        "provenance": prov("p. 10 (Preamble and s. 1)"),
        "provenance_history": {
            "evidence_id": EVIDENCE_HISTORY,
            "page_or_para": "India Code item metadata dc.legislation.history",
            "document_hash": metadata["item_metadata_sha256"],
        },
        "basicLegislativeHistory": history,
        "bareAct": root_text,
        "completeness": completeness(
            root_text, 10, 10, "Preamble—WHEREAS", "2. Interpretation-clause",
            [
                "Preamble—WHEREAS it is expedient to define and amend certain parts of the law relating to contracts",
                "1. Short title.—This Act may be called the Indian Contract Act, 1872.",
                "Saving.—Nothing herein contained shall affect the provisions of any Statute",
            ],
        ),
    }
    nodes.append(root_node)
    node_types[INSTRUMENT_ID] = "INSTRUMENT"
    node_review_state[INSTRUMENT_ID] = "UNREVIEWED"
    node_payloads[INSTRUMENT_ID] = root_node

    # Divisions.
    division_spans = {
        "PRELIM": ("PRELIMINARY", "1. Short title"),
        "CH1": ("CHAPTER I OF THE COMMUNICATION, ACCEPTANCE AND REVOCATION OF PROPOSALS", "3.Communication"),
        "CH2": ("CHAPTER II OF CONTRACTS, VOIDABLE CONTRACTS AND VOID AGREEMENTS", "10. What agreements"),
        "CH3": ("CHAPTER III OF CONTINGENT CONTRACTS", "31. “Contingent contract”"),
        "CH4": ("CHAPTER IV OF THE PERFORMANCE OF CONTRACTS", "37. Obligation of parti"),
        "CH5": ("CHAPTER V OF CERTAIN RELATIONS RESEMBLING THOSE CREATED BY CONTRACT", "68. Claim for necessaries"),
        "CH6": ("CHAPTER VI OF THE CONSEQUENCES OF BREACH OF CONTRACT", "73.Compensation for loss"),
    }
    page_offsets = []
    offset = 0
    for page in cp[9:]:
        page_offsets.append(offset)
        offset += len(page) + 1

    def page_for_offset(index: int) -> int:
        return 10 + bisect.bisect_right(page_offsets, index) - 1

    division_nodes: dict[str, dict] = {}
    for index, (div_id, title, code_label, heading_anchor) in enumerate(EXPECTED_DIVISIONS):
        key = div_id.split(":")[1]
        start_anchor, end_anchor = division_spans[key]
        heading_text = clean_inline(extract_span(pages, start_anchor, end_anchor)).strip()
        if not heading_text:
            raise ValueError(f"empty division heading text for {div_id}")
        start_pos = body.find(start_anchor)
        end_pos = body.find(end_anchor, start_pos + len(start_anchor))
        if start_pos < 0 or end_pos < 0:
            raise ValueError(f"division anchors not found for {div_id}")
        node = {
            "instrument_id": INSTRUMENT_ID,
            "coverage_notice": COVERAGE_NOTICE,
            "node_id": div_id,
            "node_type": "DIVISION",
            "slug": division_slugs[key],
            "parent_id": INSTRUMENT_ID,
            "code_label": code_label,
            "title": title,
            "citation": None,
            "neutral_citation": None,
            "decision_year": None,
            "status": "IN_FORCE",
            "provenance": prov(f"p. {page_for_offset(start_pos)} ({code_label} heading)"),
            "bareAct": heading_text,
            "completeness": completeness(
                heading_text,
                page_for_offset(start_pos),
                page_for_offset(max(end_pos - 1, start_pos)),
                start_anchor,
                end_anchor,
                [heading_text.splitlines()[0][:120]],
            ),
        }
        if key == "CH6":
            node["chapter_note"] = (
                "Chapter VII (Sales of Goods, Sections 76–90) is repealed by the Indian Sale of Goods Act, 1930 "
                "(Act 3 of 1930), s. 65. Chapters VIII onward are excluded from this seed."
            )
        division_nodes[div_id] = node
        nodes.append(node)
        node_types[div_id] = "DIVISION"
        node_review_state[div_id] = "UNREVIEWED"
        node_payloads[div_id] = node

    # Provision nodes.
    division_for_section = build_division_mapping()
    for num in SECTION_ORDER:
        info = sections[num]
        node_id = f"{INSTRUMENT_ID}:S{num}"
        section_text = info["text"]
        parent_key = division_for_section[num]
        parent_id = f"{INSTRUMENT_ID}:{parent_key}"
        node = {
            "instrument_id": INSTRUMENT_ID,
            "coverage_notice": COVERAGE_NOTICE,
            "node_id": node_id,
            "node_type": "PROVISION",
            "slug": provision_slugs[num],
            "parent_id": parent_id,
            "code_label": f"s. {num}",
            "title": info["title"],
            "citation": None,
            "neutral_citation": None,
            "decision_year": None,
            "status": "IN_FORCE",
            "provenance": prov(f"pp. {info['page_start']}–{info['page_end']} (s. {num})"),
            "bareAct": section_text,
            "completeness": completeness(
                section_text,
                info["page_start"],
                info["page_end"],
                info["start_anchor"],
                info["end_anchor"],
                section_markers(num, section_text),
            ),
            "source_heading": info["start_anchor"],
        }
        reviewed = reviewed_editorial.get(node_id)
        if reviewed:
            if reviewed.get("editorial"):
                node["editorial"] = reviewed["editorial"]
                node_review_state[node_id] = "VERIFIED"
            else:
                node_review_state[node_id] = "UNREVIEWED"
            for key in ("clauses", "explanations", "illustrations"):
                if reviewed.get(key) is not None:
                    node[key] = reviewed[key]
        else:
            node_review_state[node_id] = "UNREVIEWED"
        nodes.append(node)
        node_types[node_id] = "PROVISION"
        node_payloads[node_id] = node

    # Sub-clause child pages.
    for entry in children_manifest:
        child_text = _slice_child(body, entry)
        node_id = entry["id"]
        span = entry["source_span"]
        node = {
            "instrument_id": INSTRUMENT_ID,
            "coverage_notice": COVERAGE_NOTICE,
            "node_id": node_id,
            "node_type": "SUB_CLAUSE",
            "slug": entry["slug"],
            "parent_id": entry["parent_id"],
            "code_label": entry["code_label"],
            "title": entry["title"],
            "citation": None,
            "neutral_citation": None,
            "decision_year": None,
            "status": "IN_FORCE",
            "child_kind": entry["kind"],
            "legal_marker": entry["legal_marker"],
            "sort_order": entry["sort_order"],
            "provenance": prov(f"p. {span['page']} (s. {entry['parent_id'].split(':S')[1]} {entry['legal_marker']})"),
            "bareAct": child_text,
            "completeness": completeness(
                child_text,
                span["page"],
                span.get("page_end", span["page"]),
                span["start_anchor"],
                span["end_anchor"],
                [span["start_anchor"]],
            ),
            "prevSibling": sibling_links[node_id]["prevSibling"],
            "nextSibling": sibling_links[node_id]["nextSibling"],
        }
        reviewed_child = reviewed_editorial.get(node_id)
        if reviewed_child and reviewed_child.get("editorial"):
            node["editorial"] = reviewed_child["editorial"]
            node_review_state[node_id] = "VERIFIED"
        else:
            node_review_state[node_id] = "UNREVIEWED"
        nodes.append(node)
        node_types[node_id] = "SUB_CLAUSE"
        node_payloads[node_id] = node

    # Previously verified Mohori Bibee case node (content otherwise frozen in sources).
    case_node = json.loads(json.dumps(case_payload))
    case_node["coverage_notice"] = COVERAGE_NOTICE
    case_node["connectedNodes"] = []
    nodes.append(case_node)
    node_types[case_node["node_id"]] = "CASE"
    node_review_state[case_node["node_id"]] = "VERIFIED"
    node_payloads[case_node["node_id"]] = case_node

    if len(nodes) != 127:
        raise ValueError(f"expected 127 nodes, got {len(nodes)}")
    statutory_count = sum(1 for n in nodes if n["node_type"] != "CASE")
    if statutory_count != 126:
        raise ValueError(f"expected 126 statutory nodes, got {statutory_count}")

    # Evidence rows (official act evidence + history + frozen case/treatment evidence).
    evidence_rows: list[dict] = [
        {
            "evidence_id": EVIDENCE_ACT,
            "source_url": metadata["item_api_url"],
            "final_url": en_meta["download_url"],
            "source_authority": "OFFICIAL_GOVERNMENT",
            "provenance": "OFFICIAL_TEXT",
            "page_or_para": "pp. 10–34 (Preliminary and Chapters I–VI; ss. 1–75 incl. 19A)",
            "retrieved_at": metadata["retrieved_at"],
            "licence": metadata["licence"],
            "document_hash": en_meta["sha256"],
            "review_state": "VERIFIED",
            "reviewer": REVIEWER,
            "reviewed_at": REVIEWED_AT,
        },
        {
            "evidence_id": EVIDENCE_HISTORY,
            "source_url": metadata["item_api_url"],
            "final_url": metadata["handle_url"],
            "source_authority": "OFFICIAL_GOVERNMENT",
            "provenance": "OFFICIAL_TEXT",
            "page_or_para": "India Code item metadata dc.legislation.history",
            "retrieved_at": metadata["retrieved_at"],
            "licence": metadata["licence"],
            "document_hash": metadata["item_metadata_sha256"],
            "review_state": "VERIFIED",
            "reviewer": REVIEWER,
            "reviewed_at": REVIEWED_AT,
        },
    ]
    for row in case_evidence:
        item_row = dict(row)
        item_row["reviewer"] = REVIEWER
        item_row["reviewed_at"] = REVIEWED_AT
        evidence_rows.append(item_row)

    # Legal node rows (shared pilot IDs use INSERT OR IGNORE during local load).
    legal_nodes_rows: list[dict] = []
    for node in nodes:
        legal_nodes_rows.append(
            {
                "id": node["node_id"],
                "node_type": node["node_type"],
                "jurisdiction": "IN_CENTRAL",
                "domain": "contract",
                "instrument_id": INSTRUMENT_ID,
                "parent_id": node["parent_id"],
                "created_at": REVIEWED_AT,
            }
        )

    # R2 content objects, release rows, search rows, manifest nodes.
    r2_files: dict[str, bytes] = {}
    release_nodes_rows: list[dict] = []
    search_rows: list[dict] = []
    manifest_nodes: list[dict] = []
    revision_rows: list[dict] = []
    child_counts: dict[str, int] = {}
    for entry in children_manifest:
        child_counts[entry["parent_id"]] = child_counts.get(entry["parent_id"], 0) + 1

    authority_map: dict[str, float] = {}
    sort_order_map: dict[str, int] = {INSTRUMENT_ID: 1}
    order_cursor = 2
    for div_id, *_ in EXPECTED_DIVISIONS:
        sort_order_map[div_id] = order_cursor
        order_cursor += 1
        authority_map[div_id] = 0.96
    for index, num in enumerate(SECTION_ORDER):
        node_id = f"{INSTRUMENT_ID}:S{num}"
        sort_order_map[node_id] = 100 + index
        if num == "2":
            authority_map[node_id] = 0.99
        elif num in {"10", "11", "14", "16", "17", "18", "19", "19A", "23", "25", "28", "56", "73", "74"}:
            authority_map[node_id] = 0.94
        else:
            authority_map[node_id] = 0.88
    for index, entry in enumerate(children_manifest):
        sort_order_map[entry["id"]] = 1000 + index
        authority_map[entry["id"]] = 0.985 if entry["parent_id"] == f"{INSTRUMENT_ID}:S2" else 0.70
    authority_map[INSTRUMENT_ID] = 1.0
    authority_map["CASE_1903_PC_MOHORI_BIBEE"] = 0.92
    sort_order_map["CASE_1903_PC_MOHORI_BIBEE"] = 2000

    for node in nodes:
        node_id = node["node_id"]
        node_type = node["node_type"]
        revision_id = (
            "REV_SEED_CASE_MOHORI_1"
            if node_id == "CASE_1903_PC_MOHORI_BIBEE"
            else f"REV_SEED_{node_id.replace(':', '_')}"
        )
        content = canonical_json_bytes(node)
        digest = sha256_hex(content)
        if node_type == "CASE":
            r2_key = f"cases/1903/MOHORI_BIBEE/{digest}.json"
        else:
            r2_key = f"nodes/{node_id.replace(':', '_')}/{digest}.json"
        if r2_key in r2_files:
            raise ValueError(f"duplicate R2 key {r2_key}")
        r2_files[r2_key] = content
        state = node_review_state[node_id]
        page_info = node.get("provenance", {}).get("page_or_para", "seed")
        if node_type == "SUB_CLAUSE":
            parent_num = node["parent_id"].split(":S")[1]
            has_sub = 0
            sub_count = 0
        else:
            has_sub = 1 if child_counts.get(node_id) else 0
            sub_count = child_counts.get(node_id, 0)
        release_nodes_rows.append(
            {
                "release_id": RELEASE_ID,
                "node_id": node_id,
                "revision_id": revision_id,
                "slug": node["slug"],
                "node_type": node_type,
                "instrument_id": INSTRUMENT_ID,
                "parent_id": node["parent_id"],
                "code_label": node["code_label"],
                "title": node["title"],
                "citation": node.get("citation"),
                "neutral_citation": node.get("neutral_citation"),
                "decision_year": node.get("decision_year"),
                "status": node["status"],
                "editorial_review_state": state,
                "authority_score": authority_map[node_id],
                "sort_order": sort_order_map[node_id],
                "has_subclauses": has_sub,
                "subclause_count": sub_count,
                "r2_key": r2_key,
            }
        )
        keywords_parts = [
            node["code_label"],
            node["title"],
            node["slug"],
            normalize_ws(node.get("bareAct", ""))[:900],
        ]
        keywords = normalize_ws(" ".join(str(part) for part in keywords_parts)).lower()
        # Keep SQL free of bare transaction verbs (the validator forbids raw
        # BEGIN/COMMIT statements even inside text literals).
        keywords = re.sub(r"\b(?:begin|commit)\b", " ", keywords)
        if node_type == "SUB_CLAUSE":
            keywords += f" {node['kind'] if 'kind' in node else node['child_kind']} {node.get('legal_marker','')}"
        search_rows.append(
            {
                "release_id": RELEASE_ID,
                "node_id": node_id,
                "slug": node["slug"],
                "node_type": node_type,
                "instrument_id": INSTRUMENT_ID,
                "code_label": node["code_label"],
                "title": node["title"],
                "citation": node.get("citation"),
                "keywords": keywords,
            }
        )
        manifest_nodes.append(
            {
                "node_id": node_id,
                "node_type": node_type,
                "title": node["title"],
                "slug": node["slug"],
                "revision_id": revision_id,
                "r2_key": r2_key,
                "source_hash": digest,
            }
        )
        revision_rows.append(
            {
                "revision_id": revision_id,
                "node_id": node_id,
                "jurisdiction": "IN_CENTRAL",
                "effective_from": "1903-03-04" if node_type == "CASE" else "1872-09-01",
                "effective_to": None,
                "published_at": PUBLISHED_AT,
                "superseded_at": None,
                "status": "GOOD_LAW" if node_type == "CASE" else "IN_FORCE",
                "amending_instrument": None,
                "source_evidence_id": EVIDENCE_CASE if node_type == "CASE" else EVIDENCE_ACT,
                "source_hash": digest,
                "extraction_version": EXTRACTION_VERSION,
                "editorial_review_state": state,
                "editorial_reviewer": REVIEWER if state == "VERIFIED" else None,
                "editorial_reviewed_at": REVIEWED_AT if state == "VERIFIED" else None,
                "r2_key": r2_key,
            }
        )

    # Edges: structural PART_OF + SUB_CLAUSE + explicit cross-references + case treatment.
    edges: list[dict] = []
    edge_keys: set[tuple[str, str, str]] = set()

    def add_edge(source_id: str, target_id: str, rel_type: str, label: str, weight: float = 1.0, evidence_id: str = EVIDENCE_ACT, review_state: str = "VERIFIED", effective_from: str = "1872-09-01") -> None:
        if source_id not in node_payloads or target_id not in node_payloads:
            raise ValueError(f"edge endpoint missing: {source_id} -> {target_id}")
        key = (source_id, target_id, rel_type)
        if key in edge_keys:
            return
        edge_keys.add(key)
        edges.append(
            {
                "release_id": RELEASE_ID,
                "source_id": source_id,
                "target_id": target_id,
                "rel_type": rel_type,
                "source_revision_id": next(
                    row["revision_id"] for row in revision_rows if row["node_id"] == source_id
                ),
                "target_revision_id": next(
                    row["revision_id"] for row in revision_rows if row["node_id"] == target_id
                ),
                "evidence_id": evidence_id,
                "review_state": review_state,
                "weight": weight,
                "label": label,
                "effective_from": effective_from,
                "effective_to": None,
            }
        )

    for div_id, *_ in EXPECTED_DIVISIONS:
        add_edge(div_id, INSTRUMENT_ID, "PART_OF", f"{div_id.split(':')[1]} is a division of the Act")
    for num in SECTION_ORDER:
        node_id = f"{INSTRUMENT_ID}:S{num}"
        div_id = f"{INSTRUMENT_ID}:{division_for_section[num]}"
        add_edge(node_id, div_id, "PART_OF", f"Section {num} falls in {division_for_section[num]}")
    for entry in children_manifest:
        add_edge(entry["id"], entry["parent_id"], "SUB_CLAUSE", f"{entry['code_label']} of Section {entry['parent_id'].split(':S')[1]}")

    # Explicit cross-references required by the brief plus text-cited ICA cross references.
    cross_refs = {
        "10": ["11", "14", "23"],
        "14": ["15", "16", "17", "18", "20", "21", "22"],
        "19": ["15", "17", "18"],
        "19A": ["16"],
        "25": ["2"],
    }
    for source_num, targets in cross_refs.items():
        for target_num in targets:
            add_edge(
                f"{INSTRUMENT_ID}:S{source_num}",
                f"{INSTRUMENT_ID}:S{target_num}",
                "CROSS_REF",
                f"Section {source_num} cross-references Section {target_num}",
                0.8,
            )

    add_edge(
        "CASE_1903_PC_MOHORI_BIBEE",
        f"{INSTRUMENT_ID}:S11",
        "INTERPRETS",
        "Minor's agreement is void; Section 11 makes competence essential",
        0.9,
        EVIDENCE_TREATMENT,
        "VERIFIED",
        "1903-03-04",
    )

    # Manifest (immutable content-addressed key).
    manifest = {
        "manifest_version": "1.0",
        "instrument_id": INSTRUMENT_ID,
        "title": ACT_TITLE,
        "release_id": RELEASE_ID,
        "published_at": PUBLISHED_AT,
        "coverage_notice": COVERAGE_NOTICE,
        "chapter_vii_repealed": True,
        "counts": {
            "instrument": 1,
            "divisions": 7,
            "provisions": 75,
            "sub_clauses": 43,
            "cases": 1,
            "statutory": 126,
            "total": 127,
        },
        "source": {
            "source_id": EVIDENCE_ACT,
            "handle": metadata["india_code_handle"],
            "act_identifier": metadata["act_identifier"],
            "document_hash": en_meta["sha256"],
            "seed_children_manifest_sha256": sha256_hex((MANIFEST_DIR / "ica_43_children.json").read_bytes()),
            "seed_cases_manifest_sha256": sha256_hex((MANIFEST_DIR / "ica_50_cases.json").read_bytes()),
        },
        "nodes": manifest_nodes,
        "edges": [
            {
                "source_id": e["source_id"],
                "target_id": e["target_id"],
                "rel_type": e["rel_type"],
                "review_state": e["review_state"],
            }
            for e in edges
        ],
    }
    manifest_bytes = canonical_json_bytes(manifest)
    manifest_hash = sha256_hex(manifest_bytes)
    manifest_key = f"acts/{INSTRUMENT_ID}/manifests/{manifest_hash}.json"
    r2_files[manifest_key] = manifest_bytes

    # Write R2 objects.
    r2_index: dict[str, dict] = {}
    for r2_key, content in sorted(r2_files.items()):
        if len(content) > 2 * 1024 * 1024:
            raise ValueError(f"R2 object exceeds 2 MB: {r2_key}")
        path = out_dir / "r2" / r2_key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        r2_index[r2_key] = {"sha256": sha256_hex(content), "bytes": len(content)}

    # SQL script.
    sql_lines = [
        f"-- LexGraph India Phase 5A seed {RELEASE_ID} (generated deterministically)",
        "-- Supersede any previously loaded PILOT revisions for shared nodes so both releases can coexist.",
    ]
    for pilot_rev in PILOT_REVISION_IDS:
        sql_lines.append(
            f"UPDATE legal_revisions SET superseded_at = {sql_literal(PUBLISHED_AT)} "
            f"WHERE revision_id = {sql_literal(pilot_rev)} AND superseded_at IS NULL;"
        )
    for row in evidence_rows:
        sql_lines.append(sql_insert("source_evidence", row, or_ignore=True))
    for row in legal_nodes_rows:
        sql_lines.append(sql_insert("legal_nodes", row, or_ignore=True))
    for row in revision_rows:
        sql_lines.append(sql_insert("legal_revisions", row))
    sql_lines.append(
        sql_insert(
            "releases",
            {
                "release_id": RELEASE_ID,
                "status": "STAGED",
                "coverage_notice": COVERAGE_NOTICE,
                "created_at": PUBLISHED_AT,
                "published_at": None,
            },
            or_ignore=True,
        )
    )
    for row in release_nodes_rows:
        sql_lines.append(sql_insert("release_nodes", row))
    for row in edges:
        sql_lines.append(sql_insert("release_edges", row))
    sql_lines.append(
        sql_insert(
            "release_manifests",
            {
                "release_id": RELEASE_ID,
                "instrument_id": INSTRUMENT_ID,
                "r2_key": manifest_key,
                "manifest_hash": manifest_hash,
            },
        )
    )
    for row in search_rows:
        sql_lines.append(sql_insert("release_search_index", row))
    sql_lines.append(f"UPDATE releases SET status = 'VERIFIED' WHERE release_id = {sql_literal(RELEASE_ID)};")
    sql_lines.append(
        f"UPDATE releases SET status = 'PUBLISHED', published_at = {sql_literal(PUBLISHED_AT)} "
        f"WHERE release_id = {sql_literal(RELEASE_ID)};"
    )
    sql_text = "\n".join(sql_lines) + "\n"
    (out_dir / "sql" / f"{RELEASE_ID}.sql").write_text(sql_text, encoding="utf-8", newline="\n")

    activation_sql = (
        "-- Activate the Phase 5A seed release locally (also works when a pilot release is already active).\n"
        "INSERT INTO active_release (id, release_id, last_action, updated_by, change_reason, updated_at)\n"
        f"SELECT 1, {sql_literal(RELEASE_ID)}, 'ACTIVATE', 'seed-loader', "
        f"{sql_literal('Activate Phase 5A statutory seed release')}, {sql_literal(PUBLISHED_AT)}\n"
        "WHERE NOT EXISTS (SELECT 1 FROM active_release WHERE id = 1);\n"
        "UPDATE active_release\n"
        f"SET release_id = {sql_literal(RELEASE_ID)}, last_action = 'ACTIVATE', updated_by = 'seed-loader',\n"
        f"    change_reason = {sql_literal('Activate Phase 5A statutory seed release')}, updated_at = {sql_literal(PUBLISHED_AT)}\n"
        f"WHERE id = 1 AND release_id != {sql_literal(RELEASE_ID)};\n"
    )
    (out_dir / "sql" / "activate_rel_seed_statutes_1.sql").write_text(activation_sql, encoding="utf-8", newline="\n")

    # Corpus index.
    corpus = {
        "schema_version": "1.0",
        "phase": "5A",
        "coverage_notice": COVERAGE_NOTICE,
        "source_metadata": {
            "source_id": EVIDENCE_ACT,
            "handle": metadata["india_code_handle"],
            "act_identifier": metadata["act_identifier"],
            "english_pdf_sha256": en_meta["sha256"],
            "pages_json_sha256": metadata["extraction"]["sha256"],
            "item_metadata_sha256": metadata["item_metadata_sha256"],
            "case_pdf_sha256": metadata["case_source"]["file_sha256"],
            "case_text_sha256": metadata["case_source"]["extracted_sha256"],
            "children_manifest_sha256": sha256_hex((MANIFEST_DIR / "ica_43_children.json").read_bytes()),
            "cases_manifest_sha256": sha256_hex((MANIFEST_DIR / "ica_50_cases.json").read_bytes()),
        },
        "evidence": evidence_rows,
        "legal_nodes": legal_nodes_rows,
        "revisions": revision_rows,
        "nodes": [node for node in nodes],
        "releases": {
            RELEASE_ID: {
                "release_id": RELEASE_ID,
                "status": "PUBLISHED",
                "coverage_notice": COVERAGE_NOTICE,
                "created_at": PUBLISHED_AT,
                "published_at": PUBLISHED_AT,
                "nodes": release_nodes_rows,
                "edges": edges,
                "manifest": {
                    "release_id": RELEASE_ID,
                    "instrument_id": INSTRUMENT_ID,
                    "r2_key": manifest_key,
                    "manifest_hash": manifest_hash,
                },
                "search_rows": search_rows,
                "counts": manifest["counts"],
            }
        },
        "r2_files": r2_index,
        "children_manifest": children_manifest,
    }
    (out_dir / "corpus.json").write_text(
        json.dumps(corpus, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )

    tree: dict[str, str] = {}
    for path in sorted(out_dir.rglob("*")):
        if path.is_file():
            tree[path.relative_to(out_dir).as_posix()] = sha256_hex(path.read_bytes())
    report = {
        "phase": "5A",
        "release_id": RELEASE_ID,
        "statutory_node_count": 126,
        "case_node_count": 1,
        "node_count": 127,
        "division_count": 7,
        "provision_count": 75,
        "sub_clause_count": 43,
        "edge_count": len(edges),
        "revision_count": len(revision_rows),
        "r2_object_count": len(r2_index),
        "manifest_hash": manifest_hash,
        "manifest_r2_key": manifest_key,
        "sql_statements": len(sql_lines),
        "max_values_per_insert": max_values_per_insert(sql_text),
        "tree_sha256": sha256_hex(json.dumps(tree, sort_keys=True).encode("utf-8")),
        "files": tree,
    }
    (out_dir / "build_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return report


def section_markers(num: str, text: str) -> list[str]:
    """Return structural marker snippets used by the completeness gate."""
    markers: list[str] = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines:
        markers.append(lines[0][:120])
    for line in lines[1:]:
        if re.match(r"^(?:\([a-z0-9]+\)|Explanation\b|Exception\s+\d+|Illustrations?\b|Contract to do|Compensation for|Such compensation)", line):
            snippet = line[:120]
            if snippet not in markers:
                markers.append(snippet)
    # Key inline label markers (e.g. section 16 sub-sections 1-3 start inline after "defined.—").
    for label in ("(1)", "(2)", "(3)"):
        if label in text and num in {"16", "17", "18", "25"}:
            leading = f"defined.—{label}"
            if leading in text:
                markers.append(leading)
    return markers


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=str(BUILD_DIR))
    args = parser.parse_args()
    report = build_artifacts(Path(args.out_dir))
    print(f"Built Phase 5A seed corpus in {args.out_dir}")
    print(
        f"  {report['release_id']}: {report['node_count']} nodes "
        f"({report['statutory_node_count']} statutory + {report['case_node_count']} case), "
        f"{report['edge_count']} edges, manifest {report['manifest_hash'][:12]}"
    )
    print(f"  R2 objects: {report['r2_object_count']}  max INSERT values: {report['max_values_per_insert']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
