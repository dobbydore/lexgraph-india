"""Shared helpers for the LexGraph India Phase 1 pilot pipeline."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PILOT_DIR = ROOT / "pipelines" / "pilot"
SOURCES = PILOT_DIR / "sources"
BUILD_DIR = ROOT / "build" / "pilot"

FOOTNOTE_START = re.compile(
    r"^\s*\d+\.\s+(?:Subs\.|For the|See |Exceptions? |The words|The second|Cf\.|but”|the )"
)
NEW_PARA_RE = re.compile(
    r"^(?:\([a-z0-9]+\)\s|Explanation\s+\d|Illustrations?$|\d+[A-Z]?\.\s*[A-Z“]|"
    r"CHAPTER\s+[IVX]+$|PRELIMINARY$|Void agreements$|Preamble|Saving—|Extent, |"
    r"It is hereby enacted|ACT NO\.)"
)


def canonical_json_bytes(obj: object) -> bytes:
    """Canonical JSON used for content-addressed R2 objects."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_hex(path.read_bytes())


def normalize_ws(text: str) -> str:
    """Collapse all whitespace so PDF line wraps do not affect marker checks."""
    return re.sub(r"\s+", " ", text).strip()


def clean_page_text(page_text: str) -> str:
    """Strip page headers, footnotes and watermark; join wrapped lines into paragraphs."""
    lines = page_text.splitlines()
    while lines and (not lines[0].strip() or lines[0].strip().isdigit()):
        lines.pop(0)

    kept: list[str] = []
    for i, line in enumerate(lines):
        if line.strip() == "IndiaCode":
            continue
        if re.match(r"^\s{10,}$", line) and i + 1 < len(lines) and re.match(r"^\d+\.\s", lines[i + 1]):
            break
        if FOOTNOTE_START.match(line):
            break
        kept.append(line)

    paragraphs: list[str] = []
    current = ""
    for raw in kept:
        line = " ".join(raw.split())
        if not line:
            continue
        starts_new = bool(NEW_PARA_RE.match(line))
        ends_sentence = current.endswith((".", ";", ":"))
        if current and (starts_new or (ends_sentence and line[:1].isupper())):
            paragraphs.append(current)
            current = line
        else:
            current = f"{current} {line}".strip()
    if current:
        paragraphs.append(current)
    return "\n".join(paragraphs)


def cleaned_pages(pages: list[str]) -> list[str]:
    return [clean_page_text(p) for p in pages]


def extract_span(pages: list[str], start_anchor: str, end_anchor: str, min_page: int = 10) -> str:
    """Extract cleaned text between anchors from the frozen snapshot body (after the ToC)."""
    joined = "\n".join(cleaned_pages(pages)[min_page - 1 :])
    start = joined.index(start_anchor)
    end = joined.index(end_anchor, start + len(start_anchor))
    return joined[start:end].strip()


# Deterministic cleanup of inline editor footnote markers for the 8 pilot nodes.
INLINE_CLEANUPS = [
    ("ACT NO. 9 OF 18721", "ACT NO. 9 OF 1872"),
    ("India 2[ 3***]", "India 3***"),
    ("Saving—4*** Nothing", "Saving.—Nothing"),
    ("in writing2 or", "in writing or"),
    ("subject3, and", "subject, and"),
    ("registration of 1[documents], and", "registration of documents, and"),
    ("registered,or", "registered, or"),
]


def clean_inline(text: str) -> str:
    for old, new in INLINE_CLEANUPS:
        text = text.replace(old, new)
    return text


def load_pages() -> tuple[list[str], dict]:
    metadata = json.loads((SOURCES / "source_metadata.json").read_text(encoding="utf-8"))
    pages = json.loads((SOURCES / "a1872-9.pages.json").read_text(encoding="utf-8"))
    return pages, metadata


def max_values_per_insert(sql: str) -> int:
    """Measure the largest value tuple in a SQL script (bound-parameter budget check)."""
    maximum = 0
    pattern = re.compile(r"INSERT INTO\s+\w+\s*\([^)]*\)\s*VALUES\s*\((.*?)\);", re.S)
    for match in pattern.finditer(sql):
        values = match.group(1)
        depth = 0
        in_quote = False
        count = 1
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
    return maximum
