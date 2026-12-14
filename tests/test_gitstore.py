import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from collector import append_shard_gz, merge_rows  # noqa: E402
from rollup_git import aggregate, merge_agg, read_shard  # noqa: E402
from counts import git_counts  # noqa: E402


def row(stop="54621", svc="71", snap="2026-12-14T04:05:00+00:00", eta="2026-12-14T04:15:00+00:00"):
    return {"snapshot_ts": snap, "stop_id": stop, "service_no": svc, "seq": 1,
            "eta": eta, "vehicle_type": "DD", "load": "SEA",
            "stop_name": "Blk 223", "origin": "A", "destination": "B"}


class MergeRowsTests(unittest.TestCase):
    def test_keeps_unpolled_stops_and_replaces_polled(self):
        old = [row(stop="11111"), row(stop="54621")]
        new = [row(stop="54621", eta="2026-12-14T04:20:00+00:00")]
        merged = merge_rows(old, new, ["54621"])
        self.assertEqual([r["stop_id"] for r in merged], ["54621", "11111"])
        self.assertEqual(merged[0]["eta"], "2026-12-14T04:20:00+00:00")


class ShardGzTests(unittest.TestCase):
    def test_append_roundtrip_compact(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "shards" / "2026-12-14.jsonl.gz"
            append_shard_gz(path, [row()])
            append_shard_gz(path, [row(svc="262")])
            rows = read_shard(path)
            self.assertEqual(len(rows), 2)
            self.assertEqual([r["service_no"] for r in rows], ["71", "262"])
            self.assertNotIn("stop_name", rows[0])
            with gzip.open(path, "rt") as fh:
                self.assertEqual(len([l for l in fh if l.strip()]), 2)


class AggregateTests(unittest.TestCase):
    def test_math(self):
        rows = [
            row(snap="2026-12-14T04:05:00+00:00", eta="2026-12-14T04:15:00+00:00"),  # lead 10
            row(snap="2026-12-14T04:35:00+00:00", eta="2026-12-14T04:55:00+00:00"),  # lead 20
            row(svc="262", snap="2026-12-14T04:05:00+00:00", eta="2026-12-14T04:12:00+00:00"),
        ]
        agg = aggregate(rows)
        self.assertEqual(len(agg), 2)
        first = agg[0]
        self.assertEqual((first["stop_id"], first["service_no"]), ("54621", "262"))
        self.assertEqual(first["samples"], 1)
        self.assertAlmostEqual(first["avg_lead_minutes"], 7.0)
        second = agg[1]
        self.assertEqual(second["service_no"], "71")
        self.assertEqual(second["samples"], 2)
        self.assertAlmostEqual(second["avg_lead_minutes"], 15.0)
        self.assertAlmostEqual(second["max_lead_minutes"], 20.0)
        self.assertEqual(second["hour"], "2026-12-14T04:00:00+00:00")


class MergeAggTests(unittest.TestCase):
    def test_weighted_merge_same_key(self):
        existing = [{"stop_id": "54621", "service_no": "71",
                     "hour": "2026-12-14T04:00:00+00:00", "samples": "2",
                     "avg_lead_minutes": "15.0", "max_lead_minutes": "20.0"}]
        new = [{"stop_id": "54621", "service_no": "71",
                "hour": "2026-12-14T04:00:00+00:00", "samples": 1,
                "avg_lead_minutes": 9.0, "max_lead_minutes": 9.0},
               {"stop_id": "01012", "service_no": "10",
                "hour": "2026-12-14T04:00:00+00:00", "samples": 3,
                "avg_lead_minutes": 5.0, "max_lead_minutes": 8.0}]
        merged = merge_agg(existing, new)
        self.assertEqual(len(merged), 2)
        by_stop = {r["stop_id"]: r for r in merged}
        self.assertEqual(by_stop["54621"]["samples"], 3)
        self.assertAlmostEqual(by_stop["54621"]["avg_lead_minutes"], 13.0)
        self.assertAlmostEqual(by_stop["54621"]["max_lead_minutes"], 20.0)
        self.assertEqual(by_stop["01012"]["samples"], 3)


class RollupGitMainTests(unittest.TestCase):
    def test_old_shard_rolled_up_and_deleted_recent_kept(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            shards = data_dir / "shards"
            shards.mkdir()
            append_shard_gz(shards / "2020-01-01.jsonl.gz", [row(
                snap="2020-01-01T04:05:00+00:00", eta="2020-01-01T04:15:00+00:00")])
            append_shard_gz(shards / "2999-01-01.jsonl.gz", [row()])
            # today/yesterday shard kept by cutoff logic: use a current-date file
            from datetime import date
            today_file = shards / f"{date.today().isoformat()}.jsonl.gz"
            append_shard_gz(today_file, [row()])

            subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "rollup_git.py"),
                 "--data-dir", str(data_dir), "--raw-days", "2"],
                check=True, capture_output=True, text=True)

            self.assertFalse((shards / "2020-01-01.jsonl.gz").exists())
            rollup = data_dir / "rollups" / "2020-01-01.csv.gz"
            self.assertTrue(rollup.exists())
            lines = gzip.open(rollup, "rt").read().strip().splitlines()
            self.assertEqual(len(lines), 2)  # header + 1 row
            self.assertTrue(today_file.exists())


class GitCountsSeenTests(unittest.TestCase):
    def _write_rollup(self, path, rows):
        text = "stop_id,service_no,hour,samples,avg_lead_minutes,max_lead_minutes\n" + "".join(
            f"{s},{v},{h},1,5.0,6.0\n" for s, v, h in rows)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(text.encode("utf-8")))

    def test_seen_union_and_never_seen_excludes_old_rollup(self):
        from datetime import date

        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            (data_dir / "latest.json").write_text(
                json.dumps({"arrivals": [row()]}), encoding="utf-8")
            today = date.today().isoformat()
            self._write_rollup(data_dir / "rollups" / f"{today}.csv.gz",
                               [("54621", "71", f"{today}T04:00:00+00:00"),
                                ("01012", "10", f"{today}T04:00:00+00:00")])
            self._write_rollup(data_dir / "rollups" / "2020-01-01.csv.gz",
                               [("99999", "99", "2020-01-01T04:00:00+00:00")])
            out = git_counts(data_dir, {"54621", "01012", "99999", "88888"})
            self.assertEqual(out["seen_at_least_once_7d"], 2)
            self.assertEqual(out["distinct_stops_rollups_7d"], 2)
            self.assertEqual(out["never_seen_stops"], ["88888", "99999"])
            self.assertEqual(out["hourly_stats"], 3)


if __name__ == "__main__":
    unittest.main()
