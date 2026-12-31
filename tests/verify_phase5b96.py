"""Offline probes using immutable catalogue values and controlled text, no live cases."""
import unittest
from pipelines.automation import metadata as m, review_export

ITC="CASE_1989_SC_ITC_GEORGE_JOSEPH"


def prove(record, field, text):
    return m.citation_proof(record, record[field], evidence_text=text,
                            citation_evidence_ids=["P001_B001"])


class CitationSourceTests(unittest.TestCase):
    def test_index_never_supplies_missing_neutral(self):
        for case in review_export.CASES:
            r=m.record_for(case)
            with self.subTest(case=case):
                self.assertIsNone(prove(r,"neutral_citation",r["primary_citation"]))

    def test_index_never_supplies_missing_primary(self):
        for case in ("CASE_1951_SC_MACPHERSON_APPANNA", "CASE_1998_SC_TARSEM_SINGH"):
            r=m.record_for(case)
            with self.subTest(case=case):
                self.assertIsNone(prove(r,"primary_citation",r["neutral_citation"]))

    def test_explicit_observation_remains_usable(self):
        r=m.record_for(ITC)
        self.assertEqual(prove(r,"primary_citation","[1989] 1 SCR 469")["method"],"validated_record")

    def test_both_fields_direct(self):
        for case in review_export.CASES:
            r=m.record_for(case)
            text=r["primary_citation"]+" / "+r["neutral_citation"]
            for field in ("primary_citation","neutral_citation"):
                self.assertEqual(prove(r,field,text)["method"],"resolved_evidence")

    def test_frozen_index_does_not_claim_a_pdf_page(self):
        for cid in review_export.CASES:
            idx,=[e for e in m.record_for(cid)["metadata_evidence"] if "index_metadata" in e]
            self.assertNotIn("page",idx)
            self.assertNotIn("PDF page",idx["source_location"])

    def test_no_unobserved_entry(self):
        r=m.record_for(ITC)
        r["metadata_evidence"][0]["observed"]="Date only"
        self.assertIsNone(prove(r,"primary_citation","[1989] 1 SCR 469"))

    def test_no_wrong_page_even_if_field_matches(self):
        r=m.record_for(ITC)
        r["metadata_evidence"][0]["observed"]="AIR 1989 SC 83"
        self.assertIsNone(prove(r,"primary_citation","[1989] 1 SCR 469"))

    def test_unregistered_record_rejected(self):
        r=m.record_for(ITC)
        r["metadata_evidence"][0]["source_sha256"]="d"*64
        self.assertIsNone(prove(r,"primary_citation","[1989] 1 SCR 469"))

    def test_index_entry_still_rejected_if_type_removed(self):
        r=m.record_for(ITC)
        entry=r["metadata_evidence"][-1]
        entry.pop("index_metadata")
        entry.pop("evidence_kind",None)
        entry["citation"]=r["neutral_citation"]
        entry["page"]=1
        self.assertIsNone(prove(r,"neutral_citation",r["primary_citation"]))

    def test_no_unrelated_anchor(self):
        self.assertIsNone(prove(m.record_for(ITC),"primary_citation","[1989] 1 SCR 470"))
