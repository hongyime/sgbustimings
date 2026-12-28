#!/usr/bin/env python3
"""Availability watchdog for the deployed board and database.

Freshness is judged against the real cron-gap history rather than one inline
number: between RECOVER_AFTER_MIN and HARD_LIMIT_MIN the watchdog dispatches one
collect run and passes, because GitHub cron jitter routinely leaves multi-hour
gaps (2026-12-14..20: p50 132.6 min, p95 441.3, scheduled max 1074.6). The run
fails only when latest_snapshot is beyond HARD_LIMIT_MIN or the recovery
dispatch itself fails.

HARD_LIMIT_MIN derivation (see .agents/handoffs/2026-12-21-watchdog-false-failures-diagnosis.md):
worst observed no-recovery gap 1074.6 x 1.1 = 1182 and p99 + (p99 - p50) =
1163.8 both round up to 1200.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone

RECOVER_AFTER_MIN = 75
HARD_LIMIT_MIN = 1200

STATS_URL = "https://sgbustimings.hong-yi.me/api/stats"


def classify_age(age_min: float | None) -> str:
    """Return ok, recover or stale for latest_snapshot's age in minutes."""
    if age_min is None or age_min > HARD_LIMIT_MIN:
        return "stale"
    if age_min > RECOVER_AFTER_MIN:
        return "recover"
    return "ok"


def dispatch_collect() -> tuple[bool, str]:
    """Dispatch one collect run; return (ok, detail)."""
    try:
        r = subprocess.run(["gh", "workflow", "run", "collect.yml", "--ref", "main"],
                           capture_output=True, text=True, timeout=30)
    except Exception as e:
        return False, str(e)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


def check_freshness(age_min: float | None, dispatch=dispatch_collect) -> tuple[list, list]:
    """Recover when jitter bitten, fail only beyond the hard limit or if recovery fails."""
    lines, fail = [], []
    state = classify_age(age_min)
    age_str = f"{age_min:.1f} min" if age_min is not None else "unknown"
    if state == "ok":
        return ["- freshness OK"], fail
    ok, detail = dispatch()
    if ok:
        lines.append("- failsafe: dispatched collect once via gh workflow run")
    else:
        lines.append(f"- FAIL: failsafe dispatch failed: {detail}")
        fail.append(f"recovery dispatch failed: {detail}")
    if state == "stale":
        msg = (f"latest_snapshot stale (age {age_str} > {HARD_LIMIT_MIN} min hard limit)"
               if age_min is not None else "latest_snapshot unknown (no snapshot timestamp)")
        lines.append(f"- FAIL: {msg}")
        fail.append(msg)
    return lines, fail


def main() -> int:
    lines, fail = [], []

    def note(s):
        lines.append(s)
        print(s)

    now = datetime.now(timezone.utc)
    try:
        with urllib.request.urlopen(STATS_URL, timeout=15) as resp:
            stats = json.loads(resp.read())
    except Exception as e:
        stats = {}
        note(f"- FAIL: could not fetch /api/stats: {e}")
        fail.append(f"/api/stats fetch failed: {e}")

    source, hourly = stats.get("source"), stats.get("hourly_stats")
    latest_raw = stats.get("latest_snapshot")
    latest = None
    if latest_raw:
        try:
            latest = datetime.fromisoformat(str(latest_raw).replace("Z", "+00:00"))
        except ValueError:
            latest = None
        if latest is not None and latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
    age_min = (now - latest).total_seconds() / 60 if latest else None
    age_str = f"{age_min:.1f} min" if age_min is not None else "unknown"
    note(f"- source={source} stops={stats.get('stops')} services={stats.get('services')} "
         f"arrivals={stats.get('arrivals')} hourly_stats={hourly}")
    note(f"- latest_snapshot={latest_raw} age={age_str} "
         f"(recover after {RECOVER_AFTER_MIN} min, hard limit {HARD_LIMIT_MIN} min)")

    fresh_lines, fresh_fail = check_freshness(age_min)
    for s in fresh_lines:
        note(s)
    fail.extend(fresh_fail)

    today = now.strftime("%Y-%m-%d")
    if hourly == 0:
        if today >= "2026-12-18":
            msg = (f"hourly_stats==0 on/after 2026-12-18 pg-hourly deadline (source={source}; "
                   "git-mode hardcodes 0, prod is expected to be source=db)")
            note(f"- FAIL: {msg}")
            fail.append(msg)
        else:
            note(f"- WARN: hourly_stats==0 (source={source}) before 2026-12-18 deadline; "
                 "pg-hourly (daily 04:23Z, raw-days 2) first success expected after 2026-12-17")

    url = os.environ.get("DATABASE_URL", "")
    if not url:
        note("- DB size: skipped (DATABASE_URL secret empty)")
    else:
        try:
            import psycopg
            with psycopg.connect(url) as conn, conn.cursor() as cur:
                cur.execute("SELECT pg_database_size(current_database()), "
                            "pg_total_relation_size('arrivals'), pg_total_relation_size('hourly_stats')")
                db_bytes, arr_bytes, hr_bytes = cur.fetchone()
            note(f"- db_size_bytes={db_bytes} ({db_bytes / 1048576:.1f} MB)")
            note(f"- arrivals_size_bytes={arr_bytes} ({arr_bytes / 1048576:.1f} MB)")
            note(f"- hourly_stats_size_bytes={hr_bytes} ({hr_bytes / 1048576:.1f} MB)")
            if db_bytes > 350 * 1024 * 1024:
                note("- FAIL: database size exceeds 350MB threshold")
                fail.append(f"database size {db_bytes} bytes exceeds 350MB")
        except Exception as e:
            note(f"- FAIL: DB size check failed: {e}")
            fail.append(f"DB size check failed: {e}")

    lines += ["", ("**FAIL:** " + "; ".join(fail)) if fail else "**OK**"]
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
