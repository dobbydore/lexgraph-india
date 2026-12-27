#!/usr/bin/env python3
"""Offline regression tests for the Phase 5B private case review gates."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipelines.cases.review import (assess, banned, check_attestation, check_draft,
                                    check_metadata, digest, identity_conflicts,
                                    load_trusted_import, verify_cached, write_json)
from pipelines.pilot.common import sha256_hex

ANCHOR = {'page': 1, 'quote': 'Synthetic page: this is a fixture, not a judgment.'}
PAGES = [{'page': 1, 'text': ANCHOR['quote'] + '\nSynthetic test content only.'}]


def metadata():
    return {'title': 'Fixture v. Fixture', 'court': 'Synthetic', 'decision_date': '1953-11-16',
            'decision_year': 1953, 'slug': 'synthetic-case', 'primary_citation': '[1954] 1 SCR 9',
            'reporter_citations': [{'value': '[1954] 1 SCR 9', 'year': 1954}, {'value': 'AIR 1954 SC 7', 'year': 1954}],
            'neutral_citation': None, 'bench': ['Synthetic Justice'], 'status': {'value': 'UNKNOWN'},
            'pinpoints': {k: ANCHOR for k in ('identity', 'decision_date', 'coram')}}


class EvidenceTests(unittest.TestCase):
    def test_decision_date_and_parallel_citations_are_distinct(self):
        meta = metadata()
        check_metadata(meta, PAGES)
        meta['decision_year'] = 1954
        with self.assertRaisesRegex(ValueError, 'DECISION_YEAR_CONFLICT'):
            check_metadata(meta, PAGES)
        meta = metadata()
        meta['reporter_citations'][0]['year'] = 1955
        with self.assertRaisesRegex(ValueError, 'REPORTER_YEAR_CONFLICT'):
            check_metadata(meta, PAGES)

    def test_same_title_distinct_judgments_and_citation_collision(self):
        one = metadata()
        two = dict(metadata(), slug='different-slug', reporter_citations=[{'value': '1955 TEST 10', 'year': 1955}])
        self.assertFalse(identity_conflicts({'case-a': one, 'case-b': two}))
        two['reporter_citations'].append({'value': 'AIR  1954 SC 7', 'year': 1954})
        self.assertEqual(identity_conflicts({'case-a': one, 'case-b': two}), {'case-a', 'case-b'})
        two['reporter_citations'].pop()
        two['aliases'] = [one['slug']]
        self.assertEqual(identity_conflicts({'case-a': one, 'case-b': two}), {'case-a', 'case-b'})

    def test_exact_hashes_and_authorized_reviewer(self):
        bindings = {'case_id': 'CASE_SYNTHETIC_1', 'draft_sha256': digest(metadata())}
        decision = bindings | {'disposition': 'VERIFIED', 'reviewer': 'authorized fixture', 'reviewed_at': '2026-12-27T13:02:00Z'}
        check_attestation(decision, bindings, {'authorized fixture'}, '2026-12-27T13:00:00Z')
        with self.assertRaisesRegex(ValueError, 'AUTHORIZED_HUMAN_REVIEW_NOT_ESTABLISHED'):
            check_attestation(decision, bindings, set(), '2026-12-27T13:00:00Z')
        with self.assertRaisesRegex(ValueError, 'REVIEW_EVIDENCE_MISMATCH'):
            check_attestation(decision, bindings | {'draft_sha256': 'changed'}, {'authorized fixture'}, '2026-12-27T13:00:00Z')
        with self.assertRaisesRegex(ValueError, 'REVIEW_PREDATES_EVIDENCE'):
            check_attestation(decision, bindings, {'authorized fixture'}, '2026-12-27T13:03:00Z')

    def test_pinned_review_export(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'review.json'
            write_json(path, {'schema_version': 1})
            pin = sha256_hex(path.read_bytes())
            self.assertEqual(load_trusted_import(path, pin), {'schema_version': 1})
            write_json(path, {'schema_version': 1, 'altered': True})
            with self.assertRaisesRegex(ValueError, 'REVIEW_IMPORT_DIGEST_MISMATCH'):
                load_trusted_import(path, pin)

    def test_pinpoint_and_required_alias(self):
        cached = {'source_sha256': 'a' * 64, 'text_sha256': 'b' * 64, 'pages': PAGES}
        draft = {'source_sha256': cached['source_sha256'], 'text_sha256': cached['text_sha256'], 'metadata': metadata(),
                 'aliases': ['legacy-fixture'], 'boxes': {k: [{'summary': 'Synthetic claim.', 'pinpoint': ANCHOR}]
                     for k in ('factsInSummary', 'legalIssuesDiscussed', 'judgment', 'keyLegalTakeaways')}}
        check_draft(draft, cached, 'legacy-fixture')
        bad = deepcopy(draft)
        bad['metadata']['pinpoints']['coram'] = {'page': 1, 'quote': 'No matching language is found.'}
        with self.assertRaisesRegex(ValueError, 'PINPOINT_NOT_UNIQUE_OR_NOT_FOUND'):
            check_draft(bad, cached, 'legacy-fixture')
        with self.assertRaisesRegex(ValueError, 'MISSING_PRIOR_SLUG_ALIAS'):
            check_draft(draft, cached, 'missing-original-slug')

    def test_prohibited_fields_recursive(self):
        self.assertTrue(banned({'nested': [{'rAtIo_DeCiDeNdi': 1}]}))
        self.assertTrue(banned('RATIO\t\nDECIDENDI'))
        self.assertTrue(banned('Simple Language (qualifier)'))
        self.assertFalse(banned({'keyLegalTakeaways': ['Treatment is pending.']}))

    def test_registry_without_private_evidence_fails_closed(self):
        data, projection = assess()
        self.assertEqual(len(data['cases']), 50)
        self.assertEqual(data['eligible_cases'], 1)
        self.assertFalse(projection)
        self.assertEqual(sum(r['acquisition_status'] == 'PENDING' for r in data['cases']), 49)

    def test_cached_path_and_hash_checks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, texts = root / 'fixture.pdf', root / 'extract.json'
            raw.write_bytes(b'%PDF-1.0\n% synthetic hash fixture only')
            doc_hash = sha256_hex(raw.read_bytes())
            text_hash = sha256_hex(PAGES[0]['text'].encode())
            record = {'case_id': 'CASE_SYNTHETIC_1', 'raw_pdf_path': str(raw), 'extracted_text_path': str(texts),
                      'document_sha256': doc_hash, 'text_sha256': text_hash, 'page_count': 1,
                      'extraction_version': 'synthetic', 'retrieved_at_utc': '2026-12-27T13:00:00Z'}
            write_json(texts, {k: record[k] for k in ('case_id', 'document_sha256', 'text_sha256', 'extraction_version')}
                       | {'pages': PAGES})
            self.assertEqual(verify_cached(record, root)['page_count'], 1)
            with self.assertRaisesRegex(ValueError, 'EVIDENCE_OUTSIDE_STORE'):
                verify_cached(record, root / 'different-root')
            raw.write_bytes(b'%PDF-1.0\nmodified')
            with self.assertRaisesRegex(ValueError, 'PDF_DIGEST_MISMATCH'):
                verify_cached(record, root)


if __name__ == '__main__':
    unittest.main(verbosity=2)
