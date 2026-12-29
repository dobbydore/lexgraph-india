#!/usr/bin/env python3
"""Fail-closed preflight for any live legal-pilot inference.

Blocks when:
  * the workspace AGENTS.md is not the trusted repository version (for
    example, replaced by an untrusted instruction document), or
  * the seven Phase 5B.8.4 integrity guard tests do not pass.

The check is offline: it never calls a model API and is safe to run before a
scheduled live pilot.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

TRUSTED_AGENTS_SHA256 = "49a3dedd172f68f49db11c54b9f6e97fc7fd59d76e533d6d0de4a39aaf6f502f"
TRUSTED_AGENTS_PREFIX = "# AGENTS.md — LexGraph India Engineering & Legal Guardrails"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_workspace(workspace: Path | None = None) -> dict:
    workspace = Path(workspace or REPO_ROOT).resolve()
    blockers = []
    agents = workspace / "AGENTS.md"
    if agents.is_symlink():
        blockers.append("UNTRUSTED_AGENTS_MD_SYMLINK")
    if not agents.is_file():
        blockers.append("AGENTS_MD_MISSING")
        digest = None
        prefix_ok = False
    else:
        digest = _sha256(agents)
        try:
            prefix_ok = agents.read_text(encoding="utf-8").startswith(TRUSTED_AGENTS_PREFIX)
        except (OSError, UnicodeError):
            prefix_ok = False
        if digest != TRUSTED_AGENTS_SHA256:
            blockers.append("UNTRUSTED_AGENTS_MD_HASH")
        if not prefix_ok:
            blockers.append("UNTRUSTED_AGENTS_MD_CONTENT")
        try:
            if agents.resolve().parent != workspace:
                blockers.append("AGENTS_MD_OUTSIDE_WORKSPACE")
        except OSError:
            blockers.append("AGENTS_MD_UNRESOLVABLE")
    # Compare with the repository HEAD when available; a dirty AGENTS.md is
    # untrusted even if some other file happens to match a pinned digest.
    try:
        head = subprocess.run(
            ["git", "-C", str(workspace), "show", "HEAD:AGENTS.md"],
            capture_output=True, timeout=30, check=False,
        )
        if head.returncode != 0:
            blockers.append("GIT_HEAD_UNAVAILABLE")
        else:
            head_sha = hashlib.sha256(head.stdout).hexdigest()
            if head_sha != TRUSTED_AGENTS_SHA256:
                blockers.append("TRUSTED_HEAD_AGENTS_MISMATCH")
            if digest is not None and digest != head_sha:
                blockers.append("AGENTS_MD_DIFFERS_FROM_HEAD")
    except (OSError, subprocess.SubprocessError):
        blockers.append("GIT_HEAD_CHECK_FAILED")
    return {
        "workspace": str(workspace),
        "agents_sha256": digest,
        "expected_agents_sha256": TRUSTED_AGENTS_SHA256,
        "workspace_trusted": not blockers,
        "blockers": sorted(set(blockers)),
    }


def _verify_suite(workspace: Path, module: str, filename: str, prefix: str,
                  timeout: int) -> dict:
    tests = workspace / "tests" / filename
    if not tests.is_file():
        return {"passed": False, "returncode": None,
                "blockers": [f"{prefix}_TESTS_MISSING"]}
    command = [sys.executable, "-m", "unittest", module]
    try:
        result = subprocess.run(
            command, cwd=workspace, capture_output=True, text=True, timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return {"passed": False, "returncode": None,
                "blockers": [f"{prefix}_EXECUTION_FAILED"],
                "detail": type(error).__name__}
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    ran = bool(re.search(r"(?m)^Ran 7 tests in [^\n]+$", output))
    passed = (
        result.returncode == 0
        and ran
        and output.rstrip().endswith("\nOK")
    )
    return {
        "module": module,
        "passed": passed,
        "returncode": result.returncode,
        "tests_ran": 7 if ran else None,
        "blockers": [] if passed else [f"{prefix}_FAILED"],
    }


def verify_integrity_guards(workspace: Path | None = None, timeout: int = 180) -> dict:
    workspace = Path(workspace or REPO_ROOT).resolve()
    guard = _verify_suite(workspace, "tests.verify_pilot_guards",
                          "verify_pilot_guards.py", "PILOT_GUARDS", timeout)
    recovery = _verify_suite(workspace, "tests.verify_pilot_recovery",
                             "verify_pilot_recovery.py", "PILOT_RECOVERY", timeout)
    blockers = guard["blockers"] + recovery["blockers"]
    passed = guard["passed"] and recovery["passed"]
    return {
        "passed": passed,
        "returncode": guard["returncode"] if not guard["passed"] else recovery["returncode"],
        "tests_ran": (guard.get("tests_ran") or 0) + (recovery.get("tests_ran") or 0) if passed else None,
        "blockers": blockers,
        "suites": {"integrity_guards": guard, "recovery": recovery},
    }


def preflight(workspace: Path | None = None, skip_guards: bool = False) -> dict:
    workspace_check = verify_workspace(workspace)
    if skip_guards:
        guard_check = {"passed": None, "skipped": True, "blockers": []}
    else:
        guard_check = verify_integrity_guards(workspace)
    blockers = workspace_check["blockers"] + guard_check["blockers"]
    return {
        "ok": not blockers,
        "workspace": workspace_check,
        "integrity_guards": guard_check,
        "blockers": sorted(set(blockers)),
        "live_inference_allowed": not blockers,
    }


def assert_safe_to_run(workspace: Path | None = None, skip_guards: bool = False) -> dict:
    report = preflight(workspace, skip_guards=skip_guards)
    if not report["ok"]:
        raise ValueError(
            "PILOT_PREFLIGHT_BLOCKED:" + ",".join(report["blockers"])
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=REPO_ROOT)
    parser.add_argument("--skip-guards", action="store_true",
                        help="workspace trust check only (offline diagnostics)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = preflight(args.workspace, skip_guards=args.skip_guards)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print("PILOT PREFLIGHT:", "PASS" if report["ok"] else "BLOCKED")
        for blocker in report["blockers"]:
            print(" -", blocker)
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
