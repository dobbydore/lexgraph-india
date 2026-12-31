"""Read-only 50-case inventory. Never dispatch a task, open a provider, or grant review."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from . import evidence, indexed, metadata, privacy
from .audit_replay import require
from . import agents, audit_sources
from .review_export import CASES, MAC, safe_code
from pipelines.cases import review


def prior_task_cases(store):
    """A rejected writer can leave task files without a validated checkpoint."""
    cases = set()
    tasks = store / "tasks"
    require(not tasks.is_symlink(), "READINESS_INVALID_TASK_STORE")
    if not tasks.exists():
        return cases
    require(tasks.is_dir(), "READINESS_INVALID_TASK_STORE")
    for path in tasks.iterdir():
        if path.suffix != ".json":
            continue
        require(not path.is_symlink() and path.is_file()
                and path.stat().st_size <= agents.MAX_INPUT * 4, "READINESS_INVALID_TASK")
        envelope = review.read_json(path)
        require(isinstance(envelope, dict) and envelope.pop("request_id", None) == path.stem
                and review.digest(envelope) == path.stem, "READINESS_TASK_DIGEST_MISMATCH")
        case_id = envelope["input"]["source"]["case_id"]
        require(isinstance(case_id, str) and bool(case_id.strip()), "READINESS_TASK_CASE_MISSING")
        cases.add(case_id)
    return cases


def classify(row, jobs, store, *, prior_cases=None):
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
    if prior_cases is None:
        prior_cases = prior_task_cases(store)
    if cid in prior_cases:
        return dict(out, decision="PRIOR_OR_PARTIAL_WORK", reason="EXISTING_TASK_REVIEW_REQUIRED")
    job = jobs[cid]
    try:
        record = metadata.preflight_job(job, cid)
        packet = evidence.packet(job)
        out["packet_bytes"] = len(json.dumps(packet, ensure_ascii=False).encode())
        screen = privacy.screen_packet(packet)
        out["redactions"] = screen.redactions
        index, view = indexed.indexed_source(job, screen, record)
        policy = audit_sources.writer_policy(index) if audit_sources.boundary_info(index)["ok"] else None
        plan = out["size_plan"] = indexed.size_plan(view, index["document_chars"], policy=policy)
        if plan["writer_headroom"] < 0:
            return dict(out, decision="SIZE_BLOCKED", reason="CONTEXT_TOO_LONG")
        if plan["baseline"]["estimated_headroom"] < 0:
            return dict(out, decision="SIZE_REVIEW", reason="PROJECTED_CONTEXT_TOO_LONG")
        if plan["stress"]["estimated_headroom"] < 0:
            return dict(out, decision="SIZE_CAUTION", reason="STRESS_ESTIMATE_OVER_LIMIT")
        audit_sources.require_boundary(index)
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
    prior = prior_task_cases(store)
    result = [classify(row, jobs, store, prior_cases=prior) for row in rows]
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
