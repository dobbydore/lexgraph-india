"""Phase 5B statutory source projection and semantic gate, separate from 5A.

Load once, project existing cards before serialization, then validate the exact
cards read from R2 after serialization. The checked-in comparison reference is
a pinned engineering proposal, not human legal approval. Sources and reference
are read-only; the Phase 5A builder and its validation rules remain unchanged.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass
import hashlib
from html import unescape
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
SEED_DIR = ROOT / "pipelines" / "seed"
SOURCES = ROOT / "pipelines" / "pilot" / "sources"
REFERENCE_PATH = SEED_DIR / "reference" / "ica_126_reference.json"
CHILDREN_PATH = SEED_DIR / "manifests" / "ica_43_children.json"
INSTRUMENT_ID = "IN_CEN_1872_09"
SOURCE_SHA256 = "85a7a066098255c93001d678aeaf483f91d3080918363c03b78d40c3eeb8b386"
REFERENCE_SHA256 = "492f1f2cc2c7b3dc14e0f1511e26b1e9cbd7e6018f210efd0da63cc0d2d1342e"
EXTRACTION_VERSION = "ica-5b-raw-spans-v1"
HANDLE = "123456789/496413"
ACT_IDENTIFIER = "AC_CEN_3_20_00035_187209_1523268996428"
PINS = {
    "a1872-9.pdf": SOURCE_SHA256,
    "a1872-9.pages.json": "8430c009ad6c1bc178560ed2978f66d3bbf82ff37b4f764ec50bf2992c801dae",
    "india_code_item.json": "641bb4cbfbd6414f73c743df4c337da8d5ab11aa914efb89c8c11fe6544bc650",
    "source_metadata.json": "a8a98ed86d5f515e12d2881796268dd641a0f048e6658fd8777028263292903a",
}
CHILDREN_SHA256 = "abc3a31af551ddbcf3f3fc0d5d18a855e619ead7a62974caf67770a98322acf8"
_ALLOWED_LAYOUT = re.compile(r"[ \t\r\n\v\f]+")
_STATE_HEADER = re.compile(r"\bstate\s+amendment\b", re.I)
_PRIVATE_FIELDS = {"annotations", "state_amendments", "jurisdictional_evidence", "component_events", "temporal"}
_EDITORIAL_FIELDS = {"editorial", "clauses", "explanations", "illustrations"}


class StatutoryReferenceError(ValueError):
    """The trusted source/reference inputs failed verification; do not build."""


@dataclass(frozen=True)
class StatutoryIssue:
    code: str
    node_id: str
    detail: str


class VerifiedReference(Mapping):
    """Reference and frozen source checked together; public lookups return copies."""

    def __init__(self, *, raw: dict, pages: tuple[str, ...], item: dict):
        self._data = raw
        self._pages = pages
        self._item = item
        self.digest = REFERENCE_SHA256

    def __getitem__(self, key: str):
        return deepcopy(self._data[key])

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


def _sha(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def normalize_layout(text: str) -> str:
    """Permitted comparison only: collapse existing ASCII layout whitespace."""
    return _ALLOWED_LAYOUT.sub(" ", text).strip(" ")


def _pinned(path: Path, expected: str) -> bytes:
    data = path.read_bytes()
    if _sha(data) != expected:
        raise StatutoryReferenceError(f"SHA-256 mismatch: {path.name}")
    return data


def _verify_source_directory(sources: Path) -> tuple[tuple[str, ...], dict]:
    files = {name: _pinned(sources / name, digest) for name, digest in PINS.items()}
    metadata = json.loads(files["source_metadata.json"])
    item = json.loads(files["india_code_item.json"])
    fields = item["metadata"]
    identity = {"dc.identifier.state_name": "CENTRAL", "dc.identifier.act_number": "9",
                "dc.date.act_year": "1872", "dc.identifier.act_id": ACT_IDENTIFIER,
                "dc.date.enact_date": "1872-04-25", "dc.date.enforcement_date": "1872-09-01"}
    if item["handle"] != HANDLE or any([v["value"] for v in fields[key]] != [value]
                                        for key, value in identity.items()):
        raise StatutoryReferenceError("India Code item is not the pinned Central Act No. 9 of 1872")
    pdf = files["a1872-9.pdf"]
    pages = tuple(json.loads(files["a1872-9.pages.json"]))
    en = next(f for f in metadata["files"] if f["language"] == "EN")
    extraction = metadata["extraction"]
    if (metadata["india_code_handle"], metadata["act_identifier"], metadata["act_number"], metadata["act_year"],
        metadata["instrument_id"], metadata["source_authority"], metadata["item_metadata_sha256"]) != (
            HANDLE, ACT_IDENTIFIER, "9", 1872, INSTRUMENT_ID, "OFFICIAL_GOVERNMENT", PINS["india_code_item.json"]):
        raise StatutoryReferenceError("source metadata identity mismatch")
    if (not pdf.startswith(b"%PDF-") or not pdf.rstrip().endswith(b"%%EOF") or
        (en["file"], en["sha256"], en["bytes"], en["page_count"]) != ("a1872-9.pdf", SOURCE_SHA256, len(pdf), 53) or
        (extraction["file"], extraction["tool"], extraction["sha256"], extraction["pages"]) != (
            "a1872-9.pages.json", "PyMuPDF 2.3 (venv)", PINS["a1872-9.pages.json"], 53) or len(pages) != 53 or
        not all(isinstance(page, str) and page.strip() for page in pages) or "ACT NO. 9 OF 1872" not in pages[9]):
        raise StatutoryReferenceError("original PDF or page extraction metadata mismatch")
    return pages, item


def verify_pdf_extraction(sources: Path = SOURCES) -> int:
    """Optional direct re-extraction gate (`pymupdf` 2.3); returns verified page count."""
    import pymupdf

    pages, _ = _verify_source_directory(sources)
    if pymupdf.VersionBind != "2.3":
        raise StatutoryReferenceError("use PyMuPDF 2.3 to reproduce the pinned extraction")
    pdf = _pinned(sources / "a1872-9.pdf", SOURCE_SHA256)
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        if doc.page_count != len(pages) or any(p.get_text() != original for p, original in zip(doc, pages)):
            raise StatutoryReferenceError("direct PDF extraction is not byte-for-byte identical to frozen pages")
    return len(pages)


def _span(pages: tuple[str, ...], span: dict) -> str:
    p, start, end = (span[k] for k in ("page", "start", "end"))
    if not 1 <= p <= len(pages) or not 0 <= start < end <= len(pages[p - 1]):
        raise StatutoryReferenceError(f"invalid PDF character slice p.{p}:{start}–{end}")
    return pages[p - 1][start:end]


def _evidence(pages: tuple[str, ...], evidence: dict) -> str:
    text = "".join(_span(pages, segment) for segment in evidence["segments"])
    if _sha(text) != evidence["raw_sha256"]:
        raise StatutoryReferenceError("frozen raw range digest mismatch")
    return text


def _render(pages: tuple[str, ...], entry: dict) -> str:
    _evidence(pages, entry)
    edited = []
    seen = 0
    for s in entry["segments"]:
        p, i, end = (s[k] for k in ("page", "start", "end"))
        page = pages[p - 1]
        for edit in entry["annotations"]:
            a, b = edit["start"], edit["end"]
            if edit["page"] != p:
                continue
            if not i <= a < b <= end or page[a:b] != edit["before"]:
                raise StatutoryReferenceError(f"invalid annotation offsets in {entry['node_id']}")
            for note in edit["footnotes"]:
                value = _span(pages, note)
                if _sha(value) != note["sha256"] or not value.startswith(f"{note['number']}. "):
                    raise StatutoryReferenceError(f"invalid annotation evidence in {entry['node_id']}")
            edited.extend((page[i:a], edit["after"]))
            i = b
            seen += 1
        edited.append(page[i:end])
    if seen != len(entry["annotations"]):
        raise StatutoryReferenceError(f"unused annotation in {entry['node_id']}")
    text = re.sub(r"[ \t]+(?=\n|\Z)", "", "".join(edited)).strip(" \t\n")
    if _sha(text) != entry["line_preserved_sha256"] or _sha(normalize_layout(text)) != entry["normalized_sha256"]:
        raise StatutoryReferenceError(f"projected text differs from the independent reference: {entry['node_id']}")
    return text


def load_reference(path: Path = REFERENCE_PATH, *, sources: Path = SOURCES,
                   children_path: Path = CHILDREN_PATH) -> VerifiedReference:
    """Verify primary source bytes, frozen evidence, bounds and text (no writes)."""
    pages, item = _verify_source_directory(sources)
    ref = json.loads(_pinned(path, REFERENCE_SHA256))
    child_manifest = json.loads(_pinned(children_path, CHILDREN_SHA256))
    if ref["extraction_version"] != EXTRACTION_VERSION or ref["children_manifest_sha256"] != CHILDREN_SHA256:
        raise StatutoryReferenceError("reference version or specified children digest mismatch")
    if [ref["source"][f] for f in ("pdf_sha256", "pages_sha256", "item_sha256", "metadata_sha256")] != list(PINS.values()):
        raise StatutoryReferenceError("reference source digests do not match primary source pins")
    expected = {INSTRUMENT_ID: "INSTRUMENT", **{f"{INSTRUMENT_ID}:{d}": "DIVISION" for d in
                ("PRELIM", *(f"CH{k}" for k in range(1, 7)))},
                **{f"{INSTRUMENT_ID}:S{n}": "PROVISION" for n in (*range(2, 76), "19A")},
                **{c["id"]: "SUB_CLAUSE" for c in child_manifest["children"]}}
    entries = ref["nodes"]
    if len(expected) != 126 or set(entries) != set(expected):
        raise StatutoryReferenceError("reference does not contain exactly the required 126 statutory identities")
    rendered = {}
    for node_id, entry in entries.items():
        if entry["node_id"] != node_id or entry["node_type"] != expected[node_id]:
            raise StatutoryReferenceError(f"identity/type mismatch for {node_id}")
        for b in (entry["start_boundary"], entry["end_boundary"]):
            page, i = pages[b["page"] - 1], b["offset"]
            if (page[i:i+100].rstrip() != b["anchor"] or page[max(0, i-60):i].lstrip() != b["preceding_context"] or
                page[:i].count("\n") + 1 != b["line"]):
                raise StatutoryReferenceError(f"source boundary evidence mismatch for {node_id}")
        annexes = entry.get("jurisdictional_evidence", [])
        if len(annexes) != int(node_id in {f"{INSTRUMENT_ID}:S5", f"{INSTRUMENT_ID}:S55"}):
            raise StatutoryReferenceError(f"missing or unexpected state evidence for {node_id}")
        for annex in annexes:
            text = normalize_layout(_evidence(pages, annex))
            if (annex["jurisdiction"] != "IN_UP" or not text.startswith("STATE AMENDMENT Uttar Pradesh ") or
                f"[Vide {annex['amending_instrument']}]" not in text):
                raise StatutoryReferenceError(f"source jurisdiction evidence mismatch for {node_id}")
        rendered[node_id] = _render(pages, entry)
    for row in child_manifest["children"]:
        key = row["id"]
        entry, parent = entries[key], entries[row["parent_id"]]
        child = entry["child"]
        if (entry["parent_id"] != row["parent_id"] or child["parent_segments"] != parent["segments"] or
            child["parent_raw_sha256"] != parent["raw_sha256"] or
            any(child[k] != row[k] for k in ("legal_marker", "kind", "sort_order")) or
            rendered[key] not in rendered[row["parent_id"]] or
            any(not any(p["page"] == s["page"] and p["start"] <= s["start"] < s["end"] <= p["end"]
                        for p in parent["segments"]) for s in entry["segments"])):
            raise StatutoryReferenceError(f"independent child boundary or hierarchy mismatch for {key}")
    return VerifiedReference(raw=ref, pages=pages, item=item)


def _history(ref: VerifiedReference) -> list[str]:
    data = ref._item["metadata"]["dc.legislation.history"][0]["value"]
    return [text for value in re.split(r"<[^>]+>", data) if (text := normalize_layout(unescape(value)))]


def _completeness(entry: dict) -> dict:
    return {
        "kind": "official_pdf_raw_span_v2", "source_id": "EV_ICA_1872_OFFICIAL_EN",
        "page_start": entry["page_start"], "page_end": entry["page_end"],
        "start_anchor": entry["start_boundary"]["anchor"].splitlines()[0].rstrip(),
        "end_anchor": entry["end_boundary"]["anchor"].splitlines()[0].rstrip(),
        "start_offset": entry["start_boundary"]["offset"], "end_offset": entry["end_boundary"]["offset"],
        "end_page": entry["end_boundary"]["page"],
        "markers": [m["literal"] for m in entry["markers"]],
        "span_sha256": entry["normalized_sha256"],
    }


def derive_source_nodes(*, reference: VerifiedReference | None = None) -> dict[str, dict]:
    """Return 126 source-backed draft records keyed by node ID (includes internal temporal evidence)."""
    ref = reference or load_reference()
    records = {}
    for key, entry in ref._data["nodes"].items():
        body = _render(ref._pages, entry)
        card = {"node_id": key, "node_type": entry["node_type"], "parent_id": entry["parent_id"],
                "bareAct": body, "completeness": _completeness(entry), "temporal": deepcopy(entry["temporal"])}
        if entry["node_type"] == "PROVISION":
            card["source_heading"] = body.splitlines()[0].strip()
        if "group_heading" in entry:
            card["group_heading"] = _evidence(ref._pages, entry["group_heading"]).strip()
        if "child" in entry:
            child = entry["child"]
            card.update(child_kind=child["kind"], legal_marker=child["legal_marker"], sort_order=child["sort_order"])
        if key == INSTRUMENT_ID:
            card["basicLegislativeHistory"] = _history(ref)
        if key == INSTRUMENT_ID + ":CH6":
            card["chapter_note"] = _evidence(ref._pages, ref._data["chapter_vii_repeal_evidence"]).strip()
        records[key] = card
    return records


def apply_statutory_source(nodes: Iterable[dict], *, reference: VerifiedReference | None = None) -> list[dict]:
    """Apply 5B text to existing card metadata without touching legacy objects or cases.

    Call before assigning new revisions and serializing. This intentionally does
    not create rows, sign off legal review or set dates/effective intervals.
    Caller must set statutory editorial review state to UNREVIEWED in release rows.
    """
    source = derive_source_nodes(reference=reference)
    projected = []
    for old in nodes:
        payload = deepcopy(old)
        new = source.get(old["node_id"])
        if new:
            for field in _PRIVATE_FIELDS | _EDITORIAL_FIELDS:
                payload.pop(field, None)
            payload.update({k: v for k, v in new.items() if k != "temporal"})
            if isinstance(payload.get("provenance"), dict):
                first, last = (new["completeness"][k] for k in ("page_start", "page_end"))
                page_label = f"p. {first}" if first == last else f"pp. {first}–{last}"
                payload["provenance"].update(document_hash=SOURCE_SHA256, page_or_para=page_label)
        projected.append(payload)
    return projected


def _forbidden_root(value: object) -> bool:
    denied = {"statutoryessence", "keylegaltakeaways"}
    normalize = lambda s: re.sub(r"[^a-z]", "", s.casefold())
    if isinstance(value, dict):
        return any(normalize(k) in denied or
                   (k in {"heading", "title", "label"} and isinstance(v, str) and normalize(v) in denied) or
                   _forbidden_root(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_forbidden_root(item) for item in value)
    return False


def validate_statutory_nodes(nodes: Iterable[dict], *, reference: VerifiedReference | None = None,
                             require_approved: bool = False) -> list[StatutoryIssue]:
    """Validate complete central bodies, exact IDs, bounds and child hierarchy.

    Cases are ignored. Input must contain the entire ICA statutory projection.
    `require_approved` adds a publication gate without skipping local semantic
    checks. An issue-free local result never attests legal approval.
    """
    ref = reference or load_reference()
    expected = ref._data["nodes"]
    by_id = {}
    issues: list[StatutoryIssue] = []

    def issue(code: str, node: str, detail: str) -> None:
        issues.append(StatutoryIssue(code, node, detail))

    for node in nodes:
        key = node["node_id"]
        if key not in expected and node.get("node_type") == "CASE" and not key.startswith(INSTRUMENT_ID):
            continue
        if key in by_id:
            issue("DUPLICATE_NODE", key, "duplicate statutory node ID")
        by_id[key] = node
    for key in sorted(by_id.keys() - expected.keys()):
        issue("FORBIDDEN_SECTION_1" if re.match(rf"{INSTRUMENT_ID}:S1(?::|$)", key) else "UNEXPECTED_NODE",
              key, "not an independently specified statutory node")
    for key, entry in expected.items():
        node = by_id.get(key)
        node_type = entry["node_type"]
        child = entry.get("child")
        if node is None:
            issue({"PROVISION": "MISSING_REQUIRED_PROVISION", "SUB_CLAUSE": "MISSING_REQUIRED_CHILD"}.get(
                node_type, "MISSING_REQUIRED_NODE"), key, node_type)
            continue
        if node.get("node_type") != node_type or node.get("parent_id") != entry["parent_id"] or (
            child and (node.get("child_kind"), node.get("legal_marker"), node.get("sort_order")) != (
                child["kind"], child["legal_marker"], child["sort_order"])):
            issue("INVALID_CHILD_HIERARCHY" if child else "INVALID_NODE_HIERARCHY", key, "type, parent, legal kind/marker or order differs")
            continue
        text = node.get("bareAct")
        normalized = normalize_layout(text) if isinstance(text, str) else ""
        annexes = entry.get("jurisdictional_evidence", [])
        # Look for the full marked amendment or the inserted/substituted quote
        # even if a builder omits its headings when merging the blocks.
        annex_quotes = (quote for annex in annexes for quote in
                        re.findall(r"“([^”]+)”", normalize_layout(_evidence(ref._pages, annex))))
        if (_STATE_HEADER.search(normalized) or _PRIVATE_FIELDS.intersection(node) or
            any(quote in normalized for quote in annex_quotes)):
            issue("JURISDICTION_MISMATCH", key, "central copy must exclude internal/state amendment evidence")
            continue
        if key == INSTRUMENT_ID:
            if _forbidden_root(node):
                issue("ROOT_HEADINGS_FORBIDDEN", key, "root may not expose the prohibited headings")
                continue
            values = node.get("basicLegislativeHistory")
            if (not isinstance(values, list) or not all(isinstance(s, str) for s in values) or
                [normalize_layout(s) for s in values] != _history(ref)):
                issue("ROOT_HISTORY_MISMATCH", key, "legislative history differs from the frozen India Code item")
                continue
            if re.search(r"\b2\.\s*Interpretation-clause", normalized):
                issue("UNAUTHORIZED_BOUNDARY", key, "Section 2 must not appear on the root")
                continue
        errors_before = len(issues)
        for m in entry["markers"]:
            errors = {
                "REQUIRED_ROOT": "ROOT_TEXT_INCOMPLETE", "REQUIRED_CLAUSE": "MISSING_SECTION_2_CLAUSE",
                "REQUIRED_ILLUSTRATION": "MISSING_ILLUSTRATION", "REQUIRED_S25_STRUCTURE": "MISSING_SECTION_25_STRUCTURE",
            }
            # The structural token, not wording after it, identifies entries.
            # A word deletion in an existing illustration is a full-text error.
            contents = normalized
            needle = m["literal"]
            if m["kind"] in {"REQUIRED_CLAUSE", "REQUIRED_ILLUSTRATION"}:
                needle = m["label"]
                if m["kind"] == "REQUIRED_ILLUSTRATION":
                    contents = re.split(r"\bIllustrations\b", contents, maxsplit=1)[-1]
            if m["kind"] in errors and needle not in contents:
                issue(errors[m["kind"]], key, m["label"])
        if len(issues) != errors_before:
            continue
        if _sha(normalized) != entry["normalized_sha256"]:
            code = "INVALID_CHILD_BOUNDARY" if child else "FULL_TEXT_MISMATCH"
            issue(code, key, "complete whitespace-folded body differs from pinned statutory text")
            continue
        if node.get("completeness") != _completeness(entry):
            issue("INVALID_CHILD_BOUNDARY" if child else "UNAUTHORIZED_BOUNDARY", key,
                  "page, raw offset, anchor, markers or digest differ from the frozen reference")
            continue
        if "group_heading" in entry and node.get("group_heading") != _evidence(ref._pages, entry["group_heading"]).strip():
            issue("GROUP_HEADING_MISMATCH", key, "printed topical heading is missing or changed")
        if key == INSTRUMENT_ID + ":CH6" and node.get("chapter_note") != _evidence(ref._pages, ref._data["chapter_vii_repeal_evidence"]).strip():
            issue("CHAPTER_VII_REPEAL_NOTICE_MISMATCH", key, "repeal notice differs from the frozen source")
    if require_approved and not ref._data["review"]["approved"]:
        issue("REFERENCE_NOT_APPROVED", INSTRUMENT_ID, f"human approval is absent for {ref.digest}")
    return issues


def statutory_counts(reference: VerifiedReference | None = None) -> dict[str, int]:
    ref = reference or load_reference()
    return dict(Counter(entry["node_type"] for entry in ref._data["nodes"].values()))
