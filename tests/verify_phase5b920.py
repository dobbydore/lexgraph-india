"""Native storage, deterministic builds and benchmark hold regression tests."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from pipelines import host_io
from pipelines.automation import cache, metrics, model_router, operations, pilot_guard, review_export
from pipelines.benchmark import benchmark_models, common, discover_models, long_context, reliability
from pipelines.cases import fetch_aws_sc


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def observe_close(self, operation, action):
        create = tempfile.NamedTemporaryFile
        publish = getattr(os, operation)
        opened = []

        def track(*a, **kw):
            opened.append(create(*a, **kw))
            return opened[-1]

        def check(source, dest):
            self.assertEqual(Path(opened[-1].name), source)
            self.assertTrue(opened[-1].closed)
            return publish(source, dest)

        with mock.patch.object(tempfile, "NamedTemporaryFile", side_effect=track), \
                mock.patch.object(os, operation, side_effect=check) as invoked:
            action()
            self.assertEqual(invoked.call_count, 1)

    def test_acquisition_closed_before_replace(self):
        path = self.base / "existing"
        path.write_bytes(b"old")
        self.observe_close("replace", lambda: fetch_aws_sc.write_atomic(path, b"new"))
        self.assertEqual(path.read_bytes(), b"new")
        self.assertEqual(list(self.base.iterdir()), [path])

    def test_export_closed_before_link(self):
        path = self.base / "review"
        self.observe_close("link", lambda: review_export.export_private(path, "one"))
        with self.assertRaises(FileExistsError):
            review_export.export_private(path, "two")
        self.assertEqual(path.read_bytes(), b"one")
        self.assertEqual(list(self.base.iterdir()), [path])

    def test_acquisition_fsync_failure_preserves_prior(self):
        path = self.base / "record"
        path.write_bytes(b"prior")
        with mock.patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError):
            fetch_aws_sc.write_atomic(path, b"new")
        self.assertEqual(path.read_bytes(), b"prior")
        self.assertEqual(list(self.base.iterdir()), [path])

    def test_permission_failure_never_publishes(self):
        with mock.patch.object(host_io, "private_fd", side_effect=PermissionError), \
                self.assertRaises(PermissionError):
            review_export.export_private(self.base / "record", "fixture")
        self.assertEqual(list(self.base.iterdir()), [])

    def test_file_lock_rejects_peer_then_releases(self):
        path = self.base / "lock"
        with path.open("a+b") as first, path.open("a+b") as second:
            with host_io.exclusive(first.fileno(), wait=False):
                with self.assertRaises(OSError), host_io.exclusive(second.fileno(), wait=False):
                    self.fail("second contender admitted")
            with host_io.exclusive(second.fileno(), wait=False):
                self.assertEqual(second.tell(), 0)

    def test_unavailable_metrics_are_unknown(self):
        with mock.patch.object(Path, "read_text", side_effect=FileNotFoundError), \
                mock.patch.object(os, "getloadavg", side_effect=OSError, create=True):
            snap = operations._vps(self.base)
        for key in ("ram_total_bytes", "ram_available_bytes", "ram_used_pct", "load_pct_of_cores"):
            self.assertIsNone(snap[key])
        self.assertEqual(snap["load_average"], dict.fromkeys(["1m", "5m", "15m"]))
        self.assertGreater(snap["disk_total_bytes"], 0)

    def test_linux_metrics(self):
        with mock.patch.object(Path, "read_text", return_value="MemTotal: 1024 kB\nMemAvailable: 256 kB"), \
                mock.patch.object(os, "getloadavg", return_value=(2, 1, 0), create=True):
            snap = operations._vps(self.base)
        self.assertEqual(snap["ram_used_pct"], 75.0)
        self.assertEqual(snap["load_average"]["1m"], 2)

    def test_cache_and_metric_connections_closed(self):
        original = sqlite3.connect
        held = []
        def capture(*a, **kw):
            held.append(original(*a, **kw))
            return held[-1]
        with mock.patch.object(sqlite3, "connect", side_effect=capture):
            cache.StageCache(self.base).stats()
            metrics.increment(self.base, "a")
            self.assertEqual(metrics.load(self.base)["a"], 1)
        self.assertGreaterEqual(len(held), 4)
        for db in held:
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")

    def test_hold_never_replaces(self):
        path = self.base / "hold"
        host_io.publish_hold(path, b"first")
        with self.assertRaises(FileExistsError):
            host_io.publish_hold(path, b"second")
        self.assertEqual(path.read_bytes(), b"first")
        self.assertEqual(list(self.base.iterdir()), [path])

    def test_benchmark_before_reservation_even_with_custom_client(self):
        request, reserve, quota = mock.Mock(), mock.Mock(), mock.Mock()
        fixture = benchmark_models.load_fixtures(None)[0]
        with pilot_guard.single_case(self.base, "CASE_TEST", "worker"):
            for fn in (None, request):
                with self.assertRaisesRegex(PermissionError, "BENCHMARK_LIVE_HOLD"):
                    benchmark_models.execute_task(model_id="synthetic", fixture=fixture,
                        mode="structured", out=self.base, quota=quota, timeout=1,
                        stop_file=self.base / "STOP", api_key="fixture", request_fn=fn,
                        reserve_fn=reserve)
        self.assertFalse(quota.mock_calls)
        request.assert_not_called()
        reserve.assert_not_called()
        self.assertEqual(list(self.base.iterdir()), [pilot_guard.marker(self.base)])

    def test_direct_api_never_calls_connect(self):
        callback = mock.Mock()
        for endpoint in ("generateContent", "countTokens", "models"):
            with self.assertRaisesRegex(PermissionError, "BENCHMARK_LIVE_HOLD"):
                common.api_request("POST", endpoint, "fixture", connect=callback)
        callback.assert_not_called()

    def test_pause_precedes_key_and_file_lookup(self):
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "fixture"}):
            with self.assertRaisesRegex(PermissionError, "BENCHMARK_LIVE_HOLD"):
                common.get_api_key()
            with self.assertRaisesRegex(PermissionError, "BENCHMARK_LIVE_HOLD"):
                common.read_key_from_env_file(self.base / "absent")

    def test_count_and_discovery_no_callback(self):
        callback = mock.Mock()
        with self.assertRaisesRegex(PermissionError, "BENCHMARK_LIVE_HOLD"):
            long_context.count_prompt_tokens("m", "p", "fixture", request_fn=callback)
        with self.assertRaisesRegex(PermissionError, "BENCHMARK_LIVE_HOLD"):
            discover_models.discover(key="fixture", out=self.base, connect=callback)
        callback.assert_not_called()

    def test_benchmark_launchers_before_output_or_ledger(self):
        options = dict(out=self.base / "new", catalogue_path=self.base / "missing", models=["m"])
        for run, extra in ((benchmark_models.run_benchmark, dict(fixtures=[])),
                           (long_context.run, dict(tiers=[1])), (reliability.run_reliability, {})):
            with self.assertRaisesRegex(PermissionError, "BENCHMARK_LIVE_HOLD"):
                run(**options, **extra)
        self.assertEqual(list(self.base.iterdir()), [])

    def test_catalogue_before_custom_opener(self):
        opener = mock.Mock()
        with self.assertRaisesRegex(PermissionError, "CATALOGUE_REFRESH_HOLD"):
            model_router.verify_catalogue(["m"], "fixture", self.base, opener=opener)
        opener.assert_not_called()
        self.assertEqual(list(self.base.iterdir()), [])
