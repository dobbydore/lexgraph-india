#!/usr/bin/env python3
"""Build a non-activatable statutory review store for unresolved effective dates.

This produces new immutable text objects without rewriting historical releases
or putting an invented date into legal_revisions. The review-store SQL is for a
new disposable SQLite file only; it is not a D1 release or an activation script.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from pipelines.pilot.common import canonical_json_bytes
from pipelines.seed import statutory_v2 as statutory
from pipelines.seed.build_ica_statutes import RELEASE_ID, sql_insert

ACT = statutory.INSTRUMENT_ID
REVIEW = "ICA_STATUTORY_REVIEW_ONLY_5B_V1"
DDL = """
PRAGMA foreign_keys = ON;
CREATE TABLE nodes(node_id TEXT PRIMARY KEY, parent_id TEXT REFERENCES nodes, node_type TEXT);
CREATE TABLE revisions(revision_id TEXT PRIMARY KEY, node_id TEXT NOT NULL REFERENCES nodes,
    effective_from TEXT, effective_to TEXT, r2_key TEXT UNIQUE, source_hash TEXT, UNIQUE(revision_id,node_id));
CREATE TABLE release_nodes(release_id TEXT, node_id TEXT REFERENCES nodes, revision_id TEXT,
    r2_key TEXT, slug TEXT, PRIMARY KEY(release_id,node_id), FOREIGN KEY(revision_id,node_id) REFERENCES revisions(revision_id,node_id));
CREATE TABLE release_edges(release_id TEXT, source_id TEXT, target_id TEXT, rel_type TEXT,
    source_revision_id TEXT REFERENCES revisions, target_revision_id TEXT REFERENCES revisions,
    PRIMARY KEY(release_id,source_id,target_id,rel_type),
    FOREIGN KEY(release_id,source_id) REFERENCES release_nodes(release_id,node_id),
    FOREIGN KEY(release_id,target_id) REFERENCES release_nodes(release_id,node_id));
CREATE TABLE release_manifests(release_id TEXT PRIMARY KEY, r2_key TEXT, manifest_hash TEXT);
CREATE VIRTUAL TABLE release_search_index USING fts5(release_id UNINDEXED, node_id UNINDEXED,
    revision_id UNINDEXED, r2_key UNINDEXED, title, keywords);
