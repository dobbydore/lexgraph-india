#!/usr/bin/env python3
"""Targeted, unsigned AWS judgment acquisition; keep bytes and checkpoints private.

The metadata index supplies document identifiers, not downloadable object keys.
Build the English PDF catalog from live S3 listings before acquiring new cases.
The Phase 5B baseline ledger is read-only; new runs checkpoint a separate ledger.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
S3_BASE = "https://indian-supreme-court-judgments.s3.amazonaws.com"
DATASET_PAGE = "https://registry.opendata.aws/indian-supreme-court-judgments/"
DATASET_GITHUB = "https://github.com/vanga/indian-supreme-court-judgments"
LICENCE_URL = "https://creativecommons.org/licenses/by/4.0/"
ATTRIBUTION = "Indian Supreme Court Judgments, managed by Dattam Labs"
DEFAULT_EVIDENCE = Path.home() / ".lexgraph-evidence/phase5b"
DEFAULT_MATCHES = ROOT / "pipelines/cases/sources/aws_sc_matches.json"
DEFAULT_MANIFEST = ROOT / "pipelines/seed/manifests/ica_50_cases.json"
NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
MAX_PDF_BYTES = 48 * 1024 * 1024
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
CASE_ID = re.compile(r"CASE_[0-9A-Z_]+")
TRANSIENT = {408, 429, 500, 502, 503, 504}


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_bytes(url: str, *, max_bytes: int, timeout: float = 25, retries: int = 3, etag: str | None = None) -> tuple[str, bytes]:
    if not url.startswith(f"{S3_BASE}/"):
        raise ValueError("request outside the permitted bucket")
    opener = urllib.request.build_opener(NoRedirect())
    for attempt in range(retries):
        try:
            headers = {"User-Agent": "lexgraph-india/phase5b-targeted"}
            if etag:
                headers["If-Match"] = etag
            request = urllib.request.Request(url, headers=headers)
            with opener.open(request, timeout=timeout) as response:
                if response.status != 200:
                    raise RuntimeError(f"unexpected HTTP {response.status}")
                deadline = time.monotonic() + timeout
                chunks = bytearray()
                while True:
                    chunk = response.read1(min(65536, max_bytes + 1 - len(chunks)))
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > max_bytes:
                        raise ValueError("response exceeds byte limit")
                    if time.monotonic() > deadline:
                        raise TimeoutError("response exceeds time budget")
                return response.headers.get_content_type(), bytes(chunks)
        except urllib.error.HTTPError as exc:
            if exc.code not in TRANSIENT or attempt + 1 == retries:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt + 1 == retries:
                raise
        time.sleep(2**attempt)
    raise AssertionError("positive retry count required")


def object_url(key: str) -> str:
    if not key or any(part in ("", ".", "..") for part in key.split("/")):
        raise ValueError("invalid S3 object locator")
    return f"{S3_BASE}/{urllib.parse.quote(key, safe='/=')}"


def s3_list(prefix: str, delimiter: str = "/") -> dict:
    params = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
    if delimiter:
        params["delimiter"] = delimiter
    prefixes, contents, seen_tokens = set(), [], set()
    for _ in range(25):
        _, body = fetch_bytes(f"{S3_BASE}/?{urllib.parse.urlencode(params)}", max_bytes=2 * 1024 * 1024)
        root = ET.fromstring(body)
        if root.tag != f"{{{NS['s3']}}}ListBucketResult":
            raise ValueError("response is not an S3 ListBucketResult")
        prefixes.update(el.text for el in root.findall("s3:CommonPrefixes/s3:Prefix", NS) if el.text)
        for entry in root.findall("s3:Contents", NS):
            key = entry.findtext("s3:Key", namespaces=NS)
            if not key or not key.startswith(prefix):
                raise ValueError("S3 listed an invalid key")
            contents.append({"key": key, "size": int(entry.findtext("s3:Size", namespaces=NS) or 0),
                             "etag": entry.findtext("s3:ETag", namespaces=NS)})
        if root.findtext("s3:IsTruncated", namespaces=NS) != "true":
            return {"prefixes": sorted(prefixes), "contents": contents}
        token = root.findtext("s3:NextContinuationToken", namespaces=NS)
        if not token or token in seen_tokens:
            raise ValueError("S3 listing has missing or repeated continuation token")
        seen_tokens.add(token)
        params["continuation-token"] = token
    raise ValueError("S3 listing exceeds page budget")


def discover_layout() -> dict:
    root = s3_list("")["prefixes"]
    parts = {top: s3_list(top)["prefixes"] for top in root if top in ("data/", "metadata/")}

    def annual(parent: str, branch: str) -> list[str]:
        if branch not in parts.get(parent, []):
            return []
        return [p for p in s3_list(branch)["prefixes"] if re.fullmatch(re.escape(branch) + r"year=\d{4}/", p)]

    pdf = annual("data/", "data/pdf/")
    metadata = annual("metadata/", "metadata/tar/")
    if not pdf or not metadata:
        raise ValueError("the S3 layout has changed: review annual PDF and metadata prefixes")
    return {
        "scanned_at_utc": utc_now(), "bucket": "indian-supreme-court-judgments", "base_url": S3_BASE,
        "top_level_prefixes": root, "pdf_partition_prefixes": pdf, "metadata_tar_partition_prefixes": metadata,
        "pdf_year_partitions": [int(p[-5:-1]) for p in pdf],
        "metadata_tar_year_partitions": [int(p[-5:-1]) for p in metadata],
        "attribution": ATTRIBUTION, "licence": "CC BY 4.0", "licence_url": LICENCE_URL,
        "dataset_page": DATASET_PAGE, "dataset_source": DATASET_GITHUB,
    }


def discover_catalog(layout: dict, max_workers: int = 4) -> dict:
    """Catalog all listed English PDF locators across published annual prefixes, no PDF GETs."""
    def partition(prefix: str) -> list[dict]:
        # The language subpath is defined by the dataset; the annual prefix came from S3.
        return [item for item in s3_list(f"{prefix}english/", "")["contents"] if item["key"].endswith(".pdf")]

    prefixes = layout["pdf_partition_prefixes"]
    if not 0 < len(prefixes) <= 150:
        raise ValueError("unexpected number of annual prefixes")
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        tables = list(pool.map(partition, prefixes))
    # Empty annual partitions are reported, not silently imputed.
    return {"scanned_at_utc": utc_now(), "partition_object_counts": dict(zip(prefixes, map(len, tables))),
            "objects": [item for part in tables for item in part]}


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def save_json(path: Path, obj) -> None:
    write_atomic(path, (json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode())


def object_stem(key: str) -> str:
    return re.sub(r"(?:_EN)?\.pdf$", "", key.rsplit("/", 1)[-1])


class CandidateIndex:
    """Join metadata identities to observed locators, preserving all locations."""
    def __init__(self, rows: list[dict], catalog: list[dict] | None):
        self.has_catalog = catalog is not None
        self.by_id = defaultdict(list)
        self.neutral_keys = defaultdict(set)
        self.by_stem = defaultdict(dict)
        for row in rows:
            if row.get("key"):
                self.by_id[row["key"]].append(row)
                neutral = re.sub(r"\W", "", row.get("nc_display") or "").upper()
                if neutral:
                    self.neutral_keys[neutral].add(row["key"])
        for item in catalog or []:
            key = item["key"]
            if not re.fullmatch(r"data/pdf/year=\d{4}/english/[^/]+\.pdf", key):
                raise ValueError("unexpected locator in English PDF catalog")
            old = self.by_stem[object_stem(key)].setdefault(key, item)
            if old != item:
                raise ValueError("conflicting size or attributes for one listed object key")

    def candidates(self, match: dict) -> tuple[list[dict], dict, list[str]]:
        chosen = match.get("best_index") or {}
        key = chosen.get("key")
        rows = self.by_id.get(key, [])
        if not rows:
            raise ValueError("matched metadata identity is missing from the index")
        # Different locations/harvest times do not make a new decision.
        metadata = {json.dumps({k: v for k, v in row.items() if k not in {"path", "object_key", "partition", "scraped_at"}}, sort_keys=True) for row in rows}
        if len(metadata) != 1:
            raise ValueError("conflicting metadata for the selected index identity")
        canonical = rows[0]
        if any(chosen.get(field) != canonical.get(field) for field in ("title", "decision_date", "nc_display", "sc_citation")):
            raise ValueError("match metadata is stale or conflicts with the selected index identity")
        neutral = re.sub(r"\W", "", canonical.get("nc_display") or "").upper()
        if neutral and self.neutral_keys[neutral] != {key}:
            raise ValueError("neutral citation maps to different metadata identities")
        locators = {}
        for row in rows:
            for field in ("path", "object_key"):
                value = row.get(field)
                if not value:
                    continue
                if re.fullmatch(r"data/pdf/year=\d{4}/english/[^/]+\.pdf", value):
                    locators.update((k, v) for k, v in self.by_stem[object_stem(value)].items() if k == value)
                elif "/" not in value:
                    locators.update(self.by_stem[object_stem(value)])
        return [locators[k] for k in sorted(locators)], canonical, sorted({r["partition"] for r in rows if r.get("partition")})


def extract_pdf_text(path: Path) -> tuple[list[dict], str, str]:
    import pymupdf

    pages = []
    with pymupdf.open(path) as doc:
        if not doc.is_pdf or doc.is_repaired or doc.needs_pass or len(doc) == 0:
            raise ValueError("malformed, encrypted or zero-page PDF")
        for i, page in enumerate(doc, 1):
            text = page.get_text("text")
            spans = [f"p{i}:block{j}" for j, _ in enumerate(re.findall(r"\S(?:.*?)(?=\n[ \t]*\n|\Z)", text.strip(), re.S), 1)]
            pages.append({"page": i, "text": text, "layout_paragraph_anchors": spans})
    full = joined_text(pages)
    if len(full) < 150 or re.match(r"(?i)\s*(404\s+not found|403\s+forbidden|access denied|request blocked)\b", full):
        raise ValueError("PDF has no substantive extractable text; image-only or error page")
    return pages, full, f"pymupdf-{pymupdf.VersionBind}"


def joined_text(pages: list[dict]) -> str:
    return "\n\f\n".join(item["text"] for item in pages).strip()


def evidence_paths(root: Path, cid: str, sha: str) -> tuple[Path, Path]:
    if not CASE_ID.fullmatch(cid) or not HEX_DIGEST.fullmatch(sha):
        raise ValueError("invalid case ID or digest")
    return root / "cases/raw" / f"{cid}__{sha}.pdf", root / "cases/text" / f"{cid}__{sha}.json"


def validate_frozen_evidence(root: Path, record: dict) -> tuple[Path, list[dict]]:
    """Fail closed on stale or corrupted proof; never follow ledger-provided local paths."""
    cid, sha = record["case_id"], record["document_sha256"]
    raw, text = evidence_paths(root, cid, sha)
    if raw.is_symlink() or text.is_symlink() or sha256_file(raw) != sha:
        raise ValueError("frozen PDF digest mismatch or symlink")
    with raw.open("rb") as file:
        if not file.read(5).startswith(b"%PDF-"):
            raise ValueError("cached bytes are not a PDF")
    payload = load_json(text)
    pages = payload["pages"]
    if (payload.get("case_id") != cid or payload.get("document_sha256") != sha
            or payload.get("extraction_version") != record.get("extraction_version")
            or not pages or len(pages) != record["page_count"]
            or [p["page"] for p in pages] != list(range(1, len(pages) + 1))):
        raise ValueError("cached extraction metadata mismatch")
    full = joined_text(pages)
    if len(full) < 150 or sha256_bytes(full.encode()) != payload.get("text_sha256") or payload["text_sha256"] != record.get("text_sha256"):
        raise ValueError("cached extraction digest mismatch")
    return raw, pages


class ObjectCache:
    """Share per-locator lookups between workers; persist bytes by content digest."""
    def __init__(self, root: Path):
        self.root = root / "cases/aws_objects"
        self.locks = defaultdict(threading.Lock)
        self.guard = threading.Lock()

    def get(self, item: dict) -> tuple[Path, str, str]:
        key = item["key"]
        if not 0 < item["size"] <= MAX_PDF_BYTES:
            raise ValueError("listed object size exceeds PDF budget")
        with self.guard:
            lock = self.locks[key]
        with lock:
            checkpoint = self.root / "keys" / f"{sha256_bytes(key.encode())}.json"
            if checkpoint.exists():
                meta = load_json(checkpoint)
                sha = meta["sha256"]
                if not HEX_DIGEST.fullmatch(sha):
                    raise ValueError("invalid object cache digest")
                path = self.root / "sha256" / f"{sha}.pdf"
                if (meta["key"] != key or meta.get("etag") != item.get("etag") or item["size"] != path.stat().st_size
                        or sha256_file(path) != sha or path.is_symlink()):
                    raise ValueError("cached object locator, size or digest changed")
                return path, sha, meta["retrieved_at_utc"]
            ctype, data = fetch_bytes(object_url(key), max_bytes=item["size"], etag=item.get("etag"))
            if ctype != "application/pdf" or not data.startswith(b"%PDF-") or item["size"] != len(data):
                raise ValueError("invalid PDF response type, magic or size")
            sha = sha256_bytes(data)
            path = self.root / "sha256" / f"{sha}.pdf"
            if not path.exists():
                write_atomic(path, data)
            if path.is_symlink() or sha256_file(path) != sha:
                raise ValueError("corrupt cache blob")
            stamp = utc_now()
            save_json(checkpoint, {"key": key, "sha256": sha, "retrieved_at_utc": stamp, "etag": item.get("etag")})
            return path, sha, stamp


def failure(case: dict, match: dict, code: str | None, *, status: str = "UNAVAILABLE", **details) -> dict:
    return {"case_id": case["id"], "manifest_title": case.get("title"), "manifest_citation": case.get("citation"),
            "match_status": match.get("match_status", "UNMAPPED"), "status": status, "failure_class": code,
            "review_state": "UNREVIEWED", **details}


def acquire_case(case: dict, match: dict, index: CandidateIndex, evidence: Path, cache: ObjectCache, previous: dict | None = None) -> dict:
    if match.get("match_status") != "MATCHED":
        return failure(case, match, f"ACQUISITION_NOT_IN_AWS_{match.get('match_status', 'UNMAPPED')}")
    try:
        candidates, metadata, partitions = index.candidates(match)
    except ValueError as exc:
        return failure(case, match, "IDENTITY_CONFLICT", status="QUARANTINED", failure_detail=str(exc))
    keys = [item["key"] for item in candidates]
    try:
        frozen = None
        if previous and previous.get("status") == "ACQUIRED":
            old_key = previous["original_object_key"]
            old_locator = object_url(old_key)
            if (previous.get("source_authority") != "AWS_OPEN_DATA" or previous.get("source_metadata", {}).get("index_key") != metadata["key"]
                    or previous.get("manifest_title") != case.get("title") or previous.get("manifest_citation") != case.get("citation")
                    or old_locator not in previous.get("resolved_urls", [])
                    or not any(p.get("available") and p.get("object_key") == old_key for p in previous.get("requested_urls", []))
                    or (index.has_catalog and old_key not in keys)):
                raise ValueError("frozen evidence no longer agrees with the current source identity; reconcile without overwriting")
            path, _ = validate_frozen_evidence(evidence, previous)
            frozen = (path, previous["document_sha256"], previous["retrieved_at_utc"])
            if not keys:
                # An offline baseline resume validates existing bytes, but cannot discover alternate objects.
                return {**previous, "resume_status": "FROZEN_DIGESTS_VERIFIED_CATALOG_NOT_SUPPLIED", "review_state": "UNREVIEWED"}
        if not keys:
            return failure(case, match, "NO_LISTED_OBJECT", next_action="Refresh the S3 catalog or obtain an official PDF locator.")
        if len(keys) > 4:
            return failure(case, match, "TOO_MANY_VERSIONS", status="QUARANTINED", candidate_object_keys=keys)
        by_key = {}
        for item in candidates:
            key = item["key"]
            if frozen and key == previous["original_object_key"]:
                etag = (item.get("etag") or "").strip('"')
                previous_etag = next((p.get("etag") for p in previous["requested_urls"] if p.get("object_key") == key), None)
                if frozen[0].stat().st_size != item["size"] or (etag and previous_etag and etag != previous_etag):
                    raise ValueError("listed object differs from frozen bytes; reconcile before reuse")
                by_key[key] = frozen
            else:
                by_key[key] = cache.get(item)
        digests = {key: obj[1] for key, obj in by_key.items()}
        if len(set(digests.values())) != 1:
            return failure(case, match, "CONFLICTING_DOCUMENT_VERSIONS", status="QUARANTINED", candidate_document_sha256=digests)
        if frozen:
            return {**previous, "partitions": partitions, "candidate_document_sha256": digests,
                    "resume_status": "FROZEN_DIGESTS_VERIFIED", "review_state": "UNREVIEWED"}
        key = keys[0]
        cached, sha, stamp = by_key[key]
        pages, full, extractor = extract_pdf_text(cached)
        raw_path, text_path = evidence_paths(evidence, case["id"], sha)
        text_sha = sha256_bytes(full.encode())
        if raw_path.exists():
            if raw_path.is_symlink() or sha256_file(raw_path) != sha:
                raise ValueError("existing case PDF digest differs; not overwriting")
        else:
            write_atomic(raw_path, cached.read_bytes())
        save_json(text_path, {"case_id": case["id"], "document_sha256": sha, "text_sha256": text_sha,
                              "pages": pages, "extraction_version": extractor, "extracted_at_utc": utc_now()})
        return {
            **failure(case, match, None, status="ACQUIRED"), "source_authority": "AWS_OPEN_DATA",
            "identity_state": "MATCH_RECORD_REQUIRES_DOCUMENT_CHECK", "retrieved_at_utc": stamp,
            "requested_urls": [{"url": object_url(item["key"]), "object_key": item["key"], "available": True,
                                "etag": (item.get("etag") or "").strip('"') or None} for item in candidates],
            "resolved_urls": [object_url(key)], "original_object_key": key, "candidate_document_sha256": digests,
            "partitions": partitions, "document_sha256": sha, "text_sha256": text_sha, "page_count": len(pages),
            "image_only_pages": [p["page"] for p in pages if not p["text"].strip()],
            "extraction_version": extractor, "raw_pdf_path": str(raw_path), "extracted_text_path": str(text_path),
            "dataset_attribution": ATTRIBUTION, "dataset_licence": "CC BY 4.0", "dataset_licence_url": LICENCE_URL,
            "dataset_url": DATASET_PAGE, "source_metadata": {"index_key": metadata["key"], "index_title": metadata["title"],
            "decision_date": metadata.get("decision_date"), "decision_year": metadata.get("decision_year"),
            "sc_citation": metadata.get("sc_citation"), "neutral_citation": metadata.get("nc_display")},
        }
    except (OSError, ValueError, RuntimeError, ImportError, KeyError) as exc:
        return failure(case, match, "RESUME_OR_VALIDATION_FAILED", status="QUARANTINED",
                       failure_detail=str(exc), candidate_object_keys=keys)


def unique_rows(records: list[dict], field: str) -> dict:
    result = {}
    for row in records:
        if not CASE_ID.fullmatch(row[field]) or row[field] in result:
            raise ValueError(f"invalid or repeated case ID: {row[field]}")
        result[row[field]] = row
    return result


def quarantine_duplicates(records: dict) -> list[dict]:
    """Do not let two case slots claim one key, document digest or source identity."""
    by_claim = defaultdict(set)
    for cid, record in records.items():
        if record.get("status") != "ACQUIRED" and record.get("failure_class") != "CROSS_CASE_DUPLICATE":
            continue
        for key in {record.get("original_object_key"), *record.get("candidate_document_sha256", {})}:
            if key:
                by_claim["object", key].add(cid)
        for field in ("document_sha256", "text_sha256"):
            if record.get(field):
                by_claim[field, record[field]].add(cid)
        index_key = record.get("source_metadata", {}).get("index_key")
        if index_key:
            by_claim["index_key", index_key].add(cid)
    conflict = defaultdict(set)
    for ids in by_claim.values():
        if len(ids) > 1:
            for cid in ids:
                conflict[cid].update(ids - {cid})
    return [{**record, "status": "QUARANTINED", "failure_class": "CROSS_CASE_DUPLICATE", "conflict_case_ids": sorted(conflict[cid])}
            if cid in conflict else record for cid, record in sorted(records.items())]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--index-cache", type=Path)
    parser.add_argument("--object-catalog", type=Path)
    parser.add_argument("--matches", type=Path, default=DEFAULT_MATCHES)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--discover-only", action="store_true")
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--max-workers", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--refresh-object-catalog", action="store_true")
    args = parser.parse_args(argv)
    evidence = args.evidence_dir.resolve()
    if evidence.is_relative_to(ROOT):
        parser.error("private evidence must be outside the repository")
    baseline = evidence / "acquisition_ledger.json"
    ledger_path = (args.ledger or evidence / "aws_acquisition_checkpoint.v2.json").resolve()
    catalog_path = (args.object_catalog or evidence / "aws_object_catalog.v2.json").resolve()
    layout_path = (evidence / "aws_layout_discovery.v2.json").resolve()
    baseline_paths = [baseline.resolve(), (DEFAULT_EVIDENCE / baseline.name).resolve()]
    if any(p in baseline_paths or p.is_relative_to(ROOT) or p.name == baseline.name for p in (ledger_path, catalog_path, layout_path)):
        parser.error("private output cannot replace a baseline ledger or land inside the repository")
    if len({ledger_path, catalog_path, layout_path}) != 3:
        parser.error("private output paths must be distinct")
    if args.discover_only or args.refresh_object_catalog:
        layout = discover_layout()
        save_json(layout_path, layout)
        if args.refresh_object_catalog:
            save_json(catalog_path, discover_catalog(layout, args.max_workers))
        if args.discover_only:
            return 0
    rows = load_json(args.index_cache or evidence / "aws_sc_index.json")["rows"]
    catalog = load_json(catalog_path)["objects"] if catalog_path.exists() else None
    index = CandidateIndex(rows, catalog)
    matches = unique_rows(load_json(args.matches)["cases"], "case_id")
    cases = unique_rows(load_json(args.manifest)["cases"], "id")
    selected = set(args.case_id) or set(cases)
    if selected - cases.keys():
        parser.error("unknown --case-id")
    cache = ObjectCache(evidence)
    # Lock the same byte on every invocation, including targeted runs.
    if __package__ in (None, ""):
        import sys
        sys.path.insert(0, str(ROOT))
    from pipelines.host_io import exclusive

    evidence.mkdir(parents=True, exist_ok=True)
    with (evidence / "aws_acquisition.v2.lock").open("a+b") as lock, exclusive(lock.fileno(), wait=False):
        existing = unique_rows(load_json(ledger_path)["cases"], "case_id") if ledger_path.exists() else {}
        legacy = unique_rows(load_json(baseline)["cases"], "case_id") if baseline.exists() else {}
        # Keep all baseline acquisitions in scope for duplicate detection on targeted runs.
        records = {**{k: v for k, v in legacy.items() if v.get("status") == "ACQUIRED"}, **existing}

        def checkpoint():
            checked = quarantine_duplicates(records)
            counts = {status: sum(r["status"] == status for r in checked) for status in sorted({r["status"] for r in checked})}
            save_json(ledger_path, {"ledger_version": "2.0", "generated_utc": utc_now(), "counts": counts, "cases": checked})
            return {r["case_id"]: r for r in checked}

        def resume_row(cid):
            row = records.get(cid)
            if row and row.get("status") == "ACQUIRED":
                return row
            if row and row.get("document_sha256"):
                # Revalidate previously downloaded evidence even if it was quarantined by a duplicate check.
                return {**row, "status": "ACQUIRED"}
            return legacy.get(cid)

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
            tasks = {pool.submit(acquire_case, cases[cid], matches.get(cid, {}), index, evidence, cache,
                                 resume_row(cid)): cid for cid in sorted(selected)}
            for future in concurrent.futures.as_completed(tasks):
                records[tasks[future]] = future.result()
                result = checkpoint()
        for cid in sorted(selected):
            print(f"{cid} {result[cid]['status']} {result[cid].get('failure_class') or ''}".rstrip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
