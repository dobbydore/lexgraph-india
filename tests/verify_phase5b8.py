#!/usr/bin/env python3
"""Phase 5B.8 tests: quota tiers, provider reset, routing order, targeted correction."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path

from pipelines.automation import agents, indexed, model_router, quota, worker
from tests.verify_evidence_index import (
    JOB, CASE, auditor_answer, build_index, write_verification, writer_answer,
)

UTC = dt.UTC


class QuotaTierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.now = dt.datetime(2026, 12, 29, 7, 30, tzinfo=UTC)

    def write_config(self, payload):
        (self.folder / "quota-config.json").write_text(json.dumps(payload), encoding="utf-8")

    def manager(self, **kwargs):
        return quota.QuotaManager(self.folder, now=lambda: self.now, **kwargs)

    def test_operator_model_limits_apply_eighty_percent_once(self):
        cfg = quota._deep_merge(quota.DEFAULT_CONFIG, {
            "models": {
                "gemini-3.5-flash-lite": {
                    "requests_per_minute": 15, "input_tokens_per_minute": 250000,
                    "requests_per_day": 500, "confirmed": True},
                "gemini-3.1-flash-lite": {
                    "requests_per_minute": 15, "input_tokens_per_minute": 250000,
                    "requests_per_day": 500, "confirmed": True},
                "gemini-helium": {
                    "requests_per_minute": 5, "input_tokens_per_minute": 250000,
                    "requests_per_day": 20, "confirmed": True},
                "gemini-4-hydrogen": {
                    "requests_per_minute": 5, "input_tokens_per_minute": 250000,
                    "requests_per_day": 20, "confirmed": True},
                "gemini-3.8-flash": {
                    "requests_per_minute": 5, "input_tokens_per_minute": 250000,
                    "requests_per_day": 20, "confirmed": True},
                "gemini-3.6-flash": {
                    "requests_per_minute": 5, "input_tokens_per_minute": 250000,
                    "requests_per_day": 20, "confirmed": True},
            },
        })
        self.write_config(cfg)
        manager = self.manager()
        self.assertEqual(manager.model_limit("gemini-3.5-flash-lite", "requests_per_minute"), 12)
        self.assertEqual(manager.model_limit("gemini-3.5-flash-lite", "input_tokens_per_minute"), 200000)
        self.assertEqual(manager.model_limit("gemini-3.5-flash-lite", "requests_per_day"), 400)
        for model in ("gemini-helium", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash"):
            self.assertEqual(manager.model_limit(model, "requests_per_minute"), 4)
            self.assertEqual(manager.model_limit(model, "input_tokens_per_minute"), 200000)
            self.assertEqual(manager.model_limit(model, "requests_per_day"), 16)
        # Acting global ceiling is not reduced again by the 80% multiplier.
        self.assertEqual(manager.shared_limit("requests_per_day"), 8)

    def test_global_thirty_two_ceiling_is_final_not_reduced_twice(self):
        cfg = quota._deep_merge(quota.DEFAULT_CONFIG, {
            "shared": {"requests_per_day": 32, "confirmed": False,
                       "requests_per_minute": 100, "input_tokens_per_minute": 500000}
        })
        self.write_config(cfg)
        manager = self.manager()
        self.assertEqual(manager.shared_limit("requests_per_day"), 32)
        for i in range(32):
            self.assertEqual(manager.reserve(f"k{i}", "writer", "gemini-3.5-flash-lite", 1), "NEW")
        self.assertEqual(manager.reserve("k32", "writer", "gemini-3.5-flash-lite", 1), "DAILY_LIMIT")

    def test_provider_pacific_reset_separate_from_internal_utc_day(self):
        cfg = quota._deep_merge(quota.DEFAULT_CONFIG, {
            "shared": {"requests_per_day": 100, "confirmed": False,
                       "requests_per_minute": 100, "input_tokens_per_minute": 500000},
            "models": {"gemini-helium": {
                "requests_per_day": 20, "requests_per_minute": 100,
                "input_tokens_per_minute": 250000, "confirmed": True}},
            "provider_reset": {"timezone": "America/Los_Angeles", "hour": 0},
        })
        self.write_config(cfg)
        manager = self.manager()
        # 2026-12-29 07:30 UTC is 2026-12-28 23:30 Pacific; provider day is Dec 28.
        self.assertEqual(manager.day_key(self.now), "2026-12-29")
        self.assertEqual(manager.provider_day_key(self.now), "2026-12-28")
        for i in range(16):  # 80% of 20 RPD
            self.assertEqual(manager.reserve(f"h{i}", "auditor", "gemini-helium", 1), "NEW")
        self.assertEqual(manager.reserve("h16", "auditor", "gemini-helium", 1), "MODEL_DAILY_LIMIT")
        # 00:10 Pacific on Dec 29 is still UTC Dec 29: provider day resets, UTC day does not.
        self.now = dt.datetime(2026, 12, 29, 8, 10, tzinfo=UTC)
        manager.now = lambda: self.now
        self.assertEqual(manager.day_key(self.now), "2026-12-29")
        self.assertEqual(manager.provider_day_key(self.now), "2026-12-29")
        self.assertEqual(manager.reserve("h17", "auditor", "gemini-helium", 1), "NEW")

    def test_shared_project_limit_not_additive_across_models(self):
        cfg = quota._deep_merge(quota.DEFAULT_CONFIG, {
            "shared": {"requests_per_day": 100, "confirmed": False,
                       "requests_per_minute": 100, "input_tokens_per_minute": 500000},
            "shared_project": {"requests_per_day": 10, "requests_per_minute": 100,
                               "input_tokens_per_minute": 1000000, "confirmed": True},
        })
        self.write_config(cfg)
        manager = self.manager()
        # 80% of provider-confirmed 10 = 8 shared project requests total.
        for i in range(4):
            self.assertEqual(manager.reserve(f"w{i}", "writer", "gemini-3.5-flash-lite", 1), "NEW")
        for i in range(4):
            self.assertEqual(manager.reserve(f"a{i}", "auditor", "gemini-helium", 1), "NEW")
        self.assertEqual(manager.reserve("a4", "auditor", "gemini-helium", 1), "PROJECT_DAILY_LIMIT")

    def test_existing_usage_rows_are_preserved(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.folder / "usage.sqlite")
        db.execute("CREATE TABLE calls (key TEXT PRIMARY KEY, day TEXT, role TEXT)")
        db.execute("INSERT INTO calls VALUES ('old-key','2026-12-29','writer')")
        db.commit()
        db.close()
        cfg = quota._deep_merge(quota.DEFAULT_CONFIG, {
            "shared": {"requests_per_day": 8, "confirmed": False,
                       "requests_per_minute": 100, "input_tokens_per_minute": 500000}
        })
        self.write_config(cfg)
        manager = self.manager()
        self.assertEqual(manager.reserve("old-key", "writer", "gemini-3.5-flash-lite", 1), "RESERVED")
        self.assertEqual(manager.remaining()["requests_remaining_today"], 7)
        for i in range(7):
            self.assertEqual(manager.reserve(f"n{i}", "writer", "gemini-3.5-flash-lite", 1), "NEW")
        self.assertEqual(manager.reserve("n7", "writer", "gemini-3.5-flash-lite", 1), "DAILY_LIMIT")


class RoutingAndCorrectionTests(unittest.TestCase):
    def test_auditor_hierarchy_and_google_only(self):
        self.assertEqual(
            model_router.WRITER_CHAIN,
            ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite"),
        )
        self.assertEqual(
            model_router.AUDITOR_CHAIN,
            ("gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.1-flash-lite"),
        )
        for chain in (model_router.WRITER_CHAIN, model_router.AUDITOR_CHAIN):
            for model in chain:
                self.assertTrue(model.startswith("gemini-"))
                self.assertNotIn("gemma", model.lower())

    def test_targeted_correction_includes_previous_draft_and_original_auditor(self):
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
                    feedback = req["input"].get("feedback")
                    if isinstance(feedback, dict) and feedback.get("previous_draft"):
                        self.disputes = feedback["disputes"]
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

        model = Model()
        tasks = agents.Tasks(out, ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"], limit=8, client=model)
        draft, metrics, stats = indexed.process_indexed(JOB, tasks, None, out, CASE["id"])
        self.assertEqual(metrics["auditor_model"], "gemini-3.5-flash-lite")
        self.assertEqual([role for role, _ in calls],
                         ["writer", "auditor", "writer", "auditor"])
        self.assertTrue(all(model == "gemini-3.5-flash-lite" for role, model in calls if role == "auditor"))
        self.assertTrue(all(model == "gemini-3.1-flash-lite" for role, model in calls if role == "writer"))
        correction_input = None
        for response in (out / "responses").glob("*.json"):
            item = json.loads(response.read_text())
            if item["role"] == "writer":
                # inspect cached request task file for the correction payload
                pass
        for job_file in (out / "tasks").glob("*.json"):
            envelope = json.loads(job_file.read_text())
            feedback = envelope.get("input", {}).get("feedback")
            if (envelope["role"] == "writer" and isinstance(feedback, dict)
                    and feedback.get("previous_draft")):
                correction_input = envelope["input"]
        self.assertIsNotNone(correction_input)
        self.assertEqual(len(correction_input["feedback"]["disputes"]), 1)
        self.assertIn("boxes", correction_input["feedback"]["previous_draft"])


if __name__ == "__main__":
    unittest.main(verbosity=2)