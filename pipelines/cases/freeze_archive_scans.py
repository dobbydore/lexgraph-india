#!/usr/bin/env python3
"""Freeze selected Internet Archive facsimile pages and OCR from a private receipt bundle.

Input receipts are captured at fetch time; this command is offline and does not
trust names, a page-number OCR index, or the document's identity on their own.
Uncropped archival scans can also include reporter matter or another judgment.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

if __package__:
    from .fetch_aws_sc import CASE_ID, DEFAULT_EVIDENCE, ROOT, load_json, save_json, sha256_bytes, sha256_file, write_atomic
else:
    from fetch_aws_sc import CASE_ID, DEFAULT_EVIDENCE, ROOT, load_json, save_json, sha256_bytes, sha256_file, write_atomic


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def copy_immutable(path: Path, data: bytes) -> None:
    if path.exists():
        if path.is_symlink() or sha256_file(path) != sha256_bytes(data):
            raise ValueError(f"immutable evidence differs: {path.name}")
    else:
        write_atomic(path, data)


def freeze_case(working: Path, evidence: Path, entry: dict, receipts: dict, ocr: dict) -> dict:
    from PIL import Image

    cid, item, prefix = (entry[key] for key in ("case_id", "item", "local_prefix"))
    if not CASE_ID.fullmatch(cid) or not re.fullmatch(r"[a-z]+", prefix) or not re.fullmatch(r"[a-zA-Z0-9._-]+", item):
        raise ValueError("invalid case ID, archive ID or receipt filename")
    start, end = entry["leaf_range"]
    printed_start, printed_end = entry["reported_pages"]
    if not 0 <= start <= end <= 5000 or end - start > 35 or end - start != printed_end - printed_start:
        raise ValueError("invalid or noncontiguous page range")
    originals, page_text = [], []
    for i, leaf in enumerate(range(start, end + 1)):
        slug = f"{prefix}-{leaf}"
        jpg, txt = working / f"{slug}.jpg", working / f"{slug}.txt"
        receipt = receipts[jpg.name]
        if jpg.is_symlink() or txt.is_symlink() or jpg.stat().st_size > 3 * 1024 * 1024:
            raise ValueError("invalid archive input file")
        if (receipt["item"] != item or receipt["leaf"] != leaf or receipt["http_status"] != 200
                or receipt["content_type"] != "image/jpeg" or receipt["sha256"] != sha256_file(jpg)
                or receipt["requested_url"] != f"https://archive.org/download/{item}/page/n{leaf}.jpg"):
            raise ValueError("archive receipt identity or digest mismatch")
        resolved = urlparse(receipt["resolved_url"])
        if resolved.scheme != "https" or not resolved.hostname or not (resolved.hostname == "archive.org" or resolved.hostname.endswith(".archive.org")):
            raise ValueError("archive fetch resolved outside Internet Archive")
        with Image.open(jpg) as img:
            if img.format != "JPEG" or min(img.size) < 400:
                raise ValueError("not a substantial scan image")
            img.verify()
        text = txt.read_text(encoding="utf-8")
        if len(text.strip()) < 100:
            raise ValueError("OCR text is absent or very short")
        printed = printed_start + i
        originals.append({**receipt, "report_page": printed})
        page_text.append({"report_page": printed, "leaf": leaf, "text": text})
    for span in ("opening", "closing"):
        anchor = entry["ocr_checks"][span]
        text = re.sub(r"\s+", " ", page_text[0 if span == "opening" else -1]["text"])
        if not re.search(anchor, text, re.I):
            raise ValueError(f"{cid}: absent {span} OCR marker; review the original scan")
    sha = sha256_bytes(canonical([{"leaf": x["leaf"], "report_page": x["report_page"], "sha256": x["sha256"]} for x in originals]))
    text_sha = sha256_bytes(canonical(page_text))
    root = evidence / "cases/historical" / cid / sha
    for original in originals:
        leaf = original["leaf"]
        copy_immutable(root / f"leaf-{leaf}.jpg", (working / f"{prefix}-{leaf}.jpg").read_bytes())
    record = {
        "case_id": cid, "court": entry["court"], "archive_authority": "HISTORIC_ARCHIVE",
        "scan_provenance": "Digital Library of India scan hosted by Internet Archive (not the deciding court)",
        "source_url": f"https://archive.org/details/{item}", "source_report": entry["source_report"],
        "reported_pages": [printed_start, printed_end], "leaf_range": [start, end],
        "page_count": len(originals), "rights_basis": entry["rights_basis"], "document_bundle_sha256": sha,
        "text_sha256": text_sha, "extraction_version": ocr, "status": "ACQUIRED_SCAN_AWAITING_REVIEW",
        "review_state": "UNREVIEWED", "source_notes": entry["source_notes"],
    }
    copy_immutable(root / "extraction.json", canonical({**record, "pages": page_text, "originals": originals}))
    return record


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--plans", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, default=DEFAULT_EVIDENCE)
    args = parser.parse_args(argv)
    working, evidence = args.snapshot_dir.resolve(), args.evidence_dir.resolve()
    if working.is_relative_to(ROOT) or evidence.is_relative_to(ROOT):
        parser.error("archive input and evidence must be outside the repository")
    plans = load_json(args.plans)
    receipts = load_json(working / "receipts.json")
    ids = [row["case_id"] for row in plans["cases"]]
    if len(set(ids)) != len(ids):
        parser.error("duplicate archive case ID")
    records = [freeze_case(working, evidence, e, receipts, plans["ocr"]) for e in plans["cases"]]
    save_json(evidence / "historical_scan_ledger.v2.json", {"cases": records})
    print(f"FROZEN_ARCHIVE_CASES {len(records)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
