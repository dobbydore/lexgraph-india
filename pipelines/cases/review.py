#!/usr/bin/env python3
"""Phase 5B private evidence checks and review queue; never self-approve a record."""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))

from pipelines.pilot.common import canonical_json_bytes, sha256_hex
from pipelines.automation import metadata as automation_metadata

REGISTRY = ROOT / 'pipelines/seed/manifests/ica_50_cases.json'
PILOT_CASE = 'CASE_1903_PC_MOHORI_BIBEE'
CASE_BOXES = ('factsInSummary', 'legalIssuesDiscussed', 'judgment', 'keyLegalTakeaways')
TREATMENTS = {'INTERPRETS', 'FOLLOWS', 'DISTINGUISHES', 'OVERRULES', 'STRUCK_DOWN'}
STATUS_VALUES = {'GOOD_LAW', 'MODIFIED', 'OVERRULED', 'DISTINGUISHED', 'STRUCK_DOWN'}
HEX = re.compile(r'[a-f0-9]{64}\Z')
SLUG = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*\Z')


def digest(value) -> str:
    return sha256_hex(canonical_json_bytes(value))


def read_json(path: Path):
    return json.loads(path.read_bytes())


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode()
    tmp = path.with_suffix(path.suffix + '.new')
    tmp.write_bytes(payload)
    tmp.replace(path)


def date_utc(value: str) -> dt.datetime:
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value):
        raise ValueError('UTC timestamp required')
    return dt.datetime.fromisoformat(value.replace('Z', '+00:00'))


def citation_key(value: str) -> str:
    return re.sub('[^0-9a-z]+', '', unicodedata.normalize('NFKC', value).casefold())


def banned(value) -> bool:
    if isinstance(value, dict):
        return any(citation_key(key) in {'ratio', 'ratiodecidendi', 'simplelanguage'} or banned(item) for key, item in value.items())
    if isinstance(value, list):
        return any(banned(item) for item in value)
    if isinstance(value, str):
        text = ' '.join(unicodedata.normalize('NFKC', value).split()).casefold()
        return bool(re.search(r'\bratio\W+decidendi\b|\bsimple language\s*[(:—–-]', text))
    return False


def verify_cached(record: dict, evidence_dir: Path) -> dict:
    """Verify cached bytes, not a match status or a filename. Do not assign identity."""
    cid = record['case_id']
    if not re.fullmatch(r'CASE_[A-Z0-9_]{8,64}', cid):
        raise ValueError('BAD_CASE_ID')
    raw_digest, text_digest = record.get('document_sha256'), record.get('text_sha256')
    if not all(isinstance(d, str) and HEX.fullmatch(d) for d in (raw_digest, text_digest)):
        raise ValueError('MISSING_DIGEST')
    raw = Path(record.get('raw_pdf_path') or evidence_dir / f'cases/raw/{cid}__{raw_digest}.pdf').resolve()
    text = Path(record.get('extracted_text_path') or evidence_dir / f'cases/text/{cid}__{raw_digest}.json').resolve()
    if not all(p.is_relative_to(evidence_dir.resolve()) for p in (raw, text)):
        raise ValueError('EVIDENCE_OUTSIDE_STORE')
    pdf = raw.read_bytes()
    if not pdf.startswith(b'%PDF-') or sha256_hex(pdf) != raw_digest:
        raise ValueError('PDF_DIGEST_MISMATCH')
    extracted = read_json(text)
    if extracted['document_sha256'] != raw_digest or extracted.get('case_id') != cid:
        raise ValueError('TEXT_IDENTITY_MISMATCH')
    pages = extracted['pages']
    if not pages or [p['page'] for p in pages] != list(range(1, len(pages) + 1)):
        raise ValueError('BAD_PAGE_SEQUENCE')
    stitched = '\n\f\n'.join(p['text'] for p in pages).strip()
    if not stitched or sha256_hex(stitched.encode()) != text_digest or extracted['text_sha256'] != text_digest:
        raise ValueError('TEXT_DIGEST_MISMATCH')
    if len(pages) != record['page_count'] or record['extraction_version'] != extracted['extraction_version']:
        raise ValueError('EXTRACTION_METADATA_MISMATCH')
    date_utc(record['retrieved_at_utc'])
    return {'pages': pages, 'source_sha256': raw_digest, 'text_sha256': text_digest,
            'page_count': len(pages), 'image_only_pages': [p['page'] for p in pages if not p['text'].strip()]}


