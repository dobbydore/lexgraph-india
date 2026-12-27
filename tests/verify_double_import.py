#!/usr/bin/env python3
"""Double-import determinism check for the pilot and Phase 5A seed corpora.

Imports migrations + the PILOT release lifecycle into two isolated local
Wrangler D1 states, then the deterministic Phase 5A seed release on top, and
compares canonical table hashes. Also compares the current project state
(.wrangler/state) to the matching fresh import (pilot-active or seed-active).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PILOT_SQL_DIR = ROOT / "build" / "pilot" / "sql"
SEED_SQL_DIR = ROOT / "build" / "seed" / "sql"

TABLES = [
    "source_evidence",
    "legal_nodes",
    "legal_revisions",
    "releases",
    "release_nodes",
    "release_edges",
    "release_manifests",
    "release_search_index",
    "active_release",
    "release_activation_history",
]

PILOT_LOAD_SCRIPTS = [
    ("pilot", "REL_PILOT_1.sql"),
    ("pilot", "REL_PILOT_2.sql"),
    ("pilot", "activate_rel_pilot_1.sql"),
    ("pilot", "activate_rel_pilot_2.sql"),
    ("pilot", "rollback_rel_pilot_1.sql"),
]
SEED_LOAD_SCRIPTS = [
    ("seed", "REL_SEED_STATUTES_1.sql"),
    ("seed", "activate_rel_seed_statutes_1.sql"),
]


def run(args: list[str], cwd: Path) -> None:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(args)}\n{result.stderr[-2000:]}")


def apply_scripts(persist_dir: Path, scripts: list[tuple[str, str]]) -> None:
    base = ["node_modules/.bin/wrangler", "d1"]
    local = ["--local", "--persist-to", str(persist_dir)]
    for root_kind, script in scripts:
        sql_dir = PILOT_SQL_DIR if root_kind == "pilot" else SEED_SQL_DIR
        run(base + ["execute", "lexgraph-index"] + local + ["--file", str(sql_dir / script)], ROOT)


def import_pilot_into(persist_dir: Path) -> None:
    base = ["node_modules/.bin/wrangler", "d1"]
    local = ["--local", "--persist-to", str(persist_dir)]
    run(base + ["migrations", "apply", "lexgraph-index"] + local, ROOT)
    apply_scripts(persist_dir, PILOT_LOAD_SCRIPTS)


def import_seed_into(persist_dir: Path) -> None:
    base = ["node_modules/.bin/wrangler", "d1"]
    local = ["--local", "--persist-to", str(persist_dir)]
    run(base + ["migrations", "apply", "lexgraph-index"] + local, ROOT)
    apply_scripts(persist_dir, PILOT_LOAD_SCRIPTS + SEED_LOAD_SCRIPTS)


def find_d1_sqlite(persist_dir: Path) -> Path:
    candidates = [
        p for p in persist_dir.rglob("*.sqlite")
        if p.name != "metadata.sqlite" and "d1" in str(p)
    ]
    if len(candidates) != 1:
        raise RuntimeError(f"expected 1 D1 sqlite file under {persist_dir}, found {candidates}")
    return candidates[0]


def dump_tables(db_path: Path) -> dict:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    data: dict[str, list] = {}
    for table in TABLES:
        rows = connection.execute(f"SELECT * FROM {table}").fetchall()
        normalized = []
        for row in rows:
            item = {key: row[key] for key in row.keys()}
            normalized.append(item)
        normalized.sort(key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
        data[table] = normalized
    connection.close()
    return data


def hash_dump(data: dict) -> str:
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def active_release_of(db_path: Path) -> str | None:
    connection = sqlite3.connect(db_path)
    row = connection.execute("SELECT release_id FROM active_release WHERE id = 1").fetchone()
    connection.close()
    return row[0] if row else None


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        pilot_a, pilot_b = Path(td) / "pilot-a", Path(td) / "pilot-b"
        seed_a, seed_b = Path(td) / "seed-a", Path(td) / "seed-b"
        for state in (pilot_a, pilot_b, seed_a, seed_b):
            state.mkdir()

        print("Importing pilot corpus into two isolated states ...")
        for state in (pilot_a, pilot_b):
            import_pilot_into(state)
        pilot_dump_a = dump_tables(find_d1_sqlite(pilot_a))
        pilot_dump_b = dump_tables(find_d1_sqlite(pilot_b))
        pilot_hash_a, pilot_hash_b = hash_dump(pilot_dump_a), hash_dump(pilot_dump_b)
        print(f"Pilot import A: {pilot_hash_a}")
        print(f"Pilot import B: {pilot_hash_b}")
        if pilot_hash_a != pilot_hash_b or pilot_dump_a != pilot_dump_b:
            print("DOUBLE-IMPORT HASH COMPARISON FAILED (pilot)")
            return 1

        print("Importing Phase 5A seed on top of pilot fixtures into two isolated states ...")
        for state in (seed_a, seed_b):
            import_seed_into(state)
        seed_dump_a = dump_tables(find_d1_sqlite(seed_a))
        seed_dump_b = dump_tables(find_d1_sqlite(seed_b))
        seed_hash_a, seed_hash_b = hash_dump(seed_dump_a), hash_dump(seed_dump_b)
        print(f"Seed import A: {seed_hash_a}")
        print(f"Seed import B: {seed_hash_b}")
        if seed_hash_a != seed_hash_b or seed_dump_a != seed_dump_b:
            print("DOUBLE-IMPORT HASH COMPARISON FAILED (seed)")
            return 1

        current = ROOT / ".wrangler" / "state"
        if current.exists():
            current_db = find_d1_sqlite(current)
            active = active_release_of(current_db)
            current_hash = hash_dump(dump_tables(current_db))
            expected = seed_hash_a if active == "REL_SEED_STATUTES_1" else pilot_hash_a
            print(f"Current local state ({active}): {current_hash}")
            if current_hash != expected:
                print(f"DOUBLE-IMPORT HASH COMPARISON FAILED (current state differs from {active})")
                return 1
            print(f"Current local state matches fresh {active} import")
        print("DOUBLE-IMPORT HASH COMPARISON PASSED (pilot + Phase 5A seed)")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
