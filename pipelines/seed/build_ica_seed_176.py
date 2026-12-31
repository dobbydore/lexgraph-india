#!/usr/bin/env python3
"""Deterministic Phase 5B projection. Local candidates are never deployable.

This path reuses Phase 5A's immutable snapshots until corrected statutory
revisions are independently accepted and the historical timeline is reconciled.
The full release guard must not be bypassed to test a partial candidate.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))

from pipelines.cases.review import (
    assess, banned, date_utc, digest, load_trusted_import, read_json, write_json,
)
from pipelines.pilot.common import canonical_json_bytes, sha256_hex
from pipelines.seed.build_ica_statutes import INSTRUMENT_ID, RELEASE_ID as BASE_RELEASE, sql_insert, sql_literal

CANDIDATE = 'REL_SEED_5B_CANDIDATE_1'
PILOT = 'REL_PILOT_1'
FULL_RELEASE = 'REL_SEED_1'
BASE_MANIFEST = '5803563e467b420597e643a79b936593b50a177e9b91dbb1b2a2203326ed09f9'
LOCAL_COVERAGE = ('Partial coverage — local Phase 5B candidate for the Indian Contract Act, 1872. '
                  'Sections 1–75 including 19A only. Chapter VII is repealed; Chapters VIII onward '
                  'are excluded. Public AI enrichment is disabled.')
AUTHORITY_KIND = {'COURT_PORTAL': 'OFFICIAL_TEXT', 'AWS_OPEN_DATA': 'AWS_OPEN_DATA', 'HISTORIC_ARCHIVE': 'HISTORIC_ARCHIVE_VERIFIED'}
MAX_BYTES = 2 * 1024 * 1024


def approved_case(item: dict, sort_order: int) -> tuple[dict, dict, dict, dict, list[str], dict]:
    """Materialize already-validated review inputs. Never export private quotes."""
    draft, source, reviews = item['draft'], item['source'], item['reviews']
    meta = draft['metadata']
    cid = draft['case_id']
    status = meta['status']['value']
    published = max(x['reviewed_at'] for x in reviews.values() if isinstance(x, dict) and 'reviewed_at' in x)
    date_utc(published)
    authority = source['source_authority']
    if authority not in AUTHORITY_KIND:
        raise ValueError(f'{cid}: unsupported source authority')
    final_url = source['resolved_urls'][0]
    from urllib.parse import urlsplit

    parsed_url = urlsplit(final_url)
    if parsed_url.scheme != 'https' or not parsed_url.hostname or parsed_url.username or parsed_url.password or parsed_url.query or parsed_url.fragment:
        raise ValueError(f'{cid}: source link is not a public HTTPS document URL')
    licence = source.get('dataset_licence') or source.get('licence')
    if not isinstance(licence, str) or not licence.strip():
        raise ValueError(f'{cid}: licence missing')
    evid = dict(evidence_id=f'EV_5B_{cid}_{draft["source_sha256"][:12]}', source_url=final_url,
                final_url=final_url, source_authority=authority, provenance=AUTHORITY_KIND[authority],
                page_or_para=f'PDF page {meta["pinpoints"]["identity"]["page"]}',
                retrieved_at=source['retrieved_at_utc'], licence=licence, document_hash=draft['source_sha256'],
                review_state='VERIFIED', reviewer=reviews['source']['reviewer'],
                reviewed_at=reviews['source']['reviewed_at'])
    grid = dict(citation=meta['primary_citation'], neutralCitation=meta.get('neutral_citation'), court=meta['court'],
                year=meta['decision_year'], bench=meta['bench'], status=status)
    data = dict(node_id=cid, node_type='CASE', parent_id=None, instrument_id=INSTRUMENT_ID, slug=meta['slug'],
                title=meta['title'], code_label=f'{meta["title"]} ({meta["decision_year"]})',
                citation=grid['citation'], neutral_citation=grid['neutralCitation'], decision_year=grid['year'],
                decision_date=meta['decision_date'], status=status, metadataGrid=grid, statusAsOf=meta['status']['as_of'],
                dropboxes={key: [c['summary'] for c in claims] for key, claims in draft['boxes'].items()} | {'connectedNodes': []},
                connectedNodes=[], editorial={'review_state': 'VERIFIED'},
                provenance={key: evid[key] for key in ('evidence_id', 'source_url', 'source_authority', 'provenance', 'page_or_para', 'document_hash', 'licence', 'retrieved_at')},
                coverage_notice=LOCAL_COVERAGE)
    if authority == 'AWS_OPEN_DATA':
        data['provenance']['attribution'] = {'name': 'Indian Supreme Court Judgments', 'manager': 'Dattam Labs',
            'dataset': 'https://registry.opendata.aws/indian-supreme-court-judgments/',
            'licence_url': 'https://creativecommons.org/licenses/by/4.0/', 'transformation': 'Summarized from the page-bounded extract of the frozen judgment.'}
    if banned(data):
        raise ValueError(f'{cid}: prohibited publishable field or heading')
    content_hash = digest(data)
    nid = cid.removeprefix('CASE_')
    r2_key = f'cases/{meta["decision_year"]}/{nid}/{content_hash}.json'
    rid = f'REV_5B_{nid}_{content_hash[:16].upper()}'
    legal = dict(id=cid, node_type='CASE', jurisdiction='IN_CENTRAL', instrument_id=INSTRUMENT_ID,
                 parent_id=None, domain='CONTRACT', created_at=published)
    rev = dict(revision_id=rid, node_id=cid, jurisdiction='IN_CENTRAL', effective_from=meta['decision_date'],
               effective_to=None, published_at=published, superseded_at=None, status=status,
               amending_instrument=None, source_evidence_id=evid['evidence_id'], source_hash=content_hash,
               extraction_version=source['extraction_version'], editorial_review_state='VERIFIED',
               editorial_reviewer=reviews['editorial']['reviewer'], editorial_reviewed_at=reviews['editorial']['reviewed_at'],
               r2_key=r2_key)
    row = dict(release_id=CANDIDATE, node_id=cid, revision_id=rid, slug=meta['slug'], node_type='CASE',
               instrument_id=INSTRUMENT_ID, parent_id=None, code_label=data['code_label'], title=meta['title'],
               citation=grid['citation'], neutral_citation=grid['neutralCitation'], decision_year=grid['year'], status=status,
               editorial_review_state='VERIFIED', authority_score=0, sort_order=sort_order,
               has_subclauses=0, subclause_count=0, r2_key=r2_key)
    return legal, rev, row, data, draft['aliases'], evid


def put_object(out: Path, key: str, data: bytes, index: dict) -> None:
    if not data or len(data) >= MAX_BYTES or key.rsplit('/', 1)[-1] != f'{sha256_hex(data)}.json':
        raise ValueError(f'invalid content-addressed object: {key}')
    path = out / 'r2' / key
    if not path.resolve().is_relative_to((out / 'r2').resolve()):
        raise ValueError('object path traversal')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    index[key] = {'sha256': sha256_hex(data), 'bytes': len(data)}


def base_artifact(base: Path) -> tuple[dict, dict, dict]:
    source = read_json(base / 'corpus.json')
    release = source['releases'][BASE_RELEASE]
    pointer = release['manifest']
    manifest_bytes = (base / 'r2' / pointer['r2_key']).read_bytes()
    if sha256_hex(manifest_bytes) != BASE_MANIFEST or pointer['manifest_hash'] != BASE_MANIFEST:
        raise ValueError('Phase 5A manifest digest mismatch')
    manifest = read_json(base / 'r2' / pointer['r2_key'])
    by_id = {n['node_id']: n for n in manifest['nodes']}
    if len(by_id) != 127 or sum(n['node_type'] == 'CASE' for n in by_id.values()) != 1:
        raise ValueError('unexpected Phase 5A baseline counts')
    revisions = {rev['revision_id']: rev for rev in source['revisions']}
    for row in release['nodes']:
        nid, key, revision = row['node_id'], row['r2_key'], row['revision_id']
        pinned = by_id[nid]
        if (key, revision) != (pinned['r2_key'], pinned['revision_id']) or revisions[revision]['source_hash'] != pinned['source_hash']:
            raise ValueError(f'{nid}: mismatched Phase 5A node revision')
    if len(release['nodes']) != len(by_id) or set(by_id) != {n['node_id'] for n in release['nodes']}:
        raise ValueError('Phase 5A corpus and manifest node sets differ')
    return source, release, manifest


def build(out: Path, base: Path, registry: dict, reviewed: list[dict], require_full: bool = False) -> dict:
    if out.resolve().is_relative_to(base.resolve()) or base.resolve().is_relative_to(out.resolve()):
        raise ValueError('output and Phase 5A baseline may not overlap')
    source, old, base_manifest = base_artifact(base)
    eligible = registry['eligible_cases']
    full_blockers = ['INDEPENDENT_STATUTORY_ACCEPTANCE_AND_HISTORICAL_REVISION_PLAN_REQUIRED']
    if eligible != 50:
        full_blockers.insert(0, 'FEWER_THAN_50_REVIEWED_CASES')
    if len(reviewed) != eligible - 1 or len(registry['cases']) != 50:
        raise ValueError('eligible projection and case registry differ')
    if out.exists() and any(out.iterdir()):
        raise ValueError('output directory must be empty; do not overwrite a prior artifact')
    out.mkdir(parents=True, exist_ok=True)
    eligibility = {'schema_version': 1, 'target_release': FULL_RELEASE, 'local_release': CANDIDATE,
                   'release_eligible': False, 'blockers': full_blockers,
                   'internal_records': 176, 'eligible_cases': eligible, 'target_cases': 50,
                   'cases': [{k: row[k] for k in ('case_id', 'eligible', 'acquisition_status', 'blockers')} for row in registry['cases']]}
    # This file is not an R2 asset. No drafts/review notes/URLs/identities get exported.
    for row in eligibility['cases']:
        row['blockers'] = [b.split(':', 1)[0].split(' ', 1)[0] for b in row['blockers'] if not b.startswith('/')]
    write_json(out / 'eligibility.json', eligibility)
    if require_full:
        raise ValueError('REL_SEED_1 is ineligible: ' + ', '.join(full_blockers))
    index, case_imports = {}, []
    nodes = [dict(n, release_id=CANDIDATE) for n in old['nodes']]
    search = [dict(n, release_id=CANDIDATE) for n in old['search_rows']]
    edges = [dict(e, release_id=CANDIDATE, effective_from=None, effective_to=None) if e['rel_type'] != 'INTERPRETS'
             else dict(e, release_id=CANDIDATE) for e in old['edges']]
    manifest_entries = deepcopy(base_manifest['nodes'])
    for entry in manifest_entries:
        data = (base / 'r2' / entry['r2_key']).read_bytes()
        if sha256_hex(data) != entry['source_hash']:
            raise ValueError(f'{entry["node_id"]}: baseline revision bytes differ from pinned digest')
        put_object(out, entry['r2_key'], data, index)
    added_aliases = []
    for number, item in enumerate(sorted(reviewed, key=lambda x: x['draft']['case_id']), start=len(nodes) + 1):
        legal, revision, row, payload, aliases, evidence = approved_case(item, number)
        case_imports.append((legal, revision, evidence))
        nodes.append(row)
        put_object(out, row['r2_key'], canonical_json_bytes(payload), index)
        manifest_entries.append({k: row[k] for k in ('node_id', 'node_type', 'title', 'slug', 'revision_id', 'r2_key')} | {'source_hash': revision['source_hash']})
        added_aliases.extend({'slug': slug, 'node_id': row['node_id'], 'is_canonical': 0, 'created_at': revision['published_at']} for slug in aliases)
        extra_citations = ' '.join(x['value'] for x in item['draft']['metadata']['reporter_citations'])
        search.append({k: row[k] for k in ('release_id','node_id','slug','node_type','instrument_id','code_label','title','citation')}
                      | {'keywords': ' '.join([*aliases, extra_citations, row['neutral_citation'] or ''])})
    manifest = dict(base_manifest, release_id=CANDIDATE, coverage_notice=LOCAL_COVERAGE, nodes=manifest_entries)
    manifest['counts'] = dict(base_manifest['counts'], cases=eligible, total=126 + eligible)
    manifest['published_at'] = max([base_manifest['published_at'], *[r['published_at'] for _, r, _ in case_imports]])
    manifest['statutory_temporality'] = 'Legacy snapshot reused for navigation; no legal effective-date claim for the consolidated text.'
    manifest['case_order'] = [e['node_id'] for e in sorted((n for n in nodes if n['node_type'] == 'CASE'), key=lambda n: (-n['authority_score'], n['node_id']))]
    counts_by_parent = Counter(row['parent_id'] for row in nodes if row['node_type'] == 'SUB_CLAUSE')
    manifest['child_counts'] = dict(sorted(counts_by_parent.items()))
    data = canonical_json_bytes(manifest)
    manifest_sha = sha256_hex(data)
    key = f'acts/{INSTRUMENT_ID}/manifests/{manifest_sha}.json'
    put_object(out, key, data, index)
    pointer = dict(release_id=CANDIDATE, instrument_id=INSTRUMENT_ID, r2_key=key, manifest_hash=manifest_sha)
    release_row = dict(release_id=CANDIDATE, status='STAGED', coverage_notice=LOCAL_COVERAGE,
                       created_at=manifest['published_at'], published_at=None)
    sql_rows = [('releases', release_row)]
    for legal, revision, evidence in case_imports:
        sql_rows += [('source_evidence', evidence), ('legal_nodes', legal), ('legal_revisions', revision)]
    sql_rows += [('node_slug_aliases', row) for row in added_aliases]
    sql_rows += [('release_nodes', row) for row in nodes]
    sql_rows += [('release_edges', row) for row in edges]
    sql_rows += [('release_manifests', pointer)]
    sql_rows += [('release_search_index', row) for row in search]
    max_cells = max(len(row) for _, row in sql_rows)
    if max_cells >= 90:
        raise ValueError('SQL values budget exceeded')
    writes = [sql_insert(table, row) for table, row in sql_rows]
    sql_dir = out / 'sql'
    sql_dir.mkdir()
    sql = '\n'.join(writes) + '\n'
    (sql_dir / 'stage-local-candidate.sql').write_text(sql, encoding='utf-8', newline='\n')
    artifact_hash = digest(index)
    report = dict(phase='5B', release_id=CANDIDATE, base_manifest_sha256=BASE_MANIFEST, manifest=pointer,
                  counts=manifest['counts'], edges=dict(Counter(e['rel_type'] for e in edges)),
                  editorial_states=dict(Counter(n['editorial_review_state'] for n in nodes)),
                  object_count=len(index), r2_total_bytes=sum(x['bytes'] for x in index.values()),
                  largest_object_bytes=max(x['bytes'] for x in index.values()), r2_index_sha256=artifact_hash,
                  values_per_insert=max_cells, placeholders_per_insert=0, largest_sql_statement_bytes=max(len(w.encode()) for w in writes),
                  logical_d1_writes=len(writes), d1_budget_bytes=350_000_000, d1_size_bytes=None,
                  sql_sha256=sha256_hex(sql.encode()), release_eligible=False,
                  local_only=True, requires_local_revisions=BASE_RELEASE,
                  notes=['Phase 5A artifact bytes are untouched; unchanged revisions are pinned.',
                         'Pending cases have no public asset, edge or search row.',
                         'New case order uses stable ID when no separately defensible authority score exists.'])
    write_json(out / 'r2-index.json', index)
    write_json(out / 'build_report.json', report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, default=ROOT / 'build/seed')
    parser.add_argument('--out-dir', type=Path, required=True)
    parser.add_argument('--evidence-dir', type=Path)
    parser.add_argument('--ledger', type=Path, action='append')
    parser.add_argument('--drafts-dir', type=Path)
    parser.add_argument('--review-import', type=Path)
    parser.add_argument('--review-import-sha256')
    parser.add_argument('--authorized-reviewer', action='append', default=[])
    parser.add_argument('--require-full', action='store_true')
    args = parser.parse_args()
    if bool(args.review_import) != bool(args.review_import_sha256) or (args.review_import and not args.authorized_reviewer):
        parser.error('review import requires independently supplied digest and authorized reviewer list')
    if (args.ledger or args.drafts_dir or args.review_import) and not args.evidence_dir:
        parser.error('private evidence directory is required')
    try:
        incoming = load_trusted_import(args.review_import, args.review_import_sha256) if args.review_import else None
        registry, reviewed = assess(args.evidence_dir, args.ledger, args.drafts_dir, incoming, set(args.authorized_reviewer))
        report = build(args.out_dir, args.base, registry, reviewed, args.require_full)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f'Build refused: {exc}', file=sys.stderr)
        return 2
    print(f'{report["release_id"]}: {report["counts"]["total"]} nodes; manifest {report["manifest"]["manifest_hash"]}; local only')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
