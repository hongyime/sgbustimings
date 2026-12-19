#!/usr/bin/env python3
"""Retention tiers (keep-everything, bounded storage):

Hot tier: raw arrivals rows younger than --raw-days (default 2) stay verbatim.
Older rows are aggregated into hourly_stats (avg/max lead minutes plus the
valid-prediction dispersion fields: valid_samples, min, sample stddev, p50 and
p90 for leads inside 0..180 minutes) and then deleted from arrivals. hourly_stats
is BOUNDED:
rows older than --hourly-days (default $PG_HOURLY_RETENTION_DAYS or 365) are
pruned so the Postgres store stays inside free-tier-sized limits; the git
data branch rollups are the forever archive. Run daily from GitHub Actions
(rollup.yml pg-hourly job) with DATABASE_URL set.
"""
from __future__ import annotations

import argparse
import os


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-days", type=int, default=2, help="keep raw arrivals this many days")
    parser.add_argument("--hourly-days", type=int,
                        default=int(os.environ.get("PG_HOURLY_RETENTION_DAYS", "365")),
                        help="keep hourly_stats this many days, prune older (bounded PG store)")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit("DATABASE_URL required")

    import psycopg

    with psycopg.connect(args.database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO hourly_stats(
                    stop_id, service_no, hour, samples, avg_lead_minutes, max_lead_minutes,
                    valid_samples, min_lead_minutes, stddev_lead_minutes,
                    p50_lead_minutes, p90_lead_minutes)
                WITH recorded AS (
                    SELECT stop_id, service_no, snapshot_ts,
                           EXTRACT(EPOCH FROM (eta - snapshot_ts)) / 60.0 AS lead_minutes
                    FROM arrivals
                    WHERE snapshot_ts < now() - (%s || ' days')::interval
                ), bounded AS (
                    SELECT *, lead_minutes BETWEEN 0 AND 180 AS valid FROM recorded
                )
                SELECT stop_id, service_no, date_trunc('hour', snapshot_ts), COUNT(*),
                       AVG(lead_minutes), MAX(lead_minutes),
                       COUNT(*) FILTER (WHERE valid),
                       MIN(lead_minutes) FILTER (WHERE valid),
                       STDDEV_SAMP(lead_minutes) FILTER (WHERE valid),
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY lead_minutes)
                           FILTER (WHERE valid),
                       percentile_cont(0.9) WITHIN GROUP (ORDER BY lead_minutes)
                           FILTER (WHERE valid)
                FROM bounded
                GROUP BY 1, 2, 3
                ON CONFLICT (stop_id, service_no, hour) DO NOTHING
                """,
                (str(args.raw_days),),
            )
            aggregated = cur.rowcount
            cur.execute(
                "DELETE FROM arrivals WHERE snapshot_ts < now() - (%s || ' days')::interval",
                (str(args.raw_days),),
            )
            deleted = cur.rowcount
            cur.execute(
                "DELETE FROM hourly_stats WHERE hour < now() - (%s || ' days')::interval",
                (str(args.hourly_days),),
            )
            pruned = cur.rowcount
        if args.dry_run:
            conn.rollback()
            print(f"dry-run raw_days={args.raw_days} would_rollup={aggregated} "
                  f"would_delete={deleted} would_prune_hourly={pruned} (rolled back)")
        else:
            conn.commit()
            print(f"raw_days={args.raw_days} rolled_up={aggregated} deleted={deleted} "
                  f"pruned_hourly={pruned} hourly_days={args.hourly_days}")


if __name__ == "__main__":
    main()
