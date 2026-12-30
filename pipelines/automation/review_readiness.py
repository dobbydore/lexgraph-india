"""Read-only 50-case inventory. Never dispatch a task, open a provider, or grant review."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from . import evidence, indexed, metadata, privacy
from .audit_replay import require
from .review_export import CASES, MAC, safe_code
from pipelines.cases import review


def classify(row, jobs, store):
    cid = row["id"]
    out = {"case_id": cid, "source_state": row["state"]}
    if cid == review.PILOT_CASE:
        return dict(out, decision="LEGACY_PILOT")
    if cid == MAC:
        return dict(out, decision="TERMINAL_REVIEW")
    if cid in CASES:
        return dict(out, decision="PRIOR_MACHINE_REVIEW")
    checkpoints = (("pending-audit-disputes", ".json"), ("repair-state", ".json"),
                   ("audit-history", ".jsonl"), ("validated-writers", ".json"))
    if any((store / d / (cid + ext)).exists() for d, ext in checkpoints):
        return dict(out, decision="PRIOR_OR_PARTIAL_WORK")
    if row["state"] != "SOURCE_VERIFIED" or cid not in jobs:
        return dict(out, decision="SOURCE_BLOCKED")
    job = jobs[cid]
    try:
        record = metadata.preflight_job(job, cid)
        packet = evidence.packet(job)
        out["packet_bytes"] = len(json.dumps(packet, ensure_ascii=False).encode())
        screen = privacy.screen_packet(packet)
        out["redactions"] = screen.redactions
        index, view = indexed.indexed_source(job, screen, record)
        plan = out["size_plan"] = indexed.size_plan(view, index["document_chars"])
        if plan["writer_headroom"] < 0:
            return dict(out, decision="SIZE_BLOCKED", reason="CONTEXT_TOO_LONG")
        if plan["baseline"]["estimated_headroom"] < 0:
            return dict(out, decision="SIZE_REVIEW", reason="PROJECTED_CONTEXT_TOO_LONG")
        if plan["stress"]["estimated_headroom"] < 0:
            return dict(out, decision="SIZE_CAUTION", reason="STRESS_ESTIMATE_OVER_LIMIT")
    except privacy.ScreenBlocked:
        return dict(out, decision="PRIVACY_REVIEW")
    except (ValueError, KeyError, OSError, TypeError, AttributeError, IndexError) as err:
        return dict(out, decision="SIZE_BLOCKED" if str(err) == "CONTEXT_TOO_LONG" else "PREFLIGHT_BLOCKED",
                    reason=safe_code(err))
    return dict(out, decision="OFFLINE_PREFLIGHT_PASSED")


def inventory(rows, jobs, store):
    ids = {row["id"] for row in rows}
    expected = {row["id"] for row in review.read_json(review.REGISTRY)["cases"]}
    require(len(rows) == len(ids) == 50 and ids == expected and set(jobs) <= ids,
            "READINESS_REGISTRY_MISMATCH")
    result = [classify(row, jobs, store) for row in rows]
    return {"counts": dict(Counter(r["decision"] for r in result)), "cases": result,
            "central_inland": next(r for r in result if r["case_id"] == "CASE_1986_SC_CENTRAL_INLAND"),
            "release_eligible": False, "generation_authorized": False,
            "scope": "Source, existing work, metadata, indexed writer sizing, estimated audit/repair sizes and privacy. "
                     "Citation, full validation, actual request, worker, quota and token gates still apply."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    parser.add_argument("--ledger", action="append", type=Path, required=True)
    args = parser.parse_args()
    if not args.store.is_dir() or not args.evidence_dir.is_dir() or not (args.store/"audit-history").is_dir():
        parser.error("Expected existing private evidence and audit-history directories")
    rows, jobs = evidence.sources(args.evidence_dir, args.ledger)
    print(json.dumps(inventory(rows, jobs, args.store), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
