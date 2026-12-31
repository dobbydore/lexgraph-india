"""The Court's SCR supplement syntax must retain the supplement and page."""
import unittest
from pipelines.automation import metadata as m, review_export as exp


class SupplementTests(unittest.TestCase):
    def test_court_header(self):
        self.assertTrue(m.citation_in_text("[1959] Supp (2) SCR 406","1959 AIR 781 1959 SCR Supl. (2) 406"))

    def test_no_ordinary_volume(self):
        self.assertFalse(m.citation_in_text("[1959] 2 SCR 406","1959 SCR Supl. (2) 406"))

    def test_mismatch(self):
        for field in ("1959 SCR Supl. (1) 406", "1959 SCR Supl. (2) 405", "1958 SCR Supl. (2) 406",
                      "1959 SCR Supl. (2) 4060","1959 SCR Supl. (2) AIR 406","1959 SCR 406"):
            self.assertFalse(m.citation_in_text("[1959] Supp (2) SCR 406",field))

    def test_two_disagreeing_observations(self):
        self.assertIsNone(m.citation_proof({},"[1959] Supp (2) SCR 406",
             evidence_text="[1959] Supp (2) SCR 406 and 1959 SCR Supl. (1) 406",
             citation_evidence_ids=["P001_B001"]))

    def test_no_neutral_from_reporter(self):
        for cid in exp.CASES:
            r=m.record_for(cid)
            self.assertIsNone(m.citation_proof(r,r['neutral_citation'],evidence_text=r['primary_citation'],
                                              citation_evidence_ids=['P001_B001']))

    def test_incomplete_reporter_remains_incomplete(self):
        self.assertFalse(m.citation_in_text("[1951] 1 SCR 161","1951 SCR 161"))

    def test_no_unsupported_record(self):
        r=m.record_for("CASE_1959_SC_GHERULAL_PARAKH")
        self.assertIsNone(m.citation_proof(r,r['primary_citation'],evidence_text="1959 AIR 782",
                                          citation_evidence_ids=['P001_B001']))
