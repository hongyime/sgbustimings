import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

DB_URL = os.environ.get("TEST_DATABASE_URL", "")
MIGRATIONS = ROOT / "db" / "migrations"
DISPERSION_FIELDS = (
    "valid_samples", "min_lead_minutes", "stddev_lead_minutes",
    "p50_lead_minutes", "p90_lead_minutes",
)


def migration_sql(direction: str) -> str:
    return (MIGRATIONS / f"2026-12-19-hourly-dispersion.{direction}.sql").read_text(
        encoding="utf-8")


def make_stop(snapshot_ts: str, eta: str):
    return {
        "busStopCode": "54621",
        "busStopName": "Blk 223",
        "services": [{
            "serviceNo": "71", "originName": "Origin", "destinationName": "Destination",
            "arrivals": {"next": eta, "nextType": "DD", "nextLoad": "SEA",
                         "next2": None, "next2Type": None, "next2Load": None,
                         "next3": None, "next3Type": None, "next3Load": None},
        }],
    }


@unittest.skipUnless(DB_URL, "TEST_DATABASE_URL not set (ephemeral PG required)")
class CollectorDbIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg

        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DROP TABLE IF EXISTS hourly_stats, arrivals, services, stops CASCADE"
                )
                cur.execute((ROOT / "db" / "schema.sql").read_text(encoding="utf-8"))
            conn.commit()

    def test_dispersion_fields_populate_from_valid_predictions(self):
        import psycopg

        hour = datetime.now(timezone.utc).replace(
            minute=0, second=0, microsecond=0) - timedelta(days=10)
        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO stops(stop_id, name) VALUES ('54621', 'Blk 223') "
                    "ON CONFLICT DO NOTHING")
                cur.execute(
                    "INSERT INTO services(service_no) VALUES ('71') ON CONFLICT DO NOTHING")
                for lead in (10, 20, 240):
                    cur.execute(
                        "INSERT INTO arrivals(snapshot_ts, stop_id, service_no, seq, eta) "
                        "VALUES (%s, '54621', '71', 1, %s)",
                        (hour, hour + timedelta(minutes=lead)),
                    )
            conn.commit()
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "rollup.py"), "--raw-days", "2",
             "--hourly-days", "90", "--database-url", DB_URL],
            check=True, capture_output=True, text=True,
        )
        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT samples, max_lead_minutes, valid_samples, min_lead_minutes, "
                    "stddev_lead_minutes, p50_lead_minutes, p90_lead_minutes "
                    "FROM hourly_stats WHERE stop_id = '54621' AND service_no = '71'")
                row = cur.fetchone()
                self.assertIsNotNone(row)
                samples, max_lead, valid, low, stddev, p50, p90 = row
                self.assertEqual((samples, valid), (3, 2))  # 240-min lead is not valid
                self.assertAlmostEqual(max_lead, 240.0)
                self.assertAlmostEqual(low, 10.0)
                self.assertAlmostEqual(stddev, 50 ** 0.5, places=6)
                self.assertAlmostEqual(p50, 15.0)
                self.assertAlmostEqual(p90, 19.0)
                cur.execute("DELETE FROM hourly_stats WHERE stop_id = '54621'")
            conn.commit()

    def test_migration_up_down_is_idempotent(self):
        import psycopg

        def constraint_validated(cur):
            cur.execute(
                "SELECT convalidated FROM pg_constraint "
                "WHERE conname = 'hourly_stats_dispersion_check' "
                "AND conrelid = 'hourly_stats'::regclass")
            row = cur.fetchone()
            return None if row is None else row[0]

        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM hourly_stats")
                rows_before = cur.fetchone()[0]
                for _ in range(2):
                    cur.execute(migration_sql("up"))
                cur.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'hourly_stats'")
                columns = {r[0] for r in cur.fetchall()}
                self.assertTrue(set(DISPERSION_FIELDS) <= columns)
                self.assertTrue({"samples", "avg_lead_minutes", "max_lead_minutes"} <= columns)
                self.assertIs(constraint_validated(cur), True)  # fresh schema: validated
                for _ in range(2):
                    cur.execute(migration_sql("down"))
                cur.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'hourly_stats'")
                columns = {r[0] for r in cur.fetchall()}
                self.assertFalse(set(DISPERSION_FIELDS) & columns)
                self.assertTrue({"samples", "avg_lead_minutes", "max_lead_minutes"} <= columns)
                self.assertIsNone(constraint_validated(cur))
                cur.execute(migration_sql("up"))
                self.assertIs(constraint_validated(cur), False)  # re-added NOT VALID
                cur.execute("SELECT COUNT(*) FROM hourly_stats")
                self.assertEqual(cur.fetchone()[0], rows_before)
            conn.commit()

        with self.assertRaises(psycopg.errors.CheckViolation):
            with psycopg.connect(DB_URL) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO stops(stop_id, name) VALUES ('54621', 'Blk 223') "
                        "ON CONFLICT DO NOTHING")
                    cur.execute(
                        "INSERT INTO services(service_no) VALUES ('71') ON CONFLICT DO NOTHING")
                    cur.execute(
                        "INSERT INTO hourly_stats(stop_id, service_no, hour, samples, "
                        "avg_lead_minutes, max_lead_minutes, valid_samples, "
                        "min_lead_minutes, stddev_lead_minutes, p50_lead_minutes, "
                        "p90_lead_minutes) VALUES ('54621', '71', now() - interval "
                        "'40 days', 1, 5, 5, 0, 5, NULL, NULL, NULL)")

    def test_insert_rollup_and_history(self):
        import psycopg
        from collector import insert_db, rows_for

        os.environ["DATABASE_URL"] = DB_URL
        now = datetime.now(timezone.utc).replace(minute=5, second=0, microsecond=0)
        old_hour = now - timedelta(days=3)
        meta = {"54621": {"lat": 1.3659, "lng": 103.8377}}

        old_rows = (
            rows_for(make_stop("", (old_hour + timedelta(minutes=10)).isoformat()),
                     old_hour.isoformat(), (1,))
            + rows_for(make_stop("", (old_hour + timedelta(minutes=50)).isoformat()),
                       (old_hour + timedelta(minutes=30)).isoformat(), (1,))
        )
        fresh_rows = rows_for(
            make_stop("", (now + timedelta(minutes=8)).isoformat()), now.isoformat(), (1,))
        insert_db(old_rows + fresh_rows, meta)

        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                for table in ("stops", "services", "arrivals"):
                    cur.execute(f"SELECT COUNT(*) FROM {table}")
                    self.assertEqual(cur.fetchone()[0], 1 if table != "arrivals" else 3, table)

        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "rollup.py"), "--raw-days", "2",
             "--hourly-days", "90", "--database-url", DB_URL],
            check=True, capture_output=True, text=True,
        )

        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT samples, avg_lead_minutes, max_lead_minutes FROM hourly_stats")
                rows = cur.fetchall()
                self.assertEqual(len(rows), 1)
                samples, avg_lead, max_lead = rows[0]
                self.assertEqual(samples, 2)
                self.assertAlmostEqual(avg_lead, 15.0)  # leads 10 and 20 minutes
                self.assertAlmostEqual(max_lead, 20.0)
                cur.execute("SELECT COUNT(*) FROM arrivals")
                self.assertEqual(cur.fetchone()[0], 1)  # fresh row kept, old purged

        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO hourly_stats(stop_id, service_no, hour, samples, "
                    "avg_lead_minutes, max_lead_minutes) VALUES (%s, %s, %s, 1, 5, 5)",
                    ("54621", "71", now - timedelta(days=100)),
                )
            conn.commit()
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "rollup.py"), "--raw-days", "2",
             "--hourly-days", "90", "--database-url", DB_URL],
            check=True, capture_output=True, text=True,
        )
        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM hourly_stats")
                self.assertEqual(cur.fetchone()[0], 1)  # 100d-old pruned, bounded store

        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("httpx/FastAPI TestClient deps not installed")

        sys.path.insert(0, str(ROOT / "backend"))
        sys.modules.pop("app", None)  # force fresh import reading DATABASE_URL set above
        import app as backend_app

        client = TestClient(backend_app.app)
        resp = client.get("/api/stops/54621/history", params={"service": "71", "days": 7})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        rolled = [r for r in body["rows"] if r.get("rolled_up")]
        self.assertEqual(len(rolled), 1)
        self.assertEqual(body["source"], "db+hourly")
        stats = client.get("/api/stats").json()
        self.assertEqual((stats["arrivals"], stats["hourly_stats"]), (1, 1))
        stops_body = client.get("/api/stops").json()
        stop_54621 = [s for s in stops_body["stops"] if s["stopId"] == "54621"][0]
        self.assertAlmostEqual(stop_54621["lat"], 1.3659)
        trend = client.get("/api/stops/54621/trend", params={"service": "71"}).json()
        self.assertEqual((trend["source"], trend["service"]), ("db", "71"))
        self.assertEqual(
            (trend["samples"], trend["raw_samples"], trend["rollup_samples"]), (3, 1, 2))
        self.assertTrue(trend["insufficient_data"])
        self.assertIsNone(trend["direction"])
        trend_by_day = {b["date"]: b for b in trend["buckets"]}
        self.assertEqual(trend_by_day[now.date().isoformat()]["weighted_avg_lead_minutes"], 8.0)
        self.assertEqual(trend_by_day[old_hour.date().isoformat()]["rollup_samples"], 2)
        other_service = client.get("/api/stops/54621/trend", params={"service": "10"}).json()
        self.assertEqual(other_service["samples"], 0)
        freq = client.get("/api/stops/54621/frequency", params={"service": "71"}).json()
        self.assertEqual((freq["source"], freq["service"]), ("db", "71"))
        self.assertEqual((freq["samples"], freq["raw_samples"], freq["rollup_samples"]), (3, 1, 2))
        self.assertFalse(freq["insufficient_data"])
        self.assertEqual(len(freq["hours"]), 24)
        same_hour = {h["utc_hour"]: h for h in freq["hours"]}[now.hour]
        self.assertEqual(
            (same_hour["samples"], same_hour["raw_samples"], same_hour["rollup_samples"]),
            (3, 1, 2))
        self.assertEqual(same_hour["active_utc_days"], 2)
        self.assertEqual(same_hour["avg_prediction_states_per_active_day"], 1.5)
        other_freq = client.get("/api/stops/54621/frequency", params={"service": "10"}).json()
        self.assertEqual(other_freq["samples"], 0)
        self.assertTrue(other_freq["insufficient_data"])


if __name__ == "__main__":
    unittest.main()
