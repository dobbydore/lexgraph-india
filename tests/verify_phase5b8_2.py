#!/usr/bin/env python3
"""Phase 5B.8.2 tests: shared quota, reconciliation, routing, reports, audits."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock
from pipelines.automation.pilot_guard import single_case
from pathlib import Path

from pipelines.automation import agents, indexed, model_router, quota
from pipelines.benchmark import evaluate_models, long_context, reconcile
from tests.verify_benchmark import core_answer
from tests.verify_evidence_index import (
    CASE, JOB, auditor_answer, build_index, write_verification, writer_answer,
)

UTC = dt.UTC
NOW = dt.datetime(2026, 12, 28, 12, 0, tzinfo=UTC)


def write_config(folder: Path, **overrides):
    cfg = quota._deep_merge(quota.DEFAULT_CONFIG, overrides)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "quota-config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return cfg


def reserve_key(manager, key, role="writer", model="gemini-3.1-flash-lite", tokens=100, now=NOW):
    return manager.reserve(key, role, model, tokens=tokens, now=now)


class CrossLedgerQuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.prod = self.root / "prod"
        self.bench = self.root / "bench"
        self.lock = self.root / "quota-shared.lock"
        ledgers = [str(self.prod / "usage.sqlite"), str(self.bench / "usage.sqlite")]
        for folder in (self.prod, self.bench):
            write_config(folder, shared={
                "requests_per_day": 3, "requests_per_minute": 100,
                "input_tokens_per_minute": 500000, "confirmed": False,
            }, shared_ledger={
                "enabled": True, "ledger_paths": ledgers, "lock_path": str(self.lock),
            })

    def test_production_and_benchmark_share_one_daily_ceiling(self):
        prod = quota.QuotaManager(self.prod, now=lambda: NOW)
        bench = quota.QuotaManager(self.bench, now=lambda: NOW)
        self.assertEqual(reserve_key(prod, "p1"), "NEW")
        self.assertEqual(reserve_key(bench, "b1"), "NEW")
        self.assertEqual(reserve_key(prod, "p2"), "NEW")
        # Fourth reservation in either ledger is refused by the shared ceiling.
        self.assertEqual(reserve_key(bench, "b2"), "DAILY_LIMIT")
        self.assertEqual(reserve_key(prod, "p3"), "DAILY_LIMIT")
        self.assertEqual(prod.remaining()["requests_used_today"], 3)
        self.assertEqual(prod.remaining()["requests_remaining_today"], 0)
        usage = bench.shared_usage()
        self.assertEqual(usage["used_today"], 3)
        self.assertEqual(
            {item["path"] for item in usage["ledgers"]},
            {str(self.prod / "usage.sqlite"), str(self.bench / "usage.sqlite")},
        )
        # Same key in another ledger is a duplicate reservation, not capacity.
        self.assertEqual(reserve_key(bench, "p1"), "RESERVED")
        # Historical/isolated ledger rows are preserved untouched.
        db = sqlite3.connect(self.prod / "usage.sqlite")
        self.assertEqual(db.execute("SELECT count(*) FROM calls").fetchone()[0], 2)
        db.close()

    def test_atomic_cross_process_style_concurrency(self):
        # Ceiling is 3; consume one first, then race two managers for the last
        # two slots using independent connections and the same file lock.
        write_config(self.prod, shared={
            "requests_per_day": 2, "requests_per_minute": 100,
            "input_tokens_per_minute": 500000, "confirmed": False,
        }, shared_ledger={
            "enabled": True,
            "ledger_paths": [str(self.prod / "usage.sqlite"), str(self.bench / "usage.sqlite")],
            "lock_path": str(self.lock),
        })
        write_config(self.bench, shared={
            "requests_per_day": 2, "requests_per_minute": 100,
            "input_tokens_per_minute": 500000, "confirmed": False,
        }, shared_ledger={
            "enabled": True,
            "ledger_paths": [str(self.prod / "usage.sqlite"), str(self.bench / "usage.sqlite")],
            "lock_path": str(self.lock),
        })
        seed = quota.QuotaManager(self.prod, now=lambda: NOW)
        self.assertEqual(reserve_key(seed, "seed"), "NEW")
        results = []
        barrier = threading.Barrier(2)

        def race(manager, key):
            barrier.wait()
            results.append(reserve_key(manager, key))

        t1 = threading.Thread(target=race, args=(
            quota.QuotaManager(self.prod, now=lambda: NOW), "racer-prod"))
        t2 = threading.Thread(target=race, args=(
            quota.QuotaManager(self.bench, now=lambda: NOW), "racer-bench"))
        t1.start(); t2.start(); t1.join(); t2.join()
        self.assertEqual(sorted(results), ["DAILY_LIMIT", "NEW"])


class CredentialBindingTests(unittest.TestCase):
    def test_bound_credential_keeps_32_and_mismatch_or_override_suspends_to_8(self):
        from unittest import mock
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        key = "test-key-if4a"
        fingerprint = __import__("hashlib").sha256(key.encode()).hexdigest()
        write_config(folder, shared={
            "requests_per_day": 32, "requests_per_minute": 100,
            "input_tokens_per_minute": 500000, "confirmed": False,
        }, credential_binding={
            "enforce": True, "fingerprint_sha256": fingerprint,
            "fallback_ceiling": 8,
        })
        with mock.patch.dict("os.environ", {"GOOGLE_API_KEY": key}, clear=False):
            import os
            for name in ("GEMINI_API_KEY",):
                os.environ.pop(name, None)
            manager = quota.QuotaManager(folder, now=lambda: NOW)
            self.assertEqual(manager.credential_status()["state"], "MATCH")
            self.assertEqual(manager.shared_limit("requests_per_day"), 32)
        with mock.patch.dict("os.environ", {"GOOGLE_API_KEY": "unexpected-other-key"}, clear=False):  # pragma: allowlist secret
            manager = quota.QuotaManager(folder, now=lambda: NOW)
            self.assertEqual(manager.credential_status()["state"], "MISMATCH")
            self.assertEqual(manager.shared_limit("requests_per_day"), 8)
        with mock.patch.dict("os.environ", {
            "GEMINI_API_KEY": "unexpected-other-key",  # pragma: allowlist secret
            "GOOGLE_API_KEY": key,
        }, clear=False):
            manager = quota.QuotaManager(folder, now=lambda: NOW)
            self.assertEqual(manager.credential_status()["state"], "ENV_CONFLICT")
            self.assertEqual(manager.shared_limit("requests_per_day"), 8)


class ReservationReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.out = self.root / "benchmark"
        self.prod = self.root / "production"
        write_config(self.prod, shared={
            "requests_per_day": 8, "requests_per_minute": 100,
            "input_tokens_per_minute": 500000, "confirmed": False,
        })
        self.prod_q = quota.QuotaManager(self.prod, now=lambda: NOW)
        write_config(self.out, shared={
            "requests_per_day": 8, "requests_per_minute": 100,
            "input_tokens_per_minute": 500000, "confirmed": False,
        })
        self.bench_q = quota.QuotaManager(self.out, now=lambda: NOW)

    def result(self, path: Path, key: str, model: str, *, success=True, error=None,
               http_status=200, fixture_id="legal_core_suite", mode="structured"):
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "task_key": key, "quota_key": key, "model_id": model,
            "fixture_id": fixture_id, "mode": mode, "http_status": http_status,
            "schema_valid": success, "availability_status": (
                "LIVE_SCHEMA_COMPATIBLE" if success else "TEMPORARILY_UNAVAILABLE"
            ),
            "error_class": error, "latency_ms": 1000,
            "input_tokens": 100, "output_tokens": 20, "thinking_tokens": 0,
            "retry_count": 0,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_every_reservation_reconciled_and_two_unaccounted_explained(self):
        t = lambda minutes: NOW - dt.timedelta(minutes=minutes)
        # 1 pilot archive failure, 1 orphan, 2 core (one retry), 1 long-context, 1 reliability.
        for key, model, role, at in (
            ("pilot", "gemma-4-26b-a4b-it", "benchmark", t(30)),
            ("orphan", "gemma-4-26b-a4b-it", "benchmark", t(29)),
            ("corefail", "gemini-helium", "benchmark", t(20)),
            ("coreok", "gemini-helium", "benchmark", t(10)),
            ("lc", "gemini-3.1-flash-lite", "benchmark", t(8)),
            ("rel", "gemini-3.1-flash-lite", "benchmark", t(5)),
        ):
            self.assertEqual(
                self.bench_q.reserve(key, role, model, tokens=100, now=at), "NEW"
            )
        self.assertEqual(self.prod_q.reserve("prod1", "writer", "gemini-3.5-flash-lite",
                                             tokens=100, now=t(7)), "NEW")
        self.result(self.out / "archive/pilot/results/pilot.json", "pilot",
                    "gemma-4-26b-a4b-it", success=False, error="FINISH_RECITATION")
        self.result(self.out / "results/corefail.json", "corefail", "gemini-helium",
                    success=False, error="TRANSPORT_ERROR:TimeoutError", http_status=0)
        self.result(self.out / "results/coreok.json", "coreok", "gemini-helium")
        self.result(self.out / "long_context/results/lc.json", "lc",
                    "gemini-3.1-flash-lite", fixture_id="long_context_2000")
        self.result(self.out / "reliability/results/rel.json", "rel",
                    "gemini-3.1-flash-lite")
        (self.out / "reliability_evaluation.json").write_text(json.dumps({
            "models": {"gemini-helium": {"trials": [{"task_key": "coreok"}]}},
        }), encoding="utf-8")
        report = reconcile.reconcile(self.out, self.prod, now=NOW)
        summary = report["summary"]
        self.assertEqual(summary["reservations_total"], 6)
        self.assertEqual(summary["with_result"], 5)
        self.assertEqual(summary["orphans_without_result"], 1)
        self.assertEqual(summary["successes"], 3)
        self.assertEqual(summary["failures"], 2)
        self.assertEqual(summary["categories"], {
            "pilot_archive": 1, "orphan_reservation": 1, "core_benchmark": 2,
            "long_context": 1, "reliability_repeat_new": 1,
        })
        self.assertEqual(summary["reported_trials_model_comparison"], 4)
        self.assertEqual(summary["reported_successes"], 3)
        self.assertEqual(summary["reported_failures"], 1)
        self.assertEqual(summary["orphan_keys"], ["orphan"])
        self.assertEqual(summary["timeout_keys"], ["corefail"])
        self.assertEqual(summary["duplicate_report_reuse_keys"], ["coreok"])
        self.assertEqual(summary["retry_attempts"], 1)
        self.assertEqual({u["key"] for u in report["unaccounted"]}, {"orphan", "pilot"})
        entries = {entry["key"]: entry for entry in report["entries"]}
        self.assertEqual(entries["coreok"]["is_retry_attempt"], True)
        self.assertEqual(entries["corefail"]["is_retry_attempt"], False)
        self.assertEqual(entries["pilot"]["category"], "pilot_archive")
        self.assertEqual(entries["orphan"]["outcome"], "ORPHANED_NO_RESULT")
        self.assertEqual(report["cross_ledger"]["by_utc_day"]["2026-12-28"]["requests"], 7)
        self.assertEqual(report["cross_ledger"]["combined_events"], 7)
        self.assertEqual(report["effective_budget"]["used_today_all_ledgers"], 7)
        self.assertEqual(report["effective_budget"]["requests_remaining_today"], 1)
        self.assertFalse(report["effective_budget"]["authorized_ceiling_32_would_be_exceeded"])


class DynamicIndependenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        write_verification(self.folder)
        self.router = model_router.ModelRouter(self.folder, now=lambda: NOW)

    def test_writer_auditor_identity_collisions_and_aliases(self):
        allowed = {
            "gemini-3.1-flash-lite": {"gemini-3.5-flash-lite", "gemini-3.6-flash"},
            "gemini-3.5-flash-lite": {"gemini-3.1-flash-lite", "gemini-3.6-flash"},
            "gemini-3.6-flash": {"gemini-3.1-flash-lite", "gemini-3.5-flash-lite"},
        }
        for writer, options in allowed.items():
            chosen = self.router.next_model("auditor", writer_model=writer)
            self.assertIn(chosen, options)
            self.assertNotEqual(chosen, writer)
            self.assertNotIn(writer, self.router.eligible("auditor", excluded_models=[writer]))
        for alias, canonical in (
            ("models/gemini-3.1-flash-lite-001", "gemini-3.1-flash-lite"),
            ("gemini-3.5-flash-lite-preview", "gemini-3.5-flash-lite"),
            ("publishers/google/models/gemini-3.6-flash", "gemini-3.6-flash"),
        ):
            self.assertEqual(model_router.canonical_model_id(alias), canonical)
            chosen = self.router.next_model("auditor", writer_model=alias)
            self.assertIn(chosen, allowed[canonical])
            self.assertNotEqual(model_router.canonical_model_id(chosen), canonical)

    def test_repair_model_exclusion_and_no_eligible_auditor(self):
        # Original writer 3.1 plus repair model 3.5 leaves only 3.6 eligible.
        self.assertEqual(
            self.router.next_model(
                "auditor", writer_model="gemini-3.1-flash-lite",
                excluded_models=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
            ),
            "gemini-3.6-flash",
        )
        # Excluding every model that touched the draft leaves no auditor.
        self.assertIsNone(self.router.next_model(
            "auditor", writer_model="gemini-3.1-flash-lite",
            excluded_models=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite",
                             "gemini-3.6-flash"],
        ))
        self.assertEqual(
            self.router.eligible("auditor", excluded_models=[
                "gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.6-flash",
            ]),
            [],
        )

    def test_preserved_macpherson_helium_preference_is_respected(self):
        self.assertEqual(
            self.router.next_model(
                "auditor", writer_model="gemini-3.1-flash-lite",
                excluded_models=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
                preferred_model="gemini-helium",
                case_id="CASE_1951_SC_MACPHERSON_APPANNA",
            ),
            "gemini-helium",
        )
        # Outside the specific existing-case exception, experimental
        # preference is ignored in favour of the approved chain.
        self.assertNotEqual(
            self.router.next_model(
                "auditor", writer_model="gemini-3.1-flash-lite",
                excluded_models=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
                preferred_model="gemini-helium", case_id="CASE_OTHER",
            ),
            "gemini-helium",
        )
        # Preference never overrides writer identity exclusion.
        self.assertEqual(
            self.router.next_model(
                "auditor", writer_model="gemini-helium", preferred_model="gemini-helium",
            ),
            "gemini-3.5-flash-lite",
        )
        self.assertIn("gemini-helium", model_router.EXPERIMENTAL_INVENTORY)
        self.assertIn("gemma-4-26b-a4b-it", model_router.EXPERIMENTAL_INVENTORY)


class AdverseAuditPreservationTests(unittest.TestCase):
    def test_adverse_finding_remains_after_corrected_acceptance(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        self.enterContext(single_case(out, CASE["id"], "cli"))
        write_verification(out)
        index = build_index()
        calls = []

        class Model:
            def __init__(self):
                self.writer_count = 0

            def generate(self, model, role, key, req):
                calls.append((role, model))
                if role == "writer":
                    self.writer_count += 1
                    answer = writer_answer(index)
                    if self.writer_count > 1:
                        for claims in answer["boxes"].values():
                            for claim in claims:
                                if claim["claim_id"] == "CL4":
                                    claim["summary"] = "The respondent shall pay costs pursuant to the final order."
                    return answer
                if len([c for c in calls if c[0] == "auditor"]) == 1:
                    check_ids = req["input"]["check_ids"]
                    return auditor_answer(index, check_ids,
                                          verdicts={check_ids[-1]: "CONTRADICTED"})
                return auditor_answer(index, req["input"]["check_ids"])

        tasks = agents.Tasks(out, ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
                             limit=8, client=Model())
        draft, metrics, stats = indexed.process_indexed(JOB, tasks, None, out, CASE["id"])
        self.assertEqual(metrics["auditor_model"], "gemini-3.5-flash-lite")
        self.assertEqual([role for role, _ in calls],
                         ["writer", "auditor", "writer", "auditor"])
        history = out / "audit-history" / f"{CASE['id']}.jsonl"
        self.assertTrue(history.is_file())
        lines = [json.loads(line) for line in history.read_text().splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertFalse(lines[0]["accepted"])
        self.assertEqual(lines[0]["disputes"][0]["finding"], "CONTRADICTED")
        self.assertEqual(lines[0]["auditor_model"], "gemini-3.5-flash-lite")
        self.assertTrue(lines[1]["accepted"])
        self.assertIn("answer", lines[0])
        self.assertEqual(lines[1]["draft_provenance"]["repair_models"],
                         ["gemini-3.1-flash-lite"])
        self.assertFalse((out / "pending-audit-disputes" / (CASE["id"] + ".json")).exists())


class UnscoredAndReportTests(unittest.TestCase):
    def test_unscored_models_and_standalone_reports(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        (out / "results").mkdir(parents=True)
        catalogue = {
            "model_count": 2, "summary": {}, "dashboard_limits": {},
            "models": [
                {
                    "model_id": "gemini-3.1-flash-lite", "display_name": "Gemini 3.1 Flash Lite",
                    "category": "text_generation", "eligible_for_benchmark": True,
                    "input_token_limit": 1048576, "output_token_limit": 65536,
                    "dashboard_quota": {"requests_per_minute": 15,
                                        "input_tokens_per_minute": 250000,
                                        "requests_per_day": 500, "confirmed": True},
                },
                {
                    "model_id": "gemini-helium", "display_name": "Gemini Helium",
                    "category": "text_generation", "eligible_for_benchmark": True,
                    "input_token_limit": 1048576, "output_token_limit": 65536,
                    "dashboard_quota": {"requests_per_minute": 5,
                                        "input_tokens_per_minute": 250000,
                                        "requests_per_day": 20, "confirmed": True},
                },
            ],
        }
        (out / "catalogue.json").write_text(json.dumps(catalogue), encoding="utf-8")
        good = {
            "task_key": "good", "quota_key": "good", "model_id": "gemini-3.1-flash-lite",
            "fixture_id": "legal_core_suite", "mode": "structured", "http_status": 200,
            "schema_valid": True, "parsed_json": core_answer(),
            "availability_status": "LIVE_SCHEMA_COMPATIBLE", "error_class": None,
            "latency_ms": 1000, "input_tokens": 100, "output_tokens": 20,
            "thinking_tokens": 0, "retry_count": 0, "timestamp_utc": "2026-12-28T09:00:00+00:00",
        }
        bad = {
            "task_key": "bad", "quota_key": "bad", "model_id": "gemini-helium",
            "fixture_id": "legal_core_suite", "mode": "structured", "http_status": 503,
            "schema_valid": False, "parsed_json": None,
            "availability_status": "TEMPORARILY_UNAVAILABLE", "error_class": "HTTP_503",
            "latency_ms": 500, "input_tokens": 0, "output_tokens": 0,
            "thinking_tokens": 0, "retry_count": 0, "timestamp_utc": "2026-12-28T09:01:00+00:00",
        }
        (out / "results/good.json").write_text(json.dumps(good), encoding="utf-8")
        (out / "results/bad.json").write_text(json.dumps(bad), encoding="utf-8")
        (out / "long_context_evaluation.json").write_text(json.dumps({
            "records": [{
                "model_id": "gemini-3.1-flash-lite", "tier_target_tokens": 2000,
                "input_tokens": 1693, "availability_status": "LIVE_SCHEMA_COMPATIBLE",
                "evaluation": {"score": 100.0, "material_omission_rate": 0.0},
                "latency_ms": 1000,
            }],
        }), encoding="utf-8")
        evaluation = evaluate_models.evaluate(out=out, catalogue_path=out / "catalogue.json")
        cards = evaluation["scorecards"]
        self.assertEqual(cards["gemini-helium"]["quality_score"], "UNSCORED")
        self.assertEqual(cards["gemini-helium"]["scoring_status"], "UNSCORED")
        self.assertEqual(cards["gemini-helium"]["reasoning_accuracy"], "UNSCORED")
        self.assertEqual(cards["gemini-helium"]["reliability"]["status"], "UNSCORED")
        self.assertEqual(cards["gemini-helium"]["availability_status"], "TEMPORARILY_UNAVAILABLE")
        self.assertEqual(cards["gemini-helium"]["schema_compatibility"],
                         "no_verified_schema_compatibility")
        self.assertIsInstance(cards["gemini-3.1-flash-lite"]["quality_score"], float)
        self.assertEqual(cards["gemini-3.1-flash-lite"]["scoring_status"], "SCORED")
        html_text = (out / "model_benchmark.html").read_text(encoding="utf-8")
        self.assertTrue(html_text.startswith("<!doctype html>"))
        self.assertFalse(html_text.lstrip().startswith('"'))
        markdown = (out / "model_benchmark.md").read_text(encoding="utf-8")
        self.assertTrue(markdown.startswith("# LexGraph India"))
        self.assertIn("UNSCORED", markdown)
        self.assertIn("126 statutory nodes + 50 cases = 176 total items", markdown)
        self.assertIn("Measured input tokens", markdown)
        comparison = (out / "model_comparison.csv").read_text(encoding="utf-8")
        self.assertIn("UNSCORED", comparison)
        self.assertIn("schema_compatibility", comparison.splitlines()[0])
        benchmark = json.loads((out / "model_benchmark.json").read_text())
        self.assertEqual(benchmark["cost_scalability"]["ica_workload"]["statutory_nodes"], 126)
        self.assertEqual(benchmark["cost_scalability"]["ica_workload"]["landmark_cases"], 50)
        self.assertEqual(benchmark["cost_scalability"]["ica_workload"]["total_items"], 176)
        self.assertEqual(
            benchmark["cost_scalability"]["statute_scenarios"]["expected"]["ica_statutory_nodes"],
            126,
        )


class ContextLengthCalibrationTests(unittest.TestCase):
    def setUp(self):
        # Synthetic fixtures retain their routing/ledger tests behind the hold.
        self.enterContext(mock.patch("pipelines.benchmark.common.require_benchmark_window"))
        self.enterContext(mock.patch("pipelines.benchmark.common.http.client.HTTPSConnection",
                                     side_effect=AssertionError("NO_NETWORK_IN_FIXTURES")))

    def test_count_tokens_targets_within_five_percent(self):
        calls = []

        def fake_request(method, path, key, payload, timeout=0):
            text = payload["contents"][0]["parts"][0]["text"]
            # Simulate a real tokenizer at about four characters per token.
            total = max(1, len(text) // 4)
            calls.append((path, total))
            return {"status": 200, "headers": {}, "latency_ms": 5,
                    "body": json.dumps({"totalTokens": total}).encode()}

        fixture = long_context.calibrate_fixture(
            2000, "gemini-3.1-flash-lite", "test-key",
            request_fn=fake_request, tolerance=0.05, max_rounds=5,
        )
        measured = fixture["_document_tokens_measured"]
        self.assertLessEqual(abs(measured - 2000) / 2000, 0.05)
        self.assertTrue(fixture["_calibration"]["within_tolerance"])
        self.assertEqual(fixture["_calibration"]["method"], "countTokens")
        self.assertGreaterEqual(len(calls), 1)
        self.assertTrue(all("countTokens" in path for path, _ in calls))

    def test_out_of_tolerance_fails_closed(self):
        def impossible(method, path, key, payload, timeout=0):
            return {"status": 200, "headers": {}, "latency_ms": 1,
                    "body": json.dumps({"totalTokens": 1}).encode()}
        with self.assertRaisesRegex(ValueError, "LONG_CONTEXT_CALIBRATION_OUT_OF_TOLERANCE"):
            long_context.calibrate_fixture(
                2000, "gemini-3.1-flash-lite", "test-key",
                request_fn=impossible, tolerance=0.05, max_rounds=3,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
