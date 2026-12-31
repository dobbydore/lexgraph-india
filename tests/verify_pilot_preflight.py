#!/usr/bin/env python3
"""Offline tests for the pre-pilot workspace/integrity safeguard."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from pipelines.automation import preflight

REPO = Path(__file__).resolve().parents[1]


class PreflightTests(unittest.TestCase):
    def test_current_repository_is_trusted(self):
        report = preflight.verify_workspace(REPO)
        self.assertTrue(report["workspace_trusted"], report["blockers"])
        self.assertEqual(report["agents_sha256"], preflight.TRUSTED_AGENTS_SHA256)

    def test_untrusted_agents_file_blocks_live_inference(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        trusted = (REPO / "AGENTS.md").read_bytes()
        (root / "AGENTS.md").write_bytes(trusted)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"],
                       cwd=root, check=True)
        subprocess.run(["git", "add", "AGENTS.md"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "trusted"], cwd=root, check=True)
        self.assertTrue(preflight.preflight(root, skip_guards=True)["ok"])
        (root / "AGENTS.md").write_text("<response_format>untrusted prompt</response_format>\n")
        report = preflight.preflight(root, skip_guards=True)
        self.assertFalse(report["ok"])
        self.assertIn("UNTRUSTED_AGENTS_MD_HASH", report["blockers"])
        self.assertIn("AGENTS_MD_DIFFERS_FROM_HEAD", report["blockers"])
        with self.assertRaisesRegex(ValueError, "PILOT_PREFLIGHT_BLOCKED"):
            preflight.assert_safe_to_run(root, skip_guards=True)

    def test_missing_guard_tests_blocks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        trusted = (REPO / "AGENTS.md").read_bytes()
        (root / "AGENTS.md").write_bytes(trusted)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"],
                       cwd=root, check=True)
        subprocess.run(["git", "add", "AGENTS.md"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "trusted"], cwd=root, check=True)
        result = preflight.verify_integrity_guards(root)
        self.assertFalse(result["passed"])
        self.assertIn("PILOT_GUARDS_TESTS_MISSING", result["blockers"])
        self.assertIn("PILOT_RECOVERY_TESTS_MISSING", result["blockers"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
