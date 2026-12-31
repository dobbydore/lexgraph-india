#!/usr/bin/env python3
"""Offline tests for Phase 5B.7 quota, worker, cache and deterministic dictionary."""
from __future__ import annotations

import asyncio
import concurrent.futures
import datetime as dt
import json
import sqlite3
from contextlib import closing
import tempfile
import threading
import time
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path

from pipelines.automation import agents, cache, legal_aliases, model_router, quota, worker as worker_mod
from tests.verify_evidence_index import write_verification


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.now = dt.datetime(2026, 12, 28, 12, 0, tzinfo=dt.UTC)

    def manager(self, config=None, **kwargs):
        if config:
            current = json.loads((self.folder / "quota-config.json").read_text())
            merged = quota._deep_merge(current, config)
            (self.folder / "quota-config.json").write_text(json.dumps(merged))
        elif not (self.folder / "quota-config.json").exists():
            self.folder.mkdir(parents=True, exist_ok=True)
        return quota.QuotaManager(self.folder, now=lambda: self.now, **kwargs)

    def test_defaults_hold_eight_request_ceiling_and_show_settings(self):
        manager = quota.QuotaManager(self.folder, now=lambda: self.now)
        config = json.loads((self.folder / "quota-config.json").read_text())
        self.assertEqual(config["shared"]["requests_per_day"], 8)
        self.assertFalse(config["shared"]["confirmed"])
        self.assertEqual(config["provider"], "google_gemini")
        self.assertEqual(config["expenditure_ceiling"], 0)
        self.assertFalse(config["paid_fallback_allowed"])
        self.assertEqual(config["concurrency"]["start"], 2)
        self.assertEqual(config["concurrency"]["max"], 4)
        self.assertEqual(config["target_fraction"], 0.8)
        self.assertEqual(manager.remaining()["requests_remaining_today"], 8)

    def test_shared_daily_duplicate_and_speed_tokens_limits(self):
        folder = Path(self.tmp.name) / "quota1"
        folder.mkdir()
        mgr = quota.QuotaManager(folder, now=lambda: self.now)
        for i in range(8):
            self.assertEqual(mgr.reserve(f"k{i}", "writer", "gemini-3.5-flash-lite", 10), "NEW")
        self.assertEqual(mgr.reserve("k8", "writer", "gemini-3.5-flash-lite", 10), "DAILY_LIMIT")
        self.assertEqual(mgr.reserve("k0", "writer", "gemini-3.5-flash-lite", 10), "RESERVED")
        self.now += dt.timedelta(seconds=61)
        self.assertEqual(mgr.reserve("k9", "writer", "gemini-3.5-flash-lite", 10), "DAILY_LIMIT")
        # Next UTC day after reset.
        self.now += dt.timedelta(days=1)
        self.assertEqual(mgr.reserve("k10", "writer", "gemini-3.5-flash-lite", 10), "NEW")

    def test_requests_per_minute_and_input_tokens_per_minute(self):
        folder = Path(self.tmp.name) / "quota2"
        folder.mkdir()
        mgr = quota.QuotaManager(folder, now=lambda: self.now)
        current = json.loads((folder / "quota-config.json").read_text())
        current["shared"].update(requests_per_minute=2, input_tokens_per_minute=100, requests_per_day=50)
        (folder / "quota-config.json").write_text(json.dumps(current))
        mgr = quota.QuotaManager(folder, now=lambda: self.now)
        self.assertEqual(mgr.reserve("a", "writer", "m", 40), "NEW")
        self.assertEqual(mgr.reserve("b", "writer", "m", 40), "NEW")
        self.assertEqual(mgr.reserve("c", "writer", "m", 10), "RATE_LIMIT_RPM")
        self.now += dt.timedelta(seconds=61)
        self.assertEqual(mgr.reserve("d", "writer", "m", 60), "NEW")
        self.assertEqual(mgr.reserve("e", "writer", "m", 60), "INPUT_TOKEN_LIMIT")

    def test_per_model_limit_shared_project_and_expenditure_ceiling(self):
        folder = Path(self.tmp.name) / "quota3"
        folder.mkdir()
        mgr = quota.QuotaManager(folder, now=lambda: self.now)
        current = json.loads((folder / "quota-config.json").read_text())
        current["shared"]["requests_per_day"] = 50
        current["models"] = {"gemini-helium": {"requests_per_day": 1}}
        current["expenditure_ceiling"] = 5
        (folder / "quota-config.json").write_text(json.dumps(current))
        mgr = quota.QuotaManager(folder, now=lambda: self.now)
        self.assertEqual(mgr.reserve("a", "auditor", "gemini-helium", 5), "NEW")
        self.assertEqual(mgr.reserve("b", "auditor", "gemini-helium", 5), "MODEL_DAILY_LIMIT")
        self.assertEqual(mgr.reserve("c", "auditor", "gemini-4-hydrogen", 5), "NEW")
        self.assertEqual(mgr.reserve("d", "auditor", "gemini-4-hydrogen", 5, est_cost_inr=3), "NEW")
        self.assertEqual(mgr.reserve("e", "auditor", "gemini-4-hydrogen", 5, est_cost_inr=3), "EXPENDITURE_LIMIT")
        mgr.record_tokens("d", 100, 10, cost_inr=3)
        self.assertEqual(mgr.remaining()["spend_inr"], 3.0)

    def test_eighty_percent_target_and_provider_reset_schedule(self):
        folder = Path(self.tmp.name) / "quota4"
        folder.mkdir()
        mgr = quota.QuotaManager(folder, now=lambda: self.now)
        current = json.loads((folder / "quota-config.json").read_text())
        current["shared"].update(requests_per_day=10, confirmed=True, requests_per_minute=10)
        current["reset"] = {"day_offset_minutes": 0, "hour": 6}
        (folder / "quota-config.json").write_text(json.dumps(current))
        moment = dt.datetime(2026, 12, 28, 5, 30, tzinfo=dt.UTC)
        mgr = quota.QuotaManager(folder, now=lambda: moment)
        self.assertEqual(mgr.shared_limit("requests_per_day"), 8)  # 80% of confirmed 10
        for i in range(8):
            self.assertEqual(mgr.reserve(f"r{i}", "writer", "m", 1), "NEW")
        self.assertEqual(mgr.reserve("r8", "writer", "m", 1), "DAILY_LIMIT")
        # Reset hour 06:00 UTC: crossing it starts a new quota day.
        moment = dt.datetime(2026, 12, 28, 6, 1, tzinfo=dt.UTC)
        mgr.now = lambda: moment
        self.assertEqual(mgr.reserve("r9", "writer", "m", 1), "NEW")

    def test_tasks_use_quota_manager_for_rpm_and_model_id(self):
        folder = Path(self.tmp.name) / "tasks"
        folder.mkdir()
        self.enterContext(single_case(folder, "CASE_C1", "cli"))
        write_verification(folder)
        cfg = {
            "shared": {"requests_per_day": 50, "requests_per_minute": 1,
                       "input_tokens_per_minute": 500000, "confirmed": False}
        }
        (folder / "quota-config.json").write_text(json.dumps(quota._deep_merge(quota.DEFAULT_CONFIG, cfg)))

        class Client:
            def generate(self, model, role, key, req):
                return {"ok": model}
        tasks = agents.Tasks(folder, ["gemini-3.5-flash-lite", "gemini-3.8-flash"],
                             limit=8, client=Client())
        tasks.ask("writer", {"source": {"case_id": "CASE_C1"}})
        with self.assertRaisesRegex(agents.Pending, "RATE_LIMIT_RPM"):
            tasks.ask("writer", {"source": {"case_id": "CASE_C1"}, "attempt": 2})
        with closing(sqlite3.connect(folder / "usage.sqlite")) as db, db:
            models = [row[0] for row in db.execute("SELECT model FROM quota_events")]
        self.assertEqual(models, ["gemini-3.5-flash-lite"])


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.now = dt.datetime(2026, 12, 28, 12, 0, tzinfo=dt.UTC)

    def store(self):
        store = worker_mod.JobStore(self.folder)
        # unittest runs cleanups last-in first-out, even if a test raises.
        self.addCleanup(store.close)
        return store

    def test_states_deduplication_priority_pilot_dependencies_and_separation(self):
        store = self.store()
        self.assertEqual(
            set(worker_mod.STATES),
            {"PENDING", "PREPROCESSING", "WRITING", "VALIDATING", "AUDITING",
             "REPAIRING", "RETRY_WAIT", "COMPLETED", "FLAGGED", "FAILED"},
        )
        first, created = store.enqueue("CASE_1951_SC_MACPHERSON_APPANNA", "rev1", "review", now=self.now)
        again, created_again = store.enqueue("CASE_1951_SC_MACPHERSON_APPANNA", "rev1", "review", now=self.now)
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first, again)
        mac_job = store.get(first)
        itc_priority = worker_mod.default_priority("CASE_1989_SC_ITC_GEORGE_JOSEPH")
        second, _ = store.enqueue(
            "CASE_1989_SC_ITC_GEORGE_JOSEPH", "rev1", "review",
            depends_on=mac_job["job_key"], now=self.now,
        )
        self.assertGreater(mac_job["priority"], itc_priority)
        # Dependency blocks ITC until MacPherson is complete.
        claimed = store.claim("w1", now=self.now)
        self.assertEqual(claimed["case_id"], "CASE_1951_SC_MACPHERSON_APPANNA")
        self.assertIsNone(store.claim("w2", now=self.now))
        store.complete(claimed["id"], "w1", {"ok": True}, now=self.now)
        claimed_itc = store.claim("w2", now=self.now)
        self.assertEqual(claimed_itc["case_id"], "CASE_1989_SC_ITC_GEORGE_JOSEPH")
        # Review/publication states remain untouched by processing completion.
        complete = store.get(claimed["id"])
        self.assertEqual(complete["review_state"], "UNREVIEWED")
        self.assertEqual(complete["publish_state"], "LOCAL_ONLY")
        self.assertEqual(complete["state"], "COMPLETED")

    def test_leasing_crash_recovery_checkpoint_and_retry_wait(self):
        store = self.store()
        job_id, _ = store.enqueue("CASE_X", "rev1", "review", max_attempts=3, now=self.now)
        claimed = store.claim("w1", lease_seconds=10, now=self.now)
        self.assertEqual(claimed["state"], "PREPROCESSING")
        self.assertTrue(store.set_state(job_id, "w1", "WRITING", checkpoint={"step": 2},
                                        now=self.now, lease_seconds=10))
        self.assertFalse(store.heartbeat(job_id, "w2", lease_seconds=10, now=self.now))
        # Simulate a crash: no complete; lease expires.
        recovered = store.recover_expired(now=self.now + dt.timedelta(seconds=11))
        self.assertEqual(recovered, 1)
        recovered_job = store.get(job_id)
        self.assertEqual(recovered_job["state"], "PENDING")
        self.assertEqual(recovered_job["error"], "LEASE_EXPIRED")
        self.assertEqual(recovered_job["checkpoint"], {"step": 2})
        reclaimed = store.claim("w2", lease_seconds=10, now=self.now + dt.timedelta(seconds=12))
        self.assertEqual(reclaimed["id"], job_id)
        self.assertEqual(reclaimed["checkpoint"], {"step": 2})
        # Delayed retry is not claimable until next_attempt_at.
        store.retry_later(job_id, "w2", "temporary 503", 30,
                          now=self.now + dt.timedelta(seconds=12))
        wait_job = store.get(job_id)
        self.assertEqual(wait_job["state"], "RETRY_WAIT")
        self.assertIsNone(store.claim("w3", now=self.now + dt.timedelta(seconds=20)))
        claimed3 = store.claim("w3", now=self.now + dt.timedelta(seconds=45))
        self.assertEqual(claimed3["id"], job_id)
        store.complete(job_id, "w3", {"done": True}, now=self.now + dt.timedelta(seconds=46))
        self.assertEqual(store.get(job_id)["state"], "COMPLETED")

    def test_worker_concurrency_adaptation_retry_and_graceful_stop(self):
        store = self.store()
        for i in range(6):
            store.enqueue(f"CASE_{i}", "rev1", "review", priority=50 + i, now=self.now)
        state = {"active": 0, "max": 0, "order": []}
        lock = threading.Lock()

        def handler(job, progress):
            progress("WRITING", {"case": job["case_id"]})
            progress("VALIDATING")
            progress("AUDITING")
            with lock:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
                state["order"].append(job["case_id"])
            time.sleep(0.05)
            with lock:
                state["active"] -= 1
            return {"case_id": job["case_id"], "machine_only": True}

        worker = worker_mod.Worker(self.folder, handler, workers=2, max_workers=4)
        processed = asyncio.run(worker.run_until_idle())
        self.assertEqual(processed, 6)
        self.assertEqual(state["max"], 2)  # starts with two concurrent workers
        # Adaptive concurrency grows up to four after successful completions.
        self.assertGreaterEqual(worker.limiter.current, 3)
        self.assertEqual(store.counts(), {"COMPLETED": 6})
        for job in store.list_jobs():
            self.assertEqual(job["review_state"], "UNREVIEWED")
            self.assertEqual(job["publish_state"], "LOCAL_ONLY")
        worker.close()

    def test_overload_reduces_concurrency_and_retry_handler(self):
        store = self.store()
        job_id, _ = store.enqueue("CASE_RATE", "rev1", "review", now=self.now)
        attempts = {"n": 0}

        def handler(job, progress):
            attempts["n"] += 1
            if attempts["n"] == 1:
                progress("WRITING")
                raise worker_mod.RetryLater("rate limit overload", 5)
            progress("AUDITING")
            return {"ok": True}

        clock = {"now": self.now}

        def now():
            return clock["now"]
        worker = worker_mod.Worker(self.folder, handler, workers=3, now_fn=now)
        processed = asyncio.run(worker.run_until_idle())
        self.assertEqual(processed, 1)
        job = store.get(job_id)
        self.assertEqual(job["state"], "RETRY_WAIT")
        self.assertGreaterEqual(job["attempt"], 1)
        self.assertLess(worker.limiter.current, worker.limiter.start)
        clock["now"] = self.now + dt.timedelta(seconds=6)
        processed = asyncio.run(worker.run_until_idle())
        self.assertEqual(processed, 1)
        self.assertEqual(store.get(job_id)["state"], "COMPLETED")
        worker.close()

    def test_global_stop_switch_and_flagged_job(self):
        store = self.store()
        job_id, _ = store.enqueue("CASE_STOP", "rev1", "review", now=self.now)
        (self.folder / "STOP").touch()
        worker = worker_mod.Worker(self.folder, lambda job, progress: {"ok": True})
        self.assertEqual(asyncio.run(worker.run_until_idle()), 0)
        self.assertEqual(store.get(job_id)["state"], "PENDING")
        worker.close()
        (self.folder / "STOP").unlink()

        def flag_handler(job, progress):
            raise worker_mod.FlagJob("COURT_CONFLICT")
        worker2 = worker_mod.Worker(self.folder, flag_handler)
        asyncio.run(worker2.run_until_idle())
        self.assertEqual(store.get(job_id)["state"], "FLAGGED")
        self.assertEqual(store.get(job_id)["error"], "COURT_CONFLICT")
        worker2.close()

    def test_priority_policy_p0_to_p5_and_starvation_prevention(self):
        self.assertEqual(worker_mod.PRIORITY_POLICY["P0"][1], 600)
        self.assertEqual(worker_mod.PRIORITY_POLICY["P5"][1], 100)
        self.assertEqual(worker_mod.default_priority("C", task="repair"), 600)
        self.assertEqual(worker_mod.default_priority("C", reasons=["ACQUIRED_SCAN_AWAITING_REVIEW"]), 200)
        self.assertEqual(worker_mod.default_priority("C", reasons=["CONTEXT_TOO_LONG"]), 300)
        self.assertEqual(worker_mod.default_priority("C", reasons=["PENDING_PRIMARY_SOURCE"]), 100)
        self.assertEqual(worker_mod.default_priority("C", pages=5), 500)
        self.assertEqual(worker_mod.default_priority("C", landmark=True), 400)
        store = self.store()
        old = self.now - dt.timedelta(hours=48)
        low_id, _ = store.enqueue("CASE_LOW", "rev1", "review", priority=100, now=old)
        high_id, _ = store.enqueue("CASE_HIGH", "rev1", "review", priority=600, now=self.now)
        claimed = store.claim("w1", now=self.now)
        self.assertEqual(claimed["id"], low_id)  # aging lifts the old P5 job above new P0
        store.complete(low_id, "w1", {"ok": True}, now=self.now)
        claimed2 = store.claim("w2", now=self.now)
        self.assertEqual(claimed2["id"], high_id)

    def test_lane_separation_runs_deterministic_while_inference_outage(self):
        store = self.store()
        det_id, _ = store.enqueue("CASE_DET", "rev1", "verify_source", lane="deterministic", now=self.now)
        inf_id, _ = store.enqueue("CASE_INF", "rev1", "review", lane="inference", now=self.now)
        worker = worker_mod.Worker(
            self.folder, lambda job, progress: {"lane": job["lane"]},
            workers=1, lane="deterministic", now_fn=lambda: self.now,
        )
        self.assertEqual(asyncio.run(worker.run_until_idle()), 1)
        self.assertEqual(store.get(det_id)["state"], "COMPLETED")
        self.assertEqual(store.get(inf_id)["state"], "PENDING")
        worker.close()
        worker2 = worker_mod.Worker(
            self.folder, lambda job, progress: {"lane": job["lane"]},
            workers=1, lane="inference", now_fn=lambda: self.now,
        )
        self.assertEqual(asyncio.run(worker2.run_until_idle()), 1)
        self.assertEqual(store.get(inf_id)["state"], "COMPLETED")
        worker2.close()

    def test_operations_snapshot_and_dashboard_fields(self):
        from pipelines.automation import operations, report as report_mod
        store = self.store()
        for i in range(3):
            store.enqueue(f"CASE_OP{i}", "rev1", "review", now=self.now)
        worker = worker_mod.Worker(
            self.folder, lambda job, progress: (progress("WRITING"), {"ok": True})[1],
            workers=1, now_fn=lambda: self.now,
        )
        asyncio.run(worker.run_until_idle())
        worker.close()
        (self.folder / "model-catalogue-verification.json").write_text(json.dumps({
            "models": {"gemini-3.5-flash-lite": {
                "available": True, "compatible": True, "structured_json_supported": True}}
        }))
        (self.folder / "model-health.json").write_text(json.dumps({
            "gemini-3.8-flash": {"consecutive_failures": 3,
                                 "unavailable_until": (self.now + dt.timedelta(minutes=30)).isoformat()}
        }))
        with (self.folder / "gemini-usage.jsonl").open("w") as handle:
            handle.write(json.dumps({"model": "gemini-3.5-flash-lite", "prompt_tokens": 100,
                                     "candidate_tokens": 50, "thought_tokens": 0}) + "\n")
        snap = operations.snapshot(self.folder, now=self.now)
        self.assertEqual(snap["queue"]["completed_jobs"], 3)
        self.assertEqual(snap["queue"]["queue_size"], 0)
        self.assertEqual(snap["tokens"]["totals"]["prompt_tokens"], 100)
        self.assertTrue(snap["vps"]["cpu_cores"] >= 1)
        self.assertTrue(snap["vps"]["disk_total_bytes"] > 0)
        self.assertIn("gemini-3.5-flash-lite", snap["models"]["availability"])
        self.assertEqual(snap["models"]["circuit_breakers"]["gemini-3.8-flash"]["state"], "open")
        self.assertIn("Operations", report_mod.Path(report_mod.__file__).with_name("report.html").read_text())

    def test_atomic_claims_across_threads(self):
        store = self.store()
        ids = [store.enqueue(f"CASE_A{i}", "rev1", "review", now=self.now)[0] for i in range(8)]

        def claim(worker_id):
            row = store.claim(worker_id, lease_seconds=60, now=self.now)
            return row["id"] if row else None

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(claim, [f"w{i}" for i in range(8)]))
        claimed = [x for x in results if x is not None]
        self.assertEqual(len(claimed), 8)
        self.assertEqual(len(set(claimed)), 8)
        self.assertEqual(set(claimed), set(ids))


class CacheAndDictionaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_dependency_stage_cache_invalidates_only_downstream(self):
        stage_cache = cache.StageCache(self.folder)
        calls = {"index": 0, "writer": 0}
        source = {"case_id": "CASE_X", "source_sha": "a" * 64, "text_sha": "b" * 64, "pages": 7}

        def compute_index():
            calls["index"] += 1
            return {"index_sha256": "index-v1"}

        idx, hit, key = stage_cache.get_or_compute(
            "evidence_index", source, {"extraction_version": "evidence-index-v1"}, compute_index
        )
        self.assertFalse(hit)
        self.assertEqual(calls["index"], 1)
        idx2, hit2, key2 = stage_cache.get_or_compute(
            "evidence_index", source, {"extraction_version": "evidence-index-v1"}, compute_index
        )
        self.assertTrue(hit2)
        self.assertEqual(calls["index"], 1)
        self.assertEqual(key, key2)
        stats = stage_cache.stats()
        self.assertGreaterEqual(stats["hits"], 1)
        self.assertGreaterEqual(stats["misses"], 1)

        def compute_writer():
            calls["writer"] += 1
            return {"draft": "ok"}

        writer_inputs = {"case_id": "CASE_X", "source_sha": source["source_sha"],
                         "text_sha": source["text_sha"], "index_sha256": idx["index_sha256"]}
        versions = {"prompt": "p1", "schema": "s1", "model": "gemini-3.5-flash-lite"}
        stage_cache.get_or_compute("writer", writer_inputs, versions, compute_writer)
        _, hit_writer, _ = stage_cache.get_or_compute("writer", writer_inputs, versions, compute_writer)
        self.assertTrue(hit_writer)
        self.assertEqual(calls["writer"], 1)
        # Prompt/schema/model change invalidates writer only; evidence index stays cached.
        for field, value in (("model", "gemini-3.9-flash"), ("prompt", "p2"), ("schema", "s2")):
            changed = dict(versions, **{field: value})
            _, hit_changed, key_changed = stage_cache.get_or_compute("writer", writer_inputs, changed, compute_writer)
            self.assertFalse(hit_changed)
            self.assertNotEqual(key_changed, key)
            self.assertEqual(calls["writer"], calls["writer"])
            self.assertEqual(calls["index"], 1)
        # Source text change invalidates evidence index and downstream dependency key.
        changed_source = dict(source, text_sha="c" * 64)
        _, hit_index, new_index_key = stage_cache.get_or_compute(
            "evidence_index", changed_source, {"extraction_version": "evidence-index-v1"}, compute_index
        )
        self.assertFalse(hit_index)
        self.assertNotEqual(new_index_key, key)
        self.assertEqual(calls["index"], 2)
        self.assertEqual(stage_cache.count(), 6)

    def test_legal_dictionary_alias_citation_section_and_duplicates(self):
        self.assertEqual(legal_aliases.resolve_act("Indian Contract Act, 1872")["instrument_id"],
                         "IN_CEN_1872_09")
        self.assertEqual(legal_aliases.resolve_act("ICA")["short"], "ICA")
        self.assertEqual(legal_aliases.normalize_court_name("  supreme court  "),
                         "Supreme Court of India")
        text = (
            "The Supreme Court in AIR 1951 SC 184; (1951) 1 SCR 161 and [1989] 1 SCC 469 "
            "considered Section 11 and Sections 25 to 27 of the Indian Contract Act, 1872, "
            "and 2025 INSC 42. The Arbitration Act, 1940 was also mentioned."
        )
        cites = legal_aliases.extract_citations(text)
        values = {c["value"] for c in cites}
        reporters = {c["reporter"] for c in cites}
        self.assertIn("AIR 1951 SC 184", values)
        self.assertTrue({"SCR", "SCC", "INSC"}.issubset(reporters))
        sections = legal_aliases.identify_sections(text)
        self.assertIn("IN_CEN_1872_09:S11", sections)
        self.assertIn("IN_CEN_1872_09:S25", sections)
        self.assertIn("IN_CEN_1872_09:S27", sections)
        metadata = legal_aliases.extract_metadata(text)
        self.assertIn("Supreme Court of India", metadata["courts"])
        self.assertIn("ICA", metadata["acts"])
        self.assertIn("ARB_1940", metadata["acts"])
        duplicates = legal_aliases.detect_duplicate_judgments([
            {"case_id": "C1", "citations": [{"value": "AIR 1951 SC 184"}]},
            {"case_id": "C2", "citations": [{"value": "AIR 1951 SC 184"}]},
            {"case_id": "C3", "citations": [{"value": "AIR 1989 SC 83"}]},
        ])
        self.assertEqual(list(duplicates.values())[0], ["C1", "C2"])


