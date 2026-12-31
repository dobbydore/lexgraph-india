#!/usr/bin/env python3
"""Phase 5B.9.1 P0 metadata-integrity regression tests (offline)."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from pipelines.automation import metadata

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / "pipelines/seed/manifests/ica_50_cases.json"
ADDENDUM = REPO / "pipelines/cases/sources/phase5b_acquisition_addendum.json"


class MetadataIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = metadata.load_catalog(MANIFEST, ADDENDUM)

    def test_all_50_registry_cases_are_represented_with_separate_fields(self):
        self.assertEqual(len(self.catalog), 50)
        required = {
            "canonical_case_id", "canonical_display_title", "historical_title_aliases",
            "decision_date", "decision_year", "reporter_year", "primary_citation",
            "parallel_citations", "neutral_citation", "source_partition",
            "metadata_evidence", "verification_state",
        }
        for case_id, record in self.catalog.items():
            self.assertTrue(required.issubset(record), (case_id, required - set(record)))
        inspection = metadata.registry_inspection(self.catalog)
        self.assertEqual(inspection["registry_cases_inspected"], 50)
        self.assertEqual(inspection["reconciled_sc_cases"], 36)
        self.assertEqual(inspection["year_conflict_count"], 12)
        self.assertEqual(inspection["confirmed_year_corrections"], 12)

    def test_air_1989_sc_83_cannot_pass_as_air_1989_sc_839(self):
        record = self.catalog["CASE_1989_SC_ITC_GEORGE_JOSEPH"]
        self.assertEqual(record["primary_citation"], "AIR 1989 SC 839")
        self.assertFalse(metadata.citation_supported(
            record, "AIR 1989 SC 83", evidence_text="1989 AIR 839 1989 SCR (1) 469",
            citation_evidence_ids=["P001_B001"],
        ))
        self.assertTrue(metadata.citation_supported(
            record, "AIR 1989 SC 839", evidence_text="1989 AIR 839 1989 SCR (1) 469",
            citation_evidence_ids=["P001_B001"],
        ))

    def test_registry_only_citations_cannot_establish_accuracy(self):
        record = dict(self.catalog["CASE_1989_SC_ITC_GEORGE_JOSEPH"],
                      verification_state="UNVERIFIED_REGISTRY_ONLY")
        self.assertFalse(metadata.citation_supported(
            record, "AIR 1989 SC 839", evidence_text="judgment body without reporter page",
            citation_evidence_ids=["P001_B001"],
        ))

    def test_empty_citation_evidence_cannot_verify_a_citation(self):
        record = self.catalog["CASE_1989_SC_ITC_GEORGE_JOSEPH"]
        self.assertFalse(metadata.citation_supported(
            record, "AIR 1989 SC 839", evidence_text="AIR 1989 SC 839",
            citation_evidence_ids=[],
        ))
        with self.assertRaisesRegex(ValueError, "CITATION_EVIDENCE_MISSING"):
            metadata.validate_citations(record, ["AIR 1989 SC 839"],
                                        evidence_text="AIR 1989 SC 839",
                                        citation_evidence_ids=[])

    def test_normalised_citation_formats_match_evidence(self):
        record = self.catalog["CASE_1954_SC_SATYABRATA_GHOSE"]
        self.assertTrue(metadata.citation_in_text(
            "AIR 1954 SC 44", "1954 AIR 44 1954 SCR 310",
        ))
        self.assertFalse(metadata.citation_in_text(
            "AIR 1954 SC 44", "1954 AIR 45 1954 SCR 310",
        ))
        chacko = self.catalog["CASE_1970_SC_MC_CHACKO"]
        self.assertTrue(metadata.citation_supported(
            chacko, "(1969) 2 SCC 343", evidence_text="1969 SCC (2) 343",
            citation_evidence_ids=["P001_B001"],
        ))
        self.assertEqual(metadata.citation_signature("[1989] 1 S.C.R. 469"),
                         metadata.citation_signature("1989 SCR (1) 469"))

    def test_metadata_conflict_at_entrypoint_consumes_zero_generation_calls(self):
        from pipelines.automation import indexed
        case = {
            "id": "CASE_1989_SC_ITC_GEORGE_JOSEPH",
            "slug": "itc-ltd-v-george-joseph-fernandes",
            "court": "Supreme Court of India",
            "title": "ITC Ltd. v. George Joseph Fernandes",
            "citation": "AIR 1989 SC 83",  # unverified registry page conflicts
            "decision_year": 1989,
            "linked_provisions": [],
        }
        cache = {
            "source_sha256": "a" * 64,
            "text_sha256": "b" * 64,
            "pages": [{
                "page": 1,
                "text": (
                    "SUPREME COURT OF INDIA\n"
                    "I.T.C. LIMITED v. GEORGE JOSEPH FERNANDES\n"
                    "DATE OF JUDGMENT 06/02/1989\n"
                    "CITATION: 1989 AIR 839 1989 SCR (1) 469\n"
                    "This synthetic page exists only to reach the metadata gate. "
                    + "The Court considered the arbitration clause and the evidence. " * 20
                ),
            }],
        }
        spec = {"index_metadata": {"decision_date": "1989-02-06", "decision_year": 1989}}
        calls = []

        class NeverCalled:
            def __getattr__(self, name):
                calls.append(name)
                raise AssertionError(f"generation path touched: {name}")

        with self.assertRaisesRegex(ValueError, "METADATA_CONFLICT_REVIEW_REQUIRED:CITATION"):
            indexed.process_indexed(
                (case, spec, cache), NeverCalled(), None, REPO, case["id"],
            )
        self.assertEqual(calls, [])

    def test_unresolved_source_conflict_blocks_publication(self):
        unresolved = self.catalog["CASE_1900_CAL_RAJLUKHY_DABEE"]
        self.assertIn("PRIMARY_CITATION_REQUIRES_PRIMARY_SOURCE",
                      unresolved["unresolved_conflicts"])
        self.assertFalse(metadata.publication_eligible(
            unresolved, audit_accepted=True, human_verified=True,
            material_omission=False,
        ))

    def test_legitimate_parallel_citations_are_supported(self):
        chacko = self.catalog["CASE_1970_SC_MC_CHACKO"]
        self.assertTrue(metadata.citation_supported(
            chacko, "(1969) 2 SCC 343", evidence_text="CITATION: 1970 AIR 500 1970 SCR (1) 658 1969 SCC (2) 343",
            citation_evidence_ids=["P001_B001"],
        ))
        itc = self.catalog["CASE_1989_SC_ITC_GEORGE_JOSEPH"]
        self.assertTrue(metadata.citation_supported(
            itc, "[1989] 1 SCR 469", evidence_text="1989 SCR (1) 469",
            citation_evidence_ids=["P001_B001"],
        ))

    def test_incorrect_reporter_pages_are_detected(self):
        chacko = self.catalog["CASE_1970_SC_MC_CHACKO"]
        self.assertEqual(chacko["primary_citation"], "[1970] 1 S.C.R. 658")
        conflicts = {c["field"]: c for c in chacko["registry_conflicts"]}
        self.assertEqual(conflicts["primary_citation"]["registry"], "AIR 1970 SC 504")
        self.assertEqual(conflicts["air_parallel_citation"]["judis_reference"],
                         "AIR 1970 SC 500")
        self.assertFalse(metadata.citation_supported(
            chacko, "AIR 1970 SC 504", evidence_text="1970 AIR 500",
            citation_evidence_ids=["P001_B001"],
        ))
        # The JUDIS AIR 500 reference is preserved as a lead, but only with its
        # own matching evidence; it is not promoted to the verified primary.
        self.assertTrue(metadata.citation_supported(
            chacko, "AIR 1970 SC 500", evidence_text="1970 AIR 500",
            citation_evidence_ids=["P001_B001"],
        ))
        self.assertFalse(metadata.citation_supported(
            chacko, "AIR 1970 SC 500", evidence_text="unrelated text",
            citation_evidence_ids=["P001_B001"],
        ))
        self.assertTrue(metadata.citation_supported(
            chacko, "[1970] 1 S.C.R. 658",
            evidence_text="1970 1 S.C.R. 658", citation_evidence_ids=["P001_B001"],
        ))

    def test_decision_year_and_reporter_year_may_differ(self):
        satyabrata = self.catalog["CASE_1954_SC_SATYABRATA_GHOSE"]
        self.assertEqual(satyabrata["decision_year"], 1953)
        self.assertEqual(satyabrata["reporter_year"], 1954)
        self.assertEqual(satyabrata["decision_date"], "1953-11-16")
        chacko = self.catalog["CASE_1970_SC_MC_CHACKO"]
        self.assertEqual(chacko["decision_year"], 1969)
        self.assertEqual(chacko["reporter_year"], 1970)

    def test_historical_case_ids_remain_stable_after_correction(self):
        hakam = self.catalog["CASE_1971_SC_HUKUM_SINGH"]
        self.assertEqual(hakam["canonical_case_id"], "CASE_1971_SC_HUKUM_SINGH")
        self.assertIn("Hakam Singh", hakam["canonical_display_title"])
        self.assertIn("Hukum Singh", " ".join(hakam["historical_title_aliases"]))
        self.assertEqual(hakam["primary_citation"], "AIR 1971 SC 740")

    def test_hakam_and_hukum_discrepancies_are_detected(self):
        hakam = self.catalog["CASE_1971_SC_HUKUM_SINGH"]
        conflicts = {c["field"]: c for c in hakam["registry_conflicts"]}
        self.assertIn("title", conflicts)
        self.assertEqual(conflicts["title"]["registry"], "Hukum Singh v. Gammon (India) Ltd.")
        self.assertIn("Hakam Singh", conflicts["title"]["verified"])

    def test_metadata_conflict_consumes_zero_generation_calls(self):
        record = self.catalog["CASE_1989_SC_ITC_GEORGE_JOSEPH"]
        spec = {"index_metadata": {"decision_date": "1989-02-06", "decision_year": 1989}}
        with self.assertRaisesRegex(ValueError, "METADATA_CONFLICT_REVIEW_REQUIRED"):
            metadata.assert_pre_generation_ready(
                record, spec,
                case={"title": "ITC Ltd. v. George Joseph Fernandes",
                      "citation": "AIR 1989 SC 83"},
            )

    def test_source_discrepancy_cannot_receive_final_approval(self):
        record = dict(self.catalog["CASE_1989_SC_ITC_GEORGE_JOSEPH"],
                      verification_state="METADATA_REVIEW_REQUIRED")
        self.assertFalse(metadata.publication_eligible(
            record, audit_accepted=True, human_verified=True,
            material_omission=False,
        ))

    def test_material_omission_overrides_publication_eligibility(self):
        record = self.catalog["CASE_1989_SC_ITC_GEORGE_JOSEPH"]
        self.assertTrue(metadata.publication_eligible(
            record, audit_accepted=True, human_verified=True,
            material_omission=False,
        ))
        self.assertFalse(metadata.publication_eligible(
            record, audit_accepted=True, human_verified=True,
            material_omission=True,
        ))

    def test_existing_historical_audits_remain_immutable(self):
        path = Path("/data/home/.lexgraph-evidence/phase5b5/audit-history")
        if not path.is_dir():
            self.skipTest("private audit history not mounted")
        watched = [
            path / "CASE_1989_SC_ITC_GEORGE_JOSEPH.jsonl",
            path / "CASE_1971_SC_HUKUM_SINGH.jsonl",
            path / "CASE_1951_SC_MACPHERSON_APPANNA.jsonl",
        ]
        before = {str(p): p.read_bytes() for p in watched if p.is_file()}
        metadata.load_catalog(MANIFEST, ADDENDUM)
        metadata.registry_inspection(self.catalog)
        for name, content in before.items():
            self.assertEqual(Path(name).read_bytes(), content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
