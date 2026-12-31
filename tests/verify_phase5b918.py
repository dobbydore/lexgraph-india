"""Offline pilot sequencing. No historical store or provider is needed."""
import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from pipelines.automation import agents, audit_replay, evidence, gemini, indexed, pilot_guard, run, worker
from pipelines.cases import review

A, B = "CASE_FIRST", "CASE_SECOND"


class PilotGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.queue = worker.JobStore(self.folder)
        self.addCleanup(self.queue.close)
        self.a, _ = self.queue.enqueue(A, "rev", priority=1, lane="inference")
        self.b, _ = self.queue.enqueue(B, "rev", priority=999, lane="inference")

    def build(self, func, cid=A):
        w = worker.Worker(self.folder, func, lane="inference", workers=4, case_id=cid)
        self.addCleanup(w.close)
        return w

    def execute(self, func, cid=A):
        return asyncio.run(self.build(func, cid).run_until_idle())

    def assertUntouched(self):
        self.assertEqual(self.queue.get(self.b)["state"], "PENDING")
        self.assertEqual(self.queue.get(self.b)["attempt"], 0)

    def test_rejection_stops_before_second_and_restart(self):
        calls = []
        def handler(job, progress):
            calls.append(job["case_id"])
            pilot_guard.require_current(self.folder, A)
            raise worker.FlagJob("BAD_EVIDENCE")
        with self.assertRaisesRegex(ValueError, "NOT_ACCEPTED"):
            self.execute(handler)
        self.assertEqual(self.queue.get(self.a)["state"], "FLAGGED")
        with self.assertRaisesRegex(ValueError, "REVIEW_HOLD"):
            self.execute(handler, B)
        with self.assertRaisesRegex(ValueError, "REVIEW_HOLD"):
            with pilot_guard.single_case(self.folder, B, "cli"):
                self.fail()
        self.assertEqual(calls, [A])
        self.assertUntouched()

    def test_cli_blocks_worker(self):
        with pilot_guard.single_case(self.folder, A, "cli"):
            with self.assertRaisesRegex(ValueError, "REVIEW_HOLD|SCOPE_CONFLICT"):
                self.execute(lambda *_: self.fail(), B)
        self.assertUntouched()

    def test_no_implicit_drain(self):
        w = worker.Worker(self.folder, lambda *_: self.fail())
        self.addCleanup(w.close)
        self.assertEqual(asyncio.run(w.run_until_idle()), 0)
        with self.assertRaisesRegex(ValueError, "AMBIGUOUS_QUEUE"):
            self.execute(lambda *_: self.fail(), None)
        self.assertUntouched()

    def test_success_requires_new_review_window(self):
        self.assertEqual(self.execute(lambda job, _: {"state": "AUTO_VERIFIED"}), 1)
        self.assertEqual(self.queue.get(self.a)["state"], "COMPLETED")
        with self.assertRaisesRegex(ValueError, "REVIEW_HOLD"):
            self.execute(lambda *_: self.fail(), B)
        self.assertUntouched()

    def test_failed_handler(self):
        def fail(*args):
            raise RuntimeError("synthetic")
        with self.assertRaisesRegex(ValueError, "NOT_ACCEPTED"):
            self.execute(fail)
        self.assertEqual(self.queue.get(self.a)["state"], "FAILED")
        self.assertUntouched()

    def test_retry_is_not_acceptance(self):
        def later(*args):
            raise worker.RetryLater("DAILY_LIMIT", 5)
        with self.assertRaisesRegex(ValueError, "NOT_ACCEPTED"):
            self.execute(later)
        self.assertEqual(self.queue.get(self.a)["state"], "RETRY_WAIT")
        self.assertUntouched()

    def test_missing_receipt(self):
        def handler(*args):
            return {"case_id": A, "state": "AUTO_VERIFIED"}
        handler.legal_pilot = True
        with self.assertRaisesRegex(ValueError, "NOT_ACCEPTED"):
            self.execute(handler)
        self.assertEqual(self.queue.get(self.a)["state"], "FLAGGED")
        self.assertUntouched()

    def test_flagged_dict(self):
        with self.assertRaisesRegex(ValueError, "NOT_ACCEPTED"):
            self.execute(lambda *_: {"state": "FLAGGED"})
        self.assertUntouched()

    def test_legal_replay_mismatch(self):
        draft = {"id": A}
        stats = dict(draft_sha256=review.digest(draft), audit_sha256="a"*64)
        records = ([dict(id=A, state="SOURCE_VERIFIED")], {A: ({}, {}, {})})
        replay = dict(case_id=A, mode="HASH_BOUND", coverage_recorded=True,
                      terminal=False, receipt=dict(stats, audit_sha256="b"*64))
        with patch.object(evidence, "sources", return_value=records), \
             patch.object(evidence, "packet", return_value={}), \
             patch("pipelines.automation.privacy.screen_packet", return_value=None), \
             patch.object(indexed, "process_indexed", return_value=(draft, stats, {})), \
             patch.object(audit_replay, "recover", return_value=replay) as recover:
            handler = worker.make_legal_handler(self.folder, self.folder, self.folder/"ledger",
                                               client=object())
            with self.assertRaisesRegex(ValueError, "NOT_ACCEPTED"):
                self.execute(handler)
            recover.assert_called_once()
        self.assertEqual(self.queue.get(self.a)["state"], "FLAGGED")
        self.assertUntouched()

    def test_stop_before_claim(self):
        (self.folder / "STOP").touch()
        self.assertEqual(self.execute(lambda *_: self.fail()), 0)
        self.assertFalse(pilot_guard.marker(self.folder).exists())
        self.assertUntouched()

    def test_crash_persists(self):
        code = ("import os,sys; from pipelines.automation.pilot_guard import single_case\n"
                "with single_case(sys.argv[1], 'CASE_FIRST', 'cli'): os._exit(37)")
        proc = subprocess.run([sys.executable, "-B", "-c", code, str(self.folder)],
                              cwd=Path(__file__).resolve().parents[1], timeout=15)
        self.assertEqual(proc.returncode, 37)
        with self.assertRaisesRegex(ValueError, "REVIEW_HOLD"):
            self.execute(lambda *_: self.fail(), B)
        self.assertUntouched()

    def test_shared_lock_different_folders_race(self):
        def attempt(i):
            folder = self.folder / str(i)
            folder.mkdir()
            config = dict(shared_ledger=dict(enabled=True, lock_path=str(self.folder/"shared.lock")))
            (folder / "quota-config.json").write_text(json.dumps(config))
            try:
                with pilot_guard.single_case(folder, A if i%2 else B, "worker" if i%2 else "cli"):
                    return 1
            except ValueError as exc:
                self.assertEqual(str(exc), "PILOT_REVIEW_HOLD")
                return 0
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(16))), 1)

    def test_tampered_marker_and_wrong_case(self):
        with pilot_guard.single_case(self.folder, A, "cli"):
            with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
                pilot_guard.require_current(self.folder, B)
            pilot_guard.marker(self.folder).write_text("{}")
            with self.assertRaisesRegex(ValueError, "HOLD_CHANGED"):
                pilot_guard.require_current(self.folder, A)

    def test_unbound_provider_stopped_before_reservation(self):
        client = gemini.Gemini(self.folder, key="fixture")
        data = {"source": {"case_id": B}}
        tasks = agents.Tasks(self.folder, ["writer", "auditor"], 4, client=client)
        with patch.object(client, "_post") as post, patch.object(tasks.budget, "reserve") as reserve:
            with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
                tasks.ask("writer", data)
            with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
                client.count_tokens("writer", {"input": data})
            post.assert_not_called()
            reserve.assert_not_called()

    def test_json_by_default(self):
        page = self.folder/"index.html"
        with patch("pipelines.automation.report.render", return_value="explicit") as render:
            run.save_report(self.folder, {"case_counts": {}})
            self.assertFalse(page.exists())
            self.assertEqual(json.loads((self.folder/"triage.json").read_text()), {"case_counts": {}})
            render.assert_not_called()
            run.save_report(self.folder, {}, html=True)
            self.assertEqual(page.read_text(), "explicit")
            run.save_report(self.folder, {"later": True})
            render.assert_called_once()
            self.assertEqual(page.read_text(), "explicit")