def resolve_anchor(anchor: dict, pages: list[dict]) -> None:
    page = anchor.get('page')
    quote = anchor.get('quote')
    if type(page) is not int or not 1 <= page <= len(pages) or not isinstance(quote, str) or not 18 <= len(quote) <= 500:
        raise ValueError('INVALID_PINPOINT')
    norm = lambda s: ' '.join(s.split())
    if len(norm(quote)) < 18 or norm(pages[page - 1]['text']).count(norm(quote)) != 1:
        raise ValueError('PINPOINT_NOT_UNIQUE_OR_NOT_FOUND')


def check_metadata(meta: dict, pages: list[dict]) -> None:
    date = dt.date.fromisoformat(meta['decision_date'])
    if meta['decision_year'] != date.year:
        raise ValueError('DECISION_YEAR_CONFLICT')
    if not all(isinstance(meta.get(k), str) and meta[k].strip() for k in ('title', 'court', 'primary_citation')):
        raise ValueError('MISSING_METADATA')
    if not SLUG.fullmatch(meta['slug']) or len(meta['slug']) > 150:
        raise ValueError('INVALID_SLUG')
    citations = meta['reporter_citations']
    if not isinstance(citations, list) or not citations or meta['primary_citation'] not in {c['value'] for c in citations}:
        raise ValueError('PRIMARY_NOT_IN_REPORTER_LIST')
    seen = set()
    for citation in citations:
        key = citation_key(citation['value'])
        if not key or key in seen or type(citation['year']) is not int or not date.year <= citation['year'] <= 9999:
            raise ValueError('INVALID_REPORTER_CITATION')
        if str(citation['year']) not in citation['value']:
            raise ValueError('REPORTER_YEAR_CONFLICT')
        seen.add(key)
    if meta.get('neutral_citation') is not None and not citation_key(meta['neutral_citation']):
        raise ValueError('INVALID_NEUTRAL_CITATION')
    bench = meta['bench']
    if not isinstance(bench, list) or not bench or any(not isinstance(n, str) or not n.strip() for n in bench) or len({citation_key(n) for n in bench}) != len(bench):
        raise ValueError('INCOMPLETE_OR_DUPLICATED_CORAM')
    for key in ('identity', 'decision_date', 'coram'):
        resolve_anchor(meta['pinpoints'][key], pages)
    status = meta['status']
    if status['value'] != 'UNKNOWN':
        if status['value'] not in STATUS_VALUES or dt.date.fromisoformat(status['as_of']) < date:
            raise ValueError('INVALID_CASE_STATUS')
        resolve_anchor(status['pinpoint'], pages)
    elif status.get('as_of') or status.get('pinpoint'):
        raise ValueError('UNKNOWN_STATUS_CANNOT_ASSERT_EVIDENCE')


def identity_conflicts(metadata_by_id: dict[str, dict]) -> set[str]:
    """Titles aren't unique identifiers. Evidence/citation collisions are quarantined."""
    owners: dict[tuple[str, str], str] = {}
    collisions = set()
    for cid, item in metadata_by_id.items():
        keys = [('citation', citation_key(c['value'])) for c in item.get('reporter_citations', [])]
        if item.get('neutral_citation'):
            keys.append(('citation', citation_key(item['neutral_citation'])))
        if item.get('source_sha256'):
            keys.append(('document', item['source_sha256']))
        for slug in [item['slug'], *item.get('aliases', [])]:
            keys.append(('route', slug))
        for key in keys:
            if key[1]:
                owner = owners.setdefault(key, cid)
                if owner != cid:
                    collisions.update((owner, cid))
    return collisions


def check_draft(draft: dict, cached: dict, prior_slug: str) -> None:
    if banned(draft):
        raise ValueError('PROHIBITED_CASE_FIELD_OR_TERM')
    if (draft.get('source_sha256'), draft.get('text_sha256')) != (cached['source_sha256'], cached['text_sha256']):
        raise ValueError('DRAFT_EVIDENCE_MISMATCH')
    pages = cached['pages']
    meta = draft['metadata']
    check_metadata(meta, pages)
    aliases = draft.get('aliases', [])
    if not isinstance(aliases, list) or len(set(aliases)) != len(aliases) or any(not SLUG.fullmatch(x) or len(x) > 150 for x in aliases):
        raise ValueError('INVALID_ALIASES')
    if meta['slug'] in aliases or (meta['slug'] != prior_slug and prior_slug not in aliases):
        raise ValueError('MISSING_PRIOR_SLUG_ALIAS')
    if set(draft['boxes']) != set(CASE_BOXES):
        raise ValueError('CASE_SECTION_CONTRACT')
    for values in draft['boxes'].values():
        if not isinstance(values, list) or not values:
            raise ValueError('EMPTY_CASE_SECTION')
        for claim in values:
            if not isinstance(claim['summary'], str) or not claim['summary'].strip():
                raise ValueError('EMPTY_CASE_SUMMARY')
            resolve_anchor(claim['pinpoint'], pages)


