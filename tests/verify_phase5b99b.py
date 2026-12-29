"""Offline structural checks. All input judgments are synthetic."""
import json
import unittest
from pipelines.automation import gemini, indexed
from pipelines.cases import review
from tests import verify_evidence_index as v, verify_phase5b94 as prev


class Coverage(unittest.TestCase):
    def setUp(self):
        self.index = v.build_index()
        _, self.ids, self.binding = indexed.validate_writer(
            v.CASE, v.SPEC, v.CACHE, self.index, v.writer_answer(self.index))
        self.answer = v.auditor_answer(self.index, self.ids)
        self.rows = self.answer["coverage"]

    def validate(self):
        return indexed.validate_audit(self.answer, self.ids, self.index, v.CACHE, binding=self.binding)

    def test_schema(self):
        self.assertIn("coverage", gemini.AUDITOR_SCHEMA["required"])
        self.assertEqual(self.validate()[1]["coverage"]["topics"], 8)

    def test_missing_all(self):
        del self.answer["coverage"]
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_TOPIC"):
            self.validate()

    def test_one_topic_missing(self):
        self.rows.pop()
        with self.assertRaises(ValueError):
            self.validate()

    def test_duplicate(self):
        self.rows[-1] = self.rows[0]
        with self.assertRaises(ValueError):
            self.validate()

    def test_wrong_section(self):
        self.rows[0]["claim_ids"] = ["CL3"]
        with self.assertRaisesRegex(ValueError, "WRONG_COVERAGE_SECTION"):
            self.validate()

    def test_unknown_claim_or_metadata(self):
        for val in (["F99"], ["citations"], ["CL1", "CL1"], [], None, [["CL1"]]):
            self.rows[0]["claim_ids"] = val
            with self.assertRaises(ValueError):
                self.validate()

    def test_claim_evidence(self):
        for ref in ([], ["P999_B888"], None):
            self.rows[-1]["evidence_ids"] = ref
            with self.assertRaises(ValueError):
                self.validate()

    def test_reason_required(self):
        self.rows[-1]["reason"] = " "
        with self.assertRaises(ValueError):
            self.validate()

    def test_no_opt_out_disposition(self):
        self.rows[5].update(status="NOT_APPLICABLE", claim_ids=[])
        with self.assertRaisesRegex(ValueError, "REQUIRED_COVERAGE_TOPIC"):
            self.validate()

    def test_absent_cost_order(self):
        self.rows[-1].update(status="NOT_APPLICABLE", claim_ids=[], reason="The order is silent on costs.")
        self.assertEqual(self.validate()[0], [])

    def test_hidden_omission(self):
        self.rows[-1].update(status="OMITTED", claim_ids=[])
        with self.assertRaisesRegex(ValueError, "COVERAGE_OMISSION_CONFLICT"):
            self.validate()

    def test_repair_feedback(self):
        self.rows[-1].update(status="OMITTED", claim_ids=[], reason="Costs disposition absent.")
        self.answer.update(material_omission=True, omission_evidence_ids=self.rows[-1]["evidence_ids"])
        feedback, stats = self.validate()
        self.assertEqual(feedback[0]["topics"][0]["topic"], "costs")
        self.assertEqual(stats["coverage"]["omitted"], ["costs"])
        self.assertEqual(stats["coverage"]["evidence_references"], 8)

    def test_orphan_omission(self):
        self.answer.update(material_omission=True, omission_evidence_ids=self.rows[-1]["evidence_ids"])
        with self.assertRaisesRegex(ValueError, "COVERAGE_OMISSION_CONFLICT"):
            self.validate()

    def test_duplicate_response_keys(self):
        with self.assertRaisesRegex(ValueError,"DUPLICATE_JSON_FIELD"):
            json.loads('{"coverage":[{"status":"OMITTED","status":"COVERED"}]}',
                       object_pairs_hook=gemini._unique_fields)


class Replay(unittest.TestCase):
    def setUp(self):
        fixture = prev.ReadOnlyReplay("test_success_read_only_without_human_approval")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.f = fixture

    def test_new_digest(self):
        self.assertTrue(self.f.replay()["coverage_recorded"])
        h = json.loads(self.f.history.read_text())
        h["answer"]["coverage"][0]["reason"] = "Altered finding"
        self.f.history.write_text(json.dumps(h))
        with self.assertRaisesRegex(ValueError, "RECEIPT_MISMATCH"):
            self.f.replay()

    def test_legacy_replay(self):
        h = json.loads(self.f.history.read_text())
        del h["answer"]["coverage"]
        del h["stats"]["coverage"]
        h["audit_sha256"] = review.digest(h["answer"])
        self.f.history.write_text(json.dumps(h))
        log = [json.loads(x) for x in self.f.accept.read_text().splitlines()]
        for item in log:
            if item["event"] == "ACCEPTED":
                item.update(audit_sha256=h["audit_sha256"], audit=h["stats"])
        self.f.accept.write_text("".join(json.dumps(x)+"\n" for x in log))
        before = self.f.history.read_bytes()
        rec = self.f.replay()
        self.assertFalse(rec["coverage_recorded"])
        self.assertFalse(rec["publication_eligible"])
        self.assertEqual(before, self.f.history.read_bytes())
