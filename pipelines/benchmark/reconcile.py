#!/usr/bin/env python3
"""Reconcile benchmark and legal-pilot reservations across shared ledgers.

Reads the immutable historical ledgers and result files; it never deletes or
rewrites reservations.  Output explains every benchmark reservation, explicitly
identifies orphan reservations and report-level reuse, and reports combined
usage across the same Google project for both UTC and Pacific quota windows.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pipelines.benchmark.common import (  # type: ignore
        DEFAULT_OUT, utc_now, write_private,
    )
    from pipelines.automation.quota import QuotaManager  # type: ignore
else:
    from .common import DEFAULT_OUT, utc_now, write_private
    from pipelines.automation.quota import QuotaManager


def _load_logs(out: Path) -> dict[str, str]:
    groups = {}
    for name, label in (
        ("run.log", "initial_suite_run"),
        ("retry1.log", "retry_run_1"),
        ("retry2.log", "retry_run_2"),
    ):
        path = out / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for task in data.get("tasks") or []:
            key = task.get("task_key")
            if key:
                groups[key] = label
    return groups


def _result_index(out: Path) -> dict[str, dict]:
    index = {}
    for base in ("results", "archive", "long_context", "reliability"):
        folder = out / base
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.json")):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(item, dict):
                continue
            key = item.get("quota_key") or item.get("task_key")
            if not key:
                continue
            # Prefer the canonical location: results, long_context/results, reliability/results, archive.
            rel = path.relative_to(out).as_posix()
            if key not in index or "results/" in rel and "archive/" not in rel:
                index[key] = {"path": rel, "result": item}
    return index


def _reliability_trial_keys(out: Path) -> set[str]:
    path = out / "reliability_evaluation.json"
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    keys = set()
    for entry in (data.get("models") or {}).values():
        for trial in entry.get("trials") or []:
            if trial.get("task_key"):
                keys.add(trial["task_key"])
    return keys


def _read_ledger(path: Path) -> dict:
    if not path.is_file():
        return {"events": [], "calls": [], "missing_events": []}
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        events = [dict(row) for row in db.execute(
            "SELECT key, ts, day, provider_day, role, model, tokens, cost_inr "
            "FROM quota_events ORDER BY ts, key"
        )]
        calls = [dict(row) for row in db.execute("SELECT key, day, role FROM calls ORDER BY key")]
    finally:
        db.close()
    event_keys = {row["key"] for row in events}
    missing = [row["key"] for row in calls if row["key"] not in event_keys]
    return {"events": events, "calls": calls, "missing_events": missing}


def _event_moment(event: dict) -> str:
    return dt.datetime.fromtimestamp(float(event.get("ts") or 0), tz=dt.UTC).isoformat(timespec="seconds")


def reconcile(out: Path, production_folder: Path | None = None,
              now: dt.datetime | None = None) -> dict:
    out = Path(out)
    production_folder = Path(production_folder) if production_folder else None
    now = now or dt.datetime.now(dt.UTC)
    benchmark_ledger = _read_ledger(out / "usage.sqlite")
    results = _result_index(out)
    log_groups = _load_logs(out)
    reliability_keys = _reliability_trial_keys(out)
    reliability_new_keys = set()
    reliability_path = out / "reliability" / "results"
    if reliability_path.is_dir():
        for path in reliability_path.glob("*.json"):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                key = item.get("quota_key") or item.get("task_key")
                if key:
                    reliability_new_keys.add(key)
            except (OSError, ValueError):
                pass
    long_context_keys = set()
    lc_path = out / "long_context" / "results"
    if lc_path.is_dir():
        for path in lc_path.glob("*.json"):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                key = item.get("quota_key") or item.get("task_key")
                if key:
                    long_context_keys.add(key)
            except (OSError, ValueError):
                pass

    # Group core attempts by model+fixture+mode in chronological order to flag retries.
    core_groups: dict[tuple, list[dict]] = {}
    for event in benchmark_ledger["events"]:
        key = event["key"]
        if key in results:
            result = results[key]["result"]
            if ("archive" in results[key]["path"] or key in long_context_keys
                    or key in reliability_new_keys):
                continue
            core_groups.setdefault(
                (result.get("model_id"), result.get("fixture_id"), result.get("mode")), []
            ).append(event)
    retry_keys = set()
    for group in core_groups.values():
        group.sort(key=lambda item: float(item.get("ts") or 0))
        for event in group[1:]:
            retry_keys.add(event["key"])

    entries = []
    for index, event in enumerate(benchmark_ledger["events"], 1):
        key = event["key"]
        found = results.get(key)
        result = found["result"] if found else None
        path = found["path"] if found else None
        if path and path.startswith("archive/"):
            category = "pilot_archive"
        elif key in long_context_keys:
            category = "long_context"
        elif key in reliability_new_keys:
            category = "reliability_repeat_new"
        elif path and path.startswith("results/"):
            category = "core_benchmark"
        elif result is None:
            category = "orphan_reservation"
        else:
            category = "other_result"
        success = bool(
            result and result.get("http_status") == 200
            and result.get("schema_valid") is True
            and result.get("availability_status") in (
                "LIVE_SCHEMA_COMPATIBLE", "LIVE_TEXT_ONLY", None
            )
        )
        error_class = (result or {}).get("error_class")
        if result is None:
            outcome = "ORPHANED_NO_RESULT"
            explanation = (
                "Reserved in the benchmark ledger but no result, checkpoint or response "
                "exists; treated as interrupted/cancelled before a response was recorded "
                "and never redispatched. It still counts against the shared budget."
            )
        elif success:
            outcome = "SUCCESS"
            explanation = "HTTP 200 with schema-valid output."
        else:
            outcome = "FAILED"
            explanation = (
                f"HTTP {result.get('http_status')}; error={error_class}; "
                f"availability={result.get('availability_status')}."
            )
        reused_reports = []
        if key in reliability_keys:
            if category == "core_benchmark":
                reused_reports.append("reliability_repeat_reused_core_trial")
            elif category == "reliability_repeat_new":
                reused_reports.append("reliability_repeat_new_trial")
        entries.append({
            "reservation_number": index,
            "key": key,
            "reserved_utc": _event_moment(event),
            "utc_day": event.get("day"),
            "provider_day": event.get("provider_day"),
            "model": event.get("model"),
            "role": event.get("role"),
            "tokens_reserved": event.get("tokens"),
            "cost_inr": event.get("cost_inr") or 0,
            "run_group": log_groups.get(
                key,
                ("manual_retry_3" if key in retry_keys else "other"),
            ),
            "is_retry_attempt": key in retry_keys,
            "category": category,
            "result_path": path,
            "http_status": (result or {}).get("http_status"),
            "availability_status": (result or {}).get("availability_status"),
            "error_class": error_class,
            "outcome": outcome,
            "success": success,
            "explicit_retry_count": (result or {}).get("retry_count"),
            "latency_ms": (result or {}).get("latency_ms"),
            "input_tokens": (result or {}).get("input_tokens"),
            "output_tokens": (result or {}).get("output_tokens"),
            "thinking_tokens": (result or {}).get("thinking_tokens"),
            "reused_in_reports": reused_reports,
            "explanation": explanation,
        })

    success_count = sum(1 for e in entries if e["outcome"] == "SUCCESS")
    failed_count = sum(1 for e in entries if e["outcome"] == "FAILED")
    orphan_count = sum(1 for e in entries if e["outcome"] == "ORPHANED_NO_RESULT")
    category_counts = {}
    for entry in entries:
        category_counts[entry["category"]] = category_counts.get(entry["category"], 0) + 1
    timeout_entries = [
        e["key"] for e in entries
        if any(word in str(e.get("error_class") or "") for word in ("TIMEOUT", "Timeout", "TRANSPORT"))
    ]
    orphan_entries = [e["key"] for e in entries if e["outcome"] == "ORPHANED_NO_RESULT"]
    pilot_archive = [e["key"] for e in entries if e["category"] == "pilot_archive"]
    reused_core = [
        e["key"] for e in entries
        if "reliability_repeat_reused_core_trial" in e["reused_in_reports"]
    ]
    report_trials = [e for e in entries if e["category"] in (
        "core_benchmark", "long_context", "reliability_repeat_new"
    )]

    # Cross-ledger usage: benchmark and legal-pilot are one Google project.
    production = Path(production_folder) if production_folder else None
    production_ledger = _read_ledger(production / "usage.sqlite") if production else {"events": [], "calls": [], "missing_events": []}
    all_events = {}
    for source, ledger in (("production", production_ledger), ("benchmark", benchmark_ledger)):
        for event in ledger["events"]:
            key = event["key"]
            if key in all_events:
                all_events[key]["sources"].append(source)
                all_events[key]["tokens"] = max(all_events[key]["tokens"], int(event.get("tokens") or 0))
            else:
                all_events[key] = {
                    "key": key, "ts": float(event.get("ts") or 0),
                    "utc_day": event.get("day"), "provider_day": event.get("provider_day"),
                    "model": event.get("model"), "role": event.get("role"),
                    "tokens": int(event.get("tokens") or 0), "sources": [source],
                }
    combined_by_utc_day: dict[str, dict] = {}
    combined_by_provider_day: dict[str, dict] = {}
    combined_by_model: dict[str, dict] = {}
    for event in all_events.values():
        for bucket, key_name in ((combined_by_utc_day, "utc_day"),
                                 (combined_by_provider_day, "provider_day")):
            day = event.get(key_name)
            slot = bucket.setdefault(day, {"requests": 0, "tokens": 0, "production": 0,
                                           "benchmark": 0, "models": {}})
            slot["requests"] += 1
            slot["tokens"] += event["tokens"]
            for source in event["sources"]:
                slot[source] += 1
            model = event.get("model") or "unknown"
            slot["models"][model] = slot["models"].get(model, 0) + 1
        slot = combined_by_model.setdefault(event.get("model") or "unknown", {
            "requests": 0, "tokens": 0, "production": 0, "benchmark": 0,
        })
        slot["requests"] += 1
        slot["tokens"] += event["tokens"]
        for source in event["sources"]:
            slot[source] += 1

    quota_config = {}
    if production and (production / "quota-config.json").is_file():
        try:
            quota_config = json.loads((production / "quota-config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            quota_config = {}
    ceiling = int((quota_config.get("shared") or {}).get("requests_per_day") or 8)
    manager = QuotaManager(production, create=False) if production and (production / "quota-config.json").is_file() else None
    remaining_snapshot = manager.remaining(now) if manager else None
    today = now.astimezone(dt.UTC).date().isoformat()
    used_today = sum(1 for e in all_events.values() if e.get("utc_day") == today)
    remaining_today = max(0, ceiling - used_today)
    next_utc = dt.datetime.combine(now.astimezone(dt.UTC).date() + dt.timedelta(days=1), dt.time(0, 0), tzinfo=dt.UTC)
    local_now = now.astimezone(dt.timezone(dt.timedelta(hours=-8)))  # unused; provider reset computed from config
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo((quota_config.get("provider_reset") or {}).get("timezone") or "America/Los_Angeles")
    except Exception:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/Los_Angeles")
    local = now.astimezone(tz)
    next_local = local.date() + dt.timedelta(days=1)
    provider_reset_at = dt.datetime.combine(next_local, dt.time(0, 0), tzinfo=tz).astimezone(dt.UTC)

    report_trials_ok = sum(1 for e in report_trials if e["outcome"] == "SUCCESS")
    report_trials_failed = sum(1 for e in report_trials if e["outcome"] == "FAILED")
    return {
        "reconciled_utc": utc_now(),
        "benchmark_ledger": str(out / "usage.sqlite"),
        "production_ledger": str(production / "usage.sqlite") if production else None,
        "summary": {
            "reservations_total": len(entries),
            "with_result": len(entries) - orphan_count,
            "successes": success_count,
            "failures": failed_count,
            "orphans_without_result": orphan_count,
            "categories": category_counts,
            "reported_trials_model_comparison": len(report_trials),
            "reported_successes": report_trials_ok,
            "reported_failures": report_trials_failed,
            "retry_attempts": len(retry_keys),
            "retry_reservations_total": sum(1 for e in entries if e.get("is_retry_attempt")),
            "retry_reservations_in_logged_retry_runs": sum(
                1 for e in entries if str(e.get("run_group", "")).startswith("retry")
            ),
            "explicit_internal_retry_count_sum": sum(
                int(e.get("explicit_retry_count") or 0) for e in entries
            ),
            "timeout_reservations": len(timeout_entries),
            "timeout_keys": timeout_entries,
            "orphan_keys": orphan_entries,
            "pilot_archive_keys": pilot_archive,
            "duplicate_report_reuse_keys": reused_core,
            "duplicate_report_reuse_count": len(reused_core),
            "reliability_trial_slots": len(reliability_keys),
            "reliability_new_reservations": len(reliability_new_keys),
        },
        "unaccounted": [
            {
                "key": key,
                "kind": ("pilot_archive_result_excluded_from_comparison"
                         if key in pilot_archive else "orphan_reservation_no_result"),
                "entry": next((e for e in entries if e["key"] == key), None),
            }
            for key in (orphan_entries + pilot_archive)
        ],
        "retries": {
            "keys": sorted(retry_keys),
            "reservations_in_retry_runs": [
                {"key": e["key"], "run_group": e["run_group"], "model": e["model"],
                 "outcome": e["outcome"]} for e in entries
                if str(e.get("run_group", "")).startswith("retry")
            ],
            "note": (
                "Retry runs are explicit new content-addressed reservations after technical/schema "
                "failures; each consumes budget. Internal max_retries was zero (explicit retry_count=0); "
                "text-mode probes after HTTP 400 are recorded within the same run."
            ),
        },
        "cancellations": {
            "orphan_reservations": orphan_entries,
            "note": "No result or checkpoint exists for these reservations; classified as interrupted/cancelled before response and never redispatched.",
        },
        "duplicate_accounting": {
            "reused_core_keys": reused_core,
            "reliability_slots": len(reliability_keys),
            "reliability_new_reservations": len(reliability_new_keys),
            "note": (
                "The reliability report has 4 trial slots but only 2 new reservations: the first "
                "trial for each repeated model reuses its core benchmark result key. Count unique "
                "reservation keys for budget; never add reliability slot counts to reservation totals."
            ),
        },
        "entries": entries,
        "cross_ledger": {
            "combined_events": len(all_events),
            "by_utc_day": combined_by_utc_day,
            "by_provider_day": combined_by_provider_day,
            "by_model": combined_by_model,
            "project_scope_note": (
                "Benchmark and legal-pilot ledgers are in the same Google API key/project scope; "
                "shared project RPD is not additive. Historical reservations are preserved."
            ),
        },
        "effective_budget": {
            "utc_day": today,
            "internal_global_ceiling": ceiling,
            "used_today_all_ledgers": used_today,
            "requests_remaining_today": remaining_today,
            "provider_day": now.astimezone(tz).date().isoformat(),
            "next_utc_window_utc": next_utc.isoformat(),
            "next_provider_window_utc": provider_reset_at.isoformat(),
            "production_remaining_snapshot": remaining_snapshot,
            "authorized_ceiling_32_would_be_exceeded": used_today > 32,
            "excess_over_32_today": max(0, used_today - 32),
            "note": (
                "Shared ledger enforcement uses unique reservation keys across all member ledgers; "
                "production and benchmark reservations consume the same daily ceiling."
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--production", type=Path,
                        default=Path.home() / ".lexgraph-evidence" / "phase5b5")
    parser.add_argument("--write", action="store_true", default=True)
    args = parser.parse_args()
    report = reconcile(args.out, args.production)
    write_private(args.out / "reconciliation.json", report)
    print(json.dumps({
        "summary": report["summary"],
        "effective_budget": report["effective_budget"],
        "reconciled_utc": report["reconciled_utc"],
        "reconciliation_file": str(args.out / "reconciliation.json"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