def check_attestation(attestation: dict, expected: dict, authorized_reviewers: set[str], not_before: str) -> None:
    if attestation.get('disposition') != 'VERIFIED' or attestation.get('reviewer') not in authorized_reviewers:
        raise ValueError('AUTHORIZED_HUMAN_REVIEW_NOT_ESTABLISHED')
    if date_utc(attestation['reviewed_at']) < date_utc(not_before):
        raise ValueError('REVIEW_PREDATES_EVIDENCE')
    if any(attestation.get(k) != v for k, v in expected.items()):
        raise ValueError('REVIEW_EVIDENCE_MISMATCH')


def indexed_rows(items: list[dict], field: str) -> dict[str, dict]:
    result = {}
    for row in items:
        key = row[field]
        if key in result:
            raise ValueError(f'duplicate {field}: {key}')
        result[key] = row
    return result


def load_trusted_import(path: Path, expected_digest: str) -> dict:
    """Import only an independently pinned, owner-provided review export.

    This checks binding and revision, not authenticity of human intent. Keep
    the expected digest and authorization list in the operator's control.
    """
    data = path.read_bytes()
    if sha256_hex(data) != expected_digest:
        raise ValueError('REVIEW_IMPORT_DIGEST_MISMATCH')
    value = json.loads(data)
    if value.get('schema_version') != 1:
        raise ValueError('UNKNOWN_REVIEW_IMPORT_VERSION')
    return value


def read_acquisition(evidence_dir: Path, ledgers: list[Path]) -> dict:
    merged = {}
    for path in ledgers:
        for cid, row in indexed_rows(read_json(path)['cases'], 'case_id').items():
            existing = merged.get(cid)
            if existing and existing.get('status') == 'ACQUIRED':
                # A later quarantine must not disappear because an earlier
                # ledger happened to be read first. Identical PDF hashes do not
                # establish identical extraction text or page boundaries.
                fields = ('document_sha256', 'text_sha256', 'page_count', 'extraction_version')
                if row.get('status') == 'QUARANTINED' or (
                    row.get('status') == 'ACQUIRED' and
                    any(row.get(field) != existing.get(field) for field in fields)
                ):
                    merged[cid] = {'case_id': cid, 'status': 'QUARANTINED', 'failure_class': 'CONFLICTING_ACQUISITIONS'}
            elif not existing or existing.get('status') != 'QUARANTINED':
                merged[cid] = row
    return merged


