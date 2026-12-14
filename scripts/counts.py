#!/usr/bin/env python3
"""Print live DB counts as JSON (Supabase proof without exposing DATABASE_URL).

Run from Actions (counts.yml, manual dispatch) where the secret lives:
  DATABASE_URL=... python scripts/counts.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def main() -> None:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise SystemExit("DATABASE_URL required")

    import psycopg

    registry = 0
    stops_path = Path(os.environ.get("STOPS_FILE", "data/stops.json"))
    if stops_path.exists():
        registry = len(json.loads(stops_path.read_text(encoding="utf-8")))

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

    print(json.dumps({
        "stops": stops,
        "services": services,
        "arrivals": arrivals,
        "hourly_stats": hourly,
        "latest_snapshot": latest.isoformat() if latest else None,
        "distinct_stops_last_75min": distinct_recent,
        "registry_stops": registry,
        "recent_coverage_pct": round(100.0 * distinct_recent / registry, 1) if registry else None,
    }, indent=2))


if __name__ == "__main__":
    main()
