#!/usr/bin/env python3
"""CLI integrity gates for the independent statutory page/line audit recipe.

The recipe is the only path that creates the pinned reference. These tests keep
it non-destructive: check mode never writes, propose mode refuses overwrite and
never writes into the pinned directory, and both modes are mutually exclusive.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipelines.seed import statutory_v2 as statutory

RECIPE = ROOT / "pipelines" / "seed" / "build_reference_manifest.py"


class ReferenceAuditCliTests(unittest.TestCase):
    def setUp(self):
        self.context = tempfile.TemporaryDirectory(prefix="reference-audit-")
        self.addCleanup(self.context.cleanup)
        self.path = Path(self.context.name)

    def run_recipe(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(RECIPE), *args], cwd=ROOT,
                              capture_output=True, text=True, check=False)

    def test_check_mode_never_mutates_the_pinned_reference(self):
        before = statutory.REFERENCE_PATH.read_bytes()
        result = self.run_recipe("--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("REFERENCE REPRODUCED", result.stdout)
        self.assertIn("PROPOSED / NOT APPROVED", result.stdout)
        self.assertEqual(statutory.REFERENCE_PATH.read_bytes(), before)

    def test_propose_reproduces_reference_bytes_from_independent_coordinates(self):
        target = self.path / "proposal.json"
        result = self.run_recipe("--propose", str(target))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PROPOSED / NOT APPROVED", result.stdout)
        self.assertEqual(target.read_bytes(), statutory.REFERENCE_PATH.read_bytes())

    def test_propose_refuses_the_pinned_directory(self):
        target = statutory.REFERENCE_PATH.parent / "proposal.json"
        result = self.run_recipe("--propose", str(target))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside the pinned reference directory", result.stderr)
        self.assertFalse(target.exists())

    def test_propose_never_overwrites_an_existing_proposal(self):
        target = self.path / "existing.json"
        target.write_text("{}", encoding="utf-8")
        result = self.run_recipe("--propose", str(target))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(encoding="utf-8"), "{}")

    def test_check_and_propose_are_mutually_exclusive(self):
        target = self.path / "both.json"
        result = self.run_recipe("--check", "--propose", str(target))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(target.exists())

    def test_pinned_reference_remains_unapproved(self):
        ref = statutory.load_reference()
        self.assertEqual(ref["review"]["status"], "PROPOSED")
        self.assertEqual(ref["review"]["review_state"], "UNREVIEWED")
        self.assertIs(ref["review"]["approved"], False)
        self.assertEqual(len(ref["nodes"]), 126)
        self.assertEqual(statutory.statutory_counts(ref),
                         {"INSTRUMENT": 1, "DIVISION": 7, "PROVISION": 75, "SUB_CLAUSE": 43})


if __name__ == "__main__":
    unittest.main(verbosity=2)
