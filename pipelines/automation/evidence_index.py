"""Deterministic evidence index for lossless, addressable judgment review.

The frozen judgment pages are split into contiguous evidence blocks covering
every character of the source text. Model output addresses blocks by ID;
Python resolves the IDs locally to exact quotes, physical pages and offsets.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
import unicodedata

VERSION = "evidence-index-v1"
MAX_BLOCK = 950
MIN_QUOTE = 18
MAX_QUOTE = 500
ID_PATTERN = re.compile(r"^P(\d{3})_B(\d{3})$")


class EvidenceError(ValueError):
    pass


def _sha(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _partition(page_text: str, max_len: int = MAX_BLOCK):
    """Partition page text contiguously, preferring blank lines, newlines and sentences."""
    spans = []
    n = len(page_text)
    i = 0
    while i < n:
        end = min(n, i + max_len)
        if end < n:
            window = page_text[i:end]
            cut = -1
            for pattern in (r"\n\s*\n", r"\n", r"[.;:!?][\"')\]]*\s"):
                matches = list(re.finditer(pattern, window))
                for match in reversed(matches):
                    pos = i + match.end()
                    if pos - i >= 80:
                        cut = pos
                        break
                if cut > i:
                    break
            if cut > i:
                end = cut
        if end <= i:
            end = i + 1
        spans.append((i, end))
        i = end
    return spans or [(0, n)]


def build_index(case_id: str, source_sha256: str, text_sha256: str, pages: list[dict]) -> dict:
    if not isinstance(case_id, str) or not case_id:
        raise EvidenceError("INVALID_CASE_ID")
    if not isinstance(pages, list) or not pages:
        raise EvidenceError("MISSING_SOURCE_PAGES")
    page_texts = []
    page_numbers = []
    for page in pages:
        if (
            not isinstance(page, dict)
            or type(page.get("page")) is not int
            or not isinstance(page.get("text"), str)
        ):
            raise EvidenceError("INVALID_SOURCE_PAGE")
        if not page["text"].strip():
            raise EvidenceError("EMPTY_SOURCE_PAGE")
        page_numbers.append(page["page"])
        page_texts.append(page["text"])
    if page_numbers != list(range(1, len(page_numbers) + 1)):
        raise EvidenceError("INVALID_SOURCE_PAGE_ORDER")

    document = "".join(page_texts)
    blocks = []
    coverage = []
    offset = 0
    sequence = 0
    for page, text in zip(page_numbers, page_texts):
        spans = _partition(text)
        page_ids = []
        for number, (start, end) in enumerate(spans, 1):
            sequence += 1
            block_text = text[start:end]
            if not block_text:
                raise EvidenceError("EMPTY_EVIDENCE_BLOCK")
            evidence_id = f"P{page:03d}_B{number:03d}"
            blocks.append(
                {
                    "evidence_id": evidence_id,
                    "case_id": case_id,
                    "source_sha256": source_sha256,
                    "text_sha256": text_sha256,
                    "page": page,
                    "sequence": sequence,
                    "page_block": number,
                    "start": offset + start,
                    "end": offset + end,
                    "page_start": start,
                    "page_end": end,
                    "text": block_text,
                    "block_sha256": _sha(block_text),
                    "extraction_version": VERSION,
                    "continues_from": page_ids[-1] if page_ids else None,
                    "continues_to": None,
                }
            )
            page_ids.append(evidence_id)
        if not page_ids:
            raise EvidenceError("MISSING_EVIDENCE_BLOCKS")
        coverage.append(
            {
                "page": page,
                "page_start": offset,
                "page_end": offset + len(text),
                "blocks": page_ids,
                "ends_mid_sentence": False,
            }
        )
        offset += len(text)

    by_id = {b["evidence_id"]: b for b in blocks}
    for i, entry in enumerate(coverage):
        if i + 1 >= len(coverage):
            break
        last = by_id[entry["blocks"][-1]]
        first_next = by_id[coverage[i + 1]["blocks"][0]]
        tail = last["text"].rstrip()
        lead = page_texts[i + 1].lstrip()[:1]
        continues = (bool(tail) and not re.search(r"[.!?:;\]\)\"']$", tail)) or (lead.islower() and bool(lead))
        if continues:
            last["continues_to"] = first_next["evidence_id"]
            first_next["continues_from"] = last["evidence_id"]
            entry["ends_mid_sentence"] = True
        else:
            first_next["continues_from"] = None

    position = 0
    for block in blocks:
        if block["start"] != position:
            raise EvidenceError("EVIDENCE_COVERAGE_GAP")
        if block["text"] != document[block["start"]: block["end"]]:
            raise EvidenceError("EVIDENCE_TEXT_MISMATCH")
        if block["end"] <= block["start"]:
            raise EvidenceError("EMPTY_EVIDENCE_BLOCK")
        position = block["end"]
    if position != len(document):
        raise EvidenceError("EVIDENCE_COVERAGE_GAP")

    index = {
        "version": VERSION,
        "case_id": case_id,
        "source_sha256": source_sha256,
        "text_sha256": text_sha256,
        "page_count": len(page_texts),
        "document_chars": len(document),
        "pages": [{"page": p, "text": t} for p, t in zip(page_numbers, page_texts)],
        "coverage": coverage,
        "blocks": blocks,
    }
    index["index_sha256"] = _index_digest(blocks)
    return index


def _index_digest(blocks) -> str:
    return _sha(
        json.dumps(
            [(b["evidence_id"], b["start"], b["end"], b["block_sha256"]) for b in blocks],
            separators=(",", ":"),
        )
    )


def validate_index(index: dict, case_id: str, source_sha256: str, text_sha256: str) -> None:
    if not isinstance(index, dict) or index.get("version") != VERSION:
        raise EvidenceError("INVALID_EVIDENCE_INDEX")
    if (
        index.get("case_id") != case_id
        or index.get("source_sha256") != source_sha256
        or index.get("text_sha256") != text_sha256
    ):
        raise EvidenceError("STALE_EVIDENCE_HASH")
    pages = index.get("pages")
    blocks = index.get("blocks")
    if not isinstance(pages, list) or not pages or not isinstance(blocks, list) or not blocks:
        raise EvidenceError("MISSING_EVIDENCE_BLOCKS")
    if any(not isinstance(b, dict) for b in blocks):
        raise EvidenceError("INVALID_EVIDENCE_INDEX")
    expected = build_index(case_id, source_sha256, text_sha256, pages)
    doc = "".join(page.get("text", "") for page in pages)
    position = 0
    seen = set()
    for block in blocks:
        if block.get("evidence_id") in seen:
            raise EvidenceError("DUPLICATE_EVIDENCE_ID")
        seen.add(block.get("evidence_id"))
        if (
            block.get("case_id") != case_id
            or block.get("source_sha256") != source_sha256
            or block.get("text_sha256") != text_sha256
        ):
            raise EvidenceError("CROSS_CASE_EVIDENCE_ID")
        if block.get("start") != position or block.get("text") != doc[block.get("start"): block.get("end")]:
            raise EvidenceError("EVIDENCE_COVERAGE_GAP")
        if _sha(block.get("text", "")) != block.get("block_sha256"):
            raise EvidenceError("EVIDENCE_HASH_MISMATCH")
        position = block.get("end")
    if position != len(doc):
        raise EvidenceError("EVIDENCE_COVERAGE_GAP")
    if index.get("index_sha256") != _index_digest(blocks):
        raise EvidenceError("STALE_EVIDENCE_HASH")
    # The legacy digest does not cover local page coordinates or continuation links.
    if index != expected:
        raise EvidenceError("EVIDENCE_LAYOUT_MISMATCH")


def block_map(index: dict) -> dict:
    return {b["evidence_id"]: b for b in index.get("blocks", [])}


def resolution(index: dict, ids, *, case_id: str, source_sha256: str, text_sha256: str):
    if not isinstance(ids, list) or not ids:
        raise EvidenceError("MISSING_EVIDENCE_IDS")
    if len(ids) > 12 or any(not isinstance(item, str) for item in ids):
        raise EvidenceError("INVALID_EVIDENCE_IDS")
    if len(set(ids)) != len(ids):
        raise EvidenceError("DUPLICATE_EVIDENCE_IDS")
    if case_id != index.get("case_id"):
        raise EvidenceError("CROSS_CASE_EVIDENCE_ID")
    if source_sha256 != index.get("source_sha256") or text_sha256 != index.get("text_sha256"):
        raise EvidenceError("STALE_EVIDENCE_HASH")
    by_id = block_map(index)
    resolved = []
    for item in ids:
        match = ID_PATTERN.fullmatch(item)
        if not match:
            raise EvidenceError("UNKNOWN_EVIDENCE_ID")
        if item not in by_id:
            page = int(match.group(1))
            if page < 1 or page > index.get("page_count", 0):
                raise EvidenceError("CROSS_CASE_EVIDENCE_ID")
            raise EvidenceError("UNKNOWN_EVIDENCE_ID")
        block = by_id[item]
        if (
            block.get("case_id") != case_id
            or block.get("source_sha256") != source_sha256
            or block.get("text_sha256") != text_sha256
        ):
            raise EvidenceError("CROSS_CASE_EVIDENCE_ID")
        if _sha(block.get("text", "")) != block.get("block_sha256"):
            raise EvidenceError("EVIDENCE_HASH_MISMATCH")
        resolved.append(block)
    return resolved


def model_view(index: dict, screen, registry_hint: dict, index_hint: dict) -> dict:
    pages = []
    blocks_by_page = {}
    for block in index["blocks"]:
        blocks_by_page.setdefault(block["page"], []).append(block)
    for page in index["pages"]:
        pages.append(
            {
                "page": page["page"],
                "blocks": [
                    {
                        "evidence_id": block["evidence_id"],
                        "text": screen.scrub_text(block["text"]) if screen is not None else block["text"],
                        "continues_from": block.get("continues_from"),
                        "continues_to": block.get("continues_to"),
                    }
                    for block in blocks_by_page.get(page["page"], [])
                ],
            }
        )
    return {
        "case_id": index["case_id"],
        "source_sha256": index["source_sha256"],
        "text_sha256": index["text_sha256"],
        "page_count": index["page_count"],
        "block_count": len(index["blocks"]),
        "registry_hint": registry_hint,
        "index_hint": index_hint,
        "pages": pages,
    }


def _norm_space(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _norm_text(value: str) -> str:
    return _norm_space(value).casefold()


def unique_quote(page_text: str, local_start: int, local_end: int, *, minimum: int = 40,
                 maximum: int = MAX_QUOTE, avoid: set[str] | None = None) -> str:
    """Derive an exact substring covering the span, unique on its page."""
    avoid = avoid or set()
    page_norm = _norm_space(page_text)
    if not (0 <= local_start < local_end <= len(page_text)):
        raise EvidenceError("EVIDENCE_OFFSET_OUT_OF_RANGE")
    s, e = local_start, local_end
    # Extend to a minimum size around the span.
    while e - s < minimum and (s > 0 or e < len(page_text)):
        s = max(0, s - 50)
        e = min(len(page_text), e + 50)
    if e - s > maximum:
        e = s + maximum
    for _ in range(60):
        quote = page_text[s:e].strip()
        if MIN_QUOTE <= len(quote) <= maximum:
            norm = _norm_space(quote)
            key = norm.casefold()
            occurrences = page_norm.count(norm)
            if occurrences == 1 and key not in avoid:
                return quote
        if e - s >= maximum:
            # Try trimming leading whitespace only.
            quote = page_text[s:e].strip()
            if MIN_QUOTE <= len(quote) <= maximum:
                norm = _norm_space(quote)
                if page_norm.count(norm) == 1 and norm.casefold() not in avoid:
                    return quote
            break
        left = max(0, s - 120)
        right = min(len(page_text), e + 120)
        if right - left > maximum:
            if left < s:
                break
            right = min(len(page_text), left + maximum)
        s, e = left, right
    raise EvidenceError("EVIDENCE_PASSAGE_NOT_UNIQUE")


def _doc_base(index: dict, page: int) -> int:
    return next(entry["page_start"] for entry in index["coverage"] if entry["page"] == page)


def select_date_evidence(index: dict, iso_date: str, *, avoid: set[str] | None = None):
    date = _dt.date.fromisoformat(iso_date)
    months = [
        "", "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ]
    month = months[date.month]
    short = month[:3]
    # Verify all three components. A different date in the same year or a
    # day and month alone cannot corroborate the registry's decision date.
    d, m, y = f"0?{date.day}" if date.day < 10 else str(date.day), f"{date.month:02d}", str(date.year)
    month_digits = f"0?{date.month}" if date.month < 10 else str(date.month)
    month_name = rf"(?:{month}|{short}\.?)"
    ordinal = rf"{d}(?:st|nd|rd|th)?"
    sep = r"[\s,.-]+"
    forms = (
        rf"{y}-{m}-{date.day:02d}",
        rf"{d}[./-]{month_digits}[./-]{y}",
        rf"{ordinal}{sep}{month_name}{sep}{y}",
        rf"{month_name}{sep}{ordinal}{sep}{y}",
        rf"{y}{sep}{month_name}{sep}{ordinal}",
    )
    pattern = re.compile(r"(?<![a-z0-9])(?:" + "|".join(forms) + r")(?![a-z0-9])", re.I)
    found = []
    for block in index["blocks"]:
        for match in pattern.finditer(block["text"]):
            found.append((block["page"], block["page_start"] + match.start(),
                          block["page_start"] + match.end(), block["evidence_id"]))
    if not found:
        raise EvidenceError("DATE_EVIDENCE_NOT_FOUND")
    found.sort(key=lambda item: (item[0], item[1]))
    page, start, end, block_id = found[0]
    page_text = next(p["text"] for p in index["pages"] if p["page"] == page)
    quote = unique_quote(page_text, start, end, minimum=60, avoid=avoid)
    base = _doc_base(index, page)
    ids = []
    for block in index["blocks"]:
        if block["page"] != page:
            continue
        for mpage, mstart, mend, _ in found:
            if mpage == page and block["start"] <= base + mstart and base + mend <= block["end"]:
                ids.append(block["evidence_id"])
                break
    return quote, sorted(set(ids), key=lambda x: block_map(index)[x]["sequence"]) or [block_id], page


def name_supported(name: str, text: str) -> bool:
    # Require one ordered, contiguous name rather than a shared surname
    # or a substring of a different judge's name.
    parts = [token for token in re.findall(r"[a-z]+", _norm_text(name))
             if token not in {"justice", "hon", "ble", "the", "and", "jj"}]
    if not any(len(token) >= 3 for token in parts):
        return False
    form = r"[^a-z0-9]*".join(re.escape(part) for part in parts)
    return bool(re.search(r"(?<![a-z0-9])" + form + r"(?![a-z0-9])", _norm_text(text)))


def contiguous_texts(resolved):
    """Group resolved blocks in source order. Never bridge a page or a gap."""
    runs = []
    previous = None
    for block in sorted(resolved, key=lambda b: b["sequence"]):
        if previous is not None and any(previous[field] != block[field] for field in
                                         ("case_id", "source_sha256", "text_sha256")):
            raise EvidenceError("CROSS_CASE_EVIDENCE_ID")
        if (previous is not None and previous["page"] == block["page"]
                and previous["end"] == block["start"]
                and previous["sequence"] + 1 == block["sequence"]
                and previous["page_block"] + 1 == block["page_block"]
                and block["continues_from"] == previous["evidence_id"]):
            runs[-1] += block["text"]
        else:
            runs.append(block["text"])
        previous = block
    return runs


def select_coram(index: dict, ids, bench, *, avoid: set[str] | None = None):
    resolved = resolution(
        index, ids, case_id=index["case_id"],
        source_sha256=index["source_sha256"], text_sha256=index["text_sha256"],
    )
    runs = contiguous_texts(resolved)
    missing = [name for name in bench if not any(name_supported(name, run) for run in runs)]
    if missing:
        raise EvidenceError("CORAM_EVIDENCE_MISMATCH")
    chosen = sorted(resolved, key=lambda block: block["sequence"])[0]
    page_text = next(p["text"] for p in index["pages"] if p["page"] == chosen["page"])
    quote = unique_quote(page_text, chosen["page_start"], chosen["page_end"], minimum=60, avoid=avoid)
    return quote, [block["evidence_id"] for block in resolved], chosen["page"]


def select_block_quote(index: dict, ids, *, minimum: int = 40, avoid: set[str] | None = None,
                       required_span: tuple[int, int] | None = None, contract_version: int = 2):
    """Select an exact unique passage under the named persisted quote contract."""
    resolved = resolution(
        index, ids, case_id=index["case_id"],
        source_sha256=index["source_sha256"], text_sha256=index["text_sha256"],
    )
    if contract_version == 1:
        last_error = None
        for block in resolved:
            page_text = next(p["text"] for p in index["pages"] if p["page"] == block["page"])
            spans = [(block["page_start"], block["page_end"])]
            for sentence in re.finditer(r"[^.!?\n]+[.!?]?", block["text"]):
                start = block["page_start"] + sentence.start()
                end = block["page_start"] + sentence.end()
                if end - start >= 20:
                    spans.append((start, end))
            for start, end in spans:
                try:
                    quote = unique_quote(page_text, start, end, minimum=minimum, avoid=avoid)
                    return quote, block, resolved
                except EvidenceError as exc:
                    last_error = exc
        raise last_error or EvidenceError("EVIDENCE_PASSAGE_NOT_UNIQUE")
    if contract_version != 2:
        raise EvidenceError("UNSUPPORTED_QUOTE_BINDING_VERSION")
    avoid = {str(x).casefold() for x in (avoid or set())}
    last_error = None
    for block in resolved:
        page_text = next(p["text"] for p in index["pages"] if p["page"] == block["page"])
        content = block["text"]
        spans = []
        cursor = 0
        for line in content.splitlines(keepends=True):
            line_start = cursor
            cursor += len(line)
            line = line.rstrip()
            for match in re.finditer(r"[^.!?]+[.!?]?", line):
                left, right = match.span()
                if right - left >= minimum:
                    spans.append((line_start + left, line_start + right))
            if len(line) >= minimum:
                spans.append((line_start, line_start + len(line)))
        if len(content) >= minimum:
            spans.append((0, min(len(content), MAX_QUOTE)))
        spans = sorted(set(spans), key=lambda item: (item[1] - item[0], item[0]))
        page_norm = _norm_space(page_text).casefold()
        for left, right in spans:
            quote = content[left:right].strip()
            if not minimum <= len(quote) <= MAX_QUOTE:
                continue
            if required_span is not None:
                required_start, required_end = required_span
                document_start = block["start"] + left
                document_end = block["start"] + right
                if document_start > required_start or document_end < required_end:
                    continue
            normalized = _norm_space(quote)
            if normalized.casefold() in avoid or page_norm.count(normalized.casefold()) != 1:
                continue
            return quote, block, resolved
        last_error = EvidenceError("EVIDENCE_PASSAGE_NOT_UNIQUE_WITHIN_BLOCK")
    if required_span is not None:
        ordered = sorted(resolved, key=lambda item: item["sequence"])
        groups = []
        for block in ordered:
            if (groups and block["page"] == groups[-1][-1]["page"]
                    and groups[-1][-1]["end"] == block["start"]
                    and groups[-1][-1]["sequence"] + 1 == block["sequence"]
                    and groups[-1][-1]["page_block"] + 1 == block["page_block"]
                    and block.get("continues_from") == groups[-1][-1]["evidence_id"]):
                groups[-1].append(block)
            else:
                groups.append([block])
        for group in groups:
            if len(group) < 2 or not (group[0]["start"] <= required_span[0]
                                      and group[-1]["end"] >= required_span[1]):
                continue
            page_text = next(p["text"] for p in index["pages"] if p["page"] == group[0]["page"])
            content = "".join(block["text"] for block in group)
            spans = []
            cursor = 0
            for line in content.splitlines(keepends=True):
                line_start = cursor
                cursor += len(line)
                line = line.rstrip()
                for match in re.finditer(r"[^.!?]+[.!?]?", line):
                    left, right = match.span()
                    if right - left >= minimum:
                        spans.append((line_start + left, line_start + right))
                if len(line) >= minimum:
                    spans.append((line_start, line_start + len(line)))
            if len(content) >= minimum:
                spans.append((0, min(len(content), MAX_QUOTE)))
            page_norm = _norm_space(page_text).casefold()
            for left, right in sorted(set(spans), key=lambda item: (item[1] - item[0], item[0])):
                quote = content[left:right].strip()
                document_start = group[0]["start"] + left
                document_end = document_start + len(quote)
                normalized = _norm_space(quote)
                if (minimum <= len(quote) <= MAX_QUOTE
                        and document_start <= required_span[0] and document_end >= required_span[1]
                        and normalized.casefold() not in avoid
                        and page_norm.count(normalized.casefold()) == 1):
                    combined = {**group[0], "end": group[-1]["end"],
                                "page_end": group[-1]["page_end"], "text": content}
                    return quote, combined, resolved
    raise last_error or EvidenceError("EVIDENCE_PASSAGE_NOT_UNIQUE_WITHIN_BLOCK")
