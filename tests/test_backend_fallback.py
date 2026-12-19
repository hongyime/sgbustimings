import gzip
import os
import sys
import unittest
from datetime import datetime, timezone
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



def make_row(stop="54621", svc="71", snap="2026-12-14T13:44:14+00:00",
             eta="2026-12-14T13:50:14+00:00"):
    return {"snapshot_ts": snap, "stop_id": stop, "stop_name": "Blk 223",
            "service_no": svc, "seq": 1, "eta": eta,
            "vehicle_type": "DD", "load": "SEA"}


class BackendFallbackTests(unittest.TestCase):
    def setUp(self):
        self._orig = {name: getattr(backend_app, name)
                      for name in ("db_conn", "redis_client", "remote_latest_rows",
                                   "latest_rows", "fetch_remote", "stop_area_map")}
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
