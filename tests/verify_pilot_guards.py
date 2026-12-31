"""Offline checks for LexGraph India PR 1, first run against d00594b.

Place in tests/verify_pilot_guards.py beside tests/verify_evidence_index.py.
Run from the repository root with Python 3.12 using
    python3 -m unittest -v tests.verify_pilot_guards

The guard tests describe expected behavior and intentionally fail on the
original PR. The controls exercise successful drafting and genuine correction.
All inputs are synthetic. Each test gets its own temporary stores.
"""

import json
import os
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path
from unittest.mock import patch

from pipelines.automation import agents, gemini, indexed, model_router
from tests.verify_evidence_index import (
    CASE, JOB, auditor_answer, build_index, write_verification, writer_answer,
)


WRITER = "gemini-3.1-flash-lite"
AUDITOR = "gemini-3.5-flash-lite"


class FakeHTTP:
    """Answer token counts locally. Fail the first three generation attempts."""

    def __init__(self):
        self.generations = 0

    def request(self, method, path, body, headers):
        if method != "POST":
            raise AssertionError(method)
        self.path = path

    def getresponse(self):
        if self.path.endswith(":countTokens"):
            self.status, self.payload = 200, {"totalTokens": 40}
        elif self.path.endswith(":generateContent"):
            self.generations += 1
            if self.generations <= 3:
                self.status, self.payload = 503, {"error": {"status": "UNAVAILABLE"}}
            else:
                self.status = 200
                self.payload = {
                    "modelVersion": WRITER + "-001",
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps({"status": "ok"})}]},
                    }],
                }
        else:
            raise AssertionError(self.path)
        return self

    def getheaders(self):
        return []

    def read(self, limit):
        return json.dumps(self.payload).encode()[:limit]

    def close(self):
        pass


class FakeModels:
    """The first audit disputes CL4. A later audit can contradict or accept."""

    def __init__(self, change="correct", always_dispute=False):
        self.index = build_index()
        self.change = change
        self.always_dispute = always_dispute
        self.calls = []
        self.writer_count = 0
        self.audit_count = 0

    def generate(self, model, role, key, req):
        self.calls.append((role, model))
        if role == "writer":
            self.writer_count += 1
            answer = writer_answer(self.index)
            if self.writer_count > 1:
                for claims in answer["boxes"].values():
                    for claim in claims:
                        if claim["claim_id"] == "CL4" and self.change != "unchanged":
                            claim["summary"] = (
                                "The respondent must pay the costs of the appeal."
                                if self.writer_count == 2
                                else "The final order fixes the costs payable by the respondent."
                            )
                        if claim["claim_id"] == "CL1" and self.change == "unrelated":
                            claim["summary"] = "Unrequested change to another synthetic claim."
            return answer
        if role != "auditor":
            raise AssertionError(role)
        self.audit_count += 1
        ids = req["input"]["check_ids"]
        if "CL4" not in ids:
            raise AssertionError("Synthetic disputed claim was removed")
        failed = self.always_dispute or self.audit_count == 1
        verdicts = {"CL4": "CONTRADICTED"} if failed else {}
        return auditor_answer(self.index, ids, verdicts=verdicts)


class PilotGuards(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.enterContext(single_case(self.out, CASE["id"], "cli"))
        write_verification(self.out)
        net = patch("socket.socket.connect", side_effect=AssertionError("Live network disabled"))
        net.start()
        self.addCleanup(net.stop)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def run_once(self, client):
        tasks = agents.Tasks(self.out, [WRITER, AUDITOR], limit=8, client=client)
        return indexed.process_indexed(JOB, tasks, None, self.out, CASE["id"])

    def history(self):
        p = self.out / "audit-history" / (CASE["id"] + ".jsonl")
        return [json.loads(row) for row in p.read_text(encoding="utf-8").splitlines()]

    def test_one_reservation_cannot_send_four_generations(self):
        http = FakeHTTP()
        client = gemini.Gemini(
            self.out, key="synthetic", connect=lambda: http, sleep=lambda _: None
        )
        tasks = agents.Tasks(self.out, [WRITER, AUDITOR], limit=1, client=client)
        try:
            tasks.ask("writer", {"source": {"case_id": CASE["id"]}})
        except (agents.Pending, agents.QuotaExhausted):
            pass
        with closing(sqlite3.connect(self.out / "usage.sqlite")) as db, db:
            events = db.execute("SELECT count(*) FROM quota_events").fetchone()[0]
        self.assertEqual(events, 1)
        self.assertEqual(http.generations, 1, "A retry must reserve quota before dispatch")

    def test_unchanged_claim_cannot_clear_a_dispute(self):
        client = FakeModels(change="unchanged")
        with self.assertRaises((ValueError, agents.Pending)):
            self.run_once(client)
        self.assertEqual(client.audit_count, 1)
        self.assertEqual([r["accepted"] for r in self.history()], [False])

    def test_unrelated_edits_cannot_pass_targeted_repair(self):
        client = FakeModels(change="unrelated")
        with self.assertRaises((ValueError, agents.Pending)):
            self.run_once(client)
        self.assertEqual(client.audit_count, 1)
        self.assertEqual([r["accepted"] for r in self.history()], [False])

    def test_restart_after_failed_repair_cannot_generate_again(self):
        client = FakeModels(always_dispute=True)
        with self.assertRaises((ValueError, agents.Pending)):
            self.run_once(client)
        self.assertEqual(client.writer_count, 2)
        self.assertEqual(client.audit_count, 2)
        before = list(client.calls)
        with self.assertRaises((ValueError, agents.Pending)):
            self.run_once(client)
        self.assertEqual(client.calls, before, "A terminal dispute must survive restart")
        self.assertEqual([r["accepted"] for r in self.history()], [False, False])

    def test_preference_cannot_enable_experimental_auditor(self):
        router = model_router.ModelRouter(self.out)
        selected = router.next_model(
            "auditor", writer_model=WRITER, preferred_model="gemini-3.8-flash"
        )
        self.assertIn(selected, {AUDITOR, "gemini-3.6-flash", None})

    def test_control_real_correction_and_reaudit_can_succeed(self):
        client = FakeModels()
        self.run_once(client)
        history = self.history()
        self.assertEqual([r["accepted"] for r in history], [False, True])
        self.assertNotEqual(history[0]["draft_sha256"], history[1]["draft_sha256"])
        writers = {model for role, model in client.calls if role == "writer"}
        auditors = {model for role, model in client.calls if role == "auditor"}
        self.assertTrue(writers and auditors and writers.isdisjoint(auditors))

    def test_control_ordinary_auditor_excludes_both_writers(self):
        router = model_router.ModelRouter(self.out)
        selected = router.next_model("auditor", excluded_models=[WRITER, AUDITOR])
        self.assertEqual(selected, "gemini-3.6-flash")


if __name__ == "__main__":
    unittest.main()
