"""Offline live-path regressions. No private files or credentials required."""
import copy
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path
from unittest.mock import patch

from pipelines.automation import agents, evidence, gemini, indexed, model_router, privacy, review_readiness, worker
from pipelines.cases import review
from tests import verify_evidence_index as v


def sized(chars):
    case, spec, cache = copy.deepcopy(v.JOB)
    cache["pages"] = [{"page": 1, "text": "x" * chars}]
    return case, spec, cache


def row(job):
    return {"id": job[0]["id"], "state": "SOURCE_VERIFIED"}


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.enterContext(single_case(self.out, v.CASE["id"], "cli"))
        for name in ("tasks", "responses", "private-drafts"):
            (self.out / name).mkdir()
        self.client = gemini.Gemini(self.out, key="synthetic", connect=self.fail)
        self.tasks = agents.Tasks(self.out, [model_router.WRITER_CHAIN[0],
                                   model_router.AUDITOR_CHAIN[0]], limit=8, client=self.client)

    def classify(self, job):
        return review_readiness.classify(row(job), {job[0]["id"]: job}, self.out)

    def used(self):
        if not (self.out / "usage.sqlite").is_file():
            return 0
        with closing(sqlite3.connect(self.out / "usage.sqlite")) as conn, conn:
            return conn.execute("select count(*) from calls").fetchone()[0]

    def cache_check(self, role):
        with patch.object(self.client, "generate", side_effect=[{"test": 1}, {"test": 2}]) as generate:
            old = self.tasks.ask(role, {"source": {"case_id": v.CASE["id"]}, "x": "unchanged"})
            self.assertEqual(old, self.tasks.ask(role, {"source": {"case_id": v.CASE["id"]}, "x": "unchanged"}))
            with patch.dict(gemini.SCHEMAS[role], {"description": "changed contract"}):
                self.assertEqual(self.tasks.ask(role, {"source": {"case_id": v.CASE["id"]}, "x": "unchanged"}), {"test": 2})
            self.assertEqual(old, self.tasks.ask(role, {"source": {"case_id": v.CASE["id"]}, "x": "unchanged"}))
            self.assertEqual(generate.call_count, 2)
            self.assertEqual(self.used(), 2)

    def test_writer_schema_only(self):
        self.cache_check("writer")

    def test_auditor_schema_only(self):
        self.cache_check("auditor")

    def test_indexed_overflow(self):
        job = sized(165000)
        agents.initial_size_check(job)  # the legacy transport still fits
        self.assertEqual(self.classify(job)["decision"], "SIZE_BLOCKED")
        self.assertEqual(self.used(), 0)

    def test_audit_estimate(self):
        job = sized(141000)
        self.assertEqual(self.classify(job)["decision"], "SIZE_REVIEW")
        self.assertEqual(self.used(), 0)

    def test_contract_not_sent_to_provider(self):
        req = agents.task_request("writer", "w", {"value": "₹"}, self.client)
        body = gemini.Gemini.provider_payload("w", "writer", req)
        self.assertEqual(body["generationConfig"]["responseSchema"], gemini.SCHEMAS["writer"])
        self.assertNotIn("contract_sha256", json.dumps(body))

    def test_generation_settings_change_key(self):
        def key():
            return review.digest(agents.task_request("auditor", "a", {"same": 1}, self.client))
        old = key()
        with patch.object(gemini, "generation_config", return_value={"maxOutputTokens": 256}):
            self.assertNotEqual(key(), old)
        self.assertEqual(key(), old)

    def test_other_role_does_not_evict(self):
        def key():
            return review.digest(agents.task_request("writer", "w", {"source": {"case_id": v.CASE["id"]}}, self.client))
        old = key()
        with patch.dict(gemini.SCHEMAS["auditor"], {"description": "new"}):
            self.assertEqual(key(), old)

    def test_change_between_ask_and_generation(self):
        req = agents.task_request("writer", "w", {"source": {"case_id": v.CASE["id"]}}, self.client)
        with patch.dict(gemini.SCHEMAS["writer"], {"description": "changed"}), \
             patch.object(self.client, "_post") as post:
            with self.assertRaisesRegex(ValueError, "GEMINI_REQUEST_CONTRACT_CHANGED"):
                self.client.generate("w", "writer", "synthetic", req)
            post.assert_not_called()

    def test_legacy_task_key_unchanged(self):
        obj = agents.task_request("writer", "example", {"a": 2})
        self.assertEqual(obj, dict(version=1, role="writer", model="example",
                                   input={"a": 2}, instructions=agents.WRITER))

    def test_legacy_response_is_preserved_and_not_used(self):
        data = {"source": {"case_id": v.CASE["id"]}, "value": "same"}
        model = self.tasks.models["writer"]
        old = dict(version=1, role="writer", model=model, input=data,
                   instructions=gemini.WRITER_INSTRUCTIONS)
        key = review.digest(old)
        self.tasks.budget.reserve(key, "writer", model)
        job = self.out / "tasks" / (key + ".json")
        dest = self.out / "responses" / (key + ".json")
        agents.dump(job, dict(request_id=key, **old))
        agents.dump(dest, dict(request_id=key, role="writer", model=model, result={"old": True}))
        before = [p.read_bytes() for p in (job, dest)]
        with patch.object(self.client, "generate", return_value={"fresh": True}):
            self.assertEqual(self.tasks.ask("writer", data), {"fresh": True})
        self.assertEqual([p.read_bytes() for p in (job, dest)], before)
        self.assertEqual(self.used(), 2)

    def test_actual_writer_and_wire_match_inventory(self):
        job = copy.deepcopy(v.JOB)
        first = job[2]["pages"][0]
        first["text"] = '₹ 10,000 — "details"\nclerk@example.com\n' + first["text"]
        screen = privacy.screen_packet(evidence.packet(job))
        plan = self.classify(job)["size_plan"]
        v.write_verification(self.out)
        with patch.object(self.client, "generate", side_effect=agents.Pending("CAPTURE")) as gen:
            with self.assertRaisesRegex(agents.Pending, "CAPTURE"):
                indexed.process_indexed(job, self.tasks, screen, self.out, job[0]["id"])
        model, role, key, req = gen.call_args.args
        self.assertEqual(review.digest(req), key)
        self.assertNotIn("clerk@example.com", json.dumps(req))
        self.assertIn("__LG_REDACTED_EMAIL", json.dumps(req))
        measured = plan["writer_measured"][model]
        self.assertEqual(len(json.dumps(req, ensure_ascii=False).encode()), measured["request_bytes"])
        with patch.object(self.client, "count_tokens", return_value=10), \
             patch.object(self.client, "_post", side_effect=RuntimeError("CAPTURE")) as post:
            with self.assertRaisesRegex(RuntimeError, "CAPTURE"):
                self.client.generate(model, role, key, req)
        self.assertEqual(measured["body_bytes"], len(json.dumps(post.call_args.args[1], ensure_ascii=False).encode()))

    def test_oversize_followup_never_reserved(self):
        with patch.object(self.client, "generate") as gen:
            for role in ("writer", "auditor"):
                with self.assertRaisesRegex(ValueError, "CONTEXT_TOO_LONG"):
                    self.tasks.ask(role, {"source": {"case_id": v.CASE["id"]}, "attempt": 2, "draft": "₹"*61000})
            gen.assert_not_called()
        self.assertEqual(self.used(), 0)

    def test_byte_boundary(self):
        req = agents.task_request("writer", "w", {"data": ""}, self.client)
        req["input"]["data"] = "X" * (agents.MAX_INPUT - agents.request_bytes(req))
        agents.size_check(req)
        req["input"]["data"] += "X"
        with self.assertRaisesRegex(ValueError, "CONTEXT_TOO_LONG"):
            agents.size_check(req)

    def test_worker_rejects_before_reservation(self):
        for chars, code in ((141000, "PROJECTED_CONTEXT_TOO_LONG"), (165000, "CONTEXT_TOO_LONG")):
            job = sized(chars)
            cid = job[0]["id"]
            with patch.object(evidence, "sources", return_value=([row(job)], {cid: job})), \
                 patch.object(self.client, "generate") as gen:
                handler = worker.make_legal_handler(self.out, self.out, self.out / "fixture", client=self.client)
                with self.assertRaises(worker.FlagJob) as blocked:
                    handler({"case_id": cid}, lambda *a: None)
                self.assertEqual(blocked.exception.reason, code)
                gen.assert_not_called()
        self.assertEqual(self.used(), 0)

    def test_privacy_split_across_blocks(self):
        job = sized(10)
        job[2]["pages"][0]["text"] = "x"*943+" 9876543210 end"
        self.assertEqual(self.classify(job)["decision"], "PRIVACY_REVIEW")
        with self.assertRaises(privacy.ScreenBlocked):
            indexed.process_indexed(job, self.tasks, None, self.out, job[0]["id"])
        self.assertEqual(self.used(), 0)

    def test_stress_warning_is_distinct(self):
        result = self.classify(sized(112000))
        self.assertEqual(result["decision"], "SIZE_CAUTION")
        self.assertGreater(result["size_plan"]["baseline"]["estimated_headroom"], 0)
        self.assertLess(result["size_plan"]["stress"]["estimated_headroom"], 0)

    def test_repair_projection_guard(self):
        plan = self.classify(v.JOB)["size_plan"]
        self.assertEqual(set(plan["writer_measured"]), set(model_router.WRITER_CHAIN))
        self.assertLess(plan["baseline"]["repair_estimate"], plan["stress"]["repair_estimate"])
        plan["baseline"]["estimated_headroom"] = -1
        with self.assertRaisesRegex(ValueError, "PROJECTED_CONTEXT_TOO_LONG"):
            indexed.enforce_size_plan(plan)

    def test_changed_writer_schema_cannot_reuse_checkpoint(self):
        v.write_verification(self.out)
        cid = v.JOB[0]["id"]
        response = v.writer_answer(v.build_index())
        with patch.object(self.client, "generate", side_effect=[response, agents.Pending("NO_AUDIT")]):
            with self.assertRaisesRegex(agents.Pending, "NO_AUDIT"):
                indexed.process_indexed(v.JOB, self.tasks, None, self.out, cid)
        path = self.out / "validated-writers" / (cid + ".json")
        before = path.read_bytes()
        with patch.dict(gemini.SCHEMAS["writer"], {"description": "updated"}), \
             patch.object(self.client, "generate") as gen:
            with self.assertRaisesRegex(ValueError, "WRITER_CONTRACT_REVIEW_REQUIRED"):
                indexed.process_indexed(v.JOB, self.tasks, None, self.out, cid)
            gen.assert_not_called()
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(self.used(), 2)
