"""Offline regression probes for LexGraph India 63cec30, Python 3.12.

From the repository root, run
    PYTHONPATH=. python3 -B /path/to/verify_phase5b92.py -v
No credentials, private files, network, paid inference or live scheduler needed.
The negative examples deliberately exercise known failures on the baseline.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pipelines.automation import evidence, indexed, metadata as m, privacy, worker

ITC = "CASE_1989_SC_ITC_GEORGE_JOSEPH"
REAL_CITATION = "AIR 1989 SC 839"
BLOCK = "P001_B001"


def supports(record, text, citation=REAL_CITATION, ids=(BLOCK,)):
    return m.citation_supported(record, citation, evidence_text=text,
                                citation_evidence_ids=list(ids))


class CitationChecks(unittest.TestCase):
    def setUp(self):
        # Deliberately do not supply any external source binding. A model's
        # statement that a block is evidence cannot make it evidence.
        self.bare = dict(m.record_for(ITC), metadata_evidence=[])
        self.assertEqual(self.bare["primary_citation"], REAL_CITATION)

    def test_correct_air_order(self):
        self.assertTrue(m.citation_in_text(REAL_CITATION, "1989 AIR 839"))

    def test_reporter_volume_order(self):
        self.assertTrue(m.citation_in_text("[1998] 1 SCR 456", "1998 S.C.R. (1) 456"))

    def test_wrong_claim_correct_document(self):
        self.assertFalse(supports(self.bare, "1989 AIR 839", "AIR 1989 SC 83"))

    def test_empty_evidence_ids_rejected(self):
        self.assertFalse(supports(self.bare, "1989 AIR 839", ids=()))

    def test_right_claim_wrong_document(self):
        self.assertFalse(supports(self.bare, "CITATION: 1989 AIR 83"))

    def test_unrelated_passage_with_nonempty_id(self):
        self.assertFalse(supports(self.bare, "The appeal was dismissed."))

    def test_no_blank_text_without_separate_evidence(self):
        self.assertFalse(supports(self.bare, ""))

    def test_air_court_is_significant(self):
        self.assertFalse(m.citation_in_text(REAL_CITATION, "AIR 1989 Bom 839"))

    def test_scr_supplement_is_significant(self):
        self.assertFalse(m.citation_in_text("[1999] Supp (1) SCR 412", "[1999] 1 SCR 412"))

    def test_four_digit_page_is_not_a_second_year(self):
        # Synthetic format check, not an assertion of any real case citation.
        self.assertTrue(m.citation_in_text("AIR 2000 SC 2003", "AIR 2000 SC 2003"))

    def test_compact_neutral_citation(self):
        self.assertTrue(m.citation_in_text("1989INSC43", "1989INSC43"))


class EntryChecks(unittest.TestCase):
    def check_date_gate(self, cid, expected):
        # Accept a sourced correction or a block. A copied index date alone
        # must not clear a conflict recorded in the source inventory.
        inv = json.loads(m.ADDENDUM.read_text(encoding="utf-8"))
        spec = next(s for s in inv["cases"] if s["case_id"] == cid)
        record = m.record_for(cid)
        if record["decision_date"] == expected:
            self.assertTrue(any(expected in json.dumps(item) for item in
                                record.get("metadata_evidence", [])),
                            "Record the supporting date in the evidence trail")
        else:
            with self.assertRaisesRegex(ValueError, "METADATA_CONFLICT"):
                m.assert_pre_generation_ready(record, spec)

    def test_godrej_date_is_corrected_or_blocked(self):
        self.check_date_gate("CASE_2025_INSC_GODREJ_PROJECTS", "2025-02-03")

    def test_suresh_date_is_corrected_or_blocked(self):
        self.check_date_gate("CASE_2025_INSC_KR_SURESH", "2025-05-02")

    def test_vijaya_date_is_corrected_or_blocked(self):
        self.check_date_gate("CASE_2025_INSC_VIJAYA_BANK", "2025-05-14")

    @staticmethod
    def fixture(cid):
        case = {"id": cid, "court": "Supreme Court of India",
                "slug": "offline-test", "title": "Synthetic record",
                "citation": "AIR 1989 SC 839", "decision_year": 1989,
                "linked_provisions": []}
        spec = {"index_metadata": {"decision_date": "1989-02-06", "decision_year": 1989}}
        cache = {"source_sha256": "a" * 64, "text_sha256": "b" * 64,
                 "pages": [{"page": 1, "text": "Offline fixture only. " * 20}]}
        return case, spec, cache

    def test_unknown_case_stops_before_writer(self):
        cid = "CASE_FAKE_UNKNOWN_2026"
        job = self.fixture(cid)
        self.assertIsNone(m.record_for(cid))
        with tempfile.TemporaryDirectory() as td:
            tasks, router = Mock(), Mock()
            router.next_model.return_value = "fake-writer"
            tasks.ask.side_effect = AssertionError("Writer reached for an unknown case")
            with patch.object(indexed, "_remaining_budget", return_value=4):
                with self.assertRaisesRegex(ValueError, "METADATA_CONFLICT"):
                    indexed.process_indexed(job, tasks, None, Path(td), cid, router=router)
            tasks.ask.assert_not_called()

    def test_worker_reaches_screen_before_generation(self):
        # Exercise the production handler's call to the real packet() function.
        # Stop inside the fake screen. Never use actual evidence or credentials.
        row = {"id": ITC, "state": "SOURCE_VERIFIED"}
        job = self.fixture(ITC)
        job[0]["title"] = m.record_for(ITC)["canonical_display_title"]

        class ScreenReached(Exception):
            pass

        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(evidence, "sources", return_value=([row], {ITC: job})),
            patch.object(privacy, "screen_packet", side_effect=ScreenReached) as screen,
            patch.object(indexed, "process_indexed") as dispatch,
        ):
            handler = worker.make_legal_handler(td, Path(td), Path(td) / "mock.json", client=Mock())
            with self.assertRaises(ScreenReached):
                handler({"case_id": ITC}, Mock())
            self.assertEqual(screen.call_args.args[0]["case_id"], ITC)
            dispatch.assert_not_called()


class PromptCompletenessChecks(unittest.TestCase):
    def test_writer_and_auditor_require_completeness_without_claim_cap(self):
        import re

        from pipelines.automation import gemini
        writer = re.sub(r"\s+", " ", gemini.WRITER_INSTRUCTIONS).casefold()
        auditor = re.sub(r"\s+", " ", gemini.AUDITOR_INSTRUCTIONS).casefold()
        self.assertNotIn("one to four", writer)
        for term in ("no fixed maximum", "procedural history", "statutory provisions",
                     "qualifications or exceptions", "final disposition"):
            self.assertIn(term, writer)
        for term in ("factual accuracy", "material completeness", "material omissions",
                     "procedural history", "final disposition"):
            self.assertIn(term, auditor)


class ProofAndRemediationChecks(unittest.TestCase):
    def test_proof_methods_and_validated_record_fields(self):
        record = m.record_for(ITC)
        evidence_proof = m.citation_proof(
            record, REAL_CITATION,
            evidence_text="1989 AIR 839 1989 SCR (1) 469",
            citation_evidence_ids=[BLOCK],
        )
        self.assertEqual(evidence_proof["method"], "resolved_evidence")
        record_proof = m.citation_proof(
            record, REAL_CITATION,
            evidence_text="[1989] 1 SCR 469", citation_evidence_ids=[BLOCK],
        )
        self.assertEqual(record_proof["method"], "validated_record")
        self.assertEqual(record_proof["case_id"], ITC)
        self.assertRegex(record_proof["source_sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(record_proof["source_location"])
        self.assertEqual(record_proof["citation"], REAL_CITATION)

    def test_contradictory_evidence_blocks_record_fallback(self):
        record = m.record_for(ITC)
        self.assertIsNone(m.citation_proof(
            record, REAL_CITATION, evidence_text="CITATION: 1989 AIR 83",
            citation_evidence_ids=[BLOCK],
        ))
        self.assertFalse(m.citation_supported(
            record, REAL_CITATION, evidence_text="CITATION: 1989 AIR 83",
            citation_evidence_ids=[BLOCK],
        ))

    def test_adjacent_reporter_boundaries_are_not_crossed(self):
        text = "1989 AIR 839 1989 SCR (1) 469"
        self.assertTrue(m.citation_in_text("AIR 1989 SC 839", text))
        self.assertTrue(m.citation_in_text("[1989] 1 SCR 469", text))
        self.assertFalse(m.citation_in_text("AIR 1989 SC 469", text))
        self.assertFalse(m.citation_in_text("AIR 1989 SC 839",
                                             "AIR 1989 Bom 839"))
        self.assertFalse(m.citation_in_text("AIR 1989 SC 839",
                                             "1989 AIR 8391"))
        self.assertTrue(m.citation_in_text("AIR 2000 SC 2003",
                                            "AIR 2000 SC 2003"))
        self.assertFalse(m.citation_in_text("1989 AIR 839", "AIR 1989 SC 83"))
        self.assertFalse(m.citation_in_text("[1999] 1 SCR 412",
                                             "[1999] Supp (1) SCR 412"))
        self.assertFalse(m.citation_in_text("[1959] Supp (2) SCR 406",
                                             "[1959] Supp (1) SCR 406"))
        self.assertTrue(m.citation_in_text("2025 INSC 143", "2025INSC143"))
        self.assertFalse(m.citation_in_text("2025 INSC 143", "2025 AIR 143"))

    def test_external_proof_requires_case_hash_location_and_citation(self):
        record = json.loads(json.dumps(m.record_for(ITC)))
        for key in ("source_sha256", "source_location", "case_id", "citation"):
            broken = json.loads(json.dumps(record))
            proof_entries = [
                e for e in broken["metadata_evidence"]
                if e.get("citation") == REAL_CITATION
                or REAL_CITATION in str(e.get("observed", ""))
            ]
            entry = proof_entries[0]
            entry.pop(key, None)
            if key == "citation":
                entry["observed"] = "official source record"
            broken["metadata_evidence"] = [entry] + [
                e for e in broken["metadata_evidence"] if e not in proof_entries
            ]
            self.assertFalse(m.citation_supported(
                broken, REAL_CITATION, evidence_text="[1989] 1 SCR 469",
                citation_evidence_ids=[BLOCK],
            ), key)

    def test_date_resolution_preserves_original_index_date(self):
        cases = {
            "CASE_2025_INSC_GODREJ_PROJECTS": ("2025-02-03", "2025-02-02"),
            "CASE_2025_INSC_KR_SURESH": ("2025-05-02", "2025-05-01"),
            "CASE_2025_INSC_VIJAYA_BANK": ("2025-05-14", "2025-05-13"),
        }
        inv = json.loads(m.ADDENDUM.read_text(encoding="utf-8"))
        specs = {x["case_id"]: x for x in inv["cases"]}
        for cid, (expected, original) in cases.items():
            record = m.record_for(cid)
            self.assertEqual(record["decision_date"], expected)
            self.assertEqual(record["index_decision_date"], original)
            self.assertEqual(record["decision_date_resolution"]["original_index_decision_date"], original)
            self.assertTrue(any(expected in json.dumps(e) for e in record["metadata_evidence"]))
            self.assertTrue(m.assert_pre_generation_ready(record, specs[cid]))
            broken = dict(record, decision_date_resolution=None)
            with self.assertRaisesRegex(ValueError, "METADATA_CONFLICT"):
                m.assert_pre_generation_ready(broken, specs[cid])

    def test_supplement_scr_citations_and_chacko_mapping(self):
        expected = {
            "CASE_1959_SC_GHERULAL_PARAKH": "[1959] Supp (2) SCR 406",
            "CASE_1962_SC_BK_MONDAL": "[1962] Supp (1) SCR 876",
            "CASE_2000_SC_LATA_CONSTRUCTION": "[1999] Supp (1) SCR 412",
            "CASE_2000_SC_GHAZIABAD_DEVELOPMENT": "[2000] Supp (1) SCR 447",
        }
        for cid, citation in expected.items():
            record = m.record_for(cid)
            self.assertEqual(record["primary_citation"], citation)
            self.assertFalse(record["unresolved_conflicts"])
            self.assertIsNotNone(m.citation_signature(citation))
        chacko = m.record_for("CASE_1970_SC_MC_CHACKO")
        self.assertEqual(chacko["primary_citation"], "[1970] 1 S.C.R. 658")
        fields = {c["field"] for c in chacko["registry_conflicts"]}
        self.assertTrue({"primary_citation", "air_parallel_citation"}.issubset(fields))
        self.assertEqual(chacko["registry_citation"], "AIR 1970 SC 504")

    def test_entrypoint_identity_and_hash_mismatches_before_dispatch(self):
        case = {
            "id": ITC, "title": m.record_for(ITC)["canonical_display_title"],
            "court": "Supreme Court of India", "slug": "offline-test",
            "citation": REAL_CITATION, "decision_year": 1989,
            "linked_provisions": [],
        }
        spec = {
            "index_metadata": {"decision_date": "1989-02-06", "decision_year": 1989},
            "document_sha256": "a" * 64, "text_sha256": "b" * 64,
        }
        cache = {"source_sha256": "a" * 64, "text_sha256": "b" * 64,
                 "pages": [{"page": 1, "text": "Offline fixture only. " * 20}]}
        cases = [
            ((case, spec, cache), "CASE_OTHER_UNKNOWN", "METADATA_CONFLICT"),
            ((case, {"index_metadata": spec["index_metadata"], "text_sha256": "b" * 64}, cache),
             ITC, "EVIDENCE_IDENTITY_MISMATCH"),
            ((case, spec, dict(cache, source_sha256="c" * 64)), ITC,
             "EVIDENCE_IDENTITY_MISMATCH"),
        ]
        for job, requested, pattern in cases:
            with self.subTest(pattern=pattern, requested=requested):
                tasks, router = Mock(), Mock()
                with tempfile.TemporaryDirectory() as td:
                    with self.assertRaisesRegex(ValueError, pattern):
                        indexed.process_indexed(job, tasks, None, Path(td), requested, router=router)
                tasks.ask.assert_not_called()

    def test_checkpoint_identity_mismatch_blocks_before_dispatch(self):
        case = {
            "id": ITC, "title": m.record_for(ITC)["canonical_display_title"],
            "court": "Supreme Court of India", "slug": "offline-test",
            "citation": REAL_CITATION, "decision_year": 1989,
            "linked_provisions": [],
        }
        spec = {
            "index_metadata": {"decision_date": "1989-02-06", "decision_year": 1989},
            "document_sha256": "a" * 64, "text_sha256": "b" * 64,
        }
        cache = {"source_sha256": "a" * 64, "text_sha256": "b" * 64,
                 "pages": [{"page": 1, "text": "Offline fixture only. " * 20}]}
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            vdir = folder / "validated-writers"
            vdir.mkdir()
            (vdir / f"{ITC}.json").write_text(json.dumps({
                "case_id": "CASE_WRONG_ID", "index_sha256": "0" * 64,
                "answer": {}, "provenance": {},
            }))
            tasks, router = Mock(), Mock()
            with self.assertRaisesRegex(ValueError, "CHECKPOINT_IDENTITY"):
                indexed.process_indexed((case, spec, cache), tasks, None, folder, ITC, router=router)
            tasks.ask.assert_not_called()

    def test_worker_blocked_screen_makes_no_provider_call(self):
        row = {"id": ITC, "state": "SOURCE_VERIFIED"}
        job = EntryChecks.fixture(ITC)
        job[0]["title"] = m.record_for(ITC)["canonical_display_title"]
        provider = Mock()
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(evidence, "sources", return_value=([row], {ITC: job})),
            patch.object(privacy, "screen_packet", side_effect=privacy.ScreenBlocked(["EMAIL"])) as screen,
            patch.object(indexed, "process_indexed") as dispatch,
        ):
            handler = worker.make_legal_handler(td, Path(td), Path(td) / "mock.json", client=provider)
            with self.assertRaises(worker.FlagJob) as caught:
                handler({"case_id": ITC}, Mock())
            self.assertEqual(caught.exception.reason, "PRIVACY_BLOCKED")
            self.assertEqual(screen.call_count, 1)
            dispatch.assert_not_called()
            provider.generate.assert_not_called()


class CandidateMetadataEnforcementTests(unittest.TestCase):
    def _fixture(self, cid, material_omission=False):
        root = Path(self.td.name)
        from pipelines.cases import review
        from pipelines.pilot.common import sha256_hex
        quote = "Synthetic fixture passage long enough for a pinpoint."
        pages = [{"page": 1, "text": quote + "\nSynthetic extra content."}]
        raw = root / "cases" / "raw" / f"{cid}__{'a' * 64}.pdf"
        text_path = root / "cases" / "text" / f"{cid}__{'a' * 64}.json"
        raw.parent.mkdir(parents=True, exist_ok=True)
        text_path.parent.mkdir(parents=True, exist_ok=True)
        raw.write_bytes(b"%PDF-1.0\nsynthetic fixture only")
        doc_hash = sha256_hex(raw.read_bytes())
        stitched = "\n\f\n".join(p["text"] for p in pages).strip()
        text_hash = sha256_hex(stitched.encode())
        raw = raw.rename(raw.with_name(f"{cid}__{doc_hash}.pdf"))
        text_path = text_path.with_name(f"{cid}__{doc_hash}.json")
        record = {
            "case_id": cid, "document_sha256": doc_hash, "text_sha256": text_hash,
            "page_count": 1, "extraction_version": "synthetic",
            "retrieved_at_utc": "2026-12-27T13:00:00Z",
        }
        review.write_json(text_path, record | {"pages": pages})
        ledger = root / "ledger.json"
        review.write_json(ledger, {"cases": [{
            "case_id": cid, "status": "ACQUIRED", "document_sha256": doc_hash,
            "text_sha256": text_hash, "page_count": 1,
            "extraction_version": "synthetic", "retrieved_at_utc": "2026-12-27T13:00:00Z",
            "source_authority": "AWS_OPEN_DATA",
            "original_object_key": "synthetic/key.pdf",
            "resolved_urls": ["https://example.gov/synthetic.pdf"],
            "dataset_licence": "CC-BY-4.0",
        }]})
        manifest = json.loads((review.ROOT / "pipelines/seed/manifests/ica_50_cases.json").read_text())
        prior = next(x for x in manifest["cases"] if x["id"] == cid)
        anchor = {"page": 1, "quote": quote}
        meta = {
            "title": prior["title"], "court": "Supreme Court of India",
            "decision_date": "1989-02-06", "decision_year": 1989,
            "slug": prior["slug"], "primary_citation": "AIR 1989 SC 839",
            "reporter_citations": [{"value": "AIR 1989 SC 839", "year": 1989}],
            "neutral_citation": None, "bench": ["Synthetic Judge"],
            "status": {"value": "UNKNOWN"},
            "pinpoints": {"identity": anchor, "decision_date": anchor, "coram": anchor},
        }
        draft = {
            "case_id": cid, "source_sha256": doc_hash, "text_sha256": text_hash,
            "metadata": meta, "aliases": [],
            "material_omission": material_omission,
            "boxes": {k: [{"summary": "Synthetic claim.", "pinpoint": anchor}]
                      for k in ("factsInSummary", "legalIssuesDiscussed", "judgment", "keyLegalTakeaways")},
        }
        # Identity/title/citation must align with the catalogue for the resolved ITC fixture.
        if cid == ITC:
            records = m.load_catalog()
            rec = records[cid]
            meta.update(title=rec["canonical_display_title"],
                        primary_citation=rec["primary_citation"],
                        reporter_citations=[{"value": rec["primary_citation"], "year": rec["reporter_year"]}])
        drafts = root / "drafts"; drafts.mkdir()
        review.write_json(drafts / f"{cid}.json", draft)
        source = json.loads(ledger.read_text())["cases"][0]
        sections = {
            "source": {"source_metadata_sha256": review.digest({
                k: source.get(k) for k in ("source_authority", "original_object_key",
                                           "resolved_urls", "retrieved_at_utc", "dataset_licence")})},
            "identity": {"metadata_sha256": review.digest(meta)},
            "editorial": {"draft_sha256": review.digest(draft)},
        }
        bindings = {"case_id": cid, "source_sha256": doc_hash, "text_sha256": text_hash}
        cases = []
        for section, extra in sections.items():
            cases.append({"case_id": cid, section: bindings | extra | {
                "disposition": "VERIFIED", "reviewer": "fixture reviewer",
                "reviewed_at": "2026-12-27T13:05:00Z",
            }})
        # Merge section attestations into one case record.
        merged = {"case_id": cid}
        for item in cases:
            merged.update({k: v for k, v in item.items() if k != "case_id"})
        review_import = {"schema_version": 1, "cases": [merged]}
        return review, root, ledger, drafts, review_import

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)

    def test_unresolved_metadata_blocks_under_valid_attestations(self):
        cid = "CASE_1900_CAL_RAJLUKHY_DABEE"
        review, root, ledger, drafts, incoming = self._fixture(cid)
        # For the unresolved case use its manifest citation/title/date in draft.
        draft_path = drafts / f"{cid}.json"
        draft = json.loads(draft_path.read_text())
        manifest = json.loads((review.ROOT / "pipelines/seed/manifests/ica_50_cases.json").read_text())
        prior = next(x for x in manifest["cases"] if x["id"] == cid)
        anchor = {"page": 1, "quote": "Synthetic fixture passage long enough for a pinpoint."}
        # Rebuild with matching draft digest for attestations.
        meta = draft["metadata"]
        meta.update(title=prior["title"], decision_date="1900-01-01", decision_year=1900,
                    primary_citation=prior["citation"],
                    reporter_citations=[{"value": prior["citation"], "year": 1900}])
        draft["metadata"] = meta
        review.write_json(draft_path, draft)
        source = json.loads(ledger.read_text())["cases"][0]
        base = {"case_id": cid, "source_sha256": draft["source_sha256"], "text_sha256": draft["text_sha256"]}
        incoming["cases"][0]["identity"] = base | {
            "metadata_sha256": review.digest(meta), "disposition": "VERIFIED",
            "reviewer": "fixture reviewer", "reviewed_at": "2026-12-27T13:05:00Z",
        }
        incoming["cases"][0]["editorial"] = base | {
            "draft_sha256": review.digest(draft), "disposition": "VERIFIED",
            "reviewer": "fixture reviewer", "reviewed_at": "2026-12-27T13:05:00Z",
        }
        registry, _ = review.assess(root, [ledger], drafts, incoming, {"fixture reviewer"})
        row = next(x for x in registry["cases"] if x["case_id"] == cid)
        self.assertFalse(row["eligible"])
        self.assertTrue(any("METADATA_REVIEW_REQUIRED" in b for b in row["blockers"]), row["blockers"])
        # Legacy Mohori pilot remains the sole eligible baseline.
        baseline, _ = review.assess()
        self.assertEqual(baseline["eligible_cases"], 1)

    def test_material_omission_blocks_under_valid_attestations(self):
        review, root, ledger, drafts, incoming = self._fixture(ITC, material_omission=True)
        registry, _ = review.assess(root, [ledger], drafts, incoming, {"fixture reviewer"})
        row = next(x for x in registry["cases"] if x["case_id"] == ITC)
        self.assertFalse(row["eligible"])
        self.assertIn("MATERIAL_OMISSION_REVIEW_REQUIRED", " ".join(row["blockers"]))
        self.assertIn("UNKNOWN_STATUS_NEEDS_D1_SCHEMA_SUPPORT", " ".join(row["blockers"]))


if __name__ == "__main__":
    unittest.main()
