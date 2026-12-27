#!/usr/bin/env python3
"""Verify private Phase 5B evidence and print a sanitized, source-only inventory."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

if __package__:
    from .fetch_aws_sc import DEFAULT_EVIDENCE, DEFAULT_MANIFEST, HEX_DIGEST, ROOT, joined_text, load_json, sha256_bytes, sha256_file, unique_rows, validate_frozen_evidence
    from .freeze_archive_scans import canonical
else:
    from fetch_aws_sc import DEFAULT_EVIDENCE, DEFAULT_MANIFEST, HEX_DIGEST, ROOT, joined_text, load_json, sha256_bytes, sha256_file, unique_rows, validate_frozen_evidence
    from freeze_archive_scans import canonical


def require(condition, message: str) -> None:
    if not condition:
        raise ValueError(message)


def verified_archive(evidence: Path, row: dict) -> dict:
    cid, sha = row["case_id"], row["document_bundle_sha256"]
    require(bool(HEX_DIGEST.fullmatch(sha)), f"invalid scan digest: {cid}")
    root = evidence / "cases/historical" / cid / sha
    proof = load_json(root / "extraction.json")
    image_list = []
    for original in proof["originals"]:
        leaf, page = original["leaf"], original["report_page"]
        require(type(leaf) is int and type(page) is int, f"invalid leaf or page: {cid}")
        file_sha = sha256_file(root / f"leaf-{leaf}.jpg")
        require(original["sha256"] == file_sha, f"changed image: {cid} / {leaf}")
        image_list.append({"leaf": leaf, "report_page": page, "sha256": file_sha})
    require(len(image_list) == row["page_count"] and len(proof["pages"]) == len(image_list), f"invalid page count: {cid}")
    require(sha256_bytes(canonical(image_list)) == sha, f"invalid image bundle digest: {cid}")
    require(sha256_bytes(canonical(proof["pages"])) == row["text_sha256"], f"invalid archive OCR digest: {cid}")
    require(all(proof[k] == v for k, v in row.items()), f"invalid archive ledger metadata: {cid}")
    return {k: row[k] for k in ("case_id", "court", "archive_authority", "scan_provenance", "source_url", "source_report",
                                "reported_pages", "leaf_range", "page_count", "rights_basis", "document_bundle_sha256",
                                "text_sha256", "extraction_version", "status", "source_notes")}


def snapshot(evidence: Path, attempts: Path) -> dict:
    baseline = evidence / "acquisition_ledger.json"
    attempt_data = load_json(attempts)
    expected_baseline_sha = attempt_data["baseline_ledger_sha256"]
    require(sha256_file(baseline) == expected_baseline_sha, "baseline ledger has changed")
    cases = unique_rows(load_json(DEFAULT_MANIFEST)["cases"], "id")
    original = unique_rows(load_json(baseline)["cases"], "case_id")
    resumed = unique_rows(load_json(evidence / "aws_acquisition_checkpoint.v2.json")["cases"], "case_id")
    historical = unique_rows(load_json(evidence / "historical_scan_ledger.v2.json")["cases"], "case_id")
    pending = unique_rows(attempt_data["cases"], "case_id")
    meta = load_json(evidence / "aws_sc_index.json")
    counts_by_partition = Counter(r["partition"] for r in meta["rows"])
    catalog = load_json(evidence / "aws_object_catalog.v2.json")
    listed = {r["key"] for r in catalog["objects"]}
    require(len(listed) == len(catalog["objects"]), "duplicate object locator in catalog")
    require(set(original) == set(cases) == set(resumed), "case inventory does not equal baseline manifest")
    auditable = {}
    for cid, record in original.items():
        if record["status"] != "ACQUIRED":
            continue
        _, pages = validate_frozen_evidence(evidence, record)
        checked = resumed[cid]
        key, sha = record["original_object_key"], record["document_sha256"]
        versions = checked["candidate_document_sha256"]
        require(checked["status"] == "ACQUIRED" and versions.get(key) == sha and all(s == sha for s in versions.values())
                and set(versions) <= listed and record["text_sha256"] == checked["text_sha256"], f"unreconciled source versions: {cid}")
        if len(versions) > 1:
            for version in versions:
                if version == key:
                    continue
                checkpoint = load_json(evidence / "cases/aws_objects/keys" / f"{sha256_bytes(version.encode())}.json")
                require(checkpoint["sha256"] == sha and checkpoint["key"] == version
                        and sha256_file(evidence / "cases/aws_objects/sha256" / f"{sha}.pdf") == sha,
                        f"unverified alternate location: {cid}")
        auditable[cid] = {k: record[k] for k in ("case_id", "source_authority", "original_object_key", "partitions",
                                                  "page_count", "document_sha256", "text_sha256", "retrieved_at_utc", "extraction_version")}
        auditable[cid].update(status="ACQUIRED_BASELINE_RECONCILED", source_url=record["resolved_urls"][0],
                              candidate_document_sha256=versions, image_only_pages=[p["page"] for p in pages if not p["text"].strip()],
                              index_metadata=record["source_metadata"], source_notes="SCR facsimile; extracted pages are not a clean judgment-body transcription.")
    for cid, row in historical.items():
        require(cid not in auditable, f"duplicate historic case: {cid}")
        auditable[cid] = verified_archive(evidence, row)
    for cid, row in pending.items():
        require(cid not in auditable, f"pending row also marked acquired: {cid}")
        if row.get("candidate_document_sha256"):
            sha = row["candidate_document_sha256"]
            require(bool(HEX_DIGEST.fullmatch(sha)), f"invalid quarantined digest: {cid}")
            path = evidence / "cases/quarantine" / cid / sha
            candidate = load_json(path / "candidate.json")
            require(candidate["case_id"] == cid and sha256_file(path / "source.pdf") == sha
                    and sha256_bytes(joined_text(candidate["pages"]).encode()) == candidate["text_sha256"],
                    f"changed quarantined candidate: {cid}")
        auditable[cid] = row
    mohori = "CASE_1903_PC_MOHORI_BIBEE"
    require(mohori not in auditable, "cannot replace the frozen Mohori evidence")
    mohori_file = ROOT / "pipelines/pilot/sources/mohori_manupatra.pdf"
    mohori_evidence = load_json(ROOT / "pipelines/seed/sources/mohori_evidence.json")
    doc_sha = sha256_file(mohori_file)
    require(mohori_evidence[0]["document_hash"] == doc_sha, "Mohori PDF no longer matches frozen source evidence")
    auditable[mohori] = {"case_id": mohori, "status": "PREEXISTING_PHASE5A_SOURCE", "document_sha256": doc_sha,
                        "source_authority": "HISTORIC_ARCHIVE"}
    require(set(auditable) == set(cases), "missing or extra case in reconciled source inventory")
    for cid, row in auditable.items():
        row.update(court=cases[cid]["court"], manifest_title=cases[cid]["title"], manifest_citation=cases[cid]["citation"],
                   review_state="PREEXISTING_PHASE5A_REVIEW" if cid == mohori else "UNREVIEWED")
    return {"as_of_utc": attempt_data["as_of_utc"], "baseline_ledger_sha256": expected_baseline_sha,
            "counts": dict(Counter(r["status"] for r in auditable.values())), "new_human_verifications": 0,
            "metadata_snapshot": {"scanned_at_utc": meta["scan_utc"], "sha256": sha256_file(evidence / "aws_sc_index.json"),
                                  "row_count": len(meta["rows"]), "unique_nonempty_keys": len({r["key"] for r in meta["rows"] if r["key"]}),
                                  "partition_row_counts": dict(sorted(counts_by_partition.items()))},
            "english_pdf_listing": {"scanned_at_utc": catalog["scanned_at_utc"], "observed_object_count": len(listed),
                                    "partition_object_counts": catalog["partition_object_counts"]},
            "source_metadata_notes": attempt_data["source_metadata_notes"],
            "cases": [row for _, row in sorted(auditable.items())]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--attempts", type=Path, default=ROOT / "pipelines/cases/sources/phase5b_attempts.json")
    args = parser.parse_args(argv)
    print(json.dumps(snapshot(args.evidence_dir, args.attempts), sort_keys=True, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