"""


def sha(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_bytes())


def write_json(path: Path, obj) -> tuple[str, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical_json_bytes(obj)
    path.write_bytes(data)
    return sha(data), len(data)


def serialize_review_store(path: Path, cards: list[dict], baseline_edges: list[dict]) -> None:
    """Materialize a fresh review chain. Use build_review_store for validated entry."""
    if path.exists() and any(path.iterdir()):
        raise ValueError("review output must be a fresh empty directory")
    path.mkdir(parents=True, exist_ok=True)
    r2 = path / "r2"
    index, refs, nodes, revisions, relations, search = {}, {}, [], [], [], []
    for node in cards:
        key = node["node_id"]
        if node["node_type"] != "CASE":
            node["completeness"]["span_sha256"] = sha(statutory.normalize_layout(node["bareAct"]))
        digest = sha(canonical_json_bytes(node))
        object_key = f"nodes/{key.replace(':','_')}/{digest}.json"
        checksum, size = write_json(r2 / object_key, node)
        index[object_key] = {"sha256": checksum, "bytes": size}
        rev = f"REV_REVIEW_{key.replace(':','_')}_{digest}"
        refs[key] = dict(node_id=key, revision_id=rev, r2_key=object_key, source_hash=digest,
                         slug=node["slug"], parent_id=node.get("parent_id"), node_type=node["node_type"])
        nodes.append({k: refs[key][k] for k in ("node_id", "parent_id", "node_type")})
        revisions.append(dict(revision_id=rev, node_id=key, effective_from=None, effective_to=None,
                              r2_key=object_key, source_hash=digest))
        search.append(dict(release_id=REVIEW, node_id=key, revision_id=rev, r2_key=object_key,
                           title=node["title"], keywords=statutory.normalize_layout(node.get("bareAct", ""))))

    def edge(source: str, target: str, kind: str) -> None:
        relations.append(dict(release_id=REVIEW, source_id=source, target_id=target, rel_type=kind,
                              source_revision_id=refs[source]["revision_id"], target_revision_id=refs[target]["revision_id"]))

    for node_id, ref in refs.items():
        if ref["parent_id"]:
            edge(node_id, ref["parent_id"], "SUB_CLAUSE" if ref["node_type"] == "SUB_CLAUSE" else "PART_OF")
    for row in baseline_edges:
        if row["rel_type"] not in {"PART_OF", "SUB_CLAUSE"} and row["source_id"] in refs and row["target_id"] in refs:
            edge(row["source_id"], row["target_id"], row["rel_type"])
    counts = {kind: sum(n["node_type"] == kind for n in nodes) for kind in ("INSTRUMENT", "DIVISION", "PROVISION", "SUB_CLAUSE", "CASE")}
    child_counts = {k: sum(n["node_type"] == "SUB_CLAUSE" and n["parent_id"] == k for n in nodes) for k in refs}
    manifest = dict(release_id=REVIEW, release_eligible=False,
                    statutory_reference_sha256=statutory.REFERENCE_SHA256,
                    counts=counts, nodes=list(refs.values()), edges=relations,
                    child_counts={k: count for k, count in child_counts.items() if count})
    manifest_digest = sha(canonical_json_bytes(manifest))
    manifest_key = f"acts/{ACT}/manifests/{manifest_digest}.json"
    checksum, size = write_json(r2 / manifest_key, manifest)
    index[manifest_key] = {"sha256": checksum, "bytes": size}
    pointer = dict(release_id=REVIEW, r2_key=manifest_key, manifest_hash=manifest_digest)
    write_json(path / "r2-index.json", index)
    write_json(path / "manifest-pointer.json", pointer)
    rel_nodes = [{"release_id": REVIEW, **{k: row[k] for k in ("node_id", "revision_id", "r2_key", "slug")}}
                 for row in refs.values()]
    script = DDL + "\n".join(sql_insert(table, row) for table, rows in (
        ("nodes", nodes), ("revisions", revisions), ("release_nodes", rel_nodes), ("release_edges", relations),
        ("release_search_index", search), ("release_manifests", [pointer])) for row in rows) + "\n"
    (path / "review-store.sql").write_text(script, encoding="utf-8")


def build_review_store(path: Path, phase5a: Path) -> dict:
    """Export and check all 126 current-text records in a non-public review store."""
    path, phase5a = path.resolve(), phase5a.resolve()
    if path.is_relative_to(phase5a) or phase5a.is_relative_to(path):
        raise ValueError("review store output and Phase 5A artifact must not overlap")
    baseline = read_json(phase5a / "corpus.json")
    ref = statutory.load_reference()
    cards = statutory.apply_statutory_source(
        (n for n in baseline["nodes"] if n["node_type"] != "CASE"), reference=ref)
    issues = statutory.validate_statutory_nodes(cards, reference=ref)
    if issues:
        raise ValueError(issues)
    serialize_review_store(path, cards, baseline["releases"][RELEASE_ID]["edges"])
    pointer = read_json(path / "manifest-pointer.json")
    manifest_path = path / "r2" / pointer["r2_key"]
    if sha(manifest_path.read_bytes()) != pointer["manifest_hash"]:
        raise ValueError("written review manifest digest mismatch")
    manifest = read_json(manifest_path)
    written = []
    for row in manifest["nodes"]:
        data = (path / "r2" / row["r2_key"]).read_bytes()
        if sha(data) != row["source_hash"]:
            raise ValueError(f"written review object digest mismatch: {row['node_id']}")
        written.append(json.loads(data))
    issues = statutory.validate_statutory_nodes(written, reference=ref)
    if issues:
        raise ValueError(issues)
    source = statutory.derive_source_nodes(reference=ref)
    write_json(path / "temporal-evidence.json", {
        "statutory_reference_sha256": ref.digest, "review_status": ref["review"]["status"],
        "source": ref["source"], "nodes": {k: v["temporal"] for k,v in source.items()},
        "edges_eligible_for_historical_claims": False,
    })
    return {"counts": manifest["counts"], "manifest_sha256": pointer["manifest_hash"],
            "statutory_reference_sha256": ref.digest, "release_eligible": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase5a", type=Path, default=ROOT / "build" / "seed")
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build_review_store(args.out_dir, args.phase5a), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
