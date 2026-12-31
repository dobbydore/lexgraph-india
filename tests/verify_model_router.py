#!/usr/bin/env python3
"""Offline tests for Phase 5B.6.2 Google-only failover and circuit breaker."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path

from pipelines.automation import agents, gemini, indexed, model_router
from tests.verify_evidence_index import (
    CACHE, CASE, JOB, SPEC, auditor_answer, build_index, find_block,
    write_verification, writer_answer,
)

NOW = dt.datetime(2026, 12, 28, 6, 0, tzinfo=dt.UTC)


class CatalogueVerificationTests(unittest.TestCase):
    def test_verify_catalogue_records_and_filters_models(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)

        class Reply:
            def __init__(self, data):
                self.data = data
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(self.data).encode()

        def opener(request, timeout=30):
            if "gemini-helium" in request.full_url:
                return Reply({
                    "name": "models/gemini-helium",
                    "supportedGenerationMethods": ["generateContent", "countTokens"],
                    "inputTokenLimit": 1048576, "outputTokenLimit": 65536,
                    "thinking": True, "maxTemperature": 2,
                })
            if "gemini-4-hydrogen" in request.full_url:
                return Reply({
                    "name": "models/gemini-4-hydrogen",
                    "supportedGenerationMethods": ["generateContent"],
                    "inputTokenLimit": 1048576, "outputTokenLimit": 65536,
                })
            raise OSError("missing")

        from unittest.mock import patch
        self.enterContext(patch.object(model_router, "require_catalogue_window"))
        verification = model_router.verify_catalogue(
            ["gemini-helium", "gemini-4-hydrogen", "gemini-iunno"],
            "test-key", folder, opener=opener,
        )
        self.assertTrue(verification["models"]["gemini-helium"]["compatible"])
        self.assertTrue(verification["models"]["gemini-helium"]["structured_json_supported"])
        self.assertFalse(verification["models"]["gemini-iunno"]["available"])
        self.assertFalse(verification["models"]["gemini-4-hydrogen"]["compatible"])
        self.assertIn("not_exposed_by_api", verification["models"]["gemini-helium"]["free_tier"])
        self.assertEqual(verification["free_tier_note"].count("No billing account"), 1)

    def test_router_controls_need_verification_and_skip_incompatible(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        write_verification(folder)
        data = json.loads((folder / "model-catalogue-verification.json").read_text())
        data["models"]["gemini-3.5-flash-lite"]["compatible"] = False
        (folder / "model-catalogue-verification.json").write_text(json.dumps(data))
        router = model_router.ModelRouter(folder)
        self.assertEqual(router.eligible("writer"), ["gemini-3.1-flash-lite"])
        self.assertEqual(router.eligible("auditor"), ["gemini-3.6-flash", "gemini-3.1-flash-lite"])
        empty = folder / "empty"
        empty.mkdir()
        (empty / "model-catalogue-verification.json").write_text(json.dumps({"models": {}}))
        self.assertEqual(model_router.ModelRouter(empty).eligible("auditor"), [])


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        write_verification(self.folder)
        self.clock = NOW
        self.router = model_router.ModelRouter(self.folder, now=lambda: self.clock)

    def test_three_consecutive_failures_open_30_minute_cooldown(self):
        self.router.record_failure("gemini-3.5-flash-lite", "GEMINI_HTTP_503")
        self.assertEqual(self.router.eligible("auditor")[0], "gemini-3.5-flash-lite")
        self.router.record_failure("gemini-3.5-flash-lite", "GEMINI_HTTP_502")
        self.assertEqual(self.router.eligible("auditor")[0], "gemini-3.5-flash-lite")
        entry = self.router.record_failure("gemini-3.5-flash-lite", "GEMINI_HTTP_504")
        self.assertEqual(entry["consecutive_failures"], 3)
        expected_until = (NOW + dt.timedelta(minutes=30)).isoformat(timespec="seconds")
        self.assertEqual(entry["unavailable_until"], expected_until)
        self.assertEqual(
            self.router.eligible("auditor"), ["gemini-3.6-flash", "gemini-3.1-flash-lite"]
        )
        # Persistent across instances; no probing while open.
        reloaded = model_router.ModelRouter(self.folder, now=lambda: self.clock)
        self.assertEqual(reloaded.eligible("auditor"), ["gemini-3.6-flash", "gemini-3.1-flash-lite"])
        self.clock = NOW + dt.timedelta(minutes=29, seconds=59)
        self.assertEqual(self.router.eligible("auditor"), ["gemini-3.6-flash", "gemini-3.1-flash-lite"])
        self.clock = NOW + dt.timedelta(minutes=30, seconds=1)
        self.assertEqual(self.router.eligible("auditor")[0], "gemini-3.5-flash-lite")
        self.router.record_success("gemini-3.5-flash-lite")
        self.assertEqual(self.router.health["gemini-3.5-flash-lite"]["consecutive_failures"], 0)
        self.assertIsNone(self.router.health["gemini-3.5-flash-lite"]["unavailable_until"])

    def test_seed_prior_three_503_failures_respects_remaining_cooldown(self):
        last = NOW - dt.timedelta(minutes=5)
        self.router.seed_failures("gemini-3.5-flash-lite", 3, last)
        self.assertEqual(self.router.eligible("auditor")[0], "gemini-3.6-flash")
        self.clock = last + dt.timedelta(minutes=31)
        self.assertEqual(self.router.eligible("auditor")[0], "gemini-3.5-flash-lite")

    def test_success_resets_consecutive_failures(self):
        self.router.record_failure("gemini-3.5-flash-lite", "GEMINI_HTTP_503")
        self.router.record_failure("gemini-3.5-flash-lite", "GEMINI_HTTP_503")
        self.router.record_success("gemini-3.5-flash-lite")
        self.router.record_failure("gemini-3.5-flash-lite", "GEMINI_HTTP_503")
        self.router.record_failure("gemini-3.5-flash-lite", "GEMINI_HTTP_503")
        self.assertEqual(self.router.eligible("auditor")[0], "gemini-3.5-flash-lite")

    def test_failure_classification(self):
        for detail in ("GEMINI_HTTP_503", "GEMINI_HTTP_503: high demand", "GEMINI_HTTP_502",
                       "GEMINI_HTTP_504", "GEMINI_TRANSPORT_FAILED", "GEMINI_UNAVAILABLE"):
            self.assertTrue(model_router.is_temporary_failure(detail), detail)
        for detail in ("GEMINI_HTTP_400", "GEMINI_HTTP_401", "GEMINI_HTTP_429",
                       "GEMINI_RATE_LIMITED", "CONTRADICTED", "UNSUPPORTED", "PRIVACY_BLOCKED"):
            self.assertFalse(model_router.is_temporary_failure(detail), detail)

    def test_auditor_model_never_equals_writer(self):
        self.assertEqual(
            self.router.next_model("auditor", writer_model="gemini-3.1-flash-lite"),
            "gemini-3.5-flash-lite",
        )
        self.assertEqual(
            self.router.next_model("auditor", writer_model="gemini-3.5-flash-lite"),
            "gemini-3.6-flash",
        )
        self.assertEqual(
            self.router.next_model("auditor", writer_model="gemini-3.6-flash"),
            "gemini-3.5-flash-lite",
        )
        self.assertEqual(
            self.router.eligible("writer"),
            ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
        )


class ModelConfigTests(unittest.TestCase):
    def test_generation_config_is_model_specific(self):
        for model in model_router.AUDITOR_CHAIN:
            cfg = model_router.generation_config(model)
            self.assertEqual(cfg, {"temperature": 0, "maxOutputTokens": 16384})
            self.assertNotIn("topP", cfg)
            self.assertNotIn("topK", cfg)
            self.assertNotIn("thinkingConfig", cfg)
        unknown = model_router.generation_config("unknown-model")
        self.assertEqual(unknown, {"maxOutputTokens": 16384})

    def test_gemini_request_uses_actual_model_and_ledger(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        self.enterContext(single_case(folder, CASE["id"], "cli"))
        seen = {}

        class Reply:
            status = 200
            headers = {}
            def __init__(self, payload, raw=None):
                self.payload = payload
                self.raw = raw
            def getheaders(self):
                return []
            def read(self, limit):
                if self.raw is not None:
                    return self.raw[:limit]
                return json.dumps(self.payload).encode()

        class Conn:
            def __init__(self):
                self.replies = [
                    Reply({"totalTokens": 20}),
                    Reply({
                        "modelVersion": "gemini-helium-001",
                        "candidates": [{"finishReason": "STOP", "content": {
                            "parts": [{"text": json.dumps({"checks": []})}]}}],
                        "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 5,
                                          "totalTokenCount": 25},
                    }),
                ]
            def request(self, method, path, body, headers):
                seen["body"] = json.loads(body)
            def getresponse(self):
                return self.replies.pop(0)
            def close(self):
                pass

        conn = Conn()
        client = gemini.Gemini(folder, key="test-key", connect=lambda: conn,
                               sleep=lambda _: None)
        result = client.generate("gemini-helium", "auditor", "request-helium",
                                 {"version": 1, "role": "auditor", "model": "gemini-helium",
                                  "input": {"source": {"case_id": CASE["id"]}, "check_ids": []}, "instructions": gemini.AUDITOR_INSTRUCTIONS})
        self.assertEqual(result, {"checks": []})
        cfg = seen["body"]["generationConfig"]
        self.assertEqual(cfg["temperature"], 0)
        self.assertNotIn("topP", cfg)
        self.assertNotIn("topK", cfg)
        self.assertNotIn("thinkingConfig", cfg)
        self.assertIn("responseSchema", cfg)
        usage = json.loads(client.usage_path.read_text().splitlines()[0])
        self.assertEqual(usage["model"], "gemini-helium")
        self.assertEqual(usage["request_id"], "request-helium")


class CrossModelCacheAndProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def test_cross_model_cache_isolation(self):
        class Client:
            def __init__(self):
                self.calls = []
            def generate(self, model, role, key, req):
                self.calls.append((model, key))
                return {"seen_model": model, "key": key}
        folder = self.out / "cache"
        folder.mkdir(mode=0o700)
        self.enterContext(single_case(folder, "CASE_CACHE", "cli"))
        write_verification(folder)
        client = Client()
        tasks = agents.Tasks(folder, ["M1", "M2"], limit=8, client=client)
        payload = {"source": {"case_id": "CASE_CACHE"}}
        first = tasks.ask("writer", payload, model="M1")
        second = tasks.ask("writer", payload, model="M2")
        again = tasks.ask("writer", payload, model="M1")
        self.assertEqual(first["seen_model"], "M1")
        self.assertEqual(second["seen_model"], "M2")
        self.assertEqual(again, first)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual({call[0] for call in client.calls}, {"M1", "M2"})
        stored = {json.loads(path.read_text())["model"] for path in (folder / "tasks").glob("*.json")}
        self.assertEqual(stored, {"M1", "M2"})
        responses = [json.loads(path.read_text()) for path in (folder / "responses").glob("*.json")]
        self.assertEqual({r["model"] for r in responses}, {"M1", "M2"})
        self.assertEqual({r["request_id"] for r in responses},
                         {call[1] for call in client.calls})

    def test_paid_or_unapproved_models_are_never_routed(self):
        folder = self.out / "paid"
        folder.mkdir(mode=0o700)
        write_verification(folder)
        data = json.loads((folder / "model-catalogue-verification.json").read_text())
        data["models"]["gemini-3.8-pro-paid"] = {
            "available": True, "compatible": True, "structured_json_supported": True}
        (folder / "model-catalogue-verification.json").write_text(json.dumps(data))
        router = model_router.ModelRouter(
            folder,
            chains={"writer": ("gemini-3.1-flash-lite",),
                    "auditor": ("gemini-3.8-pro-paid", "gemini-3.5-flash-lite")},
        )
        self.assertEqual(router.eligible("auditor"), ["gemini-3.5-flash-lite"])
        self.assertTrue(all(model.startswith("gemini-") for model in
                            model_router.WRITER_CHAIN + model_router.AUDITOR_CHAIN))
        self.assertEqual(gemini.HOST, "generativelanguage.googleapis.com")
        self.assertEqual(gemini.API_VERSION, "v1beta")


class FailoverFlowTests(unittest.TestCase):
    class Model:
        def __init__(self, index, failures=None, audit_verdict=None):
            self.index = index
            self.failures = failures or {}
            self.audit_verdict = audit_verdict
            self.calls = []

        def generate(self, model, role, key, req):
            self.calls.append((role, model))
            if role == "writer":
                return writer_answer(self.index)
            error = self.failures.get(model)
            if error is not None:
                if isinstance(error, Exception):
                    raise error
                # First call for this model returns an error; list/ bool support.
                if isinstance(error, list):
                    if error:
                        error.pop(0)
                        raise ValueError(error if isinstance(error, str) else "GEMINI_HTTP_503")
                    error.clear()
                else:
                    raise ValueError(error)
            check_ids = req["input"]["check_ids"]
            if self.audit_verdict:
                return auditor_answer(self.index, check_ids, verdicts=self.audit_verdict)
            return auditor_answer(self.index, check_ids)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        write_verification(self.out)
        self.index = build_index()

    def tasks(self, model, limit=8):
        self.enterContext(single_case(self.out, CASE["id"], "cli"))
        return agents.Tasks(self.out, ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
                            limit=limit, client=model)

    def _fail_with_503_from(self, client, model):
        original = client.generate
        def generate(model_id, role, key, req):
            client.calls.append((role, model_id))
            if role == "auditor" and model_id == model:
                raise ValueError("GEMINI_HTTP_503: high demand")
            if role == "writer":
                return writer_answer(self.index)
            return auditor_answer(self.index, req["input"]["check_ids"])
        client.generate = generate

    def test_failover_503_primary_to_secondary_consumes_reservation_per_model(self):
        model = self.Model(self.index)
        self._fail_with_503_from(model, "gemini-3.5-flash-lite")
        draft, metrics, stats = indexed.process_indexed(
            JOB, self.tasks(model), None, self.out, CASE["id"]
        )
        self.assertEqual(metrics["auditor_model"], "gemini-3.6-flash")
        self.assertEqual(model.calls, [("writer", "gemini-3.1-flash-lite"),
                                       ("auditor", "gemini-3.5-flash-lite"),
                                       ("auditor", "gemini-3.6-flash")])
        with closing(sqlite3.connect(self.out / "usage.sqlite")) as db, db:
            rows = db.execute("SELECT role FROM calls ORDER BY rowid").fetchall()
        self.assertEqual(rows, [("writer",), ("auditor",), ("auditor",)])
        keys = sorted(p.stem for p in (self.out / "tasks").glob("*.json"))
        self.assertEqual(len(keys), 3)
        # Request digests and job envelopes include the actual model ID.
        models_in_jobs = {json.loads((self.out / "tasks" / (key + ".json")).read_text())["model"]
                          for key in keys}
        self.assertEqual(models_in_jobs, {"gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.6-flash"})
        events = [json.loads(l) for l in (self.out / "evidence-audit.jsonl").read_text().splitlines()]
        failover = [e for e in events if e.get("event") == "MODEL_FAILOVER"]
        self.assertEqual(failover[0]["model"], "gemini-3.5-flash-lite")
        accepted = [e for e in events if e.get("event") == "ACCEPTED"][-1]
        self.assertEqual(accepted["auditor_model"], "gemini-3.6-flash")
        health = json.loads((self.out / "model-health.json").read_text())
        self.assertEqual(health["gemini-3.5-flash-lite"]["consecutive_failures"], 1)
        self.assertEqual(health["gemini-3.6-flash"]["consecutive_failures"], 0)

    def test_502_504_and_transport_failover_but_400_429_do_not(self):
        for detail in ("GEMINI_HTTP_502", "GEMINI_HTTP_504", "GEMINI_TRANSPORT_FAILED"):
            out = self.out / ("case-" + detail.replace("_", "-"))
            out.mkdir(mode=0o700)
            write_verification(out)
            model = self.Model(self.index)
            original = model.generate
            def generate(model_id, role, key, req, detail=detail, model=model):
                model.calls.append((role, model_id))
                if role == "writer":
                    return writer_answer(self.index)
                if model_id == "gemini-3.5-flash-lite":
                    raise ValueError(detail)
                return auditor_answer(self.index, req["input"]["check_ids"])
            model.generate = generate
            tasks = agents.Tasks(out, ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"], limit=8, client=model)
            with single_case(out, CASE["id"], "cli"):
                metrics = indexed.process_indexed(JOB, tasks, None, out, CASE["id"])[1]
            self.assertEqual(metrics["auditor_model"], "gemini-3.6-flash", detail)
        for number, detail in enumerate(("GEMINI_HTTP_400: bad schema", "GEMINI_HTTP_429")):
            out = self.out / f"no-{number}"
            out.mkdir(mode=0o700)
            write_verification(out)
            model = self.Model(self.index, failures={"gemini-3.5-flash-lite": detail})
            tasks = agents.Tasks(out, ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"], limit=8, client=model)
            with self.assertRaises(agents.Pending):
                with single_case(out, CASE["id"], "cli"):
                    indexed.process_indexed(JOB, tasks, None, out, CASE["id"])
            self.assertEqual([m for role, m in model.calls if role == "auditor"], ["gemini-3.5-flash-lite"])

    def test_legal_disagreement_never_switches_model(self):
        model = self.Model(self.index, audit_verdict=None)
        writer_count = {"n": 0}
        def generate(model_id, role, key, req):
            model.calls.append((role, model_id))
            if role == "writer":
                writer_count["n"] += 1
                answer = writer_answer(self.index)
                if writer_count["n"] > 1:
                    for claims in answer["boxes"].values():
                        for claim in claims:
                            if claim["claim_id"] == "CL4":
                                claim["summary"] = "The respondent shall pay costs pursuant to the final order."
                return answer
            return auditor_answer(self.index, req["input"]["check_ids"],
                                  verdicts={req["input"]["check_ids"][-1]: "CONTRADICTED"})
        model.generate = generate
        tasks = self.tasks(model)
        with self.assertRaisesRegex(ValueError, "UNRESOLVED_DISPUTE"):
            indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"])
        auditor_models = {m for role, m in model.calls if role == "auditor"}
        self.assertEqual(auditor_models, {"gemini-3.5-flash-lite"})

    def test_circuit_breaker_skips_model_and_does_not_probe(self):
        router = model_router.ModelRouter(self.out, now=lambda: NOW)
        router.seed_failures("gemini-3.5-flash-lite", 3, NOW)
        model = self.Model(self.index)
        tasks = self.tasks(model)
        metrics = indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"], router=router)[1]
        self.assertEqual(metrics["auditor_model"], "gemini-3.6-flash")
        self.assertNotIn(("auditor", "gemini-3.5-flash-lite"), model.calls)
        self.assertEqual([m for r, m in model.calls if r == "auditor"], ["gemini-3.6-flash"])

    def test_secondary_auditor_recovery_after_primary_503(self):
        model = self.Model(self.index, failures={
            "gemini-3.5-flash-lite": "GEMINI_HTTP_503",
        })
        tasks = self.tasks(model, limit=8)
        draft, metrics, stats = indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"])
        self.assertEqual(metrics["auditor_model"], "gemini-3.6-flash")
        self.assertEqual(model.calls, [
            ("writer", "gemini-3.1-flash-lite"),
            ("auditor", "gemini-3.5-flash-lite"),
            ("auditor", "gemini-3.6-flash"),
        ])
        health = json.loads((self.out / "model-health.json").read_text())
        self.assertEqual(health["gemini-3.5-flash-lite"]["consecutive_failures"], 1)
        self.assertEqual(health["gemini-3.6-flash"]["consecutive_failures"], 0)
        events = [json.loads(l) for l in (self.out / "evidence-audit.jsonl").read_text().splitlines()]
        self.assertEqual([e["model"] for e in events if e.get("event") == "MODEL_FAILOVER"],
                         ["gemini-3.5-flash-lite"])

    def test_http_429_quota_exhaustion_stops_without_failover(self):
        class QuotaModel:
            def __init__(self, index):
                self.index = index
                self.calls = []
            def generate(self, model, role, key, req):
                self.calls.append((role, model))
                if role == "writer":
                    return writer_answer(self.index)
                raise agents.QuotaExhausted("GEMINI_QUOTA_EXHAUSTED")
        model = QuotaModel(self.index)
        tasks = self.tasks(model, limit=8)
        with self.assertRaisesRegex(agents.Pending, "QUOTA_EXHAUSTED"):
            indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"])
        self.assertEqual(model.calls, [("writer", "gemini-3.1-flash-lite"),
                                       ("auditor", "gemini-3.5-flash-lite")])
        self.assertTrue(tasks.quota_exhausted)
        health = json.loads((self.out / "model-health.json").read_text())
        self.assertNotIn("gemini-3.5-flash-lite", health)
        self.assertEqual(health["gemini-3.1-flash-lite"]["consecutive_failures"], 0)

    def test_negative_audit_verdict_is_preserved_and_not_overridden(self):
        class DisputeModel:
            def __init__(self, index):
                self.index = index
                self.calls = []
                self.writer_count = 0
            def generate(self, model, role, key, req):
                self.calls.append((role, model))
                if role == "writer":
                    self.writer_count += 1
                    answer = writer_answer(self.index)
                    if self.writer_count > 1:
                        for claims in answer["boxes"].values():
                            for claim in claims:
                                if claim["claim_id"] == "CL4":
                                    claim["summary"] = "The respondent shall pay costs pursuant to the final order."
                    return answer
                return auditor_answer(self.index, req["input"]["check_ids"],
                                      verdicts={req["input"]["check_ids"][-1]: "CONTRADICTED"})
        model = DisputeModel(self.index)
        tasks = self.tasks(model, limit=8)
        with self.assertRaisesRegex(ValueError, "UNRESOLVED_DISPUTE"):
            indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"])
        pending = self.out / "pending-audit-disputes" / (CASE["id"] + ".json")
        self.assertTrue(pending.is_file())
        saved = json.loads(pending.read_text())
        self.assertEqual(len(saved["disputes"]), 1)
        self.assertEqual(saved["auditor_model"], "gemini-3.5-flash-lite")
        self.assertEqual({m for r, m in model.calls if r == "auditor"}, {"gemini-3.5-flash-lite"})

    def test_all_auditors_503_stops_without_using_writer_retry(self):
        model = self.Model(self.index, failures={"gemini-3.5-flash-lite": "GEMINI_HTTP_503",
                                                 "gemini-3.6-flash": "GEMINI_HTTP_503"})
        tasks = self.tasks(model, limit=8)
        with self.assertRaisesRegex(agents.Pending, "NO_ELIGIBLE_AUDITOR"):
            indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"])
        self.assertEqual([m for role, m in model.calls],
                         ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.6-flash"])
        health = json.loads((self.out / "model-health.json").read_text())
        for model_name in ("gemini-3.5-flash-lite", "gemini-3.6-flash"):
            self.assertEqual(health[model_name]["consecutive_failures"], 1)

    def test_budget_limit_stops_failover(self):
        model = self.Model(self.index, failures={"gemini-3.5-flash-lite": "GEMINI_HTTP_503"})
        tasks = self.tasks(model, limit=2)  # writer + failed primary fills the day
        with self.assertRaisesRegex(agents.Pending, "DAILY_LIMIT"):
            indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"])
        with closing(sqlite3.connect(self.out / "usage.sqlite")) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM calls").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)