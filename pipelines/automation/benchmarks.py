"""Synthetic benchmarks for the private worker and fault scenarios.

Simulated timings are clearly labelled; they measure SQLite/asyncio queue
overhead and synthetic handler time, NOT live Gemini API latency.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import tempfile
import time
from pathlib import Path

from . import cache, model_router, quota as quota_mod, worker as worker_mod


def _handler_factory(delay):
    def handler(job, progress):
        progress("PREPROCESSING")
        progress("VALIDATING")
        time.sleep(delay)
        return {"simulated": True, "case_id": job["case_id"]}
    return handler


def run_queue_benchmark(job_count, concurrency, *, handler_delay=0.001, folder=None):
    base = Path(folder) if folder else Path(tempfile.mkdtemp(prefix="lexgraph-bench-"))
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    store = worker_mod.JobStore(base)
    now = dt.datetime.now(dt.UTC)
    for index in range(job_count):
        category = ("P5", "P4", "P3", "P2", "P1")[index % 5]
        store.enqueue(
            f"SYNTH_{index:05d}", "bench-v1", "review",
            priority=worker_mod.PRIORITY_POLICY[category][1],
            lane="deterministic", now=now,
        )
    store.close()
    worker = worker_mod.Worker(
        base, _handler_factory(handler_delay), workers=concurrency,
        max_workers=concurrency, adaptive=False, lane="deterministic",
    )
    started = time.perf_counter()
    processed = asyncio.run(worker.run_until_idle())
    elapsed = time.perf_counter() - started
    store = worker_mod.JobStore(base)
    counts = store.counts()
    store.close()
    worker.close()
    return {
        "jobs": job_count,
        "concurrency": concurrency,
        "processed": processed,
        "completed": counts.get("COMPLETED", 0),
        "elapsed_seconds": round(elapsed, 4),
        "jobs_per_second": round(job_count / elapsed, 1) if elapsed > 0 else None,
        "handler_delay_seconds": handler_delay,
        "simulated": True,
        "note": "Synthetic queue/handler timing only; no Gemini calls were made.",
    }


def fault_scenarios():
    results = {}
    now = dt.datetime(2026, 12, 28, 12, 0, tzinfo=dt.UTC)

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        store = worker_mod.JobStore(folder)
        job_id, _ = store.enqueue("CASE_CRASH", "rev1", "review", now=now)
        store.claim("w1", lease_seconds=5, now=now)
        store.set_state(job_id, "w1", "WRITING", checkpoint={"stage": "writer"},
                        now=now, lease_seconds=5)
        recovered = store.recover_expired(now + dt.timedelta(seconds=6))
        job = store.get(job_id)
        results["crash_interrupted_stale_lease_recovery"] = (
            recovered == 1 and job["state"] == "PENDING"
            and job["checkpoint"] == {"stage": "writer"}
        )
        store.close()

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        store = worker_mod.JobStore(folder)
        first, created1 = store.enqueue("CASE_DUP", "rev1", "review", now=now)
        second, created2 = store.enqueue("CASE_DUP", "rev1", "review", now=now)
        results["duplicate_request_prevention"] = (
            created1 is True and created2 is False and first == second
        )
        store.close()

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        store = worker_mod.JobStore(folder)
        job_id, _ = store.enqueue("CASE_RATE", "rev1", "review", max_attempts=3, now=now)
        store.claim("w1", now=now)
        store.retry_later(job_id, "w1", "provider 503", 30, now=now)
        wait_state = store.get(job_id)["state"]
        results["provider_outage_delayed_retry"] = wait_state == "RETRY_WAIT"
        store.close()

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        cfg = quota_mod._deep_merge(quota_mod.DEFAULT_CONFIG, {
            "shared": {"requests_per_day": 1, "requests_per_minute": 8,
                       "input_tokens_per_minute": 500000, "confirmed": False}
        })
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "quota-config.json").write_text(json.dumps(cfg))
        qm = quota_mod.QuotaManager(folder, now=lambda: now)
        first = qm.reserve("a", "writer", "gemini-3.5-flash-lite", 10)
        second = qm.reserve("b", "writer", "gemini-3.5-flash-lite", 10)
        results["quota_exhaustion_stops"] = first == "NEW" and second == "DAILY_LIMIT"

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        sc = cache.StageCache(folder)
        calls = {"n": 0}

        def compute():
            calls["n"] += 1
            return {"out": calls["n"]}

        sc.get_or_compute("stage", {"case": "X"}, {"version": "v1"}, compute)
        sc.get_or_compute("stage", {"case": "X"}, {"version": "v1"}, compute)
        hit = calls["n"] == 1
        sc.get_or_compute("stage", {"case": "X"}, {"version": "v2"}, compute)
        results["cache_hit_and_version_invalidation"] = hit and calls["n"] == 2

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        verify_folder = Path(tmp)
        from tests.verify_evidence_index import write_verification
        write_verification(verify_folder)
        router = model_router.ModelRouter(verify_folder, now=lambda: now)
        router.seed_failures("gemini-3.5-flash-lite", 3, now)
        eligible = router.eligible("auditor")
        results["model_failover_circuit_breaker"] = (
            eligible and eligible[0] == "gemini-3.6-flash"
        )
    return results


def estimate_processing(jobs_per_second, request_estimates, ceilings=(8, 60)):
    estimates = {}
    for ceiling in ceilings:
        estimates[f"daily_ceiling_{ceiling}"] = {}
        for corpus in (32, 50, 2000, 43500):
            requests_low = corpus * request_estimates[0]
            requests_high = corpus * request_estimates[1]
            days_low = requests_low / ceiling
            days_high = requests_high / ceiling
            estimates[f"daily_ceiling_{ceiling}"][str(corpus)] = {
                "requests_low": requests_low,
                "requests_high": requests_high,
                "days_low": round(days_low, 2),
                "days_high": round(days_high, 2),
            }
    worker_hours = {}
    for corpus in (32, 50, 2000, 43500):
        worker_hours[str(corpus)] = round(corpus / jobs_per_second / 3600.0, 3) if jobs_per_second else None
    return {
        "assumption": "2-4 Gemini generation requests per judgment (writer+auditor+repair/failover)",
        "quota_limited_estimates": estimates,
        "synthetic_worker_only_hours": worker_hours,
    }


def run_all(output_path, job_counts=(10, 50, 100, 500, 2000),
            concurrencies=(1, 2, 4), handler_delay=0.001):
    results = []
    for count in job_counts:
        for concurrency in concurrencies:
            with tempfile.TemporaryDirectory() as tmp:
                results.append(run_queue_benchmark(
                    count, concurrency, handler_delay=handler_delay, folder=Path(tmp)
                ))
    best = {}
    for concurrency in concurrencies:
        rows = [r for r in results if r["concurrency"] == concurrency and r["jobs"] == 2000]
        if rows:
            best[concurrency] = rows[0]["jobs_per_second"]
    recommended = max(best, key=lambda k: best[k]) if best else 2
    fastest_rate = best.get(recommended) or 1.0
    payload = {
        "generated_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "simulated": True,
        "label": "Synthetic SQLite/asyncio queue benchmark; not live Gemini performance",
        "handler_delay_seconds": handler_delay,
        "results": results,
        "fault_scenarios": fault_scenarios(),
        "throughput_by_concurrency_2000": best,
        "recommended_concurrency_simulated": recommended,
        "recommended_live_concurrency": 2,
        "recommendation_note": (
            "Synthetic SQLite queue timings are noisy and show write contention above "
            "one worker on this host. Recommend 2 live concurrent workers (I/O-bound "
            "Gemini calls), adapting up to 4 only after VPS load and Google quotas are "
            "confirmed."
        ),
        "estimates": estimate_processing(fastest_rate, (2, 4)),
    }
    path = Path(output_path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return payload