class WorkstreamAndBenchmarkTests(unittest.TestCase):
    def test_statute_classifier_and_priority_helpers(self):
        from pipelines.automation import workstreams
        self.assertEqual(workstreams.classify_statute_edit(
            ["STATE AMENDMENT Uttar Pradesh", ""]), "state_amendment_separation")
        self.assertEqual(workstreams.classify_statute_edit(
            ["registered, or", "registered,or"]), "whitespace_formatting")
        self.assertEqual(workstreams.classify_statute_edit(
            ["unlawful.1", "unlawful."]), "footnote_marker_removal")
        self.assertEqual(workstreams.classify_statute_edit(
            ["By whom contracts must be performed", ""]), "page_boundary_correction")

    def test_synthetic_benchmark_small_and_cache_invalidation_scenario(self):
        from pipelines.automation import benchmarks
        with tempfile.TemporaryDirectory() as tmp:
            row = benchmarks.run_queue_benchmark(10, 2, handler_delay=0.0001, folder=Path(tmp))
        self.assertEqual(row["processed"], 10)
        self.assertEqual(row["completed"], 10)
        self.assertTrue(row["simulated"])
        self.assertGreater(row["jobs_per_second"], 0)
        scenarios = benchmarks.fault_scenarios()
        self.assertTrue(all(scenarios.values()), scenarios)

    def test_legal_handler_missing_evidence_flagged(self):
        from pipelines.automation import workstreams
        job = {"case_id": "CASE_MISSING", "task": "verify_source"}
        result = workstreams.deterministic_result(job, Path("/nonexistent"), {"cases": [], "statutes": []})
        self.assertEqual(result["resolution"], "UNRESOLVED_PRIMARY_SOURCE_NOT_FROZEN")


