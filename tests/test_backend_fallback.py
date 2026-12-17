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


class _MemoryRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, ttl, value):
        self.store[key] = value


class _FakePooledConn:
    def __init__(self, pool):
        self._pool = pool

    def close(self):
        self._pool.returned.append(self)


class _FakePool:
    def __init__(self, *args, **kwargs):
        self.returned = []

    @staticmethod
    def check_connection(conn):
        return True

    def getconn(self, timeout=None):
        return _FakePooledConn(self)


def make_row(stop="54621", svc="71", snap="2026-12-14T13:44:14+00:00",
             eta="2026-12-14T13:50:14+00:00"):
    return {"snapshot_ts": snap, "stop_id": stop, "stop_name": "Blk 223",
            "service_no": svc, "seq": 1, "eta": eta,
            "vehicle_type": "DD", "load": "SEA"}


class BackendFallbackTests(unittest.TestCase):
    def setUp(self):
        self._orig = {name: getattr(backend_app, name)
                      for name in ("db_conn", "redis_client", "remote_latest_rows",
                                   "latest_rows", "fetch_remote")}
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

    def test_db_conn_reuses_pool_when_available(self):
        orig_db_conn = self._orig["db_conn"]
        backend_app.DB_URL = "postgresql://fake/db"
        backend_app.ConnectionPool = _FakePool
        backend_app._db_pool = None
        try:
            conn = orig_db_conn()
            conn.close()
            pool = backend_app._db_pool
            self.assertIsInstance(pool, _FakePool)
            self.assertEqual(pool.returned, [conn])
            conn2 = orig_db_conn()
            self.assertIs(backend_app._db_pool, pool)
            conn2.close()
            self.assertEqual(len(pool.returned), 2)
        finally:
            backend_app.DB_URL = ""
            backend_app.ConnectionPool = None
            backend_app._db_pool = None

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
