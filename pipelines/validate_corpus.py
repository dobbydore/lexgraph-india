#!/usr/bin/env python3
"""LexGraph India corpus integrity gate (SPEC v1.0 Phase 1 pilot).

Usage:
    python3 pipelines/validate_corpus.py
    python3 pipelines/validate_corpus.py --corpus-dir build/pilot --no-self-test
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipelines.common.ids import assert_canonical_id  # noqa: E402
from pipelines.pilot import common  # noqa: E402
from pipelines.pilot.common import (  # noqa: E402
    BUILD_DIR,
    SOURCES,
    canonical_json_bytes,
    clean_inline,
    extract_span,
    load_pages,
    max_values_per_insert,
    normalize_ws,
    sha256_hex,
)

EXPECTED_NODE_IDS = {
    "IN_CEN_1872_09",
    "IN_CEN_1872_09:PRELIM",
    "IN_CEN_1872_09:CH2",
    "IN_CEN_1872_09:S2",
    "IN_CEN_1872_09:S11",
    "IN_CEN_1872_09:S25",
    "IN_CEN_1872_09:S2:CL_D",
    "CASE_1903_PC_MOHORI_BIBEE",
}
TREATMENT_RELS = {"INTERPRETS", "FOLLOWS", "DISTINGUISHES", "OVERRULES", "STRUCK_DOWN"}
MAX_R2_OBJECT_BYTES = 2 * 1024 * 1024


def walk_strings(obj, path=""):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield f"{path}.{key}" if path else str(key), str(key), False
            yield from walk_strings(value, f"{path}.{key}" if path else str(key))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from walk_strings(value, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj, True


def check_no_banned_content(node: dict, errors: list[str]) -> None:
    node_id = node.get("node_id", "<unknown>")
    for path, value, is_string in walk_strings(node):
        lowered = value.lower()
        if not is_string:
            key = lowered.replace("_", "")
            if key in {"ratio", "ratiodecidendi"}:
                errors.append(f"{node_id}: prohibited ratio key at {path}")
            if node.get("node_type") == "INSTRUMENT" and (
                "takeaways" in key or key in {"statutoryessence", "statutoryessence".replace("essence", "")}
            ):
                if "takeaway" in key or "statutoryessence" in key:
                    errors.append(f"{node_id}: prohibited Instrument key at {path}")
        else:
            if "ratio decidendi" in lowered:
                errors.append(f"{node_id}: 'Ratio Decidendi' appears at {path}")
            if "(non-law student guide)" in lowered:
                errors.append(f"{node_id}: prohibited '(Non-Law Student Guide)' at {path}")
            if node.get("node_type") == "INSTRUMENT" and (
                "statutory essence" in lowered or "key legal takeaways" in lowered
            ):
                errors.append(f"{node_id}: prohibited Instrument text at {path}")


def validate_corpus(corpus_dir: Path) -> list[str]:
    errors: list[str] = []
    corpus_path = corpus_dir / "corpus.json"
    if not corpus_path.exists():
        return [f"missing {corpus_path}"]
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    if corpus.get("phase") == "5A" or "REL_SEED_STATUTES_1" in corpus.get("releases", {}):
        from pipelines.seed.validate_seed import validate_seed_corpus
        return validate_seed_corpus(corpus_dir)
    r2_root = corpus_dir / "r2"

    # ---------- Frozen source snapshot integrity ----------
    metadata = json.loads((SOURCES / "source_metadata.json").read_text(encoding="utf-8"))
    for entry in metadata["files"]:
        path = SOURCES / entry["file"]
        if not path.exists():
            errors.append(f"source snapshot missing {entry['file']}")
        elif sha256_hex(path.read_bytes()) != entry["sha256"]:
            errors.append(f"source snapshot hash mismatch for {entry['file']}")
    pages_path = SOURCES / "a1872-9.pages.json"
    if sha256_hex(pages_path.read_bytes()) != metadata["extraction"]["sha256"]:
        errors.append("frozen page text hash mismatch")
    pages, _ = load_pages()
    case_src = metadata["case_source"]
    if sha256_hex((SOURCES / case_src["file"]).read_bytes()) != case_src["file_sha256"]:
        errors.append("case archive PDF hash mismatch")
    case_text = (SOURCES / case_src["extracted_file"]).read_text(encoding="utf-8")
    if sha256_hex(case_text.encode("utf-8")) != case_src["extracted_sha256"]:
        errors.append("case archive extracted text hash mismatch")

    # ---------- Evidence ----------
    evidence_by_id = {}
    for ev in corpus["evidence"]:
        eid = ev["evidence_id"]
        if eid in evidence_by_id:
            errors.append(f"duplicate evidence_id {eid}")
        evidence_by_id[eid] = ev
        if ev["review_state"] not in {"UNREVIEWED", "IN_REVIEW", "VERIFIED", "REJECTED", "SUPERSEDED"}:
            errors.append(f"{eid}: invalid review_state")
        if ev["review_state"] == "VERIFIED" and (not ev.get("reviewer") or not ev.get("reviewed_at")):
            errors.append(f"{eid}: VERIFIED evidence needs reviewer and reviewed_at")
        if not ev["source_url"].startswith("https://") or not ev["final_url"].startswith("https://"):
            errors.append(f"{eid}: source URLs must be https")

    # ---------- Legal nodes ----------
    node_types = {}
    for node in corpus["legal_nodes"]:
        nid, ntype = node["id"], node["node_type"]
        try:
            assert_canonical_id(ntype, nid)
        except ValueError as exc:
            errors.append(f"legal_nodes: {exc}")
        if ":S1" == nid[-3:] or ":S1:" in nid:
            errors.append(f"legal_nodes: standalone Section 1 node forbidden: {nid}")
        if nid in node_types:
            errors.append(f"duplicate legal node {nid}")
        node_types[nid] = ntype

    # ---------- Revisions ----------
    revisions = {}
    for rev in corpus["revisions"]:
        rid = rev["revision_id"]
        if rid in revisions:
            errors.append(f"duplicate revision {rid}")
        revisions[rid] = rev
        if rev["node_id"] not in node_types:
            errors.append(f"{rid}: unknown node_id {rev['node_id']}")
            continue
        try:
            assert_canonical_id(node_types[rev["node_id"]], rev["node_id"])
        except ValueError as exc:
            errors.append(f"{rid}: {exc}")
        if rev["source_evidence_id"] not in evidence_by_id:
            errors.append(f"{rid}: missing source evidence")
        if rev["review_state"] if "review_state" in rev else False:
            pass
        if rev["editorial_review_state"] == "VERIFIED" and (
            not rev.get("editorial_reviewer") or not rev.get("editorial_reviewed_at")
        ):
            errors.append(f"{rid}: VERIFIED editorial revision needs reviewer")

    # ---------- R2 files ----------
    listed_keys = set(corpus["r2_files"].keys())
    actual_keys = {
        str(p.relative_to(r2_root)).replace("\\", "/")
        for p in r2_root.rglob("*")
        if p.is_file()
    } if r2_root.exists() else set()
    if listed_keys != actual_keys:
        for missing in sorted(listed_keys - actual_keys):
            errors.append(f"r2 file listed but missing: {missing}")
        for extra in sorted(actual_keys - listed_keys):
            errors.append(f"r2 file not indexed: {extra}")
    for key, meta in corpus["r2_files"].items():
        path = r2_root / key
        if not path.exists():
            continue
        data = path.read_bytes()
        if len(data) > MAX_R2_OBJECT_BYTES:
            errors.append(f"{key}: R2 object exceeds 2 MB limit ({len(data)} bytes)")
        if sha256_hex(data) != meta["sha256"]:
            errors.append(f"{key}: R2 object hash mismatch")
        if len(data) != meta["bytes"]:
            errors.append(f"{key}: R2 byte size mismatch")

    # Check each revision's r2_key/source_hash.
    for rid, rev in revisions.items():
        path = r2_root / rev["r2_key"]
        if not path.exists():
            errors.append(f"{rid}: missing R2 object {rev['r2_key']}")
            continue
        data = path.read_bytes()
        digest = sha256_hex(data)
        if digest != rev["source_hash"]:
            errors.append(f"{rid}: source_hash does not match R2 bytes")
        try:
            json.loads(data.decode("utf-8"))
        except Exception as exc:
            errors.append(f"{rid}: R2 object is not valid JSON: {exc}")

    # ---------- Releases, nodes, edges, manifests ----------
    loaded_nodes: dict[str, dict] = {}
    for release_id, rel in corpus["releases"].items():
        coverage = rel.get("coverage_notice", "")
        if "partial coverage" not in coverage.lower() or "pilot" not in coverage.lower():
            errors.append(f"{release_id}: coverage_notice must badge partial coverage")
        node_ids = {row["node_id"] for row in rel["nodes"]}
        if node_ids != EXPECTED_NODE_IDS or len(rel["nodes"]) != 8:
            errors.append(f"{release_id}: expected exactly 8 pilot nodes, got {sorted(node_ids)}")
        if any(":S1" == nid[-3:] or ":S1:" in nid for nid in node_ids):
            errors.append(f"{release_id}: standalone :S1 node present")

        row_by_id = {}
        for row in rel["nodes"]:
            nid = row["node_id"]
            row_by_id[nid] = row
            if nid not in node_types:
                errors.append(f"{release_id}/{nid}: not in legal_nodes")
            rid = row["revision_id"]
            rev = revisions.get(rid)
            if not rev:
                errors.append(f"{release_id}/{nid}: unknown revision {rid}")
                continue
            if rev["node_id"] != nid:
                errors.append(f"{release_id}/{nid}: revision node mismatch")
            if rev["r2_key"] != row["r2_key"]:
                errors.append(f"{release_id}/{nid}: r2_key mismatch with revision")
            if row["editorial_review_state"] not in {"UNREVIEWED", "IN_REVIEW", "VERIFIED", "REJECTED", "SUPERSEDED"}:
                errors.append(f"{release_id}/{nid}: invalid editorial_review_state")
            try:
                assert_canonical_id(row["node_type"], nid)
            except ValueError as exc:
                errors.append(f"{release_id}/{nid}: {exc}")
            content_path = r2_root / row["r2_key"]
            if content_path.exists() and row["r2_key"] not in loaded_nodes:
                try:
                    loaded_nodes[row["r2_key"]] = json.loads(content_path.read_text(encoding="utf-8"))
                except Exception as exc:
                    errors.append(f"{release_id}/{nid}: unreadable JSON: {exc}")

        # Edges referential integrity.
        edge_keys = set()
        unreviewed_treatment_fixture = False
        for edge in rel["edges"]:
            key = (edge["source_id"], edge["target_id"], edge["rel_type"])
            if key in edge_keys:
                errors.append(f"{release_id}: duplicate edge {key}")
            edge_keys.add(key)
            for endpoint in (edge["source_id"], edge["target_id"]):
                if endpoint not in node_ids:
                    errors.append(f"{release_id}: edge endpoint {endpoint} missing from release_nodes")
            if edge["rel_type"] in TREATMENT_RELS and edge["review_state"] == "VERIFIED":
                ev = evidence_by_id.get(edge.get("evidence_id"))
                if not ev or ev["review_state"] != "VERIFIED" or not (ev.get("page_or_para") or "").strip():
                    errors.append(f"{release_id}: VERIFIED treatment edge {key} lacks verified pinpoint evidence")
            if edge["review_state"] not in {"UNREVIEWED", "IN_REVIEW", "VERIFIED", "REJECTED", "SUPERSEDED"}:
                errors.append(f"{release_id}: edge {key} invalid review_state")
            if (
                edge["rel_type"] in TREATMENT_RELS
                and edge["review_state"] == "UNREVIEWED"
            ):
                unreviewed_treatment_fixture = True
            # Revision FKs must match the release node revisions.
            src = row_by_id.get(edge["source_id"])
            tgt = row_by_id.get(edge["target_id"])
            if src and edge.get("source_revision_id") != src["revision_id"]:
                errors.append(f"{release_id}: edge {key} source_revision_id mismatch")
            if tgt and edge.get("target_revision_id") != tgt["revision_id"]:
                errors.append(f"{release_id}: edge {key} target_revision_id mismatch")
        if not unreviewed_treatment_fixture:
            errors.append(f"{release_id}: missing UNREVIEWED treatment fixture edge")

        # Manifest.
        man = rel["manifest"]
        if man["release_id"] != release_id or man["instrument_id"] != "IN_CEN_1872_09":
            errors.append(f"{release_id}: manifest identifiers mismatch")
        man_path = r2_root / man["r2_key"]
        if not man_path.exists():
            errors.append(f"{release_id}: manifest R2 object missing")
        else:
            man_bytes = man_path.read_bytes()
            if sha256_hex(man_bytes) != man["manifest_hash"]:
                errors.append(f"{release_id}: manifest_hash mismatch")
            manifest = json.loads(man_bytes.decode("utf-8"))
            if manifest.get("release_id") != release_id:
                errors.append(f"{release_id}: manifest JSON release_id mismatch")
            m_nodes = {n["node_id"]: n for n in manifest.get("nodes", [])}
            if set(m_nodes) != node_ids:
                errors.append(f"{release_id}: manifest node list mismatch")
            for nid, row in row_by_id.items():
                mn = m_nodes.get(nid)
                if not mn:
                    continue
                if mn["r2_key"] != row["r2_key"] or mn["revision_id"] != row["revision_id"]:
                    errors.append(f"{release_id}/{nid}: manifest node entry mismatch")
                rev = revisions.get(row["revision_id"])
                if rev and mn["source_hash"] != rev["source_hash"]:
                    errors.append(f"{release_id}/{nid}: manifest source_hash mismatch")
                if "coverage_notice" not in manifest or "partial coverage" not in manifest["coverage_notice"].lower():
                    errors.append(f"{release_id}: manifest missing partial coverage badge")

        # Release-search rows.
        if len(rel["search_rows"]) != 8:
            errors.append(f"{release_id}: search index must have 8 rows")
        for row in rel["search_rows"]:
            if row["node_id"] not in node_ids:
                errors.append(f"{release_id}: search row for unknown node {row['node_id']}")

    # ---------- Node content checks ----------
    s25_rev1 = revisions.get("REV_S25_1")
    s25_rev2 = revisions.get("REV_S25_2")
    if not s25_rev1 or not s25_rev2:
        errors.append("missing S25 revision pair")
    else:
        if s25_rev1["effective_from"] != s25_rev2["effective_from"] or s25_rev1["effective_to"] != s25_rev2["effective_to"]:
            errors.append("S25 editorial correction must cover the exact same legal interval")
        if s25_rev1["r2_key"] == s25_rev2["r2_key"]:
            errors.append("S25 editorial correction must use a new immutable r2_key")
        if s25_rev1["source_hash"] == s25_rev2["source_hash"]:
            errors.append("S25 editorial correction must change content hash")

    for r2_key, node in loaded_nodes.items():
        node_id = node.get("node_id", "")
        ntype = node.get("node_type", "")
        try:
            assert_canonical_id(ntype, node_id)
        except ValueError as exc:
            errors.append(f"node content: {exc}")
        if ":S1" == node_id[-3:] or ":S1:" in node_id:
            errors.append(f"{node_id}: standalone Section 1 node forbidden")
        check_no_banned_content(node, errors)

        if ntype == "CASE":
            if set(node.get("dropboxes", {}).keys()) != {
                "factsInSummary", "legalIssuesDiscussed", "judgment", "keyLegalTakeaways", "connectedNodes"
            }:
                errors.append(f"{node_id}: case must have the five approved dropboxes")
            if not set(node.get("metadataGrid", {}).keys()) >= {
                "citation", "neutralCitation", "court", "year", "bench", "status"
            }:
                errors.append(f"{node_id}: case metadata grid incomplete")

        if node_id == "IN_CEN_1872_09:S25":
            if len(node.get("clauses", [])) != 3:
                errors.append(f"{node_id}: expected 3 clauses in S25")
            if len(node.get("explanations", [])) != 2:
                errors.append(f"{node_id}: expected 2 explanations in S25")
            labels = [i.get("label") for i in node.get("illustrations", [])]
            if labels != [f"({c})" for c in "abcdefg"]:
                errors.append(f"{node_id}: expected illustrations (a)-(g), got {labels}")
            fixtures = node.get("editorialFixtures", [])
            if not any(f.get("review_state") == "UNREVIEWED" for f in fixtures):
                errors.append(f"{node_id}: missing UNREVIEWED editorial fixture")

        completeness = node.get("completeness")
        if not completeness:
            errors.append(f"{node_id}: missing completeness object")
            continue
        if completeness.get("kind") == "official_pdf_span":
            start, end = completeness["start_anchor"], completeness["end_anchor"]
            try:
                span = clean_inline(extract_span(pages, start, end))
            except ValueError as exc:
                errors.append(f"{node_id}: anchors not found in frozen snapshot: {exc}")
                continue
            expected_span_hash = sha256_hex(normalize_ws(span).encode("utf-8"))
            if completeness.get("span_sha256") != expected_span_hash:
                errors.append(f"{node_id}: frozen span hash mismatch")
            if completeness.get("source_id") != "EV_ICA_1872_OFFICIAL_EN":
                errors.append(f"{node_id}: completeness source_id mismatch")
            content_norm = normalize_ws(node.get("bareAct", ""))
            span_norm = normalize_ws(span)
            for marker in completeness.get("markers", []):
                marker_norm = normalize_ws(marker)
                if marker_norm not in content_norm:
                    errors.append(f"{node_id}: completeness marker missing from content: {marker_norm[:70]!r}")
                if marker_norm not in span_norm:
                    errors.append(f"{node_id}: completeness marker missing from frozen source snapshot: {marker_norm[:70]!r}")
        elif completeness.get("kind") == "historic_archive_text":
            if completeness.get("file_sha256") != case_src["extracted_sha256"]:
                errors.append(f"{node_id}: historic archive text hash mismatch")
            expected_span_hash = sha256_hex(normalize_ws(case_text).encode("utf-8"))
            if completeness.get("span_sha256") != expected_span_hash:
                errors.append(f"{node_id}: historic archive span hash mismatch")
            source_norm = normalize_ws(case_text)
            for marker in completeness.get("markers", []):
                if normalize_ws(marker) not in source_norm:
                    errors.append(f"{node_id}: case marker missing from archive: {marker!r}")

    # ---------- SQL budget / guardrails ----------
    for sql_name in ("REL_PILOT_1.sql", "REL_PILOT_2.sql"):
        path = corpus_dir / "sql" / sql_name
        if not path.exists():
            errors.append(f"missing SQL script {sql_name}")
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"\bBEGIN\b|\bCOMMIT\b", text, re.I):
            errors.append(f"{sql_name}: raw BEGIN/COMMIT is forbidden; use D1 batch")
    for sql_name in ("REL_PILOT_1.sql", "REL_PILOT_2.sql"):
        path = corpus_dir / "sql" / sql_name
        if path.exists():
            maximum = max_values_per_insert(path.read_text(encoding="utf-8"))
            if maximum >= 90:
                errors.append(f"{sql_name}: INSERT tuple has {maximum} values (>=90 bound-param budget)")
            if maximum == 0:
                errors.append(f"{sql_name}: no INSERT statements found")

    return errors


def self_test_idempotency() -> tuple[bool, str]:
    builder = ROOT / "pipelines" / "pilot" / "build_pilot_8.py"
    with tempfile.TemporaryDirectory() as td:
        out1 = Path(td) / "one"
        out2 = Path(td) / "two"
        for out in (out1, out2):
            result = subprocess.run(
                [sys.executable, str(builder), "--out-dir", str(out)],
                capture_output=True, text=True, cwd=ROOT,
            )
            if result.returncode != 0:
                return False, f"builder failed: {result.stderr}"
        report1 = json.loads((out1 / "build_report.json").read_text())
        report2 = json.loads((out2 / "build_report.json").read_text())
        if report1["tree_sha256"] != report2["tree_sha256"]:
            return False, "tree hashes differ between two builder runs"
        if report1["files"] != report2["files"]:
            return False, "file hashes differ between two builder runs"
        return True, f"tree sha256={report1['tree_sha256'][:16]} ({len(report1['files'])} files identical)"


def self_test_negative_illustration_g(base_dir: Path | None = None) -> tuple[bool, str]:
    src_dir = base_dir or BUILD_DIR
    with tempfile.TemporaryDirectory() as td:
        work = Path(td) / "corpus"
        shutil.copytree(src_dir, work)
        corpus_path = work / "corpus.json"
        corpus = json.loads(corpus_path.read_text(encoding="utf-8"))

        release = corpus["releases"]["REL_PILOT_1"]
        s25_row = next(r for r in release["nodes"] if r["node_id"] == "IN_CEN_1872_09:S25")
        r2_key = s25_row["r2_key"]
        node_path = work / "r2" / r2_key
        node = json.loads(node_path.read_text(encoding="utf-8"))

        bare = node["bareAct"]
        idx = bare.find("\n(g) ")
        if idx == -1:
            return False, "could not find illustration (g) in S25 bareAct"
        node["bareAct"] = bare[:idx].rstrip() + "\n"
        node["illustrations"] = [i for i in node["illustrations"] if i["label"] != "(g)"]

        # Recompute the node content hash and re-seal every dependent hash.
        new_bytes = canonical_json_bytes(node)
        new_hash = sha256_hex(new_bytes)
        node_path.write_bytes(new_bytes)
        corpus["r2_files"][r2_key] = {"sha256": new_hash, "bytes": len(new_bytes)}
        revision = next(r for r in corpus["revisions"] if r["revision_id"] == s25_row["revision_id"])
        revision["source_hash"] = new_hash

        man = release["manifest"]
        man_path = work / "r2" / man["r2_key"]
        manifest = json.loads(man_path.read_text(encoding="utf-8"))
        for entry in manifest["nodes"]:
            if entry["node_id"] == "IN_CEN_1872_09:S25":
                entry["source_hash"] = new_hash
        man_bytes = canonical_json_bytes(manifest)
        new_man_hash = sha256_hex(man_bytes)
        man_path.write_bytes(man_bytes)
        corpus["r2_files"][man["r2_key"]] = {"sha256": new_man_hash, "bytes": len(man_bytes)}
        man["manifest_hash"] = new_man_hash

        corpus_path.write_text(json.dumps(corpus, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        errors = validate_corpus(work)
        if not errors:
            return False, "mutated corpus unexpectedly passed validation"
        completeness_errors = [e for e in errors if "completeness marker missing" in e]
        if not completeness_errors:
            return False, f"failed for wrong reason: {errors[:2]}"
        return True, f"rejected with recomputed hashes: {completeness_errors[0][:110]}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus-dir", default=None)
    parser.add_argument("--seed-dir", default=str(ROOT / "build" / "seed"))
    parser.add_argument("--no-self-test", action="store_true")
    args = parser.parse_args()

    from pipelines.seed.validate_seed import (
        self_test_seed_idempotency,
        self_test_seed_negative_drops,
        validate_seed_corpus,
    )

    if args.corpus_dir is not None:
        corpus_dir = Path(args.corpus_dir)
        corpus_file = corpus_dir / "corpus.json"
        is_seed = False
        if corpus_file.exists():
            data = json.loads(corpus_file.read_text(encoding="utf-8"))
            is_seed = data.get("phase") == "5A" or "REL_SEED_STATUTES_1" in data.get("releases", {})
        if is_seed:
            errors = validate_seed_corpus(corpus_dir)
            if errors:
                print(f"SEED VALIDATION FAILED ({len(errors)} errors):")
                for err in errors[:80]:
                    print(f"  - {err}")
                return 1
            print("SEED VALIDATION PASSED")
            if not args.no_self_test:
                ok, msg = self_test_seed_idempotency()
                print(f"SEED IDEMPOTENCY TEST {'PASSED' if ok else 'FAILED'}: {msg}")
                if not ok:
                    return 1
                ok2, msg2 = self_test_seed_negative_drops(corpus_dir)
                print(f"SEED NEGATIVE TEST (drop S2 clause / S19A, recomputed hashes) {'PASSED' if ok2 else 'FAILED'}: {msg2}")
                if not ok2:
                    return 1
            return 0
        errors = validate_corpus(corpus_dir)
        if errors:
            print(f"CORPUS VALIDATION FAILED ({len(errors)} errors):")
            for err in errors:
                print(f"  - {err}")
            return 1
        print("CORPUS VALIDATION PASSED")
        if not args.no_self_test:
            ok, msg = self_test_idempotency()
            print(f"IDEMPOTENCY TEST {'PASSED' if ok else 'FAILED'}: {msg}")
            if not ok:
                return 1
            ok2, msg2 = self_test_negative_illustration_g(corpus_dir)
            print(f"NEGATIVE TEST (strip illustration (g), recomputed hashes) {'PASSED' if ok2 else 'FAILED'}: {msg2}")
            if not ok2:
                return 1
        return 0

    pilot_errors = validate_corpus(Path(BUILD_DIR))
    if pilot_errors:
        print(f"CORPUS VALIDATION FAILED ({len(pilot_errors)} errors):")
        for err in pilot_errors:
            print(f"  - {err}")
        return 1
    print("CORPUS VALIDATION PASSED")

    seed_dir = Path(args.seed_dir)
    seed_errors = validate_seed_corpus(seed_dir)
    if seed_errors:
        print(f"SEED VALIDATION FAILED ({len(seed_errors)} errors):")
        for err in seed_errors[:80]:
            print(f"  - {err}")
        return 1
    print("SEED VALIDATION PASSED (75 provisions, 43 child pages, 127-node release)")

    if not args.no_self_test:
        ok, msg = self_test_idempotency()
        print(f"IDEMPOTENCY TEST {'PASSED' if ok else 'FAILED'}: {msg}")
        if not ok:
            return 1
        ok2, msg2 = self_test_negative_illustration_g(Path(BUILD_DIR))
        print(f"NEGATIVE TEST (strip illustration (g), recomputed hashes) {'PASSED' if ok2 else 'FAILED'}: {msg2}")
        if not ok2:
            return 1
        ok3, msg3 = self_test_seed_idempotency()
        print(f"SEED IDEMPOTENCY TEST {'PASSED' if ok3 else 'FAILED'}: {msg3}")
        if not ok3:
            return 1
        ok4, msg4 = self_test_seed_negative_drops(seed_dir)
        print(f"SEED NEGATIVE TEST (drop S2 clause / S19A, recomputed hashes) {'PASSED' if ok4 else 'FAILED'}: {msg4}")
        if not ok4:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
