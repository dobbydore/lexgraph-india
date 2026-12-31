"""Transport-independent legal scope tests. All I/O is synthetic and temporary."""
import contextvars
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pipelines.automation import agents, gemini, gemma_experimental as ge, pilot_guard as guard
from tests.verify_phase5b912 import AUDITOR, HTTP, WRITER
from tests.verify_gemma import FakeClient

A, B = "CASE_ALPHA", "CASE_BETA"


def data(case=A):
    return {"source": {"case_id": case}}


class ScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.http = HTTP()
        self.transport = Mock(return_value=self.http)
        self.client = gemini.Gemini(self.root, key="synthetic", connect=self.transport,
                                    sleep=lambda _: None)
        self.tasks = agents.Tasks(self.root, [WRITER, AUDITOR], client=self.client)
        self.request = agents.task_request("writer", WRITER, data(), self.client)

    def scope(self):
        return guard.single_case(self.root, A, "cli")

    def untouched(self):
        self.transport.assert_not_called()
        self.assertFalse(self.tasks.budget.path.exists())
        self.assertFalse((self.root / "tasks").exists())
        self.assertFalse((self.root / "responses").exists())

    def test_injected_transport_cannot_opt_out(self):
        self.client.requires_pilot_scope = False
        with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            self.tasks.ask("writer", data())
        self.untouched()

    def test_unknown_client_cannot_opt_out(self):
        for client in (Mock(spec=["generate"]), Mock(requires_pilot_scope=False)):
            t = agents.Tasks(self.root, [WRITER, AUDITOR], client=client)
            with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
                t.ask("writer", data())
            client.generate.assert_not_called()
        self.untouched()

    def test_missing_and_malformed_source(self):
        with self.scope():
            for payload in ({}, data(""), data(None), data(7), {"source": []}, data("x")):
                with self.assertRaisesRegex(ValueError, "CASE_REQUIRED"):
                    self.tasks.ask("writer", payload)
        self.untouched()

    def test_other_case_before_reservation(self):
        with self.scope(), self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            self.tasks.ask("auditor", data(B))
        self.untouched()

    def test_other_folder(self):
        with self.scope(), self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            guard.require_input(self.root/"other", data())
        self.untouched()

    def test_direct_post(self):
        with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            self.client._post("models/test:countTokens", {}, case_id=A)
        self.untouched()

    def test_direct_count(self):
        with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            self.client.count_tokens(WRITER, self.request)
        self.untouched()

    def test_direct_generate(self):
        with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            self.client.generate(WRITER, "writer", "synthetic", self.request)
        self.untouched()

    def test_valid_retries_own_reservations(self):
        self.http.failures = 1
        with self.scope():
            self.assertEqual(self.tasks.ask("writer", data()), {"ok": True})
        self.assertEqual((self.client.count_posts, self.client.generation_posts), (1, 2))
        with closing(sqlite3.connect(self.tasks.budget.path)) as db, db:
            self.assertEqual(db.execute("SELECT attempt FROM quota_events ORDER BY attempt").fetchall(),
                             [(1,), (2,)])

    def test_stop_after_transport_connect(self):
        def stop():
            (self.root / "STOP").touch()
            return self.http
        self.transport.side_effect = stop
        with self.scope(), self.assertRaisesRegex(ValueError, "STOPPED"):
            self.client.count_tokens(WRITER, self.request)
        self.assertEqual(self.client.count_posts, 0)

    def test_retry_after_marker_mutation(self):
        self.http.failures = 1
        self.client._sleep = lambda _: guard.marker(self.root).write_text("changed")
        with self.scope(), self.assertRaises(agents.Pending):
            self.tasks.ask("writer", data())
        self.assertEqual(self.client.generation_posts, 1)
        with closing(sqlite3.connect(self.tasks.budget.path)) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM quota_events").fetchone()[0], 1)

    def test_cached_result_still_requires_scope(self):
        with self.scope():
            self.tasks.ask("writer", data())
        with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            self.tasks.ask("writer", data())
        self.assertEqual(self.client.generation_posts, 1)

    def test_copied_context_expires_with_owner(self):
        with self.scope():
            context = contextvars.copy_context()
        with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            context.run(self.tasks.ask, "writer", data())
        self.untouched()

    def test_local_adapter_requires_scope(self):
        t = agents.Tasks(self.root, [WRITER, AUDITOR], port=9000)
        with patch.object(agents, "local_model") as local:
            with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
                t.ask("writer", data())
            local.assert_not_called()
        self.untouched()

    def test_gemma_scope_and_cross_case(self):
        fake = FakeClient([])
        runner = ge.GemmaExperimental(self.root, client=fake)
        def block(cid):
            return dict(case_id=cid, evidence_id="P001_B001", text="Judgment", page=1)
        with self.assertRaisesRegex(ValueError, "SCOPE_REQUIRED"):
            runner.run_task(ge.GEMMA_26B, "document_classification", [block(A)])
        with self.scope(), self.assertRaisesRegex(ValueError, "CROSS_CASE"):
            runner.run_task(ge.GEMMA_26B, "document_classification", [block(A), block(B)])
        self.assertFalse(fake.payloads)
        self.untouched()

    def test_gemma_schema_fallback_has_own_reservation(self):
        fake = FakeClient([ValueError("GEMINI_HTTP_400:schema"), {
            "summary": "An experimental summary.", "evidence_ids": ["P001_B001"]}])
        runner = ge.GemmaExperimental(self.root, client=fake, reserve_for_main_pilot=0)
        with guard.single_case(self.root, "CASE_GEMMA", "cli"):
            runner.run_task(ge.GEMMA_31B, "preliminary_case_summary",
                            [dict(case_id="CASE_GEMMA", evidence_id="P001_B001", text="X", page=1)])
        with closing(sqlite3.connect(runner.quota.path)) as db, db:
            rows = db.execute("SELECT key,logical_key,attempt FROM quota_events ORDER BY attempt").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0][0], rows[1][0])
        self.assertEqual(rows[1][1:], (rows[0][0], 2))

    def test_raw_wire_disagrees_with_outer_scope(self):
        other = agents.task_request("writer", WRITER, data(B), self.client)
        wire = self.client.provider_payload(WRITER, "writer", other)
        with self.scope(), self.assertRaisesRegex(ValueError, "WIRE_CASE_MISMATCH"):
            self.client._post("models/test:generateContent", wire, case_id=A)
        self.untouched()

    def test_raw_wire_missing_identity(self):
        with self.scope(), self.assertRaisesRegex(ValueError, "INVALID_WIRE_INPUT"):
            self.client._post("models/test:generateContent", {}, case_id=A)
        self.untouched()
