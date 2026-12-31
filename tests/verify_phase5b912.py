"""Synthetic Gemini calls and isolated ledgers only."""
import datetime as dt
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path
from unittest.mock import patch

from pipelines.automation import agents, audit_replay, gemini, indexed
from pipelines.automation.quota import QuotaManager
from tests import verify_evidence_index as fixture
from tests.verify_pilot_guards import WRITER, AUDITOR, FakeHTTP


class HTTP(FakeHTTP):
    counted = 100
    measured = 131
    failures = 0
    finish = 'STOP'

    def getresponse(self):
        self.status = 200
        if self.path.endswith(':countTokens'):
            self.payload = {'totalTokens': self.counted}
        elif self.path.endswith(':generateContent'):
            self.generations += 1
            if self.generations <= self.failures:
                self.status, self.payload = 503, {'error': {'status': 'UNAVAILABLE'}}
            else:
                self.payload = {'modelVersion': WRITER,
                    'usageMetadata': {'promptTokenCount': self.measured,
                                      'candidatesTokenCount': 34, 'totalTokenCount': self.measured + 34},
                    'candidates': [{'finishReason': self.finish,
                                    'content': {'parts': [{'text': '{"ok":true}'}]}}]}
        else:
            raise AssertionError(self.path)
        return self


class Pilot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(single_case(self.root, fixture.CASE["id"], "cli"))
        self.http = HTTP()
        self.client = gemini.Gemini(self.root, key='synthetic', connect=lambda: self.http,
                                    sleep=lambda _: None)
        self.tasks = agents.Tasks(self.root, [WRITER, AUDITOR], limit=8, client=self.client)
        self.q = self.tasks.budget.quota

    def events(self):
        with closing(sqlite3.connect(self.q.path)) as db, db:
            return db.execute('SELECT key,attempt,tokens FROM quota_events ORDER BY attempt').fetchall()

    def test_bound_inputs_only(self):
        self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.events()[0][2], 131)
        self.assertEqual(self.client.usage_summary()['total_tokens'], 165)
        self.assertEqual(self.http.generations, 1)

    def test_high_water(self):
        self.http.measured = 10
        self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.events()[0][2], 100)

    def test_retry_physical_id(self):
        self.http.failures = 1
        self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        rows = self.events()
        self.assertEqual([row[1:] for row in rows], [(1,100),(2,131)])
        self.assertEqual(json.loads(self.client.usage_path.read_text())['request_id'], rows[1][0])

    def test_rejection_counted(self):
        self.http.finish = 'MAX_TOKENS'
        with self.assertRaisesRegex(agents.Pending, 'MODEL_CALL_FAILED'):
            self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.events()[0][2], 131)

    def test_missing_count(self):
        self.http.counted = None
        with self.assertRaisesRegex(agents.Pending, 'INPUT_COUNT_UNAVAILABLE'):
            self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.http.generations, 0)

    def test_stop_after_count(self):
        def stop(*args):
            (self.root/'STOP').touch()
            return 90
        with patch.object(self.client, 'count_tokens', side_effect=stop):
            with self.assertRaisesRegex(agents.Pending, 'STOPPED'):
                self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.http.generations, 0)

    def test_scopes(self):
        for i, (block, error) in enumerate([
            (self.q.config['shared'], 'INPUT_TOKEN_LIMIT'),
            (self.q.config['shared_project'], 'PROJECT_INPUT_TOKEN_LIMIT'),
            (self.q.config['models'].setdefault(WRITER, {}), 'MODEL_INPUT_TOKEN_LIMIT')
        ]):
            with self.subTest(error=error), patch.dict(block, input_tokens_per_minute=90):
                with self.assertRaisesRegex(agents.Pending, '^'+error+'$'):
                    self.tasks.ask('writer', dict({'i': i}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.http.generations, 0)
        self.assertEqual(len(self.events()), 3)

    def test_exact_boundary_no_double_charge(self):
        self.q.config['shared']['input_tokens_per_minute'] = 100
        self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        with self.assertRaisesRegex(agents.Pending, 'INPUT_TOKEN_LIMIT'):
            self.tasks.ask('writer', dict({'b': 1}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.http.generations, 1)

    def test_peer_ledger_counts(self):
        other = QuotaManager(self.root/'peer')
        group = dict(enabled=True, lock_path=str(self.root/'shared.lock'),
                     ledger_paths=[str(other.path), str(self.q.path)])
        self.q.config['shared_ledger'] = other.config['shared_ledger'] = group
        self.q.config['shared']['input_tokens_per_minute'] = 160
        self.assertEqual(other.reserve('peer', 'writer', WRITER, tokens=80), 'NEW')
        with self.assertRaisesRegex(agents.Pending, 'INPUT_TOKEN_LIMIT'):
            self.tasks.ask('writer', dict({}, source={"case_id": fixture.CASE["id"]}))
        self.assertEqual(self.http.generations, 0)

    def test_stale_or_unbound(self):
        t = dt.datetime(2026,1,5,12,0,tzinfo=dt.UTC)
        self.q.now = lambda: t
        self.q.reserve('a','writer',WRITER, tokens=1)
        for key, model, sec in [('a',AUDITOR,0),('b',WRITER,0),('a',WRITER,61)]:
            self.q.now = lambda: t + dt.timedelta(seconds=sec)
            self.assertEqual(self.q.check_counted_input(key, model, 123), 'STALE_OR_MISSING_RESERVATION')
        self.assertEqual(self.events()[0][2], 1)

    def test_duplicate_replay_and_auditor_only_resume(self):
        # Real cache and indexed path. A rejected answer cannot turn into a receipt.
        f = fixture
        f.write_verification(self.root)
        calls = []
        def answer(model, role, key, req, **kwargs):
            calls.append((role,model))
            if role == 'writer':
                return f.writer_answer(f.build_index())
            result = f.auditor_answer(f.build_index(), req['input']['check_ids'])
            if len(calls) == 2:
                next(c for c in result['checks'] if c['id']=='CL4')['evidence_ids'] *= 2
            return result
        def run():
            return indexed.process_indexed(f.JOB, self.tasks, None, self.root, f.CASE['id'])
        with patch.object(self.client,'generate',side_effect=answer):
            with patch.object(self.client,'auditor_instructions',gemini.AUDITOR_INSTRUCTIONS):
                for _ in range(2):
                    with self.assertRaisesRegex(ValueError,'DUPLICATE_EVIDENCE_IDS:CL4.evidence_ids'):
                        run()
                self.assertEqual(len(calls),2)
                self.assertFalse((self.root/'audit-history'/f"{f.CASE['id']}.jsonl").exists())
                old = {p:p.read_bytes() for d in ['responses','tasks','validated-writers']
                       for p in (self.root/d).glob('*.json')}
            run()
            self.assertEqual(calls,[('writer',WRITER),('auditor',AUDITOR),('auditor',AUDITOR)])
            self.assertEqual(len(self.events()),3)
            self.assertTrue(all(p.read_bytes()==raw for p,raw in old.items()))
            verified = audit_replay.recover(f.JOB, self.root, f.CASE['id'])
            self.assertEqual(verified['mode'],'HASH_BOUND')
            self.assertTrue(verified['coverage_recorded'])
            self.assertFalse(verified['publication_eligible'])
