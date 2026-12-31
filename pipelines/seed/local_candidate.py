#!/usr/bin/env python3
"""Activate or roll back the local-only Phase 5B release in disposable SQLite/D1.

This script has no remote mode, accepts no Cloudflare credentials, and never
runs a reset. Stop the local Worker before importing or switching.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3
from contextlib import closing
import sys

ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))

from pipelines.cases.review import digest, read_json
from pipelines.pilot.common import sha256_hex
from pipelines.seed.build_ica_seed_176 import BASE_MANIFEST, BASE_RELEASE, CANDIDATE, PILOT, base_artifact


def statements(script: str):
    pending = ''
    for line in script.splitlines(keepends=True):
        if not pending and (not line.strip() or line.lstrip().startswith('--')):
            continue
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ''
    if pending.strip():
        raise ValueError('incomplete SQL statement')


def apply_script(connection: sqlite3.Connection, sql: str):
    for stmt in statements(sql):
        connection.execute(stmt)


def validate_artifact(artifact: Path) -> tuple[dict, str]:
    report = read_json(artifact / 'build_report.json')
    eligibility = read_json(artifact / 'eligibility.json')
    if report['release_id'] != CANDIDATE or report['local_only'] is not True or eligibility['release_eligible'] is not False:
        raise ValueError('NOT_LOCAL_CANDIDATE')
    index = read_json(artifact / 'r2-index.json')
    if digest(index) != report['r2_index_sha256']:
        raise ValueError('R2_INDEX_DIGEST_MISMATCH')
    keys = {p.relative_to(artifact / 'r2').as_posix() for p in (artifact / 'r2').rglob('*') if p.is_file()}
    if set(index) != keys:
        raise ValueError('R2_OBJECT_SET_MISMATCH')
    for key, entry in sorted(index.items()):
        raw = (artifact / 'r2' / key).read_bytes()
        if sha256_hex(raw) != entry['sha256'] or len(raw) != entry['bytes'] or key.rsplit('/', 1)[-1] != f'{entry["sha256"]}.json':
            raise ValueError(f'R2_OBJECT_DIGEST_MISMATCH {key}')
    pointer = report['manifest']
    if index[pointer['r2_key']]['sha256'] != pointer['manifest_hash']:
        raise ValueError('MANIFEST_DIGEST_MISMATCH')
    manifest = read_json(artifact / 'r2' / pointer['r2_key'])
    if manifest['counts'] != report['counts'] or manifest['release_id'] != CANDIDATE:
        raise ValueError('MANIFEST_CONTENT_MISMATCH')
    sql = (artifact / 'sql' / 'stage-local-candidate.sql').read_bytes()
    if sha256_hex(sql) != report['sql_sha256']:
        raise ValueError('STAGING_SQL_DIGEST_MISMATCH')
    return report, sql.decode('utf-8')


def verify_staged(db: sqlite3.Connection, report: dict) -> None:
    record = db.execute('SELECT r2_key, manifest_hash FROM release_manifests WHERE release_id = ?', (CANDIDATE,)).fetchone()
    pointer = report['manifest']
    if record != (pointer['r2_key'], pointer['manifest_hash']):
        raise ValueError('CONFLICTING_EXISTING_RELEASE')
    node_count = report['counts']['total']
    for table, count in (('release_nodes', node_count), ('release_edges', sum(report['edges'].values())), ('release_search_index', node_count)):
        if db.execute(f'SELECT count(*) FROM {table} WHERE release_id = ?', (CANDIDATE,)).fetchone()[0] != count:
            raise ValueError(f'INCOMPLETE_STAGED_{table.upper()}')
    if db.execute('''SELECT count(*) FROM release_nodes AS rn
            JOIN legal_revisions AS lr ON lr.revision_id = rn.revision_id AND lr.node_id = rn.node_id
            WHERE rn.release_id = ? AND (rn.r2_key != lr.r2_key OR (rn.node_type = 'CASE' AND
            (rn.editorial_review_state != 'VERIFIED' OR lr.editorial_review_state != 'VERIFIED')))''', (CANDIDATE,)).fetchone()[0]:
        raise ValueError('CANDIDATE_REVISION_INELIGIBLE')


def switch(db: sqlite3.Connection, expected: str, new: str, action: str, when: str) -> None:
    result = db.execute('''UPDATE active_release SET release_id = ?, last_action = ?, updated_by = 'phase5b-local',
        change_reason = 'Phase 5B local acceptance only', updated_at = ? WHERE id = 1 AND release_id = ?''',
                        (new, action, when, expected))
    if result.rowcount != 1:
        raise ValueError('STALE_ACTIVE_POINTER')


def apply(db_path: Path, artifact: Path, base: Path, expected: str, operation: str,
          interrupt_after: int | None = None) -> str:
    report, sql = validate_artifact(artifact)
    manifest = read_json(artifact / 'r2' / report['manifest']['r2_key'])
    when = manifest['published_at']
    with closing(sqlite3.connect(f'{db_path.resolve().as_uri()}?mode=rw', uri=True, isolation_level=None)) as db, db:
        db.execute('PRAGMA foreign_keys = ON')
        db.execute('BEGIN IMMEDIATE')
        try:
            active = db.execute('SELECT release_id FROM active_release WHERE id = 1').fetchone()
            state = db.execute('SELECT status FROM releases WHERE release_id = ?', (CANDIDATE,)).fetchone()
            if operation == 'rollback' and active == (PILOT,) and state == ('ROLLED_BACK',):
                verify_staged(db, report)
                db.commit()
                return 'NOOP_ALREADY_ROLLED_BACK'
            if operation == 'activate' and active == (CANDIDATE,) and state == ('PUBLISHED',):
                verify_staged(db, report)
                db.commit()
                return 'NOOP_ALREADY_ACTIVE'
            if active != (expected,):
                raise ValueError('STALE_ACTIVE_POINTER')
            if operation == 'rollback':
                verify_staged(db, report)
                switch(db, expected, PILOT, 'ROLLBACK', when)
                db.execute("UPDATE releases SET status = 'ROLLED_BACK' WHERE release_id = ?", (CANDIDATE,))
            elif state:
                if state == ('ROLLED_BACK',):
                    raise ValueError('TERMINAL_RELEASE_ID')
                raise ValueError('CONFLICTING_EXISTING_RELEASE')
            else:
                # Local only: the exact previous generated fixture supplies the pinned revisions.
                # On a pilot-only fixture, no publication-time mutation is committed unless
                # the new candidate activates in the same disposable transaction.
                base_row = db.execute('SELECT manifest_hash FROM release_manifests WHERE release_id = ?', (BASE_RELEASE,)).fetchone()
                if not base_row:
                    base_artifact(base)
                    base_sql = base / 'sql' / f'{BASE_RELEASE}.sql'
                    if sha256_hex(base_sql.read_bytes()) != BASE_SQL_SHA256:
                        raise ValueError('HISTORICAL_SQL_DIGEST_MISMATCH')
                    apply_script(db, base_sql.read_text(encoding='utf-8'))
                elif base_row != (BASE_MANIFEST,):
                    raise ValueError('CONFLICTING_PHASE_5A_BASELINE')
                for i, stmt in enumerate(statements(sql), 1):
                    db.execute(stmt)
                    if i == interrupt_after:
                        raise RuntimeError('TEST_INTERRUPTED_IMPORT')
                verify_staged(db, report)
                db.execute("UPDATE releases SET status = 'VERIFIED' WHERE release_id = ?", (CANDIDATE,))
                db.execute("UPDATE releases SET status = 'PUBLISHED', published_at = ? WHERE release_id = ?", (when, CANDIDATE))
                switch(db, expected, CANDIDATE, 'ACTIVATE', when)
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('FOREIGN_KEY_CHECK_FAILED')
            if db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0] > report['d1_budget_bytes']:
                raise ValueError('D1_BUDGET_EXCEEDED')
            db.commit()
            return 'ACTIVATED' if operation == 'activate' else 'ROLLED_BACK'
        except BaseException:
            db.rollback()
            raise


# Frozen compatibility SQL. Its original fixture is not rewritten in Phase 5B.
BASE_SQL_SHA256 = '43a85506c9fdacc9eff6351edf1bd89b9945b67c73837b4c595ab93fdd8b560e'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--disposable-state', type=Path, required=True)
    parser.add_argument('--artifact', type=Path, required=True)
    parser.add_argument('--base', type=Path, default=ROOT / 'build/seed')
    parser.add_argument('--expect-active', choices=[PILOT, BASE_RELEASE, CANDIDATE], required=True)
    parser.add_argument('operation', choices=['activate', 'rollback'])
    args = parser.parse_args()
    location = args.disposable_state.resolve()
    if location.is_relative_to(ROOT) or not (location / '.lexgraph-phase5b-disposable').is_file():
        parser.error('state must be an explicitly marked disposable directory outside the checkout')
    candidates = [p for p in location.rglob('*.sqlite') if p.name != 'metadata.sqlite' and 'd1' in p.parts]
    if len(candidates) != 1 or not candidates[0].resolve().is_relative_to(location):
        parser.error('exactly one local D1 SQLite file required')
    if args.operation == 'rollback' and args.expect_active != CANDIDATE:
        parser.error('rollback expected pointer must be the candidate')
    try:
        print(apply(candidates[0], args.artifact, args.base, args.expect_active, args.operation))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        print(f'Local release operation refused: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
