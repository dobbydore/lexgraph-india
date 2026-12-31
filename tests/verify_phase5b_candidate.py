#!/usr/bin/env python3
"""Offline build, fail-closed eligibility and transactional release lifecycle tests."""
from pathlib import Path
import shutil
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipelines.cases.review import assess, read_json
from pipelines.seed.build_ica_seed_176 import BASE_RELEASE, CANDIDATE, PILOT, ROOT, build
from pipelines.seed.local_candidate import apply, apply_script, validate_artifact

BASE = ROOT / 'build/seed'
TABLES = ['source_evidence', 'legal_nodes', 'legal_revisions', 'releases', 'release_nodes', 'release_edges',
          'release_manifests', 'release_search_index', 'active_release', 'release_activation_history']


def fixture(db_path, include_seed=False):
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        for path in sorted((ROOT / 'migrations').glob('*.sql')):
            db.executescript(path.read_text(encoding='utf-8'))
        for name in ('REL_PILOT_1', 'REL_PILOT_2', 'activate_rel_pilot_1', 'activate_rel_pilot_2', 'rollback_rel_pilot_1'):
            apply_script(db, (ROOT / 'build/pilot/sql' / f'{name}.sql').read_text(encoding='utf-8'))
        db.execute("UPDATE releases SET status = 'ROLLED_BACK' WHERE release_id = 'REL_PILOT_2'")
        if include_seed:
            for name in (BASE_RELEASE, 'activate_rel_seed_statutes_1'):
                apply_script(db, (BASE / 'sql' / f'{name}.sql').read_text(encoding='utf-8'))


def snapshot(path):
    with closing(sqlite3.connect(path)) as db, db:
        return {table: sorted(db.execute(f'SELECT * FROM {table}').fetchall(), key=repr) for table in TABLES}


def pilot_content(path):
    with closing(sqlite3.connect(path)) as db, db:
        return [sorted(db.execute(f"SELECT * FROM {table} WHERE release_id = 'REL_PILOT_1'").fetchall(), key=repr)
                for table in ('release_nodes', 'release_edges', 'release_manifests', 'release_search_index')]


class CandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = tempfile.TemporaryDirectory()
        cls.path = Path(cls.context.name)
        cls.registry, cls.items = assess()
        cls.artifact = cls.path / 'candidate'
        cls.report = build(cls.artifact, BASE, cls.registry, cls.items)

    @classmethod
    def tearDownClass(cls):
        cls.context.cleanup()

    def test_artifact_contains_no_pending_rows_and_full_build_blocked(self):
        report, sql = validate_artifact(self.artifact)
        eligible = read_json(self.artifact / 'eligibility.json')
        self.assertEqual((eligible['internal_records'], eligible['eligible_cases'], eligible['target_cases']), (176, 1, 50))
        self.assertEqual(report['counts']['total'], 127)
        for pending in (r['case_id'] for r in eligible['cases'] if not r['eligible']):
            self.assertNotIn(pending, sql)
        failed = self.path / 'full-refused'
        with self.assertRaisesRegex(ValueError, 'FEWER_THAN_50_REVIEWED_CASES'):
            build(failed, BASE, self.registry, self.items, require_full=True)
        self.assertEqual({p.name for p in failed.iterdir()}, {'eligibility.json'})

    def test_build_reproducibility(self):
        path = self.path / 'duplicate-artifact'
        build(path, BASE, self.registry, self.items)
        self.assertEqual({p.relative_to(path): p.read_bytes() for p in path.rglob('*') if p.is_file()},
                         {p.relative_to(self.artifact): p.read_bytes() for p in self.artifact.rglob('*') if p.is_file()})

    def test_pilot_only_dual_import_replay_and_rollback(self):
        paths = [self.path / f'pilot-{i}.sqlite' for i in range(2)]
        for path in paths:
            fixture(path)
            before = pilot_content(path)
            apply(path, self.artifact, BASE, PILOT, 'activate')
            first = snapshot(path)
            self.assertEqual(first['active_release'][0][1], CANDIDATE)
            self.assertEqual(len(first['release_activation_history']), 4)
            self.assertEqual(apply(path, self.artifact, BASE, PILOT, 'activate'), 'NOOP_ALREADY_ACTIVE')
            self.assertEqual(snapshot(path), first)
            self.assertEqual(pilot_content(path), before)
            self.assertEqual(apply(path, self.artifact, BASE, CANDIDATE, 'rollback'), 'ROLLED_BACK')
            last = snapshot(path)
            self.assertEqual(last['active_release'][0][1], PILOT)
            self.assertEqual(len(last['release_activation_history']), 5)
            self.assertEqual(pilot_content(path), before)
            self.assertEqual(apply(path, self.artifact, BASE, CANDIDATE, 'rollback'), 'NOOP_ALREADY_ROLLED_BACK')
            self.assertEqual(snapshot(path), last)
            with self.assertRaisesRegex(ValueError, 'TERMINAL_RELEASE_ID'):
                apply(path, self.artifact, BASE, PILOT, 'activate')
        self.assertEqual(snapshot(paths[0]), snapshot(paths[1]))

    def test_phase5a_upgrade_and_stale_guard(self):
        path = self.path / 'seed.sqlite'
        fixture(path, include_seed=True)
        before = snapshot(path)
        with self.assertRaisesRegex(ValueError, 'STALE_ACTIVE_POINTER'):
            apply(path, self.artifact, BASE, PILOT, 'activate')
        self.assertEqual(snapshot(path), before)
        self.assertEqual(apply(path, self.artifact, BASE, BASE_RELEASE, 'activate'), 'ACTIVATED')
        self.assertEqual(snapshot(path)['active_release'][0][1], CANDIDATE)
        self.assertEqual(apply(path, self.artifact, BASE, CANDIDATE, 'rollback'), 'ROLLED_BACK')

    def test_interruption_rolls_back_even_supporting_legacy_import(self):
        path = self.path / 'interrupted.sqlite'
        fixture(path)
        before = snapshot(path)
        with self.assertRaisesRegex(RuntimeError, 'TEST_INTERRUPTED_IMPORT'):
            apply(path, self.artifact, BASE, PILOT, 'activate', interrupt_after=82)
        self.assertEqual(snapshot(path), before)
        self.assertEqual(apply(path, self.artifact, BASE, PILOT, 'activate'), 'ACTIVATED')

    def test_matching_report_does_not_authorize_tampered_asset(self):
        path = self.path / 'hash-mismatch'
        shutil.copytree(self.artifact, path)
        pointer = self.report['manifest']['r2_key']
        with (path / 'r2' / pointer).open('ab') as out:
            out.write(b' ')
        with self.assertRaisesRegex(ValueError, 'R2_OBJECT_DIGEST_MISMATCH'):
            validate_artifact(path)


if __name__ == '__main__':
    unittest.main(verbosity=2)
