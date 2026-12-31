"""Offline regression cases for the review, worker and publication boundaries."""
import contextlib
import copy
import datetime as dt
import hashlib
import io
import os
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from pipelines.automation.pilot_guard import single_case
from unittest.mock import patch

from pipelines.automation import (agents, audit_replay, evidence_index as ei,
                                  indexed, metadata, preflight, quota, review_export, worker)
from pipelines.automation import review_readiness
from pipelines.cases import review
from tests import verify_evidence_index as v

ROOT = Path(__file__).resolve().parents[1]
CID = v.CASE["id"]


class PrivateFixture(unittest.TestCase):
    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.root = Path(store.name)


class EvidenceBoundary(unittest.TestCase):
    def test_wrong_page_rejected_even_with_updated_digest(self):
        idx = v.build_index()
        idx["blocks"][0]["page"] = 99
        idx["index_sha256"] = ei._index_digest(idx["blocks"])
        with self.assertRaises(ValueError):
            ei.validate_index(idx, CID, v.CACHE["source_sha256"], v.CACHE["text_sha256"])

    def test_reordered_pages(self):
        with self.assertRaises(ValueError):
            ei.build_index(CID, "a"*64, "b"*64, list(reversed(v.CACHE["pages"])))

    def test_wrong_day_and_wrong_year_rejected(self):
        for wrong in ("2000-01-15", "2000-01-06", "1999-01-05", "2000-02-05"):
            with self.subTest(wrong=wrong), self.assertRaises(ei.EvidenceError):
                ei.select_date_evidence(v.build_index(), wrong)

    def test_common_surname_cannot_identify_judge(self):
        self.assertFalse(ei.name_supported("A. B. Example", "B. C. Example, J."))
        self.assertTrue(ei.name_supported("A. B. Example", "A.B. Example, J."))

    def test_spec_and_cache_identity_checked_separately(self):
        for position in (1, 2):
            job = copy.deepcopy(v.JOB)
            job[position]["case_id"] = "CASE_OTHER_OTHER"
            with self.assertRaises(ValueError):
                metadata.preflight_job(job, CID)

    def test_skipped_guards_are_not_success(self):
        proc = subprocess.CompletedProcess([], 0, "", "Ran 7 tests in 0.9s\n\nOK (skipped=1)\n")
        with patch.object(preflight.subprocess, "run", return_value=proc):
            self.assertFalse(preflight._verify_suite(ROOT, "stub", Path(__file__).name, "GUARD", 2)["passed"])


class QueueBoundary(PrivateFixture):
    def setUp(self):
        super().setUp()
        self.queue = worker.JobStore(self.root)
        self.addCleanup(self.queue.close)
        self.t = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        self.key, _ = self.queue.enqueue(CID, "revision", lane="inference", max_attempts=1, now=self.t)

    def test_no_handler_cannot_consume_work(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(worker.main(["--folder", str(self.root), "--once"]), 2)
        self.assertEqual(self.queue.get(self.key)["state"], "PENDING")

    def test_expired_owner_cannot_mutate_before_reclaim(self):
        self.queue.claim("old", lease_seconds=3, now=self.t)
        deadline = self.t + dt.timedelta(seconds=3)
        for name, args in (("heartbeat", ()), ("set_state", ("WRITING",)), ("checkpoint", ({},)),
                           ("complete", ({},)), ("flag", ("flag",)), ("fail", ("fail",)),
                           ("retry_later", ("retry", 5)), ("requeue", ())):
            with self.subTest(method=name):
                self.assertFalse(getattr(self.queue, name)(self.key, "old", *args, now=deadline))
        self.assertEqual(self.queue.get(self.key)["state"], "PREPROCESSING")

    def test_recovery_does_not_create_bonus_attempts(self):
        self.queue.claim("old", lease_seconds=3, now=self.t)
        deadline = self.t + dt.timedelta(seconds=3)
        self.assertEqual(self.queue.recover_expired(deadline), 1)
        self.assertIsNone(self.queue.claim("new", now=deadline))
        self.assertEqual(self.queue.get(self.key)["state"], "FAILED")

    def test_bad_attempt_limit(self):
        with self.assertRaises(ValueError):
            self.queue.enqueue(CID, "other", max_attempts=0)


    def test_custom_key_cannot_join_two_cases(self):
        self.queue.enqueue(CID, "revision-2", key="same")
        with self.assertRaisesRegex(ValueError, "JOB_KEY_IDENTITY_CONFLICT"):
            self.queue.enqueue("CASE_OTHER_CASE", "revision-2", key="same")


class CatalogIntegrity(PrivateFixture):
    def test_returned_mutation_does_not_taint_cache(self):
        case = "CASE_1989_SC_ITC_GEORGE_JOSEPH"
        entry = metadata.record_for(case)
        entry["metadata_evidence"].clear()
        self.assertTrue(metadata.record_for(case)["metadata_evidence"])

    def test_file_replacement_and_removal_are_observed(self):
        path = self.root / "corrections.json"
        path.write_bytes(metadata.CORRECTIONS.read_bytes())
        self.assertEqual(len(metadata.load_catalog(corrections_path=path)), 50)
        path.write_text('{"cases":{}, "cases":{}}')
        with self.assertRaisesRegex(ValueError, "DUPLICATE_CATALOG_FIELD"):
            metadata.load_catalog(corrections_path=path)
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            metadata.load_catalog(corrections_path=path)

    def test_case_collisions_cannot_shadow_existing_rows(self):
        path = self.root / "catalog.json"
        data = json.loads(metadata.MANIFEST.read_text())
        data["cases"].append(data["cases"][0])
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "DUPLICATE_CATALOG_CASE"):
            metadata.load_catalog(manifest_path=path)


