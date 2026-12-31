"""Private operations snapshot for the local dashboard (no judgment text)."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from .quota import QuotaManager


def _parse(text):
    if not text:
        return None
    try:
        stamp = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.UTC)
        return stamp.astimezone(dt.UTC)
    except ValueError:
        return None


def _jobs_snapshot(folder: Path):
    path = folder / "jobs.sqlite"
    result = {
        "queue_size": 0, "active_workers": 0, "pending_jobs": 0,
        "completed_jobs": 0, "flagged_jobs": 0, "failed_jobs": 0,
        "retry_wait_jobs": 0, "by_state": {}, "by_lane": {},
        "processing_time_seconds": {"avg": None, "p95": None, "samples": 0},
        "cases_per_hour": 0.0, "retry_rate": 0.0,
        "estimated_completion_hours": None, "estimated_completion_utc": None,
    }
    if not path.is_file():
        return result
    now = dt.datetime.now(dt.UTC)
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute("SELECT * FROM jobs")]
    by_state, by_lane = {}, {}
    durations = []
    active_owners = set()
    attempts = retries = 0
    completed_rows = []
    for row in rows:
        state = row["state"]
        by_state[state] = by_state.get(state, 0) + 1
        lane = row.get("lane") or "deterministic"
        by_lane[lane] = by_lane.get(lane, 0) + 1
        attempts += int(row.get("attempt") or 0)
        retries += max(0, int(row.get("attempt") or 0) - 1)
        if state in ("PREPROCESSING", "WRITING", "VALIDATING", "AUDITING", "REPAIRING"):
            expires = _parse(row.get("lease_expires"))
            if expires and expires > now and row.get("lease_owner"):
                active_owners.add(row["lease_owner"])
        if state == "COMPLETED":
            completed_rows.append(row)
            started = _parse(row.get("started_at")) or _parse(row.get("created_at"))
            ended = _parse(row.get("updated_at"))
            if started and ended and ended >= started:
                durations.append((ended - started).total_seconds())
    completed = by_state.get("COMPLETED", 0)
    pending = by_state.get("PENDING", 0) + by_state.get("RETRY_WAIT", 0)
    queue_size = len(rows) - completed - by_state.get("FLAGGED", 0) - by_state.get("FAILED", 0)
    durations_sorted = sorted(durations)
    p95 = None
    if durations_sorted:
        p95 = durations_sorted[max(0, math.ceil(0.95 * len(durations_sorted)) - 1)]
    cases_per_hour = 0.0
    if completed_rows:
        starts = [
            _parse(row.get("started_at")) or _parse(row.get("created_at"))
            for row in completed_rows
        ]
        ends = [_parse(row.get("updated_at")) for row in completed_rows]
        starts = [s for s in starts if s]
        ends = [e for e in ends if e]
        if starts and ends:
            span = max((max(ends) - min(starts)).total_seconds(), 1.0)
            cases_per_hour = completed / (span / 3600.0)
    eta_hours = None
    eta_utc = None
    if pending and cases_per_hour > 0:
        eta_hours = pending / cases_per_hour
        eta_utc = (now + dt.timedelta(hours=eta_hours)).isoformat(timespec="seconds")
    result.update({
        "queue_size": max(0, queue_size),
        "active_workers": len(active_owners),
        "pending_jobs": pending,
        "completed_jobs": completed,
        "flagged_jobs": by_state.get("FLAGGED", 0),
        "failed_jobs": by_state.get("FAILED", 0),
        "retry_wait_jobs": by_state.get("RETRY_WAIT", 0),
        "by_state": by_state,
        "by_lane": by_lane,
        "processing_time_seconds": {
            "avg": sum(durations) / len(durations) if durations else None,
            "p95": p95,
            "samples": len(durations),
        },
        "cases_per_hour": cases_per_hour,
        "retry_rate": retries / attempts if attempts else 0.0,
        "estimated_completion_hours": eta_hours,
        "estimated_completion_utc": eta_utc,
    })
    return result


def _cache_snapshot(folder: Path):
    stage_hits = stage_misses = 0
    path = folder / "stage-cache.sqlite"
    if path.is_file():
        try:
            with closing(sqlite3.connect(path, timeout=30)) as db, db:
                for kind, value in db.execute("SELECT kind,value FROM stage_cache_metrics"):
                    if kind == "hits":
                        stage_hits = int(value)
                    elif kind == "misses":
                        stage_misses = int(value)
        except sqlite3.Error:
            pass
    response_hits = response_misses = 0
    path = folder / "metrics.sqlite"
    if path.is_file():
        try:
            with closing(sqlite3.connect(path, timeout=30)) as db, db:
                values = {k: int(v) for k, v in db.execute("SELECT key,value FROM metrics")}
            response_hits = values.get("response_cache_hits", 0)
            response_misses = values.get("response_cache_misses", 0)
        except sqlite3.Error:
            pass
    hits = stage_hits + response_hits
    misses = stage_misses + response_misses
    return {
        "hit_rate": hits / (hits + misses) if hits + misses else None,
        "hits": hits, "misses": misses,
        "stage": {"hits": stage_hits, "misses": stage_misses},
        "response": {"hits": response_hits, "misses": response_misses},
    }


def _tokens(folder: Path):
    path = folder / "gemini-usage.jsonl"
    per_model = {}
    totals = {"responses": 0, "prompt_tokens": 0, "candidate_tokens": 0, "thought_tokens": 0}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            model = row.get("model", "unknown")
            entry = per_model.setdefault(model, {"responses": 0, "prompt_tokens": 0,
                                                 "candidate_tokens": 0, "thought_tokens": 0})
            entry["responses"] += 1
            for key in ("prompt_tokens", "candidate_tokens", "thought_tokens"):
                value = int(row.get(key) or 0)
                entry[key] += value
                totals[key] += value
            totals["responses"] += 1
    return {"totals": totals, "per_model": per_model}


def _models(folder: Path, now=None):
    availability = {}
    verification = folder / "model-catalogue-verification.json"
    if verification.is_file():
        try:
            data = json.loads(verification.read_text(encoding="utf-8"))
            for model, entry in (data.get("models") or {}).items():
                availability[model] = {
                    "available": bool(entry.get("available")),
                    "compatible": bool(entry.get("compatible")),
                    "structured_json_supported": bool(entry.get("structured_json_supported")),
                    "free_tier": entry.get("free_tier"),
                }
        except (OSError, ValueError):
            pass
    breaker = {}
    health_path = folder / "model-health.json"
    now = now or dt.datetime.now(dt.UTC)
    if health_path.is_file():
        try:
            health = json.loads(health_path.read_text(encoding="utf-8"))
            for model, entry in health.items():
                until = _parse(entry.get("unavailable_until"))
                breaker[model] = {
                    "consecutive_failures": entry.get("consecutive_failures", 0),
                    "unavailable_until": entry.get("unavailable_until"),
                    "state": "open" if until and until > now else "closed_or_cooldown_expired",
                    "last_failure": entry.get("last_failure"),
                    "last_success": entry.get("last_success"),
                }
        except (OSError, ValueError):
            pass
    return {"availability": availability, "circuit_breakers": breaker}


def _vps(folder=None):
    memory = {}
    try:
        lines = Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = ()
    for line in lines:
        key, _, value = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            parts = value.split()
            if len(parts) == 2 and parts[0].isdecimal() and parts[1] == "kB":
                memory[key] = int(parts[0]) * 1024
    total_mem, available_mem = memory.get("MemTotal"), memory.get("MemAvailable")
    if total_mem is None or (available_mem is not None and available_mem > total_mem):
        available_mem = None
    try:
        load = os.getloadavg()
    except (AttributeError, OSError):
        load = None
    cores = os.cpu_count() or 1
    volume = Path(folder or ".").resolve()
    while not volume.exists() and volume != volume.parent:
        volume = volume.parent
    disk = shutil.disk_usage(volume)
    return {
        "cpu_cores": cores,
        "load_average": {k: round(load[i], 2) if load else None
                         for i, k in enumerate(("1m", "5m", "15m"))},
        "load_pct_of_cores": round(load[0] * 100.0 / cores, 1) if load else None,
        "ram_total_bytes": total_mem,
        "ram_available_bytes": available_mem,
        "ram_used_pct": (round(100.0 * (total_mem - available_mem) / total_mem, 1)
                         if total_mem and available_mem is not None else None),
        "disk_total_bytes": disk.total,
        "disk_used_bytes": disk.used,
        "disk_free_bytes": disk.free,
        "disk_used_pct": round(100.0 * disk.used / disk.total, 1) if disk.total else None,
    }


def snapshot(folder, quota_folder=None, now=None):
    folder = Path(folder)
    quota_dir = Path(quota_folder) if quota_folder else folder
    queue = _jobs_snapshot(folder)
    cache = _cache_snapshot(folder)
    tokens = _tokens(folder)
    models = _models(folder, now)
    try:
        quota_state = QuotaManager(quota_dir, create=False).remaining()
        quota_config = QuotaManager(quota_dir, create=False).config
    except (OSError, sqlite3.Error):
        quota_state = {}
        quota_config = {}
    benchmarks = None
    bench_path = folder / "benchmarks.json"
    if bench_path.is_file():
        try:
            benchmarks = json.loads(bench_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            benchmarks = None
    return {
        "generated_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "queue": queue,
        "cache": cache,
        "tokens": tokens,
        "quota": {
            "remaining": quota_state,
            "configured": {
                "shared": quota_config.get("shared"),
                "concurrency": quota_config.get("concurrency"),
                "expenditure_ceiling": quota_config.get("expenditure_ceiling"),
            },
        },
        "models": models,
        "vps": _vps(folder),
        "benchmarks": benchmarks,
    }
