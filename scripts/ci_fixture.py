#!/usr/bin/env python3
"""Run frozen pilot or Phase 5A checks in a disposable, loopback-only project.

Install the lockfile with npm ci and Chromium with npx playwright install
chromium first. No command in this runner uses the checkout's .wrangler,
tracked build artifacts, dotenv files, or unpublished evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Phase 5A reference build digests. Recheck actual bytes, including names and SQL.
TREE_HASH = {
    "pilot": "bec34b43f203aa1251311eaf5436b03460848727690e54121dd32c62fa61ce9a",
    "seed": "b616a60a682f546860b24f97fc5debb1727ff2638d6458555a43bbaf9ada93ab",
}
RELEASE = {"pilot": ("REL_PILOT_1", 8), "seed": ("REL_SEED_STATUTES_1", 127)}
PORTS = {"pilot": 4321, "seed": 4322}
BUILDERS = {"pilot": "pipelines/pilot/build_pilot_8.py", "seed": "pipelines/seed/build_ica_statutes.py"}
PILOT_IMPORTS = ("REL_PILOT_1", "REL_PILOT_2")
PILOT_LIFECYCLE = ("activate_rel_pilot_1", "activate_rel_pilot_2", "rollback_rel_pilot_1")
SEED_IMPORTS = ("REL_SEED_STATUTES_1", "activate_rel_seed_statutes_1")

# Only the pre-existing frozen inputs are eligible for this ordinary CI path.
# Do not glob any judgment/evidence directory or copy dotenv/worker secrets.
FILES = (
    ".gitignore", "astro.config.mjs", "package.json", "package-lock.json", "playwright.config.ts",
    "tsconfig.json", "vitest.config.ts", "wrangler.jsonc", "scripts/ci_seed_r2.mjs",
    "pipelines/validate_corpus.py", *BUILDERS.values(), "pipelines/pilot/common.py",
    "pipelines/pilot/sources/a1872-9.pages.json", "pipelines/pilot/sources/a1872-9.pdf",
    "pipelines/pilot/sources/H1872-09.pdf", "pipelines/pilot/sources/india_code_item.json",
    "pipelines/pilot/sources/mohori_manupatra.pdf", "pipelines/pilot/sources/mohori_manupatra.txt",
    "pipelines/pilot/sources/source_metadata.json", "pipelines/seed/validate_seed.py",
    "pipelines/seed/manifests/ica_43_children.json", "pipelines/seed/manifests/ica_50_cases.json",
    "pipelines/seed/sources/mohori_case_frozen.json", "pipelines/seed/sources/mohori_evidence.json",
    "pipelines/seed/sources/reviewed_pilot_editorial.json", "tests/ci_playwright.config.ts",
    "tests/visibility.test.ts", "tests/graph-stress.test.ts",
    "tests/e2e.spec.ts", "tests/ids.test.ts", "tests/search.test.ts", "tests/verify_v1.py",
    "tests/verify_double_import.py", "tests/verify_phase2_api.py", "tests/verify_seed_api.py",
)


def run(project: Path, env: dict[str, str], *args: str, quiet: bool = False) -> None:
    print("+", *args, flush=True)
    subprocess.run(args, cwd=project, env=env, check=True, stdout=subprocess.DEVNULL if quiet else None)


def snapshot_project(project: Path, fixture: str) -> None:
    if not (ROOT / "node_modules/.bin/wrangler").is_file():
        raise RuntimeError("Run npm ci in the checkout first")
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
         "src/", "public/", "migrations/*.sql", "sql/*.sql", "pipelines/common/*.py"], cwd=ROOT,
    )
    for rel in set(FILES) | {os.fsdecode(p) for p in paths.split(b"\0") if p}:
        source = ROOT / rel
        if not source.exists() and rel not in FILES:
            continue  # Tracked path deleted in the current working tree.
        if source.resolve() != source or not source.is_file():
            raise RuntimeError(f"Not a regular checkout file: {rel}")
        target = project / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    # Share installed package code, not node_modules itself: Vite and Astro
    # can create their own dot-directory caches in this fresh workspace.
    dependencies = project / "node_modules"
    dependencies.mkdir()
    for entry in (ROOT / "node_modules").iterdir():
        if not entry.name.startswith(".") or entry.name == ".bin":
            (dependencies / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
    (project / ".lexgraph-ci-fixture").write_text(fixture + "\n", encoding="utf-8")


def build_fixtures(project: Path, env: dict[str, str], fixture: str) -> None:
    for kind in ("pilot",) if fixture == "pilot" else ("pilot", "seed"):
        run(project, env, sys.executable, BUILDERS[kind])
        tree = project / "build" / kind
        report_path = tree / "build_report.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        files = {path.relative_to(tree).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in tree.rglob("*") if path.is_file() and path != report_path}
        digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        if files != report["files"] or digest != report["tree_sha256"] or digest != TREE_HASH[kind]:
            raise RuntimeError(f"{kind} fixture tree does not match the frozen build: {digest}")
        print(f"{kind} frozen tree verified: {digest} ({len(files)} files)", flush=True)


def load_fixture(project: Path, env: dict[str, str], fixture: str, *, pilot_only: bool = False) -> None:
    """Apply local SQL and R2; pilot_only omits REL_PILOT_2 rows/history for lifecycle tests."""
    if (project / ".lexgraph-ci-fixture").read_text(encoding="utf-8").strip() != fixture:
        raise RuntimeError("Fixture workspace marker mismatch")
    if (project / ".wrangler/state").exists():
        raise RuntimeError("Fixture loader requires a fresh disposable state")
    if pilot_only and fixture != "pilot":
        raise ValueError("pilot_only requires the pilot fixture")
    wrangler = ("node_modules/.bin/wrangler", "d1")
    run(project, env, *wrangler, "migrations", "apply", "lexgraph-index", "--local")

    def sql(kind: str, names: tuple[str, ...]) -> None:
        for name in names:
            run(project, env, *wrangler, "execute", "lexgraph-index", "--local", "--file", f"build/{kind}/sql/{name}.sql")

    sql("pilot", PILOT_IMPORTS[:1] if pilot_only else PILOT_IMPORTS)
    sql("pilot", PILOT_LIFECYCLE[:1] if pilot_only else PILOT_LIFECYCLE)
    run(project, env, "node", "scripts/ci_seed_r2.mjs", fixture, *(("--pilot-only",) if pilot_only else ()))
    if fixture == "seed":
        sql("seed", SEED_IMPORTS)


@contextmanager
def fixture_server(project: Path, env: dict[str, str], port: int, artifacts: Path):
    # Never reuse a pre-existing server, even if it happens to serve this fixture.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
    base = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    log_path = artifacts / "astro.log"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            ["node_modules/.bin/astro", "dev", "--ignore-lock", "--host", "127.0.0.1", "--port", str(port)],
            cwd=project, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    with opener.open(base + "/api/health", timeout=3) as response:
                        if json.load(response).get("ok") is True:
                            break
                except (OSError, ValueError):
                    pass
                time.sleep(0.5)
            else:
                raise RuntimeError(f"Disposable Astro server did not start; see {log_path}")
            with opener.open(base + "/api/acts/IN_CEN_1872_09/manifest", timeout=30) as response:
                manifest = json.load(response)
            expected = RELEASE[env["LEXGRAPH_FIXTURE"]]
            actual = (manifest.get("release_id"), len(manifest.get("manifest", {}).get("nodes", [])))
            if actual != expected:
                raise RuntimeError(f"Fixture mismatched at {base}: expected {expected}, got {actual}")
            print(f"Serving verified {actual[0]} ({actual[1]} nodes) at {base}", flush=True)
            yield base
        finally:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()


def check_browser_report(report: Path, fixture: str) -> None:
    def tests(suites):
        for suite in suites:
            for spec in suite.get("specs", []):
                yield from ((spec["title"], test) for test in spec["tests"])
            yield from tests(suite.get("suites", []))

    results = json.loads(report.read_text(encoding="utf-8"))
    passed: Counter = Counter()
    skipped: Counter = Counter()
    for title, test in tests(results["suites"]):
        project = test["projectName"]
        if test["status"] == "expected" and test["expectedStatus"] == "passed":
            passed[project] += 1
            continue
        reasons = {a.get("description") for a in test["annotations"] if a["type"] == "skip"}
        if test["status"] == "skipped" and (
            (project == "mobile-chromium" and reasons == {"desktop coverage"}) or
            (project == "desktop-chromium" and reasons == {"mobile only"})
        ):
            skipped["viewport"] += 1
        elif (test["status"] == "skipped" and fixture == "pilot" and project == "desktop-chromium"
              and title.startswith("Phase 5A seed:") and reasons == {"requires REL_SEED_STATUTES_1"}):
            skipped["fixture"] += 1
        else:
            raise RuntimeError(f"Unexpected browser result: {project} / {title}: {test['status']}, {reasons}")
    if (not passed["desktop-chromium"] or not passed["mobile-chromium"]
            or skipped["fixture"] != (1 if fixture == "pilot" else 0)):
        raise RuntimeError("Playwright did not exercise the expected fixture/viewport matrix")
    print(f"Browser: {passed['desktop-chromium']} desktop + {passed['mobile-chromium']} mobile passed; "
          f"{skipped['viewport']} viewport skips, {skipped['fixture']} fixture skips", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", choices=tuple(RELEASE))
    parser.add_argument("--port", type=int, help="loopback port (pilot 4321, seed 4322)")
    parser.add_argument("--artifacts", type=Path, help="new output directory for logs/reports; default: unique temp directory")
    parser.add_argument("--static", action="store_true", help="also run Astro check/build and Vitest")
    parser.add_argument("--no-browser", action="store_true", help="local debugging only: run API but not Playwright")
    args = parser.parse_args()
    port = args.port if args.port is not None else PORTS[args.fixture]
    if not 1 <= port <= 65535:
        parser.error("--port must be 1–65535")
    if args.artifacts:
        artifacts = args.artifacts.resolve()
        if artifacts.is_relative_to(ROOT / ".wrangler"):
            parser.error("--artifacts must be outside the developer's Wrangler state")
        artifacts.mkdir(parents=True, exist_ok=False)
    else:
        artifacts = Path(tempfile.mkdtemp(prefix=f"lexgraph-{args.fixture}-reports-"))
    print(f"Artifacts: {artifacts}", flush=True)
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("CLOUDFLARE_", "CF_", "WRANGLER_", "PLAYWRIGHT_HTML_", "PLAYWRIGHT_JSON_"))}
    env.update(LEXGRAPH_FIXTURE=args.fixture, LEXGRAPH_BASE_URL=f"http://127.0.0.1:{port}",
               LEXGRAPH_BROWSER_ARTIFACTS=str(artifacts), WRANGLER_SEND_METRICS="false", ASTRO_TELEMETRY_DISABLED="1",
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")

    with tempfile.TemporaryDirectory(prefix=f"lexgraph-{args.fixture}-") as tmp:
        project = Path(tmp)
        snapshot_project(project, args.fixture)
        if args.fixture == "pilot":
            run(project, env, sys.executable, "tests/verify_v1.py")
        if args.static:
            run(project, env, "npm", "run", "check")
            run(project, env, "npm", "run", "build")
            run(project, env, "node_modules/.bin/vitest", "run")
        build_fixtures(project, env, args.fixture)
        run(project, env, sys.executable, "pipelines/validate_corpus.py", "--corpus-dir", f"build/{args.fixture}")
        load_fixture(project, env, args.fixture)
        if args.fixture == "seed":
            run(project, env, sys.executable, "tests/verify_double_import.py")
        with fixture_server(project, env, port, artifacts):
            api = "verify_phase2_api.py" if args.fixture == "pilot" else "verify_seed_api.py"
            run(project, env, sys.executable, f"tests/{api}")
            if not args.no_browser:
                run(project, env, "node_modules/.bin/playwright", "test", "--config", "tests/ci_playwright.config.ts")
                check_browser_report(artifacts / "playwright.json", args.fixture)


if __name__ == "__main__":
    # Let GitHub/timeouts unwind context managers rather than orphan the server.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Fixture gate failed: {exc}")