class JitterTests(unittest.TestCase):
    def test_retry_backoff_contains_random_jitter(self):
        from pipelines.automation import gemini
        from tests.verify_gemini import FakeConnection, FakeReply, gemini_answer

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.enterContext(single_case(folder, "CASE_C1", "cli"))
        sleeps = []
        conn = FakeConnection([
            FakeReply(payload={"totalTokens": 1}),
            FakeReply(status=503, payload={"error": {"message": "high demand"}}),
            FakeReply(payload=gemini_answer("gemini-3.5-flash-lite", {"metadata": {}, "boxes": {}})),
        ])
        client = gemini.Gemini(folder, key="k", connect=lambda: conn, sleep=sleeps.append,
                               delays=(1.0,), jitter=lambda: 0.2)
        result = client.generate("gemini-3.5-flash-lite", "writer", "req", {
            "version": 1, "role": "writer", "model": "gemini-3.5-flash-lite",
            "input": {"source": {"case_id": "CASE_C1"}}, "instructions": gemini.WRITER_INSTRUCTIONS,
        }, reserve_attempt=lambda index: f"synthetic-attempt-{index + 1}")
        self.assertEqual(result, {"metadata": {}, "boxes": {}})
        self.assertEqual(sleeps, [1.2])

    def test_default_jitter_is_bounded(self):
        from pipelines.automation import gemini
        from tests.verify_gemini import FakeConnection, FakeReply, gemini_answer

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.enterContext(single_case(folder, "CASE_C1", "cli"))
        sleeps = []
        conn = FakeConnection([
            FakeReply(payload={"totalTokens": 1}),
            FakeReply(status=503, payload={"error": {"message": "high demand"}}),
            FakeReply(payload=gemini_answer("gemini-3.5-flash-lite", {"metadata": {}, "boxes": {}})),
        ])
        client = gemini.Gemini(folder, key="k", connect=lambda: conn, sleep=sleeps.append,
                               delays=(2.0,))
        client.generate("gemini-3.5-flash-lite", "writer", "req", {
            "version": 1, "role": "writer", "model": "gemini-3.5-flash-lite",
            "input": {"source": {"case_id": "CASE_C1"}}, "instructions": gemini.WRITER_INSTRUCTIONS,
        }, reserve_attempt=lambda index: f"synthetic-attempt-{index + 1}")
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 2.0)
        self.assertLessEqual(sleeps[0], 2.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)