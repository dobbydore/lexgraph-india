"""Independent synthetic tests for case-scoped citations and process outcomes."""
import copy
import json
import sys
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path
from unittest.mock import patch

from pipelines.automation import agents, audit_sources, audit_replay, gemini, indexed, review_readiness, run
from pipelines.cases import review
from tests import verify_evidence_index as fx
from tests.verify_phase5b912 import HTTP, WRITER, AUDITOR
from tests.verify_phase5b915 import index


class Pilot(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.http = HTTP()
        self.client = gemini.Gemini(self.root, key="synthetic", connect=lambda: self.http,
                                    sleep=lambda _: None)
        self.tasks = agents.Tasks(self.root, [WRITER, AUDITOR], limit=8, client=self.client)
        self.idx, self.view = indexed.indexed_source(fx.JOB, None, None)
        self.policy = audit_sources.writer_policy(self.idx)
        self.cid = fx.CASE["id"]
        self.enterContext(single_case(self.root, self.cid, "cli"))
        fx.write_verification(self.root)

    def request(self):
        data = indexed.writer_input(self.view, 1, [], policy=copy.deepcopy(self.policy))
        return agents.task_request("writer", WRITER, data, self.client)

    def test_narrative_enum_metadata_separate(self):
        original = copy.deepcopy(gemini.SCHEMAS)
        req = self.request()
        payload = self.client.provider_payload(WRITER, "writer", req)
        schema = payload["generationConfig"]["responseSchema"]["properties"]
        for box in schema["boxes"]["properties"].values():
            refs = box["items"]["properties"]["evidence_ids"]
            self.assertEqual(refs["items"]["enum"], self.policy["allowed_evidence_ids"])
            self.assertEqual(refs["minItems"], 1)
            self.assertNotIn("P001_B001", refs["items"]["enum"])
            self.assertNotIn("P020_B003", refs["items"]["enum"])
        self.assertNotIn("enum", schema["metadata"]["properties"]["identity_evidence_ids"]["items"])
        self.assertEqual(original, gemini.SCHEMAS)
        self.assertEqual(json.loads(payload["contents"][0]["parts"][0]["text"])["source"], self.view)

    def test_tampered_request_contract(self):
        req = self.request()
        req["input"]["citation_policy"]["allowed_evidence_ids"].pop()
        with self.assertRaisesRegex(ValueError, "CONTRACT_CHANGED"):
            self.client.provider_payload(WRITER, "writer", req)

    def test_invented_id_in_schema(self):
        req = self.request()
        req["input"]["citation_policy"]["allowed_evidence_ids"].append("P020_B003")
        with self.assertRaisesRegex(ValueError, "INVALID_CITATION_POLICY"):
            self.client.provider_payload(WRITER, "writer", req)

    def test_fresh_writer_cache_and_unmodified_auditor_input(self):
        old = agents.task_request("writer", WRITER, indexed.writer_input(self.view, 1, []), self.client)
        self.assertNotEqual(old["contract_sha256"], self.request()["contract_sha256"])
        self.assertNotEqual(review.digest(old), review.digest(self.request()))
        self.assertNotIn("citation_policy", indexed.auditor_input(self.view, {}, [], 1))

    def test_exclude_header_and_footer(self):
        idx = index("Synopsis.\n", "Judgment / Order of the Supreme Court\n",
                    "The appeal is dismissed in this case.\n", "Headnotes prepared by: Editor.")
        self.assertEqual(audit_sources.writer_policy(idx)["allowed_evidence_ids"], ["P003_B001"])

    def test_costs_followed_by_separate_pending_applications(self):
        idx = index("Judgment / Order of the Supreme Court\n",
                    "66. The parties shall bear their own costs.\n",
                    "67. Pending applications, if any, stand disposed of.\n")
        direction = audit_sources.costs_direction(idx, audit_sources.require_boundary(idx))
        self.assertEqual(direction["status"], "PARTIES_BEAR_OWN_COSTS")
        self.assertEqual(direction["evidence_ids"], ["P002_B001"])

    def test_two_rejected_attempts_never_reach_auditor(self):
        bad = fx.writer_answer(self.idx)
        bad["boxes"]["judgment"][0]["evidence_ids"].append("P020_B003")
        bad["boxes"]["factsInSummary"][0]["evidence_ids"].insert(0, "P001_B001")
        original = copy.deepcopy(bad)
        with patch.object(self.client, "generate", return_value=bad) as gen:
            with self.assertRaisesRegex(ValueError, "INELIGIBLE_NARRATIVE_REFERENCE"):
                indexed.process_indexed(fx.JOB, self.tasks, None, self.root, self.cid)
        self.assertEqual([c.args[1] for c in gen.call_args_list], ["writer", "writer"])
        feedback = gen.call_args.args[3]["input"]["feedback"]
        self.assertEqual(feedback["total_invalid"], 2)
        self.assertNotIn("P020_B003", json.dumps(feedback))
        self.assertEqual(bad, original)
        self.assertFalse((self.root / "validated-writers" / (self.cid+".json")).exists())
        self.assertFalse((self.root / "audit-history" / (self.cid+".jsonl")).exists())

    def test_corrected_attempt_replays(self):
        calls = []
        def generate(model, role, key, req, **kwargs):
            calls.append(role)
            if role == "auditor":
                return fx.auditor_answer(self.idx, req["input"]["check_ids"])
            result = fx.writer_answer(self.idx)
            if len(calls) == 1:
                result["boxes"]["judgment"][0]["evidence_ids"].append("P020_B003")
            return result
        with patch.object(self.client, "generate", side_effect=generate):
            _, metrics, _ = indexed.process_indexed(fx.JOB, self.tasks, None, self.root, self.cid)
        self.assertEqual(calls, ["writer", "writer", "auditor"])
        rows = [dict(id=self.cid, state="AUTO_VERIFIED", draft_sha256=metrics["draft_sha256"])]
        run.require_machine_result(rows, {self.cid: fx.JOB}, self.root, self.cid)

    def test_retry_count_separate_from_token_count(self):
        self.http.failures = 1
        self.tasks.ask("writer", {"source": {"case_id": self.cid}})
        self.tasks.ask("writer", {"source": {"case_id": self.cid}})
        self.assertEqual((self.client.count_posts, self.client.generation_posts), (1, 2))

    def test_flagged_or_pending_never_success(self):
        with patch.object(audit_replay, "recover") as replay:
            for state in ("FLAGGED", "SOURCE_VERIFIED", "PENDING"):
                with self.assertRaisesRegex(ValueError, "NOT_ACCEPTED"):
                    run.require_machine_result([dict(id=self.cid, state=state)], {}, self.root, self.cid)
            replay.assert_not_called()

    def test_stale_or_incomplete_receipt(self):
        rows = [dict(id=self.cid, state="AUTO_VERIFIED", draft_sha256="expected")]
        ok = dict(case_id=self.cid, mode="HASH_BOUND", coverage_recorded=True, terminal=False,
                  receipt={"draft_sha256":"expected"})
        for change in (dict(case_id="other"), dict(mode="LEGACY_CORROBORATED"),
                       dict(coverage_recorded=False), dict(terminal=True),
                       dict(receipt={"draft_sha256":"other"})):
            with patch.object(audit_replay, "recover", return_value={**ok, **change}):
                with self.assertRaisesRegex(ValueError, "REPLAY_FAILED"):
                    run.require_machine_result(rows, {self.cid:fx.JOB}, self.root, self.cid)

    def test_cli_refuses_unscoped_and_multi_case_before_dispatch(self):
        base = ["run", "--mode", "gemini", "--out", str(self.root),
                "--evidence-dir", str(self.root.parent/"outside"), "--ledger", "ledger",
                "--models", WRITER, AUDITOR]
        with patch("pipelines.automation.preflight.assert_safe_to_run"), patch.object(run, "sources") as jobs:
            for extra in ([], ["--case", "A", "--case", "B"]):
                with patch.object(sys, "argv", base + extra):
                    self.assertEqual(run.main(), 2)
            jobs.assert_not_called()

    def test_rejected_writer_task_is_prior_work_without_checkpoint(self):
        original = self.request()
        key = review.digest(original)
        path = self.root / "tasks" / (key + ".json")
        agents.dump(path, dict(original, request_id=key))
        row = dict(id=self.cid, state="SOURCE_VERIFIED")
        result = review_readiness.classify(row, {self.cid: fx.JOB}, self.root)
        self.assertEqual(result["decision"], "PRIOR_OR_PARTIAL_WORK")
        self.assertEqual(result["reason"], "EXISTING_TASK_REVIEW_REQUIRED")

    def test_task_case_substitution_stops_inventory(self):
        original = self.request()
        key = review.digest(original)
        path = self.root / "tasks" / (key + ".json")
        original["input"]["source"]["case_id"] = "OTHER"
        agents.dump(path, dict(original, request_id=key))
        with self.assertRaisesRegex(ValueError, "READINESS_TASK_DIGEST_MISMATCH"):
            review_readiness.prior_task_cases(self.root)
