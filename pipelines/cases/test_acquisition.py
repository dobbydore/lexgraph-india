"""Offline regression tests for targeted Phase 5B acquisition."""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from pipelines.cases import fetch_aws_sc as a
from pipelines.cases import freeze_archive_scans as h

K1 = "data/pdf/year=1965/english/sc_report_1966_EN.pdf"
K2 = "data/pdf/year=1966/english/sc_report_1966_EN.pdf"
ROW = {"key": "report", "path": "sc_report_1966", "title": "Alpha v. Beta", "decision_date": "1965-08-30",
       "decision_year": 1965, "citation_year": "1966", "nc_display": "1965 INSC 99", "sc_citation": "[1966] 1 SCR 656",
       "partition": "metadata/tar/year=1965/metadata.tar"}
MATCH = {"match_status": "MATCHED", "best_index": ROW, "case_id": "CASE_FIXTURE_A"}
CASE = {"id": "CASE_FIXTURE_A", "title": "Alpha v. Beta", "citation": "[1966] 1 SCR 656"}
CASE_B = {**CASE, "id": "CASE_FIXTURE_B"}
PDF = b"%PDF-1.6\nsynthetic object\n"


def obj(key, size=len(PDF)):
    return {"key": key, "size": size, "etag": '"test-etag"'}


def freeze(root, key=K1):
    sha = a.sha256_bytes(PDF)
    pages = [{"page": 1, "text": "Synthetic frozen report text. " * 20}]
    text_sha = a.sha256_bytes(a.joined_text(pages).encode())
    record = {"case_id": CASE["id"], "status": "ACQUIRED", "source_authority": "AWS_OPEN_DATA",
              "document_sha256": sha, "extraction_version": "fixture", "page_count": 1, "text_sha256": text_sha,
              "original_object_key": key, "retrieved_at_utc": "2026-01-01T00:00:00Z", "manifest_title": CASE["title"],
              "manifest_citation": CASE["citation"], "source_metadata": {"index_key": ROW["key"]},
              "requested_urls": [{"available": True, "object_key": key, "etag": "test-etag"}],
              "resolved_urls": [a.object_url(key)]}
    raw, text = a.evidence_paths(root, CASE["id"], sha)
    a.write_atomic(raw, PDF)
    a.save_json(text, {"case_id": CASE["id"], "document_sha256": sha, "text_sha256": text_sha,
                       "extraction_version": "fixture", "pages": pages})
    return record, raw, text


