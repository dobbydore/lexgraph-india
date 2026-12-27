#!/usr/bin/env python3
"""Offline Phase 5B release-eligibility gate. Never deploys, never reads private evidence.

Builds the local candidate from the checked-in frozen Phase 5A baseline with no
acquisition ledger or human review input, then checks the fail-closed release
invariants required by the Phase 5B brief:

- the internal registry still targets 176 records and 50 reviewed cases;
- fewer than 50 reviewed cases keeps the full release ineligible;
- the eligible public projection contains only the eligible nodes (126 + eligible);
- the manifest digest matches its bytes, filename, pointer and build report.

Exit 0 means all invariants held and the gate reported the release ineligible
(or reported the exact blockers). Exit 1 means the report contradicted the
frozen facts - fail closed. Nothing in this script has a deployment path.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from pipelines.cases.review import assess, read_json
from pipelines.pilot.common import sha256_hex
from pipelines.seed.build_ica_seed_176 import CANDIDATE, FULL_RELEASE, build
from pipelines.seed.local_candidate import validate_artifact

STATUTORY_NODES = 126


def fail(message: str) -> int:
    print(f"RELEASE GATE FAILED: {message}", file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=ROOT / "build/seed")
    parser.add_argument("--expect-manifest-sha256", required=False,
                        help="exact artifact digest the frozen inputs must reproduce")
    args = parser.parse_args()

    registry, reviewed = assess()
    with tempfile.TemporaryDirectory(prefix="lexgraph-release-gate-") as temp:
        out = Path(temp) / "candidate"
        build(out, args.base, registry, reviewed)
        report, sql = validate_artifact(out)
        eligibility = read_json(out / "eligibility.json")
        manifest_bytes = (out / "r2" / report["manifest"]["r2_key"]).read_bytes()
        manifest = read_json(out / "r2" / report["manifest"]["r2_key"])

        if eligibility["internal_records"] != 176 or eligibility["target_cases"] != 50:
            return fail("internal registry no longer targets 176 records / 50 cases")
        eligible_cases = eligibility["eligible_cases"]
        rows = eligibility["cases"]
        if eligible_cases != sum(1 for row in rows if row["eligible"]):
            return fail("eligible_cases disagrees with per-case eligibility rows")
        if eligible_cases < 50:
            if eligibility["release_eligible"]:
                return fail("release marked eligible with fewer than 50 reviewed cases")
            if "FEWER_THAN_50_REVIEWED_CASES" not in eligibility["blockers"]:
                return fail("missing FEWER_THAN_50_REVIEWED_CASES blocker")
        if report["release_eligible"] is not False:
            return fail("local candidate must never be release eligible")
        total = STATUTORY_NODES + eligible_cases
        if report["counts"]["total"] != total or manifest["counts"]["total"] != total:
            return fail(f"candidate node count is not 126 + {eligible_cases}")
        if manifest["counts"]["cases"] != eligible_cases:
            return fail("manifest case count disagrees with eligibility")
        digest = sha256_hex(manifest_bytes)
        pointer = report["manifest"]
        key = f"acts/IN_CEN_1872_09/manifests/{digest}.json"
        if pointer["manifest_hash"] != digest or pointer["r2_key"] != key:
            return fail("manifest pointer does not match exact bytes")
        if args.expect_manifest_sha256 and digest != args.expect_manifest_sha256:
            return fail(f"artifact digest drifted: {digest} != {args.expect_manifest_sha256}")
        for row in rows:
            if not row["eligible"] and row["case_id"] in sql:
                return fail(f"pending case leaked into candidate SQL: {row['case_id']}")

    lines = [
        f"Target release: {FULL_RELEASE} (176 internal records / 50 reviewed cases)",
        f"Local candidate: {CANDIDATE} (not deployable)",
        f"Eligible reviewed cases: {eligible_cases}/50",
        f"Eligible public nodes: {total} ({STATUTORY_NODES} statutory + {eligible_cases} case)",
        f"Manifest SHA-256: {digest}",
        "Blockers: " + ", ".join(eligibility["blockers"]),
        "Result: RELEASE INELIGIBLE - fail-closed; no deployment performed.",
    ]
    for line in lines:
        print(line)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("\n".join(f"- {line}" for line in lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