def assess(evidence_dir: Path | None = None, ledgers: list[Path] | None = None, drafts_dir: Path | None = None,
           review_import: dict | None = None, authorized_reviewers: set[str] | None = None) -> tuple[dict, list[dict]]:
    registry = read_json(REGISTRY)
    originals = indexed_rows(registry['cases'], 'id')
    if len(originals) != 50 or originals[PILOT_CASE]['review_state'] != 'VERIFIED':
        raise ValueError('INVALID_FROZEN_REGISTRY')
    if any(r['review_state'] != 'UNREVIEWED' for cid, r in originals.items() if cid != PILOT_CASE):
        raise ValueError('PHASE_5A_REGISTRY_HAS_UNEXPECTED_REVIEW')
    acquired = read_acquisition(evidence_dir, ledgers or []) if evidence_dir else {}
    if set(acquired) - originals.keys():
        raise ValueError('UNKNOWN_ACQUISITION_CASE_ID')
    review_by_id = indexed_rows((review_import or {}).get('cases', []), 'case_id')
    if set(review_by_id) - (originals.keys() - {PILOT_CASE}):
        raise ValueError('UNKNOWN_OR_LEGACY_REVIEW_CASE_ID')
    authorized = authorized_reviewers or set()
    identity = {PILOT_CASE: dict(slug=originals[PILOT_CASE]['slug'], reporter_citations=[{'value': originals[PILOT_CASE]['citation']}])}
    queue, treatments, reviewed_cases = [], [], []
    for cid, prior in sorted(originals.items()):
        is_pilot = cid == PILOT_CASE
        row = dict(case_id=cid, title=prior['title'], legacy_slug=prior['slug'], planned_authority=prior['source_authority'],
                   acquisition_status='FROZEN_LEGACY' if is_pilot else 'PENDING',
                   identity_state='VERIFIED' if is_pilot else 'UNREVIEWED',
                   source_state='VERIFIED' if is_pilot else 'UNREVIEWED', editorial_state='VERIFIED' if is_pilot else 'UNREVIEWED',
                   eligible=is_pilot, blockers=[])
        if is_pilot:
            queue.append(row)
            treatments.append(dict(case_id=cid, target_id='IN_CEN_1872_09:S11', edge_type='INTERPRETS', state='VERIFIED', evidence_id='EV_MOHORI_1903_TREATS_S11'))
            continue
        for target in prior['linked_provisions']:
            treatments.append(dict(case_id=cid, target_id=target, edge_type=None, state='UNREVIEWED', evidence_id=None, next_action='Confirm whether the actual judgment supports this proposed relation and supply a pinpoint.'))
        source = acquired.get(cid)
        if source:
            row['acquisition_status'] = source['status']
            if source.get('failure_class'):
                row['blockers'].append(source['failure_class'])
        if not source or source.get('status') != 'ACQUIRED':
            row['blockers'].append('PRIMARY_JUDGMENT_NOT_FROZEN')
            queue.append(row)
            continue
        try:
            cached = verify_cached(source, evidence_dir)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            row.update(acquisition_status='QUARANTINED', blockers=['CACHED_EVIDENCE_INVALID', str(exc) if isinstance(exc, ValueError) else type(exc).__name__])
            queue.append(row)
            continue
        row.update(source_sha256=cached['source_sha256'], text_sha256=cached['text_sha256'], page_count=cached['page_count'],
                   image_only_pages=cached['image_only_pages'], acquisition_authority=source['source_authority'])
        draft_file = drafts_dir / f'{cid}.json' if drafts_dir else None
        if not draft_file or not draft_file.is_file():
            row['blockers'].append('EVIDENCE_BOUND_CASE_DRAFT_MISSING')
            queue.append(row)
            continue
        try:
            draft = read_json(draft_file)
            if draft.get('case_id') != cid:
                raise ValueError('DRAFT_CASE_ID_MISMATCH')
            check_draft(draft, cached, prior['slug'])
            meta = draft['metadata']
            identity[cid] = dict(meta, aliases=draft['aliases'], source_sha256=cached['source_sha256'])
            bindings = {'case_id': cid, 'source_sha256': cached['source_sha256'], 'text_sha256': cached['text_sha256']}
            sections = {'source': {'source_metadata_sha256': digest({k: source.get(k) for k in ('source_authority', 'original_object_key', 'resolved_urls', 'retrieved_at_utc', 'dataset_licence')})},
                        'identity': {'metadata_sha256': digest(meta)}, 'editorial': {'draft_sha256': digest(draft)}}
            row['review_bindings'] = {section: bindings | extra for section, extra in sections.items()}
            decisions = review_by_id.get(cid, {})
            for section, expected in row['review_bindings'].items():
                try:
                    check_attestation(decisions.get(section, {}), expected, authorized, source['retrieved_at_utc'])
                    row[section + '_state'] = 'VERIFIED'
                except (KeyError, ValueError, TypeError) as exc:
                    row['blockers'].append(f'{section.upper()}_REVIEW: {exc}')
            # Newer acquisition workflow: unresolved metadata or material
            # omissions remain blocking even when all human attestations are
            # otherwise valid. The legacy Mohori pilot above is preserved.
            record = automation_metadata.record_for(cid)
            material_omission = (
                draft.get('material_omission') is True
                or (isinstance(draft.get('metadata'), dict)
                    and draft['metadata'].get('material_omission') is True)
                or any(str(flag).upper() == 'MATERIAL_OMISSION'
                       for flag in (draft.get('editorial_flags') or []))
            )
            if not record:
                row['blockers'].append('METADATA_RECORD_MISSING')
            else:
                if record.get('unresolved_conflicts'):
                    row['blockers'].append('METADATA_REVIEW_REQUIRED: ' + ','.join(record['unresolved_conflicts']))
                # A standalone human review can exist without a machine audit.
                # An explicitly adverse machine review cannot be ignored.
                adverse = (draft.get("audit_accepted", True) is not True
                           or draft.get("pending_dispute")
                           or draft.get("editorial_review_required")
                           or draft.get("metadata_review_required")
                           or any(str(flag).upper() in {"EDITORIAL_REVIEW_REQUIRED",
                                  "METADATA_REVIEW_REQUIRED", "UNRESOLVED_DISPUTE"}
                                  for flag in draft.get("editorial_flags", [])))
                attested = all(row.get(section + "_state") == "VERIFIED"
                               for section in row["review_bindings"])
                if not automation_metadata.publication_eligible(
                    record, audit_accepted=not adverse, human_verified=attested,
                    material_omission=material_omission,
                ):
                    row['blockers'].append('METADATA_OR_EDITORIAL_REVIEW_REQUIRED')
                if material_omission:
                    row['blockers'].append('MATERIAL_OMISSION_REVIEW_REQUIRED')
                draft_meta = draft['metadata']
                if draft_meta['title'] != record.get('canonical_display_title'):
                    row['blockers'].append('METADATA_DRAFT_TITLE_MISMATCH')
                if draft_meta['court'] != prior['court']:
                    row['blockers'].append('METADATA_DRAFT_COURT_MISMATCH')
                # Check the same frozen source binding as the generation paths.
                if any(e.get('source_sha256') != cached['source_sha256']
                       or e.get('text_sha256') != cached['text_sha256']
                       for e in record.get('metadata_evidence', []) if 'index_metadata' in e):
                    row['blockers'].append('METADATA_EVIDENCE_DIGEST_MISMATCH')
                if (record.get('primary_citation')
                        and automation_metadata.citation_key(draft_meta['primary_citation'])
                        != automation_metadata.citation_key(record['primary_citation'])):
                    row['blockers'].append('METADATA_DRAFT_CITATION_MISMATCH')
                if (record.get('decision_date')
                        and draft_meta['decision_date'] != record['decision_date']):
                    row['blockers'].append('METADATA_DRAFT_DATE_MISMATCH')
            if meta['status']['value'] == 'UNKNOWN':
                row['blockers'].append('UNKNOWN_STATUS_NEEDS_D1_SCHEMA_SUPPORT')
            if not row['blockers']:
                row['eligible'] = True
                reviewed_cases.append({'draft': draft, 'source': source, 'reviews': decisions})
        except (OSError, KeyError, ValueError, TypeError) as exc:
            row['blockers'].append(f'DRAFT_VALIDATION: {exc}')
        queue.append(row)
    conflicts = identity_conflicts(identity)
    for row in queue:
        if row['case_id'] in conflicts and row['case_id'] != PILOT_CASE:
            row['eligible'] = False
            row['blockers'].append('IDENTITY_COLLISION')
    reviewed_cases = [r for r in reviewed_cases if r['draft']['case_id'] not in conflicts]
    return {'registry_version': 'phase5b-v2', 'baseline_registry_sha256': sha256_hex(REGISTRY.read_bytes()),
            'cases': queue, 'proposed_treatments': treatments,
            'target_cases': 50, 'eligible_cases': sum(row['eligible'] for row in queue)}, reviewed_cases


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence-dir', type=Path, required=True)
    parser.add_argument('--ledger', type=Path, action='append', required=True)
    parser.add_argument('--drafts-dir', type=Path)
    parser.add_argument('--review-import', type=Path)
    parser.add_argument('--review-import-sha256')
    parser.add_argument('--authorized-reviewer', action='append', default=[])
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    if bool(args.review_import) != bool(args.review_import_sha256) or (args.review_import and not args.authorized_reviewer):
        parser.error('review import requires independently supplied digest and authorized reviewer list')
    incoming = load_trusted_import(args.review_import, args.review_import_sha256) if args.review_import else None
    registry, _ = assess(args.evidence_dir, args.ledger, args.drafts_dir, incoming, set(args.authorized_reviewer))
    if not args.out.resolve().is_relative_to(args.evidence_dir.resolve()):
        parser.error('review queue must remain in the private evidence store')
    write_json(args.out, registry)
    print(f"Reviewed eligible: {registry['eligible_cases']}/{registry['target_cases']}; private queue written")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