class Limits(PrivateFixture):
    def test_bad_config_no_fallback(self):
        config = self.root / "quota-config.json"
        for text in ("[", "[]", '{"target_fraction":1.1}'):
            config.write_text(text)
            with self.assertRaises(ValueError):
                quota.QuotaManager(self.root)
            self.assertEqual(config.read_text(), text)

    def test_zero_is_disabled(self):
        (self.root / "quota-config.json").write_text('{"shared":{"requests_per_day":0}}')
        manager = quota.QuotaManager(self.root, day_limit_override=100)
        self.assertEqual(manager.reserve("key", "writer"), "DAILY_LIMIT")

    def test_cli_cannot_increase_configured_maximum(self):
        self.assertEqual(quota.QuotaManager(self.root, day_limit_override=100)
                         .shared_limit("requests_per_day"), 8)

    def test_negative_and_nonfinite_cost(self):
        manager = quota.QuotaManager(self.root)
        for value in (-1.0, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                manager.reserve("test", "writer", est_cost_inr=value)
        self.assertEqual(manager.shared_usage()["used_today"], 0)

    def test_merge_legacy_calls_and_physical_retries(self):
        manager = quota.QuotaManager(self.root)
        day = manager.day_key()
        data = {"events": {k: {"day": day, "provider_day":day, "model":"offline"}
                           for k in ("base", "retry")},
                "calls": {k: {"day": day} for k in ("base", "legacy")}, "ledgers": [], "spend":0}
        with patch.object(manager, "_aggregate", return_value=data):
            snapshot = manager.shared_usage()
        self.assertEqual(snapshot["used_today"], 3)
        self.assertEqual(snapshot["used_today_by_utc_day"][day], 3)


class ReadOnlyReplay(PrivateFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(single_case(self.root, CID, "cli"))
        v.write_verification(self.root)
        self.model = v.IndexedProcessTests.FakeModel(v.build_index())
        tasks = agents.Tasks(self.root, ["gemini-3.5-flash-lite", "gemini-3.8-flash"],
                             limit=4, client=self.model)
        indexed.process_indexed(v.JOB, tasks, None, self.root, CID)
        self.history = self.root / "audit-history" / (CID+".jsonl")
        self.accept = self.root / "evidence-audit.jsonl"

    def replay(self):
        return audit_replay.recover(v.JOB, self.root, CID)

    def test_success_read_only_without_human_approval(self):
        before = self.history.read_bytes()
        rec = self.replay()
        self.assertEqual(rec["mode"], "HASH_BOUND")
        self.assertFalse(rec["publication_eligible"])
        self.assertEqual(len(rec["checks"]), 9)
        self.assertEqual(len(rec["claims"]), 4)
        self.assertEqual(self.history.read_bytes(), before)
        self.assertEqual(self.model.calls, ["writer", "auditor"])

    def test_replay_requires_original_draft(self):
        next((self.root / "private-drafts").glob("*.json")).unlink()
        with self.assertRaises(ValueError):
            self.replay()

    def test_no_earlier_success_fallback(self):
        original = self.history.read_text()
        stale = json.loads(original)
        stale["draft_sha256"] = "a"*64
        self.history.write_text(original+"\n"+json.dumps(stale)+"\n")
        with self.assertRaises(ValueError):
            self.replay()

    def test_audit_reason_changed(self):
        entry = json.loads(self.history.read_text())
        entry["answer"]["checks"][-1]["reason"] = "Different review rationale"
        self.history.write_text(json.dumps(entry))
        with self.assertRaisesRegex(ValueError, "RECEIPT_MISMATCH"):
            self.replay()

    def test_cross_case_history(self):
        entry = json.loads(self.history.read_text())
        entry["case_id"] = "CASE_OTHER_CASE"
        self.history.write_text(json.dumps(entry))
        with self.assertRaisesRegex(ValueError, "CROSS_CASE"):
            self.replay()

    def test_ambiguous_acceptance(self):
        original = self.accept.read_text()
        row = next(json.loads(s) for s in original.splitlines() if json.loads(s)["event"] == "ACCEPTED")
        row["writer_model"] = "other"
        self.accept.write_text(original+"\n"+json.dumps(row))
        with self.assertRaisesRegex(ValueError, "AMBIGUOUS"):
            self.replay()

    def test_duplicate_keys_rejected(self):
        self.history.write_text('{"case_id":"A","case_id":"B"}')
        with self.assertRaisesRegex(ValueError, "DUPLICATE"):
            self.replay()

    def test_legacy_is_labelled_separately(self):
        receipt = self.replay()["receipt"]
        for path in (self.history, self.accept):
            rows = [json.loads(s) for s in path.read_text().splitlines()]
            for row in rows:
                row.pop("receipt_version", None)
                for k in receipt:
                    if k != "draft_sha256":
                        row.pop(k, None)
            path.write_text("".join(json.dumps(r)+"\n" for r in rows))
        self.assertEqual(self.replay()["mode"], "LEGACY_CORROBORATED")

    def test_untrusted_markdown_and_source_text_are_escaped(self):
        rec = self.replay()
        claim = rec["claims"][0]
        claim["summary"] = "<b>changed</b>"
        rec["blocks"][claim["evidence_ids"][0]]["text"] = "</blockquote><script>"
        result = review_export.render_claim(claim, rec)
        self.assertIn("&lt;b&gt;changed", result)
        self.assertNotIn("<script>", result)

    def test_unknown_input_html_rejected(self):
        with self.assertRaises(ValueError):
            review_export.render(b"<script>untrusted</script>")

    def test_export_does_not_overwrite(self):
        output = self.root / "review.html"
        review_export.export_private(output, "first")
        with self.assertRaises(FileExistsError):
            review_export.export_private(output, "second")
        self.assertEqual(output.read_text(), "first")
        if os.name == "nt":
            from pipelines.host_io import verify_windows_private
            verify_windows_private(output)
        else:
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)


class OfflineReadiness(PrivateFixture):
    def test_existing_and_terminal_records_are_excluded(self):
        for cid in review_export.CASES:
            classified = review_readiness.classify({"id": cid, "state": "SOURCE_VERIFIED"}, {}, self.root)
            expected = "TERMINAL_REVIEW" if cid == review_export.MAC else "PRIOR_MACHINE_REVIEW"
            self.assertEqual(classified["decision"], expected)

    def test_exactly_one_bucket_for_each_real_registry_id(self):
        cases = review.read_json(review.REGISTRY)["cases"]
        rows = [{"id": case["id"], "state": "UNREVIEWED"} for case in cases]
        result = review_readiness.inventory(rows, {}, self.root)
        self.assertEqual(sum(result["counts"].values()), 50)
        self.assertEqual(result["central_inland"]["decision"], "SOURCE_BLOCKED")
        self.assertFalse(result["generation_authorized"])
        with self.assertRaises(ValueError):
            review_readiness.inventory(rows[:-1] + [rows[0]], {}, self.root)

    def test_initial_size_gate_is_distinct_from_source_verified(self):
        row = {"id": CID, "state": "SOURCE_VERIFIED"}
        job = copy.deepcopy(v.JOB)
        job[2]["pages"][0]["text"] += "x"*agents.MAX_INPUT
        result = review_readiness.classify(row, {CID: job}, self.root)
        self.assertEqual(result["decision"], "SIZE_BLOCKED")
        self.assertGreater(result["packet_bytes"], agents.MAX_INPUT)

    def test_failed_screen_does_not_start_a_task(self):
        row = {"id": CID, "state": "SOURCE_VERIFIED"}
        with patch.object(review_readiness.privacy, "screen_packet",
                          side_effect=review_readiness.privacy.ScreenBlocked(["PRIVATE"])):
            result = review_readiness.classify(row, {CID:v.JOB}, self.root)
        self.assertEqual(result["decision"], "PRIVACY_REVIEW")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_conflicting_extractions_remain_quarantined_in_either_order(self):
        acquired = {"case_id": CID, "status":"ACQUIRED", "document_sha256": "a"*64,
                    "text_sha256":"b"*64, "page_count":2, "extraction_version":"v1"}
        for other in (dict(acquired, text_sha256="c"*64), dict(acquired, status="QUARANTINED"),
                      dict(acquired, page_count=3), dict(acquired, extraction_version="v2")):
            files = []
            for i, record in enumerate((acquired, other)):
                path = self.root / f"{i}.json"
                path.write_text(json.dumps({"cases": [record]}))
                files.append(path)
            for sequence in (files, files[::-1]):
                self.assertEqual(review.read_acquisition(self.root, sequence)[CID]["status"], "QUARANTINED")


class Publication(PrivateFixture):
    def setUp(self):
        super().setUp()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            self.db.executescript(path.read_text())
        for name in ("REL_PILOT_1", "activate_rel_pilot_1", "REL_PILOT_2",
                     "activate_rel_pilot_2", "rollback_rel_pilot_1"):
            self.db.executescript((ROOT/"build"/"pilot"/"sql"/(name+".sql")).read_text())

    def test_real_release_lifecycle(self):
        self.assertEqual(self.db.execute("SELECT release_id FROM active_release").fetchone()[0], "REL_PILOT_1")
        for name in ("REL_SEED_STATUTES_1", "activate_rel_seed_statutes_1"):
            self.db.executescript((ROOT/"build"/"seed"/"sql"/(name+".sql")).read_text())
        self.assertEqual(self.db.execute("SELECT release_id FROM active_release").fetchone()[0],
                         "REL_SEED_STATUTES_1")

    def test_immutable_files(self):
        for group in ("pilot", "seed"):
            objects = list((ROOT/"build"/group/"r2").rglob("*.json"))
            self.assertTrue(objects)
            for path in objects:
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), path.stem)

    def test_no_active_pointer_deletion(self):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "ACTIVATION_REQUIRES"):
            self.db.execute("DELETE FROM active_release")

    def test_new_release_must_be_staged(self):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "START_STAGED"):
            self.db.execute("INSERT INTO releases(release_id,status,coverage_notice) VALUES ('TEST','PUBLISHED','t')")

    def test_release_members_cannot_move(self):
        self.db.execute("INSERT INTO releases(release_id,coverage_notice) VALUES ('PROBE','test')")
        cols = ",".join(r[1] for r in self.db.execute("PRAGMA table_info(release_nodes)") if r[1] != "release_id")
        self.db.execute(f"INSERT INTO release_nodes SELECT 'PROBE', {cols} FROM release_nodes "
                        "WHERE release_id='REL_PILOT_1' AND node_type='INSTRUMENT'")
        self.db.execute("INSERT INTO release_manifests SELECT 'PROBE', instrument_id, r2_key, manifest_hash "
                        "FROM release_manifests WHERE release_id='REL_PILOT_1'")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "MEMBERSHIP_IMMUTABLE"):
            self.db.execute("UPDATE release_manifests SET release_id='REL_PILOT_2' WHERE release_id='PROBE'")


if __name__ == "__main__":
    unittest.main()
