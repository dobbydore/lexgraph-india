#!/usr/bin/env python3
"""Double-import determinism check for the Phase 2 pilot corpus.

Imports migrations + REL_PILOT_1 + REL_PILOT_2 + the activation lifecycle into
two brand-new isolated local Wrangler D1 states (--persist-to) and compares a
canonical dump hash of every application table. Also compares the current
project state (.wrangler/state) when present.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = ROOT / "build" / "pilot" / "sql"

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

LOAD_SCRIPTS = [
    "REL_PILOT_1.sql",
    "REL_PILOT_2.sql",
    "activate_rel_pilot_1.sql",
    "activate_rel_pilot_2.sql",
    "rollback_rel_pilot_1.sql",
]


def run(args: list[str], cwd: Path) -> None:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(args)}\n{result.stderr[-2000:]}")


def import_into(persist_dir: Path) -> None:
    base = ["npx", "wrangler", "d1"]
    local = ["--local", "--persist-to", str(persist_dir)]
    run(base + ["migrations", "apply", "lexgraph-index"] + local, ROOT)
    for script in LOAD_SCRIPTS:
        run(base + ["execute", "lexgraph-index"] + local + ["--file", str(SQL_DIR / script)], ROOT)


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


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        state_a = Path(td) / "state-a"
        state_b = Path(td) / "state-b"
        for state in (state_a, state_b):
            print(f"Importing into isolated state {state.name} ...")
            state.mkdir()
            import_into(state)
        dump_a = dump_tables(find_d1_sqlite(state_a))
        dump_b = dump_tables(find_d1_sqlite(state_b))
        hash_a, hash_b = hash_dump(dump_a), hash_dump(dump_b)
        print(f"Import A: {hash_a}")
        print(f"Import B: {hash_b}")
        if hash_a != hash_b or dump_a != dump_b:
            print("DOUBLE-IMPORT HASH COMPARISON FAILED")
            return 1
        for table in TABLES:
            print(f"  {table}: {len(dump_a[table])} rows")

        current = ROOT / ".wrangler" / "state"
        if current.exists():
            current_hash = hash_dump(dump_tables(find_d1_sqlite(current)))
            print(f"Current local state: {current_hash}")
            if current_hash != hash_a:
                print("DOUBLE-IMPORT HASH COMPARISON FAILED (current local state differs)")
                return 1
            print("Current local state matches both fresh imports")
        print("DOUBLE-IMPORT HASH COMPARISON PASSED")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
