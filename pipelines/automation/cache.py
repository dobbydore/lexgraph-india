"""Dependency-based stage cache for incremental private legal processing.

Keys include the stage name, upstream content hashes and explicit version
identifiers (extraction version, prompt/schema version, model id). Changing a
source document, model, prompt, schema or extractor therefore recomputes only
affected downstream stages while unchanged stages remain cache hits.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def canonical_hash(value) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class StageCache:
    def __init__(self, folder, path=None):
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = Path(path) if path else self.folder / "stage-cache.sqlite"
        self._initialize()

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def _initialize(self):
        with closing(self._connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS stage_cache (
                    stage TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    inputs TEXT NOT NULL,
                    versions TEXT NOT NULL,
                    output_sha256 TEXT NOT NULL,
                    output TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (stage, cache_key)
                )
                """
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS stage_cache_metrics ("
                "kind TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)"
            )
            db.commit()

    def _bump(self, kind):
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS stage_cache_metrics ("
                "kind TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)"
            )
            db.execute(
                "INSERT INTO stage_cache_metrics(kind,value) VALUES (?,1) "
                "ON CONFLICT(kind) DO UPDATE SET value=value+1",
                (kind,),
            )
            db.commit()

    def stats(self):
        with closing(self._connect()) as db, db:
            rows = db.execute("SELECT kind,value FROM stage_cache_metrics").fetchall()
        data = {row["kind"]: row["value"] for row in rows}
        hits, misses = data.get("hits", 0), data.get("misses", 0)
        data["hit_rate"] = hits / (hits + misses) if hits + misses else None
        return data

    def stage_key(self, stage: str, inputs: dict, versions: dict) -> str:
        return canonical_hash({
            "stage": stage,
            "inputs": inputs,
            "versions": versions,
        })

    def get(self, stage: str, inputs: dict, versions: dict):
        key = self.stage_key(stage, inputs, versions)
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT output, output_sha256 FROM stage_cache WHERE stage=? AND cache_key=?",
                (stage, key),
            ).fetchone()
        if not row:
            self._bump("misses")
            return None, key
        self._bump("hits")
        return json.loads(row["output"]), key

    def put(self, stage: str, inputs: dict, versions: dict, output) -> str:
        key = self.stage_key(stage, inputs, versions)
        serialized = json.dumps(output, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        with closing(self._connect()) as db, db:
            db.execute(
                """
                INSERT INTO stage_cache(stage, cache_key, inputs, versions,
                    output_sha256, output, created_at)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(stage, cache_key) DO UPDATE SET
                    inputs=excluded.inputs, versions=excluded.versions,
                    output_sha256=excluded.output_sha256, output=excluded.output,
                    created_at=excluded.created_at
                """,
                (
                    stage,
                    key,
                    json.dumps(inputs, sort_keys=True, ensure_ascii=False),
                    json.dumps(versions, sort_keys=True, ensure_ascii=False),
                    digest,
                    serialized,
                    dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                ),
            )
            db.commit()
        return key

    def get_or_compute(self, stage: str, inputs: dict, versions: dict, compute):
        cached, key = self.get(stage, inputs, versions)
        if cached is not None:
            return cached, True, key
        output = compute()
        self.put(stage, inputs, versions, output)
        return output, False, key

    def clear(self):
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM stage_cache")
            db.commit()

    def count(self):
        with closing(self._connect()) as db, db:
            return db.execute("SELECT count(*) FROM stage_cache").fetchone()[0]