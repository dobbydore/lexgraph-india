"""Deterministic workstreams that continue when Gemini inference is unavailable.

No legal status is promoted, no statutory text is changed and no human review
is implied. Results are written to the private output folder.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path

from . import legal_aliases

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
}
DATE_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(January|February|March|April|May|June|July|"
    r"August|September|October|November|December)\s*,?\s*(\d{4})\b",
    re.IGNORECASE,
)


def find_text(evidence_dir: Path, case_id: str):
    matches = sorted((Path(evidence_dir) / "cases" / "text").glob(case_id + "__*.json"))
    if not matches:
        return None
    return json.loads(matches[0].read_text(encoding="utf-8"))


def dates_in_text(text: str):
    found = []
    for day, month, year in DATE_RE.findall(text or ""):
        try:
            value = dt.date(int(year), MONTHS[month.lower()], int(day)).isoformat()
        except ValueError:
            continue
        if value not in found:
            found.append(value)
    return found


def deterministic_result(job, evidence_dir, triage):
    task = job["task"]
    case_id = job["case_id"]
    rows = {row["id"]: row for row in triage.get("cases", [])}
    statutes = {row["id"]: row for row in triage.get("statutes", [])}
    evidence_dir = Path(evidence_dir)

    if task == "verify_source":
        row = rows.get(case_id, {})
        text = find_text(evidence_dir, case_id)
        return {
            "workstream": "missing_primary_source",
            "case_id": case_id,
            "citation": row.get("citation"),
            "cached_text_present": text is not None,
            "resolution": "UNRESOLVED_PRIMARY_SOURCE_NOT_FROZEN",
            "action": row.get("action"),
            "status_preserved": row.get("state"),
        }

    if task == "ocr_scan_review":
        ledger = json.loads(
            (evidence_dir / "historical_scan_ledger.v2.json").read_text(encoding="utf-8")
        )
        entry = next(c for c in ledger["cases"] if c["case_id"] == case_id)
        digest = entry["document_bundle_sha256"]
        folder = evidence_dir / "cases" / "historical" / case_id / digest
        extraction_path = folder / "extraction.json"
        extraction = json.loads(extraction_path.read_text(encoding="utf-8"))
        pages = extraction.get("pages") or []
        first_page = (pages[0].get("text") if pages else "") or ""
        last_page = (pages[-1].get("text") if pages else "") or ""
        image_files = sorted(folder.glob("leaf-*.jpg"))
        return {
            "workstream": "historical_scan",
            "case_id": case_id,
            "court": extraction.get("court"),
            "bundle_sha256": digest,
            "page_count_declared": entry.get("page_count"),
            "page_count_extraction": extraction.get("page_count"),
            "page_count_pages": len(pages),
            "image_files": len(image_files),
            "text_chars": sum(len(p.get("text") or "") for p in pages),
            "ocr_tool": (extraction.get("extraction_version") or {}).get("tool"),
            "ocr_uncertainty": (extraction.get("extraction_version") or {}).get("uncertainty"),
            "first_page_dates": dates_in_text(first_page),
            "disposition_keywords_last_page": [
                word for word in ("dismissed", "allowed", "decreed", "affirmed", "reversed",
                                  "remanded", "acquitted", "convicted")
                if re.search(r"\b" + word + r"\b", last_page, re.IGNORECASE)
            ],
            "review_state": extraction.get("review_state"),
            "resolution": "OCR_PAGE_CHECK_RECORDED_HUMAN_REVIEW_REQUIRED",
        }

    if task == "identity_check":
        matches = json.loads((evidence_dir / "aws_case_matches.json").read_text(encoding="utf-8"))
        issue = next(
            (item for item in matches.get("unresolved_identities", []) if item["case_id"] == case_id),
            {},
        )
        row = rows.get(case_id, {})
        return {
            "workstream": "identity_conflict",
            "case_id": case_id,
            "title": row.get("title"),
            "citation": row.get("citation"),
            "index_status": issue.get("status"),
            "issue": issue.get("issue"),
            "resolution": "UNRESOLVED_IDENTITY_CONFLICT_REQUIRES_OFFICIAL_SOURCE",
        }

    if task == "date_check":
        row = rows.get(case_id, {})
        text = find_text(evidence_dir, case_id)
        first_page = ""
        if text and text.get("pages"):
            first_page = text["pages"][0].get("text") or ""
        found = dates_in_text(first_page)
        index_date = row.get("index_date")
        return {
            "workstream": "reported_date_conflict",
            "case_id": case_id,
            "index_date": index_date,
            "first_page_dates": found,
            "index_date_matches_source": bool(index_date and index_date in found),
            "notes": row.get("notes"),
            "resolution": "DATE_CONFLICT_UNRESOLVED_HUMAN_DECISION_REQUIRED",
        }

    if task == "oversize_plan":
        row = rows.get(case_id, {})
        text = find_text(evidence_dir, case_id)
        pages = (text or {}).get("pages") or []
        chunks = []
        current = {"pages": [], "chars": 0}
        maximum = 120_000
        for page in pages:
            length = len(page.get("text") or "")
            if current["pages"] and current["chars"] + length > maximum:
                chunks.append({"page_start": current["pages"][0],
                               "page_end": current["pages"][-1],
                               "chars": current["chars"]})
                current = {"pages": [], "chars": 0}
            current["pages"].append(page.get("page"))
            current["chars"] += length
        if current["pages"]:
            chunks.append({"page_start": current["pages"][0],
                           "page_end": current["pages"][-1],
                           "chars": current["chars"]})
        return {
            "workstream": "oversized_judgment",
            "case_id": case_id,
            "title": row.get("title"),
            "citation": row.get("citation"),
            "page_count": len(pages),
            "total_chars": sum(len(p.get("text") or "") for p in pages),
            "lossless_chunk_plan": chunks,
            "pages_dropped": 0,
            "resolution": "LOSSLESS_SHARD_PLAN_READY_NO_HUMAN_REVIEW",
        }

    if task == "statute_diff":
        row = statutes.get(case_id)
        if row is None:
            return {"workstream": "statutory_discrepancy", "id": case_id,
                    "resolution": "MISSING_STATUTE_RECORD"}
        edits = row.get("edits") or []
        categories = sorted({classify_statute_edit(edit) for edit in edits})
        return {
            "workstream": "statutory_discrepancy",
            "id": case_id,
            "title": row.get("title"),
            "pages": row.get("pages"),
            "edits": edits,
            "categories": categories,
            "resolution": "DETERMINISTIC_CLASSIFICATION_ONLY_NOT_APPROVED",
        }
    return {"workstream": "unknown", "task": task, "case_id": case_id}


def classify_statute_edit(edit):
    before, after = edit
    combined = f"{before}\n{after}"
    if "STATE AMENDMENT" in combined or "Amendment of section" in combined or "Uttar Pradesh" in combined:
        return "state_amendment_separation"
    if re.fullmatch(r"[\s\W]*", before.replace(" ", "").replace("\u2014", "x")) and False:
        return "whitespace_formatting"
    if before.replace(" ", "") == after.replace(" ", "") and before != after:
        return "whitespace_formatting"
    if re.fullmatch(r"[*.;:\-\s]+", before) or re.fullmatch(r"[*.;:\-\s]+", after):
        if before.replace(" ", "") != after.replace(" ", ""):
            if re.fullmatch(r"[*.;\-\s]+", after) or "*" in combined:
                return "footnote_marker_removal"
    if "*" in before or "*" in after:
        return "footnote_marker_removal"
    if re.search(r"\d\[", before) or before.endswith("]") or after.endswith("]"):
        return "footnote_marker_removal"
    def without_markers(value):
        return re.sub(r"[\d\[\]*]+", "", value or "").strip()
    if before != after and without_markers(before) == without_markers(after):
        return "footnote_marker_removal"
    if before and not after:
        if len(before.split()) <= 10 and not before.rstrip().endswith((".", ";", ",")):
            return "page_boundary_correction"
        return "editorial_correction"
    if not before and after:
        return "footnote_marker_removal" if "*" in after else "editorial_correction"
    if legal_aliases.normalize_court_name(before) or legal_aliases.normalize_court_name(after):
        return "editorial_correction"
    if re.sub(r"[^\w]", "", before) == re.sub(r"[^\w]", "", after):
        return "punctuation" if " " in before or " " in after else "whitespace_formatting"
    if re.search(r"[.—,;:\[\]\"“”]", combined) and len(before) <= 6:
        return "punctuation"
    if "***" in combined or before.strip() in ("3***;", "***;"):
        return "footnote_marker_removal"
    return "unresolved_discrepancy"


def build_jobs(triage, evidence_dir):
    jobs = []
    for row in triage.get("cases", []):
        cid = row["id"]
        reasons = set(row.get("reasons") or [])
        if "PENDING_PRIMARY_SOURCE" in reasons:
            jobs.append({"case_id": cid, "task": "verify_source", "category": "P5"})
        if "ACQUIRED_SCAN_AWAITING_REVIEW" in reasons:
            jobs.append({"case_id": cid, "task": "ocr_scan_review", "category": "P4"})
        if "PENDING_IDENTITY_CONFLICT" in reasons:
            jobs.append({"case_id": cid, "task": "identity_check", "category": "P5"})
        if "REPORTED_DATE_CONFLICT" in reasons:
            jobs.append({"case_id": cid, "task": "date_check", "category": "P5"})
        if "CONTEXT_TOO_LONG" in reasons:
            jobs.append({"case_id": cid, "task": "oversize_plan", "category": "P3"})
    for row in triage.get("statutes", []):
        if row.get("state") == "TEXT_CHANGE":
            jobs.append({"case_id": row["id"], "task": "statute_diff", "category": "P5"})
    return jobs


def job_key(case_id, task):
    return hashlib.sha256(f"{case_id}|deterministic-v1|{task}".encode()).hexdigest()


def run_deterministic(evidence_dir, triage_path, output_folder, base_revision="det-v1"):
    """Enqueue and process all deterministic workstream jobs through the worker."""
    import asyncio

    from .worker import JobStore, Worker, PRIORITY_POLICY

    evidence_dir = Path(evidence_dir)
    triage = json.loads(Path(triage_path).read_text(encoding="utf-8"))
    output_folder = Path(output_folder)
    output_folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    store = JobStore(output_folder)
    ids = {}
    specs = build_jobs(triage, evidence_dir)
    for spec in specs:
        priority = PRIORITY_POLICY[spec["category"]][1]
        job_id, created = store.enqueue(
            spec["case_id"], base_revision, spec["task"],
            priority=priority, lane="deterministic", now=dt.datetime.now(dt.UTC),
        )
        ids[(spec["case_id"], spec["task"])] = job_id
    store.close()

    def handler(job, progress):
        progress("PREPROCESSING")
        result = deterministic_result(job, evidence_dir, triage)
        progress("VALIDATING")
        return result

    worker = Worker(output_folder, handler, workers=2, max_workers=4, lane="deterministic")
    processed = asyncio.run(worker.run_until_idle())
    worker.close()
    store = JobStore(output_folder)
    jobs = store.list_jobs()
    results = [job for job in jobs if job.get("lane") == "deterministic"]
    by_task = {}
    for job in results:
        by_task.setdefault(job["task"], []).append(job.get("result") or {})
    summary = {
        "generated_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "mode": "deterministic_only_no_gemini_calls",
        "processed": processed,
        "jobs_total": len(specs),
        "by_task": {task: len(items) for task, items in by_task.items()},
        "missing_primary_sources": by_task.get("verify_source", []),
        "historical_scans": by_task.get("ocr_scan_review", []),
        "identity_conflicts": by_task.get("identity_check", []),
        "reported_date_conflicts": by_task.get("date_check", []),
        "oversized_judgments": by_task.get("oversize_plan", []),
        "statutory_discrepancies": by_task.get("statute_diff", []),
        "statute_category_counts": {},
        "status_promotions": 0,
        "statutory_changes_approved": 0,
    }
    counts = {}
    statute_items = by_task.get("statute_diff", [])
    unique_nodes = {}
    for item in statute_items:
        node_id = item.get("id")
        categories = sorted(set(item.get("categories") or []))
        unique_nodes[node_id] = {
            "id": node_id,
            "title": item.get("title"),
            "pages": item.get("pages"),
            "categories": categories,
            "edits": item.get("edits") or [],
            "resolution": item.get("resolution"),
        }
        for category in categories:
            counts[category] = counts.get(category, 0) + 1
    summary["statute_category_counts"] = counts
    summary["statute_nodes_total"] = len(unique_nodes)
    summary["statute_label_total"] = sum(len(v["categories"]) for v in unique_nodes.values())
    summary["statute_overlapping_nodes"] = [
        {"id": node["id"], "categories": node["categories"]}
        for node in unique_nodes.values() if len(node["categories"]) > 1
    ]
    summary["unique_statute_nodes"] = list(unique_nodes.values())
    path = output_folder / "workstreams.json"
    path.write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    path.chmod(0o600)
    statute_path = output_folder / "statute-discrepancies.json"
    statute_path.write_text(
        json.dumps(
            {
                "generated_utc": summary["generated_utc"],
                "nodes_total": len(unique_nodes),
                "labels_total": summary["statute_label_total"],
                "overlapping_nodes": summary["statute_overlapping_nodes"],
                "category_counts": counts,
                "approval_state": "NOT_APPROVED_PROPOSED_REFERENCE_UNCHANGED",
                "nodes": list(unique_nodes.values()),
            },
            indent=1, ensure_ascii=False,
        ) + "\n",
        encoding="utf-8",
    )
    statute_path.chmod(0o600)
    store.close()
    return summary