class AcquisitionTests(unittest.TestCase):
    def test_paginated_s3(self):
        def page(key, more):
            end = "<IsTruncated>true</IsTruncated><NextContinuationToken>a+b/</NextContinuationToken>" if more else "<IsTruncated>false</IsTruncated>"
            return "application/xml", f'<ListBucketResult xmlns="{a.NS["s3"]}">{end}<Contents><Key>{key}</Key><Size>12</Size></Contents></ListBucketResult>'.encode()
        with mock.patch.object(a, "fetch_bytes", side_effect=[page(K1, True), page(K2, False)]) as get:
            self.assertEqual([x["key"] for x in a.s3_list("data/pdf/", "")["contents"]], [K1, K2])
            self.assertIn("continuation-token=a%2Bb%2F", get.call_args.args[0])

    def test_index_preserves_locations_and_uses_listing_not_years(self):
        elsewhere = K1.replace("1965", "1971")
        duplicate = {**ROW, "partition": "metadata/tar/year=1966/metadata.tar", "scraped_at": "later"}
        idx = a.CandidateIndex([ROW, duplicate], [obj(elsewhere), obj(elsewhere)])
        found, _, parts = idx.candidates(MATCH)
        self.assertEqual(found, [obj(elsewhere)])
        self.assertEqual(len(parts), 2)
        self.assertEqual(a.CandidateIndex([ROW], []).candidates(MATCH)[0], [])

    def test_conflicting_index_data_and_colliding_neutral_citations(self):
        for rows, why in [([ROW, {**ROW, "title": "Different case"}], "conflicting metadata"),
                          ([ROW, {**ROW, "key": "different"}], "neutral citation")]:
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, why):
                a.CandidateIndex(rows, [obj(K1)]).candidates(MATCH)

    def test_resume_reuses_bytes_even_if_ledger_path_is_wrong(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec, _, _ = freeze(root)
            rec["raw_pdf_path"] = "/wrong/ignored.pdf"
            with mock.patch.object(a, "fetch_bytes", side_effect=AssertionError("unexpected GET")):
                result = a.acquire_case(CASE, MATCH, a.CandidateIndex([ROW], [obj(K1)]), root, a.ObjectCache(root), rec)
            self.assertEqual(result["resume_status"], "FROZEN_DIGESTS_VERIFIED")

    def test_resume_detects_missing_source_and_corrupt_text_without_get(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec, _, text = freeze(root)
            with mock.patch.object(a, "fetch_bytes", side_effect=AssertionError("unexpected GET")):
                gone = a.acquire_case(CASE, MATCH, a.CandidateIndex([ROW], []), root, a.ObjectCache(root), rec)
                self.assertEqual(gone["status"], "QUARANTINED")
                a.write_atomic(text, b'{"pages": []}')
                invalid = a.acquire_case(CASE, MATCH, a.CandidateIndex([ROW], [obj(K1)]), root, a.ObjectCache(root), rec)
            self.assertIn("extraction metadata", invalid["failure_detail"])

    def test_duplicate_objects_compared_by_sha_not_first_match(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec, _, _ = freeze(root)
            idx = a.CandidateIndex([ROW], [obj(K1), obj(K2)])
            with mock.patch.object(a, "fetch_bytes", return_value=("application/pdf", PDF)) as get:
                result = a.acquire_case(CASE, MATCH, idx, root, a.ObjectCache(root), rec)
                self.assertEqual(get.call_count, 1)
                self.assertEqual(get.call_args.args[0], a.object_url(K2))
                self.assertEqual(len(set(result["candidate_document_sha256"].values())), 1)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rec, _, _ = freeze(root)
            with mock.patch.object(a, "fetch_bytes", return_value=("application/pdf", PDF.replace(b"1.6", b"1.7"))):
                result = a.acquire_case(CASE, MATCH, idx, root, a.ObjectCache(root), rec)
            self.assertEqual(result["failure_class"], "CONFLICTING_DOCUMENT_VERSIONS")
            self.assertEqual(result["status"], "QUARANTINED")

    def test_parallel_locator_cache_dedup_and_corrupt_blob(self):
        with tempfile.TemporaryDirectory() as td:
            c = a.ObjectCache(Path(td))
            with mock.patch.object(a, "fetch_bytes", return_value=("application/pdf", PDF)) as get, ThreadPoolExecutor(4) as pool:
                looked_up = list(pool.map(c.get, [obj(K1)] * 8))
                self.assertEqual(get.call_count, 1)
                self.assertEqual(len(set(looked_up)), 1)
                looked_up[0][0].write_bytes(b"corrupt")
                with self.assertRaisesRegex(ValueError, "cached object"):
                    c.get(obj(K1))
                self.assertEqual(get.call_count, 1)

    def test_html_or_disguised_pdf_does_not_enter_object_cache(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(a, "fetch_bytes", return_value=("application/pdf", b"<html>Error")):
            with self.assertRaisesRegex(ValueError, "invalid PDF response"):
                a.ObjectCache(Path(td)).get(obj(K1))
            self.assertFalse(any(Path(td).rglob("*.pdf")))

    def test_duplicate_claims_survive_targeted_retry(self):
        first = {"case_id": CASE["id"], "document_sha256": "a" * 64, "status": "ACQUIRED"}
        second = {**first, "case_id": CASE_B["id"], "status": "QUARANTINED", "failure_class": "CROSS_CASE_DUPLICATE"}
        result = a.quarantine_duplicates({CASE["id"]: first, CASE_B["id"]: second})
        self.assertEqual([r["status"] for r in result], ["QUARANTINED", "QUARANTINED"])

    def test_live_cli_scoped_run_preserves_prior_rows_and_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            frozen, _, _ = freeze(root)
            a.save_json(root / "acquisition_ledger.json", {"cases": [frozen]})
            original = a.sha256_file(root / "acquisition_ledger.json")
            a.save_json(root / "aws_sc_index.json", {"rows": [ROW]})
            a.save_json(root / "manifest.json", {"cases": [CASE, CASE_B]})
            a.save_json(root / "matches.json", {"cases": [MATCH, {"case_id": CASE_B["id"], "match_status": "AMBIGUOUS"}]})
            flags = ["--evidence-dir", td, "--manifest", str(root / "manifest.json"), "--matches", str(root / "matches.json")]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    a.main(flags + ["--ledger", str(root / "acquisition_ledger.json")])
                a.main(flags + ["--case-id", CASE_B["id"]])
                a.main(flags + ["--case-id", CASE["id"]])
            ledger = a.load_json(root / "aws_acquisition_checkpoint.v2.json")
            self.assertEqual(ledger["counts"], {"ACQUIRED": 1, "UNAVAILABLE": 1})
            self.assertEqual(a.sha256_file(root / "acquisition_ledger.json"), original)

    def test_archive_immutable_copy(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "leaf.jpg"
            h.copy_immutable(p, b"archive scan")
            h.copy_immutable(p, b"archive scan")
            with self.assertRaisesRegex(ValueError, "immutable evidence"):
                h.copy_immutable(p, b"edited page")
            self.assertEqual(p.read_bytes(), b"archive scan")


if __name__ == "__main__":
    unittest.main()
