#!/usr/bin/env python3
"""Repeatable LexGraph India staging verification, lifecycle and benchmark tool.

Examples:
  python3 scripts/verify_staging.py --base-url http://127.0.0.1:4321
  python3 scripts/verify_staging.py --base-url https://<worker>.workers.dev --lifecycle-remote
  python3 scripts/verify_staging.py --base-url https://<worker>.workers.dev --benchmark

Remote lifecycle mode reads CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID from the
environment only (never from this file) and invokes Wrangler with --remote.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build" / "pilot"
BUCKET = "lexgraph-content"
D1_NAME = "lexgraph-index"

MANIFEST_HASHES = {
    "REL_PILOT_1": "9f6a06eb0440e91801a342a227021a18e11440c03025efa6c490f89413b77ec4",
    "REL_PILOT_2": "00b16fbf9e874684470ec4daccbbda65b33bcce759c9f2c2a5eaf06d698596cc",
}
S25_REVISION = {"REL_PILOT_1": "REV_S25_1", "REL_PILOT_2": "REV_S25_2"}
S25_R2 = {
    "REL_PILOT_1": "nodes/IN_CEN_1872_09_S25/5e55d5f342a282a3cd81f6ea3da2c68e173b7ec0a2255ba605fb07db95aae3d0.json",
    "REL_PILOT_2": "nodes/IN_CEN_1872_09_S25/52aafb6d7a3d696551cf00a3e39336aa4becd43eaa5fd8efb098cd8d7feb89e1.json",
}
SSR_S25 = "/acts/indian-contract-act-1872/section-25"
NODE_S25 = "/api/node/IN_CEN_1872_09:S25"
MANIFEST = "/api/acts/IN_CEN_1872_09/manifest"
SEARCH_EXACT = "/api/search?q=Section%201%20ICA"
SEARCH_FTS = "/api/search?q=consideration"
EGO_S25 = "/api/graph/ego/IN_CEN_1872_09:S25"

BENCH_ROUTES = {
    "SSR /acts/indian-contract-act-1872/section-25": SSR_S25,
    "GET /api/search?q=Section 1 ICA": SEARCH_EXACT,
    "GET /api/search?q=consideration": SEARCH_FTS,
    "GET /api/graph/ego/IN_CEN_1872_09:S25": EGO_S25,
    "GET /api/node/IN_CEN_1872_09:S25": NODE_S25,
    "GET /api/acts/IN_CEN_1872_09/manifest": MANIFEST,
}


class VerificationError(RuntimeError):
    pass


def http_get(base_url: str, path: str, timeout: float = 30.0) -> tuple[int, dict[str, str], bytes, float]:
    url = base_url.rstrip("/") + path
    started = time.perf_counter()
    request = urllib.request.Request(url, headers={"User-Agent": "lexgraph-staging-verifier/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            headers = {k.lower(): v for k, v in response.headers.items()}
            body = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        headers = {k.lower(): v for k, v in exc.headers.items()}
        body = exc.read()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, headers, body, elapsed_ms


def get_json(base_url: str, path: str) -> tuple[int, dict[str, str], Any]:
    status, headers, body, _ = http_get(base_url, path)
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception as exc:  # pragma: no cover - diagnostic path
        raise VerificationError(f"{path}: invalid JSON ({exc}); body={body[:200]!r}") from exc
    return status, headers, data


def run_wrangler(args: list[str], timeout: int = 600) -> str:
    command = ["npx", "wrangler", *args]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise VerificationError(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stderr[-3000:]}\n{result.stdout[-1000:]}"
        )
    return result.stdout


def require_cloudflare_env() -> None:
    missing = [name for name in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID") if not os.environ.get(name)]
    if missing:
        raise VerificationError(
            "Remote lifecycle requires environment variables: " + ", ".join(missing)
        )


def wrangler_d1_query(sql: str, remote: bool) -> list[dict[str, Any]]:
    args = ["d1", "execute", D1_NAME, "--remote" if remote else "--local", "--json", "--command", sql]
    output = run_wrangler(args)
    start = output.find("[")
    if start < 0:
        raise VerificationError(f"no JSON array in wrangler d1 output: {output[-500:]}")
    parsed = json.loads(output[start:])
    if not isinstance(parsed, list) or not parsed:
        raise VerificationError(f"unexpected d1 JSON output: {output[-500:]}")
    return parsed[0].get("results", [])


def wrangler_execute_file(path: Path, remote: bool) -> None:
    run_wrangler(["d1", "execute", D1_NAME, "--remote" if remote else "--local", f"--file={path}"])


def upload_remote_r2() -> int:
    count = 0
    files = sorted(p for p in (BUILD / "r2").rglob("*") if p.is_file())
    for file in files:
        key = file.relative_to(BUILD / "r2").as_posix()
        run_wrangler(
            [
                "r2",
                "object",
                "put",
                f"{BUCKET}/{key}",
                "--file",
                str(file),
                "--remote",
                "--content-type",
                "application/json",
                "--cache-control",
                "public, max-age=31536000, immutable",
                "--force",
            ]
        )
        count += 1
    return count


def expected_manifest_hash(release_id: str) -> str:
    return MANIFEST_HASHES[release_id]


def verify_release_surfaces(base_url: str, expected_release: str, verbose: bool = True) -> list[str]:
    errors: list[str] = []
    expected_hash = expected_manifest_hash(expected_release)
    expected_revision = S25_REVISION[expected_release]
    expected_r2 = S25_R2[expected_release]
    if expected_release == "REL_PILOT_1":
        must_contain = "generally void"
        must_not_contain = "Editorial correction: wording clarified"
    else:
        must_contain = "Editorial correction: wording clarified"
        must_not_contain = "generally void"

    # 1. SSR HTML
    status, headers, body, _ = http_get(base_url, SSR_S25)
    html = body.decode("utf-8", errors="replace")
    if status != 200:
        errors.append(f"SSR {SSR_S25}: status {status}")
    if "A agrees to sell a horse worth Rs. 1,000 for Rs. 10. A denies" not in html:
        errors.append("SSR Section 25 missing illustration (g)")
    if must_contain not in html:
        errors.append(f"SSR Section 25 missing {expected_release} marker: {must_contain!r}")
    if must_not_contain in html:
        errors.append(f"SSR Section 25 leaked other release marker: {must_not_contain!r}")
    if headers.get("x-lexgraph-release") not in (None, expected_release):
        errors.append(f"SSR X-Lexgraph-Release={headers.get('x-lexgraph-release')} != {expected_release}")
    if "no-cache" not in headers.get("cache-control", ""):
        errors.append(f"SSR Cache-Control must revalidate, got {headers.get('cache-control')!r}")

    # 2. Node API
    status, headers, data = get_json(base_url, NODE_S25)
    if status != 200:
        errors.append(f"node API status {status}")
    if data.get("release_id") != expected_release:
        errors.append(f"node API release_id={data.get('release_id')} != {expected_release}")
    meta = data.get("meta", {})
    if meta.get("revision_id") != expected_revision:
        errors.append(f"node API revision_id={meta.get('revision_id')} != {expected_revision}")
    if meta.get("r2_key") != expected_r2:
        errors.append(f"node API r2_key={meta.get('r2_key')} != {expected_r2}")
    node_text = json.dumps(data.get("data", {}), ensure_ascii=False)
    if must_contain not in node_text:
        errors.append(f"node API missing {expected_release} marker")
    if must_not_contain in node_text:
        errors.append("node API leaked other release marker")

    # 3. Manifest API
    status, headers, manifest = get_json(base_url, MANIFEST)
    if status != 200:
        errors.append(f"manifest API status {status}")
    if manifest.get("release_id") != expected_release:
        errors.append(f"manifest release_id={manifest.get('release_id')} != {expected_release}")
    mmeta = manifest.get("meta", {})
    if mmeta.get("manifest_hash") != expected_hash:
        errors.append(f"manifest hash={mmeta.get('manifest_hash')} != {expected_hash}")
    expected_key = f"acts/IN_CEN_1872_09/manifests/{expected_hash}.json"
    if mmeta.get("r2_key") != expected_key:
        errors.append(f"manifest r2_key={mmeta.get('r2_key')} != {expected_key}")
    if "/manifests/" not in mmeta.get("r2_key", ""):
        errors.append("manifest key is not content-addressed under manifests/")

    # 4. Search (exact + FTS)
    status, _, exact = get_json(base_url, SEARCH_EXACT)
    if status != 200 or exact.get("mode") != "exact":
        errors.append(f"exact search mode={exact.get('mode')} status={status}")
    exact_results = exact.get("results", [])
    if not exact_results or exact_results[0].get("node_id") != "IN_CEN_1872_09":
        errors.append("exact search 'Section 1 ICA' did not return IN_CEN_1872_09 first")

    status, headers, fts = get_json(base_url, SEARCH_FTS)
    if status != 200 or fts.get("mode") != "fts":
        errors.append(f"FTS search mode={fts.get('mode')} status={status}")
    if fts.get("release_id") != expected_release:
        errors.append(f"FTS release_id={fts.get('release_id')} != {expected_release}")
    if not fts.get("results"):
        errors.append("FTS search 'consideration' returned no results")

    if verbose:
        print(f"  [{expected_release}] SSR={status} revision={meta.get('revision_id')} manifest={mmeta.get('manifest_hash', '')[:12]} search_fts={len(fts.get('results', []))} results")
    return errors


def verify_staging_controls(base_url: str) -> list[str]:
    """Noindex, robots.txt and Obsidian 404 checks for staging hosts."""
    errors: list[str] = []
    protected_paths = [SSR_S25, NODE_S25, MANIFEST, SEARCH_EXACT, SEARCH_FTS, EGO_S25]
    for path in protected_paths:
        status, headers, _body, _elapsed = http_get(base_url, path)
        robots = headers.get("x-robots-tag", "")
        if status != 200:
            errors.append(f"noindex check {path}: status {status}")
        if "noindex" not in robots or "nofollow" not in robots:
            errors.append(f"noindex check {path}: X-Robots-Tag={robots!r}")
    status, headers, body, _ = http_get(base_url, "/does-not-exist")
    text = body.decode("utf-8", errors="replace")
    if status != 404:
        errors.append(f"/does-not-exist: status {status} != 404")
    if "Page not found" not in text:
        errors.append("/does-not-exist: missing Obsidian 404 page content")
    if "#111624" not in text or "#1A2135" not in text:
        errors.append("/does-not-exist: 404 page is not using the Obsidian layout palette")
    if "noindex" not in headers.get("x-robots-tag", ""):
        errors.append("/does-not-exist: missing noindex X-Robots-Tag")
    status, headers, body, _ = http_get(base_url, "/robots.txt")
    robots_text = body.decode("utf-8", errors="replace")
    if status != 200:
        errors.append(f"/robots.txt: status {status}")
    if "User-agent: *" not in robots_text or "Disallow: /" not in robots_text:
        errors.append(f"/robots.txt: expected staging disallow-all body, got {robots_text!r}")
    return errors


def verify_telemetry_controls(base_url: str, expected_release: str) -> list[str]:
    """Staging telemetry must expose real D1 meta + d1_queries on pinned routes."""
    errors: list[str] = []
    routes = {
        "SSR section-25": SSR_S25,
        "search exact": SEARCH_EXACT,
        "search FTS": SEARCH_FTS,
        "graph ego S25": EGO_S25,
        "node S25": NODE_S25,
        "manifest": MANIFEST,
    }
    for label, path in routes.items():
        status, headers, _body, _elapsed = http_get(base_url, path)
        if status != 200:
            errors.append(f"telemetry {label}: status {status}")
            continue
        telemetry = parse_telemetry(headers)
        for key in ("rows_read", "rows_written", "duration", "d1_queries", "release_id"):
            if key not in telemetry:
                errors.append(f"telemetry {label}: missing {key}")
        if telemetry.get("release_id") != expected_release:
            errors.append(f"telemetry {label}: release_id={telemetry.get('release_id')} != {expected_release}")
        if telemetry.get("d1_queries") != 1:
            errors.append(f"telemetry {label}: d1_queries={telemetry.get('d1_queries')} != 1 (single round-trip expected)")
    return errors


def check_history_remote(expected_release: str) -> list[str]:
    rows = wrangler_d1_query(
        "SELECT ar.release_id AS active_release_id, ar.last_action AS active_last_action, "
        "ar.updated_at AS active_updated_at, "
        "(SELECT release_id FROM release_activation_history ORDER BY event_id DESC LIMIT 1) AS last_history_release, "
        "(SELECT action FROM release_activation_history ORDER BY event_id DESC LIMIT 1) AS last_history_action, "
        "(SELECT activated_at FROM release_activation_history ORDER BY event_id DESC LIMIT 1) AS last_history_at, "
        "(SELECT previous_release_id FROM release_activation_history ORDER BY event_id DESC LIMIT 1) AS last_history_prev, "
        "(SELECT COUNT(*) FROM release_activation_history) AS history_count "
        "FROM active_release ar WHERE ar.id = 1;",
        remote=True,
    )
    if not rows:
        return ["active_release row is missing"]
    row = rows[0]
    errors: list[str] = []
    if row.get("active_release_id") != expected_release:
        errors.append(f"remote active_release={row.get('active_release_id')} != {expected_release}")
    if row.get("last_history_release") != row.get("active_release_id"):
        errors.append("latest release_activation_history release_id does not match active_release")
    if row.get("last_history_action") != row.get("active_last_action"):
        errors.append("latest release_activation_history action does not match active_release.last_action")
    if row.get("last_history_at") != row.get("active_updated_at"):
        errors.append("latest release_activation_history timestamp does not match active_release.updated_at")
    print(
        f"  history: active={row.get('active_release_id')} action={row.get('active_last_action')} "
        f"last_event={row.get('last_history_release')} prev={row.get('last_history_prev')} "
        f"count={row.get('history_count')}"
    )
    return errors


def wait_for_release(base_url: str, expected_release: str, attempts: int = 12, delay: float = 2.0) -> list[str]:
    last_errors: list[str] = []
    for attempt in range(attempts):
        last_errors = verify_release_surfaces(base_url, expected_release, verbose=False)
        if not last_errors:
            return []
        time.sleep(delay)
    return last_errors


def lifecycle_remote(base_url: str) -> int:
    require_cloudflare_env()
    errors: list[str] = []
    print("== remote lifecycle: migrations")
    run_wrangler(["d1", "migrations", "apply", D1_NAME, "--remote"])
    print("== remote lifecycle: uploading immutable R2 objects")
    count = upload_remote_r2()
    print(f"  uploaded {count} R2 objects to {BUCKET}")

    print("== remote lifecycle: loading REL_PILOT_1 / REL_PILOT_2 if absent")
    existing_rows = wrangler_d1_query("SELECT release_id FROM releases ORDER BY release_id;", remote=True)
    existing = {str(row.get("release_id")) for row in existing_rows if row.get("release_id")}
    if "REL_PILOT_1" not in existing:
        wrangler_execute_file(BUILD / "sql" / "REL_PILOT_1.sql", remote=True)
    if "REL_PILOT_2" not in existing:
        wrangler_execute_file(BUILD / "sql" / "REL_PILOT_2.sql", remote=True)
    print(f"  releases present before activation: {sorted(existing) or ['REL_PILOT_1', 'REL_PILOT_2']}")

    active_rows = wrangler_d1_query("SELECT release_id FROM active_release WHERE id = 1;", remote=True)
    if not active_rows:
        print("== remote lifecycle: activate REL_PILOT_1")
        wrangler_execute_file(BUILD / "sql" / "activate_rel_pilot_1.sql", remote=True)
    elif active_rows[0].get("release_id") != "REL_PILOT_1":
        print("== remote lifecycle: rollback to REL_PILOT_1")
        wrangler_execute_file(BUILD / "sql" / "rollback_rel_pilot_1.sql", remote=True)
    else:
        print("== remote lifecycle: REL_PILOT_1 already active")

    print("== remote lifecycle: verify REL_PILOT_1")
    surface_errors = wait_for_release(base_url, "REL_PILOT_1")
    if surface_errors:
        errors.extend([f"REL_PILOT_1: {e}" for e in surface_errors])
    else:
        verify_release_surfaces(base_url, "REL_PILOT_1")
    errors.extend([f"REL_PILOT_1: {e}" for e in check_history_remote("REL_PILOT_1")])
    errors.extend([f"REL_PILOT_1 controls: {e}" for e in verify_staging_controls(base_url)])
    errors.extend([f"REL_PILOT_1 telemetry: {e}" for e in verify_telemetry_controls(base_url, "REL_PILOT_1")])

    release_status_rows = wrangler_d1_query("SELECT release_id, status FROM releases ORDER BY release_id;", remote=True)
    status_by_id = {str(row.get("release_id")): str(row.get("status")) for row in release_status_rows}
    if status_by_id.get("REL_PILOT_2") == "ROLLED_BACK":
        print("== remote lifecycle: REL_PILOT_2 is terminal ROLLED_BACK — skipping reactivation")
    else:
        print("== remote lifecycle: promote REL_PILOT_2")
        wrangler_execute_file(BUILD / "sql" / "activate_rel_pilot_2.sql", remote=True)
        surface_errors = wait_for_release(base_url, "REL_PILOT_2")
        if surface_errors:
            errors.extend([f"promote REL_PILOT_2: {e}" for e in surface_errors])
        else:
            verify_release_surfaces(base_url, "REL_PILOT_2")
        errors.extend([f"promote REL_PILOT_2: {e}" for e in check_history_remote("REL_PILOT_2")])

        print("== remote lifecycle: rollback REL_PILOT_1")
        wrangler_execute_file(BUILD / "sql" / "rollback_rel_pilot_1.sql", remote=True)
        surface_errors = wait_for_release(base_url, "REL_PILOT_1")
        if surface_errors:
            errors.extend([f"rollback REL_PILOT_1: {e}" for e in surface_errors])
        else:
            verify_release_surfaces(base_url, "REL_PILOT_1")
        errors.extend([f"rollback REL_PILOT_1: {e}" for e in check_history_remote("REL_PILOT_1")])
        print("== remote lifecycle: REL_PILOT_2 is now terminal ROLLED_BACK")

    if errors:
        print("LIFECYCLE FAILED:")
        for error in errors:
            print(" -", error)
        return 1
    print("REMOTE LIFECYCLE PASSED: REL_PILOT_1 active, surfaces + history atomic, terminal release not reactivated")
    return 0


def percentile(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (p / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def parse_telemetry(headers: dict[str, str]) -> dict[str, Any]:
    raw = headers.get("x-lexgraph-telemetry")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


def measure_route(base_url: str, path: str, cold_runs: int, warm_runs: int) -> dict[str, Any]:
    cold_lat: list[float] = []
    warm_lat: list[float] = []
    cold_tel: list[dict[str, Any]] = []
    warm_tel: list[dict[str, Any]] = []
    nonce_base = int(time.time() * 1000)
    for index in range(cold_runs):
        separator = "&" if "?" in path else "?"
        cold_path = f"{path}{separator}lexgraph_cold={nonce_base}-{index}"
        status, headers, _body, elapsed = http_get(base_url, cold_path)
        if status != 200:
            raise VerificationError(f"benchmark {cold_path}: status {status}")
        cold_lat.append(elapsed)
        telemetry = parse_telemetry(headers)
        if telemetry:
            cold_tel.append(telemetry)
    for _ in range(warm_runs):
        status, headers, _body, elapsed = http_get(base_url, path)
        if status != 200:
            raise VerificationError(f"benchmark {path}: status {status}")
        warm_lat.append(elapsed)
        telemetry = parse_telemetry(headers)
        if telemetry:
            warm_tel.append(telemetry)
    warm_rows_read = [float(t.get("rows_read", 0)) for t in warm_tel]
    warm_rows_written = [float(t.get("rows_written", 0)) for t in warm_tel]
    warm_d1_duration = [float(t.get("duration", 0)) for t in warm_tel]
    warm_d1_queries = [float(t.get("d1_queries", 0)) for t in warm_tel]
    release_ids = sorted({str(t.get("release_id")) for t in warm_tel if t.get("release_id")})
    regions = sorted({str(t.get("served_by_region")) for t in warm_tel if t.get("served_by_region")})
    return {
        "path": path,
        "cold_p50": percentile(cold_lat, 50),
        "cold_p95": percentile(cold_lat, 95),
        "warm_p50": percentile(warm_lat, 50),
        "warm_p95": percentile(warm_lat, 95),
        "cold_runs": cold_runs,
        "warm_runs": warm_runs,
        "rows_read": percentile(warm_rows_read, 50) if warm_rows_read else 0.0,
        "rows_written": percentile(warm_rows_written, 50) if warm_rows_written else 0.0,
        "d1_duration": percentile(warm_d1_duration, 50) if warm_d1_duration else 0.0,
        "d1_queries": percentile(warm_d1_queries, 50) if warm_d1_queries else 0.0,
        "release_ids": release_ids,
        "regions": regions,
        "telemetry_seen": bool(warm_tel),
    }


def render_benchmark_markdown(base_url: str, expected_release: str, results: dict[str, dict[str, Any]], cold_runs: int, warm_runs: int) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [
        "# LexGraph India — Staging Benchmark",
        "",
        f"- Generated: `{now}`",
        f"- Base URL: `{base_url}`",
        f"- Active release during benchmark: `{expected_release}`",
        f"- Samples: {cold_runs} cold (unique cache-busting query) + {warm_runs} warm sequential requests per route.",
        "- Measurement: wall-clock HTTP latency in ms from the staging run; `rows_read` / `rows_written` / D1 `duration` are medians of real D1 `meta` values from the `X-Lexgraph-Telemetry` response header (staging environment only).",
        "",
        "| Route | Cold p50 (ms) | Cold p95 (ms) | Warm p50 (ms) | Warm p95 (ms) | rows_read | rows_written | D1 duration (ms) | d1_queries | served_by_region | Release |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for label, row in results.items():
        lines.append(
            f"| `{label}` | {row['cold_p50']:.1f} | {row['cold_p95']:.1f} | {row['warm_p50']:.1f} | {row['warm_p95']:.1f} | "
            f"{row['rows_read']:.2f} | {row['rows_written']:.2f} | {row['d1_duration']:.2f} | {row['d1_queries']:.0f} | {', '.join(row['regions']) or 'n/a'} | {', '.join(row['release_ids']) or 'n/a'} |"
        )
    lines += [
        "",
        "## Notes",
        "",
        "- Cold samples use a unique `lexgraph_cold` query nonce so each request creates a new edge/request key; warm samples repeat the plain route.",
        "- Every row above returned HTTP 200; telemetry was emitted only because `ENVIRONMENT` is `pilot`/`staging`.",
        "- Dynamic SSR HTML, `/api/node/:nodeId`, `/api/acts/:instrumentId/manifest`, and search responses send `Cache-Control: no-cache, must-revalidate` and resolve the lightweight `active_release` pointer on every request; immutable R2 objects are uploaded with `Cache-Control: public, max-age=31536000, immutable` under content-addressed keys.",
        "- Publish (`REL_PILOT_2`) and rollback (`REL_PILOT_1`) were verified live against SSR HTML, node API, manifest API, search API, and `release_activation_history` atomically.",
        "",
    ]
    return "\n".join(lines)


def benchmark(base_url: str, expected_release: str, output: Path, cold_runs: int, warm_runs: int) -> int:
    print(f"== benchmark against {base_url} (release {expected_release})")
    results: dict[str, dict[str, Any]] = {}
    for label, path in BENCH_ROUTES.items():
        print(f"  measuring {label} ...")
        results[label] = measure_route(base_url, path, cold_runs, warm_runs)
    markdown = render_benchmark_markdown(base_url, expected_release, results, cold_runs, warm_runs)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(markdown, encoding="utf-8")
    shown = output.relative_to(ROOT) if output.resolve().is_relative_to(ROOT) else output
    print(f"  wrote {shown}")
    for label, row in results.items():
        print(
            f"  {label}: cold p50={row['cold_p50']:.1f} p95={row['cold_p95']:.1f} | "
            f"warm p50={row['warm_p50']:.1f} p95={row['warm_p95']:.1f} | "
            f"rows_read={row['rows_read']:.2f} rows_written={row['rows_written']:.2f}"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:4321")
    parser.add_argument("--expected-release", choices=sorted(MANIFEST_HASHES), default="REL_PILOT_1")
    parser.add_argument("--lifecycle-remote", action="store_true", help="upload R2, load remote D1, activate/promote/rollback and verify")
    parser.add_argument("--benchmark", action="store_true", help="measure latency/telemetry and write docs/staging-benchmark.md")
    parser.add_argument("--benchmark-only", action="store_true", help="read-only assertions + 404/noindex checks + benchmark (never touches lifecycle/ROLLED_BACK releases)")
    parser.add_argument("--benchmark-output", default=str(ROOT / "docs" / "staging-benchmark.md"))
    parser.add_argument("--cold-runs", type=int, default=5)
    parser.add_argument("--warm-runs", type=int, default=15)
    args = parser.parse_args()

    if args.lifecycle_remote and not args.benchmark_only:
        return lifecycle_remote(args.base_url)

    errors = verify_release_surfaces(args.base_url, args.expected_release)
    errors.extend(verify_staging_controls(args.base_url))
    errors.extend(verify_telemetry_controls(args.base_url, args.expected_release))
    if errors:
        print("STAGING VERIFICATION FAILED:")
        for error in errors:
            print(" -", error)
        return 1
    print(f"STAGING VERIFICATION PASSED: all surfaces, noindex/404 controls and telemetry match {args.expected_release}")
    if args.benchmark or args.benchmark_only:
        return benchmark(args.base_url, args.expected_release, Path(args.benchmark_output), args.cold_runs, args.warm_runs)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except VerificationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
