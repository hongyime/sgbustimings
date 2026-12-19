import gzip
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


class _FakeCursor:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        pass

    def fetchall(self):
        return []

    def fetchone(self):
        return (0,)


class _FakeConn:
    def cursor(self):
        return _FakeCursor()

    def close(self):
        pass


class _RaisingRedis:
    def get(self, key):
        raise ConnectionError("redis down")

    def setex(self, *args):
        pass


class _CorruptRedis:
    def get(self, key):
        return "not-json{"

    def setex(self, *args):
        pass


class _RowsCursor:
    def __init__(self, rows_per_call):
        self.rows_per_call = list(rows_per_call)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        pass

    def fetchall(self):
        return self.rows_per_call.pop(0) if self.rows_per_call else []


class _RowsConn:
    def __init__(self, rows_per_call):
        self.cursor_obj = _RowsCursor(rows_per_call)

    def cursor(self):
        return self.cursor_obj

    def close(self):
        pass


class _MemoryRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, ttl, value):
        self.store[key] = value


FIXED_NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


class _ServiceCursor:
    """In-memory stand-in that answers per (stop, service) and records SQL."""

    def __init__(self, arrivals, hourly, calls):
        self.arrivals = arrivals
        self.hourly = hourly
        self.calls = calls
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        service = params[1]
        self.rows = self.arrivals.get(service, []) if "FROM arrivals" in sql else self.hourly.get(service, [])

    def fetchall(self):
        return self.rows


class _ServiceConn:
    def __init__(self, arrivals, hourly):
        self.calls = []
        self.cursor_obj = _ServiceCursor(arrivals, hourly, self.calls)

    def cursor(self):
        return self.cursor_obj

    def close(self):
        pass



def make_row(stop="54621", svc="71", snap="2026-12-14T13:44:14+00:00",
             eta="2026-12-14T13:50:14+00:00"):
    return {"snapshot_ts": snap, "stop_id": stop, "stop_name": "Blk 223",
            "service_no": svc, "seq": 1, "eta": eta,
            "vehicle_type": "DD", "load": "SEA"}


