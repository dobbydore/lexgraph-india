"""Synthetic evidence, fake provider and temporary private store only."""
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pipelines.automation import agents, audit_replay, audit_sources, gemini, indexed, run
from pipelines.cases import review
from tests import verify_evidence_index as v
from tests.verify_pilot_guards import WRITER, AUDITOR, FakeHTTP


class Sources(unittest.TestCase):
    def setUp(self):
        self.index = {"blocks": [
            dict(evidence_id="H", page=1, text="Reporter summary.\n"),
            dict(evidence_id="B", page=2, text="JUDGMENT / ORDER OF THE SUPREME COURT. 1. Findings."),
            dict(evidence_id="F", page=3, text="33. No order as to costs. "),
        ]}
        position = 0
        for block in self.index["blocks"]:
            block.update(start=position, end=position + len(block["text"]))
            position = block["end"]
        final = self.index["blocks"][-1]
        self.binding = {"claims":[dict(claim_id="C", quote_offsets=[final["start"], final["end"]],
                                        summary="No costs were ordered.", evidence_ids=["F"])]}
        self.answer = dict(checks=[dict(id="identity", evidence_ids=["H"]),
                                   dict(id="C", evidence_ids=["F"])],
                           coverage=[dict(topic="costs", status="COVERED",
                                          claim_ids=["C"], evidence_ids=["F"])])

    def guard(self):
        return audit_sources.guard(self.index, self.binding, self.answer)

    def test_selected_reporter_quote_with_body_reference(self):
        self.binding["claims"][0].update(quote_offsets=[0,10],evidence_ids=["H","F"])
        self.assertEqual(audit_sources.reporter_quotes(self.index, self.binding), ["C"])
        with self.assertRaisesRegex(ValueError, "USE_JUDGMENT_BODY_FOR_PRIMARY_QUOTES:C"):
            self.guard()

    def test_selected_body_quote_with_secondary_reporter(self):
        self.binding["claims"][0].update(evidence_ids=["H","F"])
        self.guard()

    def test_metadata_header_ok(self):
        self.guard()

    def test_unsupported_costs_skip(self):
        self.answer["coverage"][0].update(status="NOT_APPLICABLE", claim_ids=[])
        with self.assertRaisesRegex(ValueError, "EXPRESS_COSTS_REVIEW"):
            self.guard()

    def test_silent_disposition(self):
        self.index["blocks"][-1]["text"] = "Appeal dismissed."
        self.index["blocks"][-1]["end"] = self.index["blocks"][-1]["start"] + len("Appeal dismissed.")
        self.binding["claims"][0]["quote_offsets"] = [self.index["blocks"][-1]["start"],
                                                       self.index["blocks"][-1]["end"]]
        self.answer["coverage"][0].update(status="NOT_APPLICABLE", claim_ids=[])
        self.guard()

    def test_unrelated_claim(self):
        self.binding["claims"][0]["summary"] = "Appeal allowed."
        with self.assertRaisesRegex(ValueError, "COSTS_BINDING_REVIEW"):
            self.guard()

    def test_mismatched_evidence(self):
        self.binding["claims"][0]["evidence_ids"] = ["B"]
        with self.assertRaisesRegex(ValueError, "COSTS_(PASSAGE_)?BINDING_REVIEW"):
            self.guard()

    def test_headnote_only_check(self):
        self.answer["checks"][1]["evidence_ids"] = ["H"]
        with self.assertRaisesRegex(ValueError, "PREAMBLE_ONLY:auditor.C"):
            self.guard()

    def test_reporter_only_writer(self):
        self.binding["claims"][0]["evidence_ids"] = ["H"]
        with self.assertRaisesRegex(ValueError, "PREAMBLE_ONLY:writer.C"):
            self.guard()

    def test_preamble_only_topic(self):
        self.answer["coverage"][0]["evidence_ids"] = ["H"]
        with self.assertRaisesRegex(ValueError, "PREAMBLE_ONLY:coverage.costs"):
            self.guard()

    def test_mixed_and_split(self):
        self.index["blocks"][0]["text"] += "JUDGMENT / "
        self.index["blocks"][1]["text"] = "ORDER OF THE SUPREME COURT. Body."
        self.answer["checks"][1]["evidence_ids"] = ["H","B"]
        self.assertEqual(audit_sources.inspect(self.index,self.binding,self.answer)["mixed"],["auditor.C"])
        with self.assertRaisesRegex(ValueError, "MIXED_BOUNDARY_BLOCK:auditor.C"):
            self.guard()

    def test_two_defects(self):
        idx = v.build_index()
        _, ids, binding = indexed.validate_writer(*v.JOB, idx, v.writer_answer(idx))
        a = v.auditor_answer(idx, ids)
        a["checks"][-1]["evidence_ids"] *= 2
        a["coverage"][-1]["claim_ids"] = []
        for code in ("DUPLICATE_EVIDENCE_IDS", "INVALID_COVERAGE_CLAIM"):
            with self.assertRaisesRegex(ValueError, code):
                indexed.validate_audit(a,ids,idx,v.CACHE,binding=binding)
            a["checks"][-1]["evidence_ids"] = a["checks"][-1]["evidence_ids"][:1]


