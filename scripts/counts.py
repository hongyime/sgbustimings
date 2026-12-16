#!/usr/bin/env python3
"""Print live DB counts as JSON (Supabase proof without exposing DATABASE_URL).

Run from Actions (counts.yml, manual dispatch) where the secret lives:
  DATABASE_URL=... python scripts/counts.py
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
from datetime import date, timedelta
from pathlib import Path


def git_counts(data_dir: Path, registry_ids: set[str]) -> dict:
    registry = len(registry_ids)
    latest_path = data_dir / "latest.json"
    arrivals_rows: list = []
    latest_snapshot = None
    if latest_path.exists():
        arrivals_rows = json.loads(latest_path.read_text(encoding="utf-8")).get("arrivals") or []
        if arrivals_rows:
            latest_snapshot = max(r["snapshot_ts"] for r in arrivals_rows if r.get("snapshot_ts"))
    shard_files = sorted((data_dir / "shards").glob("*.jsonl.gz")) if (data_dir / "shards").exists() else []
    shard_rows = 0
    for f in shard_files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            shard_rows += sum(1 for line in fh if line.strip())
    rollup_files = sorted((data_dir / "rollups").glob("*.csv.gz")) if (data_dir / "rollups").exists() else []
    rollup_rows = 0
    rollup_stops_7d: set[str] = set()
    cutoff = date.today() - timedelta(days=7)
    for f in rollup_files:
        with gzip.open(f, "rt", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
            rollup_rows += len(rows)
            try:
                file_date = date.fromisoformat(f.name[:10])
            except ValueError:
                file_date = None
            if file_date is not None and file_date >= cutoff:
                rollup_stops_7d.update(r["stop_id"] for r in rows if r.get("stop_id"))
    latest_stops = {r["stop_id"] for r in arrivals_rows if r.get("stop_id")}
    distinct = len(latest_stops)
    seen = latest_stops | rollup_stops_7d
    never_seen = sorted(registry_ids - seen) if registry_ids else []
    return {
        "mode": "git",
        "stops": distinct,
        "services": len({r["service_no"] for r in arrivals_rows if r.get("service_no")}),
        "arrivals": len(arrivals_rows),
        "shard_files": [f.name for f in shard_files],
        "shard_rows": shard_rows,
        "hourly_stats": rollup_rows,
        "rollup_files": [f.name for f in rollup_files],
        "latest_snapshot": latest_snapshot,
        "distinct_stops_last_75min": distinct,
        "distinct_stops_rollups_7d": len(rollup_stops_7d),
        "seen_at_least_once_7d": len(seen),
        "seen_coverage_7d_pct": round(100.0 * len(seen) / registry, 1) if registry else None,
        "never_seen_count": len(never_seen),
        "never_seen_stops": never_seen,
        "registry_stops": registry,
        "recent_coverage_pct": round(100.0 * distinct / registry, 1) if registry else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="git-mode data branch checkout (skips Postgres)")
    args = parser.parse_args()

    stops_path = Path(os.environ.get("STOPS_FILE", "data/stops.json"))
    registry_ids: set[str] = set()
    if stops_path.exists():
        for entry in json.loads(stops_path.read_text(encoding="utf-8")):
            if isinstance(entry, dict) and entry.get("stopId"):
                registry_ids.add(str(entry["stopId"]))
            elif isinstance(entry, str):
                registry_ids.add(entry)
    registry = len(registry_ids)
    if args.data_dir is not None:
        print(json.dumps(git_counts(args.data_dir, registry_ids), indent=2))
        return

    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise SystemExit("DATABASE_URL required (or pass --data-dir for git mode)")

    import psycopg

    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM stops")
            stops = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM services")
            services = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM arrivals")
            arrivals = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM hourly_stats")
            hourly = cur.fetchone()[0]
            cur.execute("SELECT MAX(snapshot_ts) FROM arrivals")
            latest = cur.fetchone()[0]
            cur.execute(
                "SELECT COUNT(DISTINCT stop_id) FROM arrivals "
                "WHERE snapshot_ts > now() - interval '75 minutes'"
            )
            distinct_recent = cur.fetchone()[0]
            cur.execute(
                "SELECT pg_database_size(current_database()), "
                "pg_total_relation_size('arrivals'), pg_total_relation_size('hourly_stats')"
            )
            db_size, arrivals_size, hourly_size = cur.fetchone()

    print(json.dumps({
        "stops": stops,
        "services": services,
        "arrivals": arrivals,
        "hourly_stats": hourly,
        "latest_snapshot": latest.isoformat() if latest else None,
        "distinct_stops_last_75min": distinct_recent,
        "registry_stops": registry,
        "recent_coverage_pct": round(100.0 * distinct_recent / registry, 1) if registry else None,
        "db_size_bytes": db_size,
        "arrivals_size_bytes": arrivals_size,
        "hourly_stats_size_bytes": hourly_size,
    }, indent=2))


if __name__ == "__main__":
    main()
