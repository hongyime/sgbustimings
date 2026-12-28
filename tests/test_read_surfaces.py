import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = str(ROOT / "backend")

_saved_env = {}
backend_app = None


def setUpModule():
    global backend_app
    for key in ("DATABASE_URL", "REDIS_URL"):
        _saved_env[key] = os.environ.pop(key, None)
    sys.path.insert(0, BACKEND_DIR)
    sys.modules.pop("app", None)
    import app as fresh_app

    backend_app = fresh_app


def tearDownModule():
    sys.modules.pop("app", None)
    for key, value in _saved_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class _ScriptedCursor:
    """Answers each execute with the next scripted entry; records SQL."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.entry = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        entry = self.script.pop(0)
        if isinstance(entry, Exception):
            raise entry
        self.entry = entry

    def fetchone(self):
        return self.entry

    def fetchall(self):
        return self.entry


class _ScriptedConn:
    def __init__(self, script):
        self.cursor_obj = _ScriptedCursor(script)
        self.calls = self.cursor_obj.calls

    def cursor(self):
        return self.cursor_obj

    def close(self):
        pass


FIXED_NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def make_row(stop="54621", svc="71", snap="2026-12-21T11:44:14+00:00",
             eta="2026-12-21T11:50:14+00:00"):
    return {"snapshot_ts": snap, "stop_id": stop, "stop_name": "Blk 223",
            "service_no": svc, "seq": 1, "eta": eta,
            "vehicle_type": "DD", "load": "SEA"}


class _Base(unittest.TestCase):
    def setUp(self):
        self._orig = {name: getattr(backend_app, name)
                      for name in ("db_conn", "redis_client", "remote_latest_rows",
                                   "latest_rows", "_now_utc")}
        self.addCleanup(self._restore)
        backend_app.db_conn = lambda: None
        backend_app.redis_client = lambda: None
        backend_app.remote_latest_rows = lambda: []
        backend_app.latest_rows = lambda: []
        backend_app._now_utc = lambda: FIXED_NOW

    def _restore(self):
        for name, value in self._orig.items():
            setattr(backend_app, name, value)

    def _client(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("TestClient unavailable (httpx not installed)")
        return TestClient(backend_app.app)


class DispersionApiTests(_Base):
    def test_no_db_is_explicit_with_null_metadata(self):
        out = backend_app.dispersion("54621", "71")
        self.assertEqual(out["source"], "unavailable")
        self.assertEqual(out["hours"], [])
        self.assertTrue(out["insufficient_data"])
        self.assertEqual(out["hour_rows"], 0)
        self.assertEqual(out["valid_samples"], 0)
        self.assertIsNone(out["coverage"]["hour_share_with_dispersion"])
        self.assertIsNone(out["coverage"]["sample_share_valid"])
        self.assertIn("never zero", out["null_meaning"])

    def test_rows_preserve_nulls_and_report_honest_coverage(self):
        hour = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
        conn = _ScriptedConn([[
            (hour, 5, 4, 10.0, 5.0, 20.0, 28.0),
            (hour + timedelta(hours=1), 3, None, None, None, None, None),
            (hour + timedelta(hours=2), 2, 0, None, None, None, None),
            (hour + timedelta(hours=3), 1, 1, 7.0, None, 7.0, 7.0),
        ]])
        backend_app.db_conn = lambda: conn
        out = backend_app.dispersion("54621", "71")
        self.assertEqual(out["source"], "db")
        self.assertEqual(out["hour_rows"], 4)
        self.assertEqual(out["hours_with_dispersion"], 2)
        self.assertEqual(out["legacy_null_hours"], 1)
        self.assertEqual(out["zero_valid_hours"], 1)
        self.assertEqual(out["valid_samples"], 5)
        self.assertEqual(out["samples"], 11)
        self.assertEqual(out["coverage"]["hour_share_with_dispersion"], 0.5)
        self.assertEqual(out["coverage"]["sample_share_valid"], 0.455)
        legacy = out["hours"][1]
        self.assertIsNone(legacy["valid_samples"])
        self.assertFalse(legacy["dispersion_recorded"])
        self.assertIsNone(legacy["stddev_lead_minutes"])
        self.assertIsNone(legacy["coverage_share"])
        single = out["hours"][3]
        self.assertEqual(single["valid_samples"], 1)
        self.assertIsNone(single["stddev_lead_minutes"])
        self.assertEqual(single["p50_lead_minutes"], 7.0)
        self.assertEqual([h["valid_samples"] for h in out["hours"][1:3]], [None, 0])

    def test_query_is_stop_and_service_scoped_with_the_90_day_window(self):
        conn = _ScriptedConn([[]])
        backend_app.db_conn = lambda: conn
        out = backend_app.dispersion("54621", "71")
        sql, params = conn.calls[0]
        self.assertIn("stop_id = %s AND service_no = %s", sql)
        self.assertEqual(params[:2], ("54621", "71"))
        self.assertEqual(params[2], FIXED_NOW - timedelta(days=90))
        self.assertEqual(out["window_days"], 90)

    def test_requires_a_nonblank_service(self):
        client = self._client()
        self.assertEqual(client.get("/api/stops/54621/dispersion").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/dispersion?service=%20").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/dispersion?service=71").status_code, 200)


class ConsistencyLabTests(_Base):
    def _service_row(self, service, samples, hours=3, stops=2, legacy=1,
                     stddev_sum=None, p50_sum=None, p90_sum=None):
        stddev_sum = samples * 4.0 if stddev_sum is None else stddev_sum
        p50_sum = samples * 20.0 if p50_sum is None else p50_sum
        p90_sum = samples * 30.0 if p90_sum is None else p90_sum
        return (service, hours, legacy, samples, samples, stddev_sum,
                samples, p50_sum, samples, p90_sum, stops)

    def test_no_db_stays_in_collecting(self):
        out = backend_app.consistency(30)
        self.assertEqual(out["source"], "unavailable")
        self.assertEqual(out["coverage"]["state"], "collecting")
        self.assertEqual(out["rows"], [])
        self.assertEqual(out["coverage"]["samples"], 0)
        self.assertEqual(out["suppressed_services"], 0)

    def test_three_states_suppression_and_ranking(self):
        conn = _ScriptedConn([[
            self._service_row("3", 3),
            self._service_row("10", 10),
            self._service_row("71", 35, stddev_sum=35 * 2.0),
            self._service_row("72", 40, stddev_sum=40 * 8.0),
        ]])
        backend_app.db_conn = lambda: conn
        out = backend_app.consistency(30)
        self.assertEqual(out["source"], "db")
        self.assertEqual(out["coverage"]["state"], "rankings")
        self.assertEqual(out["coverage"]["collecting_services"], 1)
        self.assertEqual(out["coverage"]["preliminary_services"], 1)
        self.assertEqual(out["coverage"]["ranked_services"], 2)
        self.assertEqual(out["suppressed_services"], 1)
        services = [r["service_no"] for r in out["rows"]]
        self.assertNotIn("3", services)
        by = {r["service_no"]: r for r in out["rows"]}
        self.assertEqual(by["10"]["coverage_state"], "preliminary")
        self.assertIsNone(by["10"]["rank"])
        self.assertEqual(by["71"]["coverage_state"], "rankings")
        self.assertEqual(by["71"]["rank"], 1)
        self.assertEqual(by["72"]["rank"], 2)
        self.assertLess(by["71"]["relative_spread"], by["72"]["relative_spread"])
        for row in out["rows"]:
            self.assertGreaterEqual(row["samples"], out["min_score_samples"])
            self.assertIsNotNone(row["weighted_mean_stddev_minutes"])
        ranked = [r for r in out["rows"] if r["rank"] is not None]
        self.assertEqual([r["rank"] for r in ranked], list(range(1, len(ranked) + 1)))
        self.assertIn("30", out["methodology"])
        self.assertIn("not", out["methodology"])

    def test_preliminary_only_when_no_ranked_service(self):
        conn = _ScriptedConn([[self._service_row("10", 12)]])
        backend_app.db_conn = lambda: conn
        self.assertEqual(backend_app.consistency(7)["coverage"]["state"], "preliminary")

    def test_collecting_only_when_no_scored_service(self):
        conn = _ScriptedConn([[self._service_row("3", 2)]])
        backend_app.db_conn = lambda: conn
        out = backend_app.consistency(7)
        self.assertEqual(out["coverage"]["state"], "collecting")
        self.assertEqual(out["rows"], [])
        self.assertEqual(out["suppressed_services"], 1)

    def test_legacy_null_rows_are_counted_not_zeroed(self):
        conn = _ScriptedConn([[
            ("71", 0, 4, 0, 0, 0, 0, 0, 0, 0, 0),
        ]])
        backend_app.db_conn = lambda: conn
        out = backend_app.consistency(30)
        self.assertEqual(out["rows"], [])
        self.assertEqual(out["suppressed_services"], 1)

    def test_days_bounds(self):
        client = self._client()
        self.assertEqual(client.get("/api/consistency?days=0").status_code, 422)
        self.assertEqual(client.get("/api/consistency?days=366").status_code, 422)
        self.assertEqual(client.get("/api/consistency?days=7").status_code, 200)


class MonitoringTests(_Base):
    def test_no_db_no_git_is_all_unavailable_and_never_fabricated(self):
        out = backend_app.monitoring()
        self.assertEqual(out["source"], "unavailable")
        self.assertEqual(out["collection"]["status"], "unavailable")
        self.assertIsNone(out["collection"]["latest_snapshot"])
        self.assertEqual(out["rate_limit"]["status"], "unavailable")
        self.assertIsNone(out["rate_limit"]["signal"])
        self.assertIn("No rate-limit data is recorded", out["rate_limit"]["reason"])
        for section in ("database", "retention", "dispersion"):
            self.assertEqual(out[section]["status"], "unavailable")
            self.assertIn("DATABASE_URL", out[section]["reason"])

    def test_no_db_falls_back_to_git_freshness_only(self):
        backend_app.remote_latest_rows = lambda: [make_row()]
        out = backend_app.monitoring()
        self.assertEqual(out["source"], "git-data")
        self.assertEqual(out["collection"]["source"], "git-data")
        self.assertEqual(out["collection"]["status"], "fresh")
        self.assertEqual(out["collection"]["observed_stops"], 1)
        self.assertEqual(out["collection"]["arrivals_rows"], 1)
        self.assertEqual(out["database"]["status"], "unavailable")
        self.assertEqual(out["dispersion"]["status"], "unavailable")

    def _db_script(self, latest=None, hourly=None, sizes=None):
        latest = latest or (
            FIXED_NOW - timedelta(minutes=20), FIXED_NOW - timedelta(days=3),
            120, 400,
        )
        hourly = hourly or (
            FIXED_NOW - timedelta(days=89), FIXED_NOW - timedelta(hours=1),
            900, 700, 25000, FIXED_NOW - timedelta(hours=5),
        )
        sizes = sizes or (250_000_000, 120_000_000, 90_000_000)
        return [latest, hourly, sizes]

    def test_db_sections_report_freshness_coverage_size_retention_and_dispersion(self):
        conn = _ScriptedConn(self._db_script())
        backend_app.db_conn = lambda: conn
        out = backend_app.monitoring()
        self.assertEqual(out["source"], "db")
        collection = out["collection"]
        self.assertEqual(collection["status"], "fresh")
        self.assertEqual(collection["age_minutes"], 20.0)
        self.assertEqual(collection["observed_stops"], 400)
        self.assertEqual(collection["coverage_share"], round(400 / len(backend_app.registry_stops()), 3))
        self.assertEqual(out["database"]["db_size_bytes"], 250_000_000)
        self.assertEqual(out["retention"]["observed_retention_days"], 89.0)
        self.assertEqual(out["retention"]["rollup_last_run"]["status"], "unavailable")
        self.assertIn("Actions logs", out["retention"]["rollup_last_run"]["reason"])
        self.assertEqual(out["dispersion"]["status"], "accumulating")
        self.assertEqual(out["dispersion"]["rows_with_dispersion"], 700)
        self.assertEqual(out["dispersion"]["legacy_null_rows"], 200)
        self.assertEqual(out["dispersion"]["valid_samples"], 25000)
        self.assertEqual(out["dispersion"]["share_with_dispersion"], round(700 / 900, 3))
        self.assertIn("never backfilled", " ".join(out["dispersion"]["failure_paths"]))

    def test_old_snapshot_is_stale_and_old_dispersion_is_stalled(self):
        conn = _ScriptedConn(self._db_script(
            latest=(FIXED_NOW - timedelta(hours=30), FIXED_NOW - timedelta(days=10), 5, 0),
            hourly=(FIXED_NOW - timedelta(days=89), FIXED_NOW - timedelta(hours=30),
                    10, 10, 80, FIXED_NOW - timedelta(days=10)),
        ))
        backend_app.db_conn = lambda: conn
        out = backend_app.monitoring()
        self.assertEqual(out["collection"]["status"], "stale")
        self.assertEqual(out["dispersion"]["status"], "stalled")
        self.assertEqual(out["dispersion"]["days_since_dispersion"], 10.0)

    def test_empty_db_is_empty_not_zero_filled(self):
        conn = _ScriptedConn(self._db_script(
            latest=(None, None, 0, 0), hourly=(None, None, 0, 0, 0, None),
            sizes=(0, 0, 0)))
        backend_app.db_conn = lambda: conn
        out = backend_app.monitoring()
        self.assertEqual(out["collection"]["status"], "empty")
        self.assertIsNone(out["collection"]["latest_snapshot"])
        self.assertIsNone(out["collection"]["age_minutes"])
        self.assertEqual(out["retention"]["status"], "empty")
        self.assertEqual(out["dispersion"]["status"], "no_data")
        self.assertIsNone(out["dispersion"]["share_with_dispersion"])

    def test_query_failure_is_an_explicit_error_path(self):
        script = self._db_script()
        script[1] = RuntimeError("connection lost")
        conn = _ScriptedConn(script)
        backend_app.db_conn = lambda: conn
        out = backend_app.monitoring()
        self.assertEqual(out["database"]["status"], "error")
        self.assertEqual(out["retention"]["status"], "error")
        self.assertEqual(out["dispersion"]["status"], "error")
        self.assertIn("RuntimeError", out["database"]["reason"])
        self.assertEqual(out["collection"]["status"], "error")
        self.assertEqual(out["rate_limit"]["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