class Restricted(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.enterContext(single_case(self.folder, v.CASE["id"], "cli"))
        self.models = [WRITER,AUDITOR]
        self.http = FakeHTTP()
        self.client = gemini.Gemini(self.folder,key="synthetic",delays=(),connect=lambda: self.http)
        self.data = {"source":{"case_id":v.CASE["id"]}}
        self.key = review.digest(agents.task_request("auditor",AUDITOR,self.data,self.client))
        self.tasks = agents.SingleAuditTasks(self.folder,self.models,client=self.client,audit_key=self.key)

    def test_one_http_generation(self):
        with self.assertRaises(agents.Pending):
            self.tasks.ask("auditor",self.data,model=AUDITOR)
        with self.assertRaises(agents.Pending):
            self.tasks.ask("auditor",self.data,model=AUDITOR)
        self.assertEqual(self.http.generations,1)

    def test_wrong_role_model_hash(self):
        for role,model,data in [("writer",WRITER,self.data), ("auditor",WRITER,self.data),
                                ("auditor",AUDITOR,dict(self.data, changed=True))]:
            with self.assertRaises(agents.Pending):
                self.tasks.ask(role,data,model=model)
        self.assertFalse(self.tasks.budget.path.exists())
        self.assertEqual(self.http.generations,0)

    def test_no_transport_retry(self):
        with self.assertRaisesRegex(ValueError,"DISABLE_TRANSPORT"):
            agents.SingleAuditTasks(self.folder,self.models,client=gemini.Gemini(self.folder,key='synthetic'),
                                    audit_key=self.key)

    def test_requires_one_case(self):
        for mode,cases in [("gemini",[]), ("gemini",["a","b"]), ("local",["a"])]:
            with self.assertRaisesRegex(ValueError,"REQUIRES_ONE"):
                run.run(SimpleNamespace(mode=mode,case=cases,audit_only_key=self.key))

    def resume(self, dispute):
        idx = v.build_index()
        v.write_verification(self.folder)
        client = self.client
        regular = agents.Tasks(self.folder,self.models,client=client)
        calls = []
        def generate(model,role,key,req,**kwargs):
            calls.append(role)
            if role=="writer":
                return v.writer_answer(idx)
            a = v.auditor_answer(idx,req["input"]["check_ids"])
            if len(calls)==2:
                a["checks"][-1]["evidence_ids"] *= 2
                a["coverage"][-1]["claim_ids"] = []
            elif dispute:
                c = a["coverage"][-1]
                c.update(status="OMITTED",claim_ids=[])
                a.update(material_omission=True,omission_evidence_ids=c["evidence_ids"])
            return a
        cid=v.CASE["id"]
        with patch.object(client,"generate",side_effect=generate):
            with patch.object(client,"auditor_instructions",gemini.AUDITOR_INSTRUCTIONS):
                with self.assertRaisesRegex(ValueError,"DUPLICATE_EVIDENCE_IDS"):
                    indexed.process_indexed(v.JOB,regular,None,self.folder,cid)
            old = {p:p.read_bytes() for d in ["responses","tasks","validated-writers"]
                   for p in (self.folder/d).glob("*.json")}
            task = next(t for p in (self.folder/"tasks").glob("*.json")
                        if (t:=review.read_json(p))["role"]=="auditor")
            key=review.digest(agents.task_request("auditor",AUDITOR,task["input"],client))
            limited=agents.SingleAuditTasks(self.folder,self.models,client=client,audit_key=key)
            if dispute:
                with self.assertRaisesRegex(agents.Pending,"AUDIT_ONLY_SCOPE"):
                    indexed.process_indexed(v.JOB,limited,None,self.folder,cid)
                self.assertTrue((self.folder/"pending-audit-disputes"/(cid+".json")).is_file())
                self.assertEqual(review.read_json(self.folder/"repair-state"/(cid+".json"))["correction_attempts"],0)
            else:
                indexed.process_indexed(v.JOB,limited,None,self.folder,cid)
                self.assertEqual(audit_replay.recover(v.JOB,self.folder,cid)["mode"],"HASH_BOUND")
            self.assertEqual(calls,["writer","auditor","auditor"])
            self.assertTrue(all(p.read_bytes()==raw for p,raw in old.items()))

    def test_resume_with_dispute_preserves_allowance(self):
        self.resume(True)

    def test_resume_complete(self):
        self.resume(False)
