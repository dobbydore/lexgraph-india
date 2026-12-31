"""Synthetic crash recovery tests. All writes are local to the test directory."""

import json
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path
from unittest.mock import patch

from pipelines.automation import agents, indexed
from tests.verify_pilot_guards import (
    AUDITOR, CASE, JOB, WRITER, FakeModels, write_verification,
)


class Interrupted(Exception):
    pass


class PilotRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(single_case(self.root, CASE["id"], "cli"))
        self.model = FakeModels()
        self.filename = CASE["id"] + ".json"
        self.validated = self.root / "validated-writers" / self.filename
        self.pending = self.root / "pending-audit-disputes" / self.filename
        self.repair = self.root / "repair-state" / self.filename
        write_verification(self.root)
        network = patch("socket.socket.connect", side_effect=AssertionError("Offline tests only"))
        network.start()
        self.addCleanup(network.stop)

    def run_case(self, stop=None, limit=8):
        def progress(state, detail):
            if stop and detail.get("stage") == stop and detail.get("attempt") == 2:
                raise Interrupted(stop)

        tasks = agents.Tasks(self.root, [WRITER, AUDITOR], limit=limit, client=self.model)
        return indexed.process_indexed(
            JOB, tasks, None, self.root, CASE["id"], progress=progress
        )

    def interrupt(self, stage="auditor"):
        with self.assertRaises(Interrupted):
            self.run_case(stop=stage)
        self.assertEqual(self.model.writer_count, 2)
        self.assertEqual(self.model.audit_count, 1)

    def assert_stopped(self):
        previous_calls = list(self.model.calls)
        history = self.root / "audit-history" / (CASE["id"] + ".jsonl")
        previous_audit = history.read_bytes()
        with self.assertRaisesRegex(ValueError, "REPAIR_CHECKPOINT_REVIEW_REQUIRED"):
            self.run_case()
        self.assertEqual(self.model.calls, previous_calls)
        self.assertEqual(history.read_bytes(), previous_audit)

    def test_stop_when_interrupted_before_correction_validation(self):
        self.interrupt("writer_correction_validation")
        self.assert_stopped()

    def test_missing_saved_correction_never_reuses_original_cached_draft(self):
        self.interrupt()
        self.validated.unlink()
        self.assert_stopped()

    def test_changed_correction_is_not_reaudited(self):
        self.interrupt()
        record = json.loads(self.validated.read_text())
        for claims in record["answer"]["boxes"].values():
            claims[0]["summary"] += " Different version."
        self.validated.write_text(json.dumps(record))
        self.assert_stopped()

    def test_changed_repair_provenance_blocks_resume(self):
        self.interrupt()
        record = json.loads(self.validated.read_text())
        record["provenance"]["repair_models"] = []
        self.validated.write_text(json.dumps(record))
        self.assert_stopped()

    def test_missing_repair_state_blocks_an_already_repaired_version(self):
        self.interrupt()
        self.repair.unlink()
        self.assert_stopped()

    def test_saved_repair_resumes_at_auditor_only(self):
        self.interrupt()
        before = list(self.model.calls)
        _, metrics, _ = self.run_case()
        self.assertEqual(self.model.calls, before + [("auditor", AUDITOR)])
        self.assertEqual(metrics["attempts"], 2)

    def test_legacy_pending_dispute_does_not_consume_repair_before_generation(self):
        with self.assertRaises(agents.Pending):
            self.run_case(limit=2)
        self.assertTrue(self.pending.is_file())
        self.assertEqual(self.model.writer_count, 1)
        # Earlier pilot runs retained the pending record and no repair-state file.
        self.repair.unlink()
        _, metrics, _ = self.run_case()
        self.assertEqual(self.model.writer_count, 2)
        self.assertEqual(self.model.audit_count, 2)
        self.assertEqual(metrics["attempts"], 2)


if __name__ == "__main__":
    unittest.main()