class BackendFallbackTests(unittest.TestCase):
    def setUp(self):
        self._orig = {name: getattr(backend_app, name)
                      for name in ("db_conn", "redis_client", "remote_latest_rows",
                                   "latest_rows", "fetch_remote", "stop_area_map",
                                   "_now_utc")}
        self.addCleanup(self._restore)
        backend_app.db_conn = lambda: None
        backend_app.redis_client = lambda: None
        backend_app._remote_cache.clear()

    def _restore(self):
        for name, value in self._orig.items():
            setattr(backend_app, name, value)

    def test_arrivals_prefers_remote_git_data_over_local_file(self):
        remote = [make_row(eta="2026-12-14T13:50:14+00:00")]
        local = [make_row(eta="2026-12-14T00:26:22+00:00")]
        backend_app.remote_latest_rows = lambda: remote
        backend_app.latest_rows = lambda: local
        out = backend_app.arrivals("54621")
        self.assertEqual(out["source"], "git-data")
        self.assertEqual(out["arrivals"][0]["eta"], "2026-12-14T13:50:14+00:00")

    def test_arrivals_falls_back_to_local_when_remote_empty(self):
        backend_app.remote_latest_rows = lambda: []
        backend_app.latest_rows = lambda: [make_row()]
        out = backend_app.arrivals("54621")
        self.assertEqual(out["source"], "latest.json")
        self.assertEqual(len(out["arrivals"]), 1)

    def test_stats_latest_snapshot_is_max_not_first(self):
        backend_app.remote_latest_rows = lambda: [
            make_row(snap="2026-12-14T01:00:00+00:00"),
            make_row(snap="2026-12-14T22:17:06+00:00")]
        backend_app.latest_rows = lambda: []
        self.assertEqual(backend_app.stats()["latest_snapshot"], "2026-12-14T22:17:06+00:00")

    def test_history_and_stats_fall_through_when_db_empty(self):
        backend_app.db_conn = lambda: _FakeConn()
        backend_app.remote_latest_rows = lambda: [make_row()]
        backend_app.latest_rows = lambda: []
        backend_app.fetch_remote = lambda path, ttl=300.0: None
        hist = backend_app.history("54621", None, 7)
        self.assertEqual(hist["source"], "git-rollups")
        self.assertEqual(len(hist["rows"]), 1)
        stats = backend_app.stats()
        self.assertEqual(stats["source"], "git-data")
        self.assertEqual(stats["arrivals"], 1)

    def test_stats_prefers_remote(self):
        backend_app.remote_latest_rows = lambda: [
            make_row(), make_row(stop="01012", svc="10")]
        backend_app.latest_rows = lambda: [make_row()]
        out = backend_app.stats()
        self.assertEqual(out["source"], "git-data")
        self.assertEqual((out["stops"], out["services"], out["arrivals"]), (2, 2, 2))

    def test_history_git_mode_combines_remote_latest_and_rollup(self):
        today = datetime.now(timezone.utc).date().isoformat()
        csv_text = (
            "stop_id,service_no,hour,samples,avg_lead_minutes,max_lead_minutes\n"
            f"54621,71,{today}T04:00:00+00:00,4,7.5,11.0\n"
            f"01012,10,{today}T04:00:00+00:00,2,5.0,6.0\n"
        )
        gz = gzip.compress(csv_text.encode("utf-8"))
        backend_app.fetch_remote = (
            lambda path, ttl=300.0: gz if path == f"rollups/{today}.csv.gz" else None)
        backend_app.remote_latest_rows = lambda: [make_row()]
        backend_app.latest_rows = lambda: [make_row(eta="2026-12-14T00:26:22+00:00")]
        out = backend_app.history("54621", "71", 7)
        self.assertEqual(out["source"], "git-rollups")
        rolled = [r for r in out["rows"] if r.get("rolled_up")]
        self.assertEqual(len(rolled), 1)
        self.assertEqual(rolled[0]["snapshot_ts"], f"{today}T04:00:00+00:00")
        self.assertTrue(rolled[0]["eta"].startswith(f"{today}T04:07:30"))
        raw = [r for r in out["rows"] if not r.get("rolled_up")]
        self.assertEqual(len(raw), 1)  # remote latest only, stale local ignored

    def test_arrivals_falls_through_when_redis_get_raises(self):
        backend_app.redis_client = lambda: _RaisingRedis()
        backend_app.remote_latest_rows = lambda: [make_row()]
        backend_app.latest_rows = lambda: []
        out = backend_app.arrivals("54621")
        self.assertEqual(out["source"], "git-data")
        self.assertEqual(len(out["arrivals"]), 1)

    def test_arrivals_falls_through_when_redis_value_corrupt(self):
        backend_app.redis_client = lambda: _CorruptRedis()
        backend_app.remote_latest_rows = lambda: [make_row()]
        backend_app.latest_rows = lambda: []
        out = backend_app.arrivals("54621")
        self.assertEqual(out["source"], "git-data")
        self.assertEqual(len(out["arrivals"]), 1)

    def test_explorer_no_db_is_explicit_and_never_uses_live_data(self):
        backend_app.stop_area_map = lambda: {}
        backend_app.remote_latest_rows = lambda: [make_row()]
        backend_app.latest_rows = lambda: [make_row()]
        out = backend_app.explorer(7)
        self.assertEqual(out["source"], "unavailable")
        self.assertTrue(out["insufficient_data"])
        self.assertEqual(len(out["areas"]), len(backend_app.planning_areas()))
        self.assertTrue(all(a["distinct_services"] == 0 and a["confidence"] == "none"
                            for a in out["areas"]))

    def test_explorer_counts_distinct_services_per_area(self):
        codes = [a["code"] for a in backend_app.planning_areas()[:2]]
        backend_app.stop_area_map = lambda: {"S1": codes[0], "S2": codes[0], "S3": codes[1]}
        ts = datetime.fromisoformat
        backend_app.db_conn = lambda: _RowsConn([
            [("S1", "71", ts("2026-12-01T00:00:00+00:00"), ts("2026-12-02T00:00:00+00:00")),
             ("S2", "71", ts("2026-12-01T06:00:00+00:00"), ts("2026-12-03T00:00:00+00:00")),
             ("S2", "262", ts("2026-12-02T00:00:00+00:00"), ts("2026-12-02T08:00:00+00:00")),
             ("S3", "10", ts("2026-12-05T00:00:00+00:00"), ts("2026-12-05T01:00:00+00:00")),
             ("S4", "99", ts("2026-12-05T00:00:00+00:00"), ts("2026-12-05T01:00:00+00:00"))],
            [],
        ])
        out = backend_app.explorer(30)
        self.assertEqual(out["source"], "db")
        by = {a["code"]: a for a in out["areas"]}
        self.assertEqual(by[codes[0]]["distinct_services"], 2)
        self.assertEqual(by[codes[0]]["observed_stops"], 2)
        self.assertEqual(by[codes[0]]["first_observation"], "2026-12-01T00:00:00+00:00")
        self.assertEqual(by[codes[0]]["last_observation"], "2026-12-03T00:00:00+00:00")
        self.assertIn(by[codes[0]]["confidence"], ("high", "medium"))
        self.assertEqual(by[codes[1]]["distinct_services"], 1)
        self.assertEqual(out["excluded_service_rows"], 1)
        empty = [a for a in out["areas"] if a["code"] not in codes[:2]]
        self.assertEqual(empty[0]["confidence"], "none")

    def test_explorer_second_call_served_from_redis(self):
        calls = []
        ts = datetime.fromisoformat("2026-12-01T00:00:00+00:00")

        def fake_db():
            calls.append(1)
            return _RowsConn([[("S1", "71", ts, ts)], []])

        backend_app.stop_area_map = lambda: {"S1": backend_app.planning_areas()[0]["code"]}
        backend_app.db_conn = fake_db
        memory_redis = _MemoryRedis()
        backend_app.redis_client = lambda: memory_redis
        first = backend_app.explorer(30)
        second = backend_app.explorer(30)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)

    def test_explorer_rejects_unsupported_days(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            backend_app.explorer(8)

    def test_history_second_call_served_from_redis(self):
        fake = _MemoryRedis()
        backend_app.redis_client = lambda: fake
        backend_app.remote_latest_rows = lambda: []
        backend_app.latest_rows = lambda: []
        calls = []

        def fake_remote(path, ttl=300.0):
            calls.append(path)
            return None

        backend_app.fetch_remote = fake_remote
        first = backend_app.history("54621", "71", 30)
        fetches_after_first = len(calls)
        second = backend_app.history("54621", "71", 30)
        self.assertEqual(first, second)
        self.assertEqual(fetches_after_first, 30)
        self.assertEqual(len(calls), fetches_after_first)

    def _fix_now(self):
        backend_app._now_utc = lambda: FIXED_NOW

    def _lead_rows(self, day, lead, count=1):
        snap = day.replace(hour=8, minute=0, second=0, microsecond=0)
        return [(snap, snap + timedelta(minutes=lead)) for _ in range(count)]

    def test_trend_no_db_is_explicit_and_never_uses_live_data(self):
        self._fix_now()
        calls = []
        backend_app.remote_latest_rows = lambda: calls.append("remote") or [make_row()]
        backend_app.latest_rows = lambda: calls.append("local") or [make_row()]
        out = backend_app.trend("54621", "71")
        self.assertEqual(calls, [])
        self.assertEqual(out["source"], "unavailable")
        self.assertEqual(out["service"], "71")
        self.assertTrue(out["insufficient_data"])
        self.assertIsNone(out["direction"])
        self.assertEqual(out["samples"], 0)
        self.assertEqual(len(out["buckets"]), 7)
        self.assertTrue(all(
            b["samples"] == 0 and b["raw_samples"] == 0 and b["rollup_samples"] == 0
            and b["weighted_avg_lead_minutes"] is None for b in out["buckets"]))

    def test_trend_buckets_are_seven_utc_days_oldest_first(self):
        self._fix_now()
        out = backend_app.trend("54621", "71")
        self.assertEqual(
            [b["date"] for b in out["buckets"]],
            ["2026-12-13", "2026-12-14", "2026-12-15", "2026-12-16",
             "2026-12-17", "2026-12-18", "2026-12-19"])

    def test_trend_weights_rollups_and_reports_raw_vs_rollup_coverage(self):
        self._fix_now()
        arrivals = self._lead_rows(FIXED_NOW, 10) + self._lead_rows(FIXED_NOW, 20)
        arrivals += [
            (FIXED_NOW, FIXED_NOW - timedelta(minutes=5)),
            (FIXED_NOW, FIXED_NOW + timedelta(minutes=181)),
        ]
        hourly_hour = datetime(2026, 12, 13, 16, 30, tzinfo=timezone.utc).astimezone(
            timezone(timedelta(hours=8)))
        hourly = [(hourly_hour, 4, 30.0), (FIXED_NOW, 2, 200.0)]
        backend_app.db_conn = lambda: _ServiceConn({"71": arrivals}, {"71": hourly})
        out = backend_app.trend("54621", "71")
        self.assertEqual(out["source"], "db")
        by_day = {b["date"]: b for b in out["buckets"]}
        today = by_day["2026-12-19"]
        self.assertEqual(
            (today["samples"], today["raw_samples"], today["rollup_samples"]), (2, 2, 0))
        self.assertEqual(today["weighted_avg_lead_minutes"], 15.0)
        earlier = by_day["2026-12-13"]
        self.assertEqual(
            (earlier["samples"], earlier["raw_samples"], earlier["rollup_samples"]), (4, 0, 4))
        self.assertEqual(earlier["weighted_avg_lead_minutes"], 30.0)
        self.assertEqual((out["samples"], out["raw_samples"], out["rollup_samples"]), (6, 2, 4))

    def test_trend_never_mixes_services(self):
        self._fix_now()
        arrivals = {"71": self._lead_rows(FIXED_NOW, 10),
                    "10": self._lead_rows(FIXED_NOW, 100, count=3)}
        hourly = {"71": [(FIXED_NOW, 2, 40.0)],
                  "10": [(FIXED_NOW, 8, 120.0)]}
        conn = _ServiceConn(arrivals, hourly)
        backend_app.db_conn = lambda: conn
        out = backend_app.trend("54621", "71")
        self.assertEqual(out["service"], "71")
        self.assertEqual((out["samples"], out["raw_samples"], out["rollup_samples"]), (3, 1, 2))
        self.assertEqual(out["buckets"][-1]["weighted_avg_lead_minutes"], 30.0)
        for sql, params in conn.calls:
            self.assertIn("service_no = %s", sql)
            self.assertEqual(params[:2], ("54621", "71"))
        other = backend_app.trend("54621", "10")
        self.assertEqual(other["samples"], 11)
        self.assertEqual(other["buckets"][-1]["weighted_avg_lead_minutes"],
                         round((300 + 960) / 11, 2))

    def test_trend_direction_gate_needs_20_samples_and_2_buckets(self):
        self._fix_now()
        day1 = FIXED_NOW - timedelta(days=1)
        backend_app.db_conn = lambda: _ServiceConn(
            {"71": self._lead_rows(day1, 10, count=10)}, {"71": []})
        out = backend_app.trend("54621", "71")
        self.assertTrue(out["insufficient_data"])
        self.assertIsNone(out["direction"])

        backend_app.db_conn = lambda: _ServiceConn(
            {"71": self._lead_rows(day1, 10, count=18) + self._lead_rows(FIXED_NOW, 90)},
            {"71": []})
        out = backend_app.trend("54621", "71")
        self.assertEqual(out["samples"], 19)
        self.assertTrue(out["insufficient_data"])
        self.assertIsNone(out["direction"])

        backend_app.db_conn = lambda: _ServiceConn(
            {"71": self._lead_rows(FIXED_NOW, 10, count=20)}, {"71": []})
        out = backend_app.trend("54621", "71")
        self.assertEqual(out["bucket_count"], 1)
        self.assertTrue(out["insufficient_data"])
        self.assertIsNone(out["direction"])

        backend_app.db_conn = lambda: _ServiceConn(
            {"71": self._lead_rows(day1, 10, count=10) + self._lead_rows(FIXED_NOW, 20, count=10)},
            {"71": []})
        out = backend_app.trend("54621", "71")
        self.assertFalse(out["insufficient_data"])
        self.assertEqual(out["direction"], "rising")
        self.assertEqual(out["slope_minutes_per_day"], 10.0)

    def _trend_client(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("TestClient unavailable (httpx not installed)")
        return TestClient(backend_app.app)

    def test_trend_requires_a_nonblank_service(self):
        client = self._trend_client()
        self.assertEqual(client.get("/api/stops/54621/trend").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/trend?service=").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/trend?service=%20").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/trend?service=71").status_code, 200)

    def test_frequency_no_db_is_explicit_and_never_uses_live_data(self):
        self._fix_now()
        calls = []
        backend_app.remote_latest_rows = lambda: calls.append("remote") or [make_row()]
        backend_app.latest_rows = lambda: calls.append("local") or [make_row()]
        out = backend_app.frequency("54621", "71")
        self.assertEqual(calls, [])
        self.assertEqual(out["source"], "unavailable")
        self.assertEqual(out["service"], "71")
        self.assertTrue(out["insufficient_data"])
        self.assertEqual((out["samples"], out["raw_samples"], out["rollup_samples"]), (0, 0, 0))
        self.assertEqual(out["bucket"], "UTC hour")
        self.assertEqual(out["lead_bounds_minutes"], [0, 180])
        self.assertEqual([h["utc_hour"] for h in out["hours"]], list(range(24)))
        self.assertTrue(all(
            h["samples"] == 0 and h["raw_samples"] == 0 and h["rollup_samples"] == 0
            and h["active_utc_days"] == 0
            and h["avg_prediction_states_per_active_day"] is None for h in out["hours"]))

    def test_frequency_rows_are_24_utc_hours_in_a_90_day_window(self):
        self._fix_now()
        out = backend_app.frequency("54621", "71")
        self.assertEqual([h["utc_hour"] for h in out["hours"]], list(range(24)))
        self.assertEqual(out["window_days"], 90)
        self.assertEqual(out["window_start"], (FIXED_NOW - timedelta(days=90)).isoformat())

    def test_frequency_filters_leads_counts_coverage_and_dedupes_active_days(self):
        self._fix_now()
        base = datetime(2026, 12, 18, 7, 30, tzinfo=timezone.utc)
        arrivals = [
            (base, base + timedelta(minutes=10)),
            (base + timedelta(minutes=5), base + timedelta(minutes=25)),
            (base, base - timedelta(minutes=5)),
            (base, base + timedelta(minutes=181)),
            (datetime(2026, 12, 19, 7, 5, tzinfo=timezone.utc),
             datetime(2026, 12, 19, 7, 15, tzinfo=timezone.utc)),
        ]
        sgt_hour = datetime(2026, 12, 18, 15, 0, tzinfo=timezone(timedelta(hours=8)))
        hourly = [(sgt_hour, 4, 30.0), (sgt_hour, 2, 200.0)]
        backend_app.db_conn = lambda: _ServiceConn({"71": arrivals}, {"71": hourly})
        out = backend_app.frequency("54621", "71")
        self.assertEqual(out["source"], "db")
        hour7 = out["hours"][7]
        self.assertEqual(
            (hour7["samples"], hour7["raw_samples"], hour7["rollup_samples"]), (7, 3, 4))
        self.assertEqual(hour7["active_utc_days"], 2)
        self.assertEqual(hour7["avg_prediction_states_per_active_day"], 3.5)
        self.assertEqual(out["hours"][0]["samples"], 0)
        self.assertIsNone(out["hours"][0]["avg_prediction_states_per_active_day"])
        self.assertEqual(out["hour_count"], 1)
        self.assertFalse(out["insufficient_data"])
        self.assertEqual((out["samples"], out["raw_samples"], out["rollup_samples"]), (7, 3, 4))

    def test_frequency_never_mixes_services(self):
        self._fix_now()
        arrivals = {"71": self._lead_rows(FIXED_NOW, 10),
                    "10": self._lead_rows(FIXED_NOW, 100, count=3)}
        hourly = {"71": [(FIXED_NOW.replace(hour=8), 2, 40.0)],
                  "10": [(FIXED_NOW.replace(hour=8), 8, 120.0)]}
        conn = _ServiceConn(arrivals, hourly)
        backend_app.db_conn = lambda: conn
        out = backend_app.frequency("54621", "71")
        self.assertEqual(out["service"], "71")
        self.assertEqual((out["samples"], out["raw_samples"], out["rollup_samples"]), (3, 1, 2))
        self.assertEqual(out["hours"][8]["active_utc_days"], 1)
        self.assertEqual(out["hours"][8]["avg_prediction_states_per_active_day"], 3.0)
        for sql, params in conn.calls:
            self.assertIn("service_no = %s", sql)
            self.assertEqual(params[:2], ("54621", "71"))
            self.assertEqual(params[2], FIXED_NOW - timedelta(days=90))
        other = backend_app.frequency("54621", "10")
        self.assertEqual(other["samples"], 11)

    def test_frequency_requires_a_nonblank_service(self):
        client = self._trend_client()
        self.assertEqual(client.get("/api/stops/54621/frequency").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/frequency?service=").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/frequency?service=%20").status_code, 422)
        self.assertEqual(client.get("/api/stops/54621/frequency?service=71").status_code, 200)

    def _history_client(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("TestClient unavailable (httpx not installed)")
        backend_app.remote_latest_rows = lambda: []
        backend_app.latest_rows = lambda: []
        backend_app.fetch_remote = lambda path, ttl=300.0: None
        return TestClient(backend_app.app)

    def test_history_days_365_accepted(self):
        resp = self._history_client().get("/api/stops/54621/history?days=365")
        self.assertEqual(resp.status_code, 200)

    def test_history_days_366_rejected(self):
        resp = self._history_client().get("/api/stops/54621/history?days=366")
        self.assertEqual(resp.status_code, 422)


if __name__ == "__main__":
    unittest.main()
