#!/usr/bin/env python3
"""Controlled repeat trials for shortlisted models (Phase 5B.8A).

Uses the same isolated quota ledger as the core benchmark, stores repeats in a
separate directory so they do not contaminate the primary scorecard, and reports
sample sizes explicitly (no p95 claims from small n).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pipelines.benchmark.common import DEFAULT_OUT, get_api_key, utc_now, write_private  # type: ignore
    from pipelines.benchmark.benchmark_models import (  # type: ignore
        ensure_quota, execute_task, load_catalogue, load_fixtures,
    )
    from pipelines.benchmark.evaluate_models import score_core_suite  # type: ignore
else:
    from .common import DEFAULT_OUT, get_api_key, utc_now, write_private
    from .benchmark_models import ensure_quota, execute_task, load_catalogue, load_fixtures
    from .evaluate_models import score_core_suite


def _trial_summary(result: dict, fixture: dict) -> dict:
    ev = None
    if isinstance(result.get("parsed_json"), dict) and result.get("schema_valid"):
        ev = score_core_suite(result["parsed_json"], fixture, result)
    return {
        "task_key": result.get("task_key"),
        "availability_status": result.get("availability_status"),
        "schema_valid": bool(result.get("schema_valid")),
        "http_status": result.get("http_status"),
        "latency_ms": result.get("latency_ms"),
        "input_tokens": result.get("input_tokens"),
        "output_tokens": result.get("output_tokens"),
        "thinking_tokens": result.get("thinking_tokens"),
        "retry_count": int(result.get("retry_count") or 0),
        "score": ev["score"] if ev else 0.0,
        "evidence_accuracy": ev["categories"]["evidence_reference_accuracy"] if ev else 0.0,
        "verdicts": {
            str(item.get("claim_id")): item.get("verdict")
            for item in (result.get("parsed_json") or {}).get("test_b", [])
            if isinstance(item, dict)
        } if ev else {},
        "flags": ev["flags"] if ev else [],
    }


def run_reliability(*, out: Path, catalogue_path: Path, models: list[str],
                    repeats: int = 1, timeout: int = 240,
                    tag: str = "repeat1") -> dict:
    from pipelines.benchmark import common
    common.require_benchmark_window()
    catalogue = load_catalogue(catalogue_path)
    quota = ensure_quota(out, catalogue)
    fixture = next(f for f in load_fixtures(None) if f["id"] == "legal_core_suite")
    rel_dir = out / "reliability"
    rel_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = out / "reliability_evaluation.json"
    prior = {}
    if path.is_file():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            for mid, entry in (old.get("models") or {}).items():
                prior[mid] = entry
        except (OSError, ValueError):
            pass
    main_results = []
    for p in sorted((out / "results").glob("*.json")):
        try:
            main_results.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    models_out = {}
    for model_id in models:
        baseline = None
        for r in main_results:
            if r.get("model_id") == model_id and r.get("fixture_id") == "legal_core_suite" \
                    and r.get("schema_valid") and r.get("mode") == "structured":
                baseline = r
                break
        trials = []
        if baseline:
            trials.append(_trial_summary(baseline, fixture))
        for index in range(1, repeats + 1):
            result = execute_task(
                model_id=model_id, fixture=fixture, mode="structured", out=rel_dir,
                quota=quota, timeout=timeout, stop_file=out / "STOP",
                api_key=get_api_key(), cache=False,
                retry_tag=f"{tag}-{index}",
            )
            trials.append(_trial_summary(result, fixture))
            write_private(path, {
                "updated_utc": utc_now(), "models": {**prior, **models_out,
                                                     model_id: {"trials": trials}},
                "quota": quota.remaining(),
            })
        latencies = [t["latency_ms"] for t in trials if isinstance(t["latency_ms"], (int, float))]
        successes = sum(1 for t in trials if t["schema_valid"])
        verdicts_identical = 0
        if trials and trials[0]["verdicts"]:
            ref = trials[0]["verdicts"]
            verdicts_identical = sum(1 for t in trials if t["verdicts"] == ref)
        scores = [float(t["score"] or 0) for t in trials]
        evidence = [float(t["evidence_accuracy"] or 0) for t in trials]
        models_out[model_id] = {
            "sample_size": len(trials),
            "requests": len(trials),
            "successful_requests": successes,
            "failed_requests": len(trials) - successes,
            "success_percentage": round(100.0 * successes / len(trials), 1) if trials else 0.0,
            "failure_rate": round(1.0 - successes / len(trials), 3) if trials else 1.0,
            "retry_rate": round(sum(1 for t in trials if t["retry_count"] > 0) / len(trials), 3)
            if trials else 0.0,
            "median_latency_ms": round(statistics.median(latencies), 1) if latencies else None,
            "json_compliance_percentage": round(100.0 * successes / len(trials), 1) if trials else 0.0,
            "consistency_identical_verdicts": verdicts_identical,
            "consistency_percentage": round(100.0 * verdicts_identical / len(trials), 1) if trials else 0.0,
            "mean_score": round(statistics.mean(scores), 2) if scores else 0.0,
            "score_range": [min(scores), max(scores)] if scores else [0.0, 0.0],
            "mean_evidence_accuracy": round(statistics.mean(evidence), 2) if evidence else 0.0,
            "evidence_accuracy_range": [min(evidence), max(evidence)] if evidence else [0.0, 0.0],
            "trials": trials,
            "note": "Small-sample controlled repeats; no p95 or general legal accuracy claim.",
        }
        prior[model_id] = models_out[model_id]
    summary = {
        "updated_utc": utc_now(),
        "models": prior,
        "quota": quota.remaining(),
        "notes": [
            "Repeats use identical prompts and model settings, temperature 0.",
            "Success is schema-valid JSON output; failures include transport, rate-limit and schema errors.",
            "Sample sizes are reported per model; no p95 claim is made.",
        ],
    }
    write_private(path, summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--catalogue", type=Path, default=DEFAULT_OUT / "catalogue.json")
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--tag", default="repeat1")
    args = parser.parse_args()
    summary = run_reliability(
        out=args.out, catalogue_path=args.catalogue, models=args.model,
        repeats=args.repeats, timeout=args.timeout, tag=args.tag,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
