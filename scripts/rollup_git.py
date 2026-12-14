#!/usr/bin/env python3
"""Git-mode retention for the data branch (no Postgres):

Raw tier:  shards/<YYYY-MM-DD>.jsonl.gz appended by the collector each run.
Rollups:   shards older than --raw-days are aggregated per (stop, service, hour)
           into rollups/<YYYY-MM-DD>.csv.gz and the shard file is deleted.

Run daily from Actions against a checkout of the `data` branch.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


def aggregate(rows) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for r in rows:
        snap = datetime.fromisoformat(r["snapshot_ts"])
        eta = datetime.fromisoformat(r["eta"])
        hour = snap.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        lead = (eta - snap).total_seconds() / 60.0
        key = (r["stop_id"], r["service_no"], hour.isoformat())
        g = groups.get(key)
        if g is None:
            groups[key] = {"samples": 1, "sum": lead, "max": lead}
        else:
            g["samples"] += 1
            g["sum"] += lead
            g["max"] = max(g["max"], lead)
    out = []
    for (stop_id, service_no, hour), g in sorted(groups.items()):
        out.append({
            "stop_id": stop_id,
            "service_no": service_no,
            "hour": hour,
            "samples": g["samples"],
            "avg_lead_minutes": round(g["sum"] / g["samples"], 3),
            "max_lead_minutes": round(g["max"], 3),
        })
    return out


def read_shard(path: Path) -> list[dict]:
    rows = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def read_rollup(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def merge_agg(existing: list[dict], new: list[dict]) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for r in list(existing) + list(new):
        samples = int(r["samples"])
        key = (r["stop_id"], r["service_no"], r["hour"])
        g = groups.setdefault(key, {"samples": 0, "sum": 0.0, "max": float(r["max_lead_minutes"])})
        g["samples"] += samples
        g["sum"] += float(r["avg_lead_minutes"]) * samples
        g["max"] = max(g["max"], float(r["max_lead_minutes"]))
    return [
        {
            "stop_id": stop_id, "service_no": service_no, "hour": hour,
            "samples": g["samples"],
            "avg_lead_minutes": round(g["sum"] / g["samples"], 3),
            "max_lead_minutes": round(g["max"], 3),
        }
        for (stop_id, service_no, hour), g in sorted(groups.items())
    ]


def write_rollup(path: Path, agg: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=[
            "stop_id", "service_no", "hour", "samples", "avg_lead_minutes", "max_lead_minutes"])
        writer.writeheader()
        writer.writerows(agg)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("data-live"))
    parser.add_argument("--raw-days", type=int, default=2)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cutoff = date.today() - timedelta(days=args.raw_days)
    shards_dir = args.data_dir / "shards"
    rolled_files = rolled_rows = deleted = 0
    if shards_dir.exists():
        for shard in sorted(shards_dir.glob("*.jsonl.gz")):
            try:
                shard_date = date.fromisoformat(shard.name[:10])
            except ValueError:
                continue
            if shard_date > cutoff or (shard_date == cutoff and args.raw_days > 0):
                continue
            agg = aggregate(read_shard(shard))
            target = args.data_dir / "rollups" / f"{shard_date.isoformat()}.csv.gz"
            if target.exists():
                agg = merge_agg(read_rollup(target), agg)
            print(f"{shard.name}: {len(agg)} rollup rows -> {target}")
            if not args.dry_run:
                write_rollup(target, agg)
                shard.unlink()
            rolled_files += 1
            rolled_rows += len(agg)
            deleted += 1
    print(f"raw_days={args.raw_days} cutoff={cutoff} rolled_files={rolled_files} "
          f"rolled_rows={rolled_rows} deleted={deleted}" + (" (dry-run)" if args.dry_run else ""))


if __name__ == "__main__":
    main()
