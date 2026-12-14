#!/usr/bin/env python3
"""Poll bus.gov.sg arrivals for every stop in the registry (15-min cadence in Actions).

API (unauthenticated, live-probed 2026-12-13):
  GET https://www.bus.gov.sg/api/trpc/bus.getArrivals?input={"json":{"stopId":"<id>"}}
  -> result.data.json.{busStopCode,busStopName,services[].{serviceNo,originName,
     destinationName,arrivals.{next,next2,next3,nextType,nextLoad,...}}}

Outputs: data/latest.json (full snapshot), data/snapshots/<ts>.jsonl (history rows),
and Postgres rows when DATABASE_URL is set (schema in db/schema.sql).
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

API = "https://www.bus.gov.sg/api/trpc/bus.getArrivals"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}
SLOTS = [("next", "nextType", "nextLoad"), ("next2", "next2Type", "next2Load"), ("next3", "next3Type", "next3Load")]


class Pacer:
    """Global request pacing + shared 429 cooldown across worker threads.

    Fixed registry order meant the same tail stops ate the rate limit every
    cycle; pacing starts evenly and a 429 pauses everyone together instead
    of each thread retrying into the limit.
    """

    def __init__(self, rate_per_sec: float = 0.0):
        self.interval = 1.0 / rate_per_sec if rate_per_sec > 0 else 0.0
        self._lock = threading.Lock()
        self._next_at = 0.0
        self._cooldown_until = 0.0

    def wait_turn(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                if now >= self._next_at and now >= self._cooldown_until:
                    self._next_at = now + self.interval
                    return
                delay = max(self._next_at, self._cooldown_until) - now
            time.sleep(min(delay, 0.5))

    def trip_cooldown(self, seconds: float) -> None:
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + seconds)


def fetch_stop(stop_id: str, pacer: Pacer | None = None) -> dict:
    qs = urllib.parse.urlencode({"input": json.dumps({"json": {"stopId": stop_id}})})
    url = f"{API}?{qs}"
    last_err: Exception | None = None
    for attempt in range(4):
        if pacer is not None:
            pacer.wait_turn()
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            return payload["result"]["data"]["json"]
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code == 429:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait = float(retry_after) if retry_after and retry_after.isdigit() else min(60.0, 5.0 * (2**attempt))
                if pacer is not None:
                    pacer.trip_cooldown(wait + random.uniform(0, 2))
                else:
                    time.sleep(wait + random.uniform(0, 2))
            else:
                time.sleep(1 + attempt)
        except Exception as exc:  # noqa: BLE001 - retried then surfaced in summary
            last_err = exc
            time.sleep(1 + attempt)
    raise RuntimeError(f"stop {stop_id}: {last_err}")


def rows_for(stop: dict, snapshot_ts: str, seqs: tuple[int, ...] = (1, 2, 3)) -> list[dict]:
    rows: list[dict] = []
    for svc in stop.get("services") or []:
        arrivals = svc.get("arrivals") or {}
        for seq, (when_key, type_key, load_key) in enumerate(SLOTS, start=1):
            eta = arrivals.get(when_key)
            if not eta or seq not in seqs:
                continue
            rows.append(
                {
                    "snapshot_ts": snapshot_ts,
                    "stop_id": stop.get("busStopCode"),
                    "stop_name": stop.get("busStopName"),
                    "service_no": svc.get("serviceNo"),
                    "origin": svc.get("originName"),
                    "destination": svc.get("destinationName"),
                    "seq": seq,
                    "eta": eta,
                    "vehicle_type": arrivals.get(type_key),
                    "load": arrivals.get(load_key),
                }
            )
    return rows


def shard_of(stop_id: str, shards: int) -> int:
    return zlib.crc32(stop_id.encode()) % shards


def load_stops(args: argparse.Namespace) -> tuple[list[str], dict[str, dict]]:
    meta: dict[str, dict] = {}
    if args.stop_id:
        ids = list(args.stop_id)
    else:
        data = json.loads(Path(args.stops_file).read_text(encoding="utf-8"))
        ids = []
        for e in data:
            if isinstance(e, dict):
                sid = str(e["stopId"])
                meta[sid] = e
            else:
                sid = str(e)
            ids.append(sid)
    if args.max_stops:
        ids = ids[: args.max_stops]
    if getattr(args, "shards", 1) > 1:
        ids = [s for s in ids if shard_of(s, args.shards) == args.shard]
    return ids, meta


COMPACT_KEYS = ("snapshot_ts", "stop_id", "service_no", "seq", "eta", "vehicle_type", "load")


def merge_rows(old_rows: list[dict], new_rows: list[dict], polled_ids) -> list[dict]:
    polled = set(polled_ids)
    return list(new_rows) + [r for r in old_rows if r.get("stop_id") not in polled]


def append_shard_gz(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "ab", compresslevel=6) as gz:
        for row in rows:
            compact = {k: row.get(k) for k in COMPACT_KEYS}
            gz.write((json.dumps(compact, separators=(",", ":")) + "\n").encode("utf-8"))


def insert_db(rows: list[dict], stops_meta: dict[str, dict] | None = None) -> None:
    import psycopg  # optional dep, only when DATABASE_URL is set

    stops_meta = stops_meta or {}
    stops = {
        (
            r["stop_id"],
            r["stop_name"],
            stops_meta.get(r["stop_id"], {}).get("lat"),
            stops_meta.get(r["stop_id"], {}).get("lng"),
        )
        for r in rows
        if r["stop_id"]
    }
    services = {(r["service_no"], r["origin"], r["destination"]) for r in rows if r["service_no"]}
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO stops(stop_id, name, lat, lng) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (stop_id) DO UPDATE SET name = EXCLUDED.name, "
                "lat = COALESCE(EXCLUDED.lat, stops.lat), lng = COALESCE(EXCLUDED.lng, stops.lng), updated_at = now()",
                sorted(stops),
            )
            cur.executemany(
                "INSERT INTO services(service_no, origin, destination) VALUES (%s, %s, %s) "
                "ON CONFLICT (service_no) DO UPDATE SET origin = EXCLUDED.origin, "
                "destination = EXCLUDED.destination, updated_at = now()",
                sorted(services),
            )
            cur.executemany(
                "INSERT INTO arrivals(snapshot_ts, stop_id, service_no, seq, eta, vehicle_type, load) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        datetime.fromisoformat(r["snapshot_ts"]),
                        r["stop_id"],
                        r["service_no"],
                        r["seq"],
                        datetime.fromisoformat(r["eta"]),
                        r["vehicle_type"],
                        r["load"],
                    )
                    for r in rows
                ],
            )
        conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stops-file", default="data/stops.json")
    parser.add_argument("--stop-id", action="append", default=[], help="poll only this stop (repeatable)")
    parser.add_argument("--max-stops", type=int, default=None, help="limit stops polled (smoke runs)")
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--seqs", default="1,2,3", help="arrival slots to store, e.g. 1 for Actions/PG tier")
    parser.add_argument("--shards", type=int, default=1, help="split stops by hash(stop_id) mod N (throttle relief)")
    parser.add_argument("--shard", type=int, default=0, help="shard index to poll when --shards > 1")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--merge-latest", action="store_true",
                        help="keep previous latest.json rows for unpolled stops (sharded runs on the data branch)")
    parser.add_argument("--raw-daily", action="store_true",
                        help="append compact rows to shards/<date>.jsonl.gz (git-as-DB raw tier)")
    parser.add_argument("--skip-snapshot", action="store_true", help="do not write snapshots/<ts>.jsonl")
    parser.add_argument("--rate-per-sec", type=float, default=0.0,
                        help="max request starts/sec across threads (0 = unpaced; Actions uses 3)")
    args = parser.parse_args()

    stop_ids, stops_meta = load_stops(args)
    seqs = tuple(int(s) for s in args.seqs.split(",") if s.strip())
    snapshot_ts = datetime.now(timezone.utc).isoformat()
    random.shuffle(stop_ids)
    pacer = Pacer(args.rate_per_sec)
    rows: list[dict] = []
    errors = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {pool.submit(fetch_stop, sid, pacer): sid for sid in stop_ids}
        for fut in as_completed(futures):
            try:
                rows.extend(rows_for(fut.result(), snapshot_ts, seqs))
            except Exception as exc:  # noqa: BLE001 - counted, run continues
                errors += 1
                print(f"WARN {futures[fut]}: {exc}", file=__import__("sys").stderr)

    args.data_dir.mkdir(parents=True, exist_ok=True)
    stops_with_rows = len({r["stop_id"] for r in rows if r["stop_id"]})
    coverage_pct = round(100.0 * stops_with_rows / len(stop_ids), 1) if stop_ids else 0.0
    latest_rows = rows
    if args.merge_latest:
        existing = args.data_dir / "latest.json"
        if existing.exists():
            try:
                old_rows = json.loads(existing.read_text(encoding="utf-8")).get("arrivals") or []
                latest_rows = merge_rows(old_rows, rows, stop_ids)
            except Exception:
                latest_rows = rows
    latest = {
        "generated_at": snapshot_ts,
        "stops_polled": len(stop_ids),
        "stops_with_rows": stops_with_rows,
        "coverage_pct": coverage_pct,
        "errors": errors,
        "arrivals": latest_rows,
    }
    (args.data_dir / "latest.json").write_text(json.dumps(latest, ensure_ascii=False), encoding="utf-8")
    if not args.skip_snapshot:
        snapshots = args.data_dir / "snapshots"
        snapshots.mkdir(exist_ok=True)
        stamp = snapshot_ts.replace(":", "").replace("-", "").replace("+", "p").replace(".", "")
        with (snapshots / f"{stamp}.jsonl").open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    if args.raw_daily and rows:
        append_shard_gz(args.data_dir / "shards" / f"{snapshot_ts[:10]}.jsonl.gz", rows)

    if os.environ.get("DATABASE_URL"):
        insert_db(rows, stops_meta)
        print("db: inserted")
    print(f"stops={len(stop_ids)} rows={len(rows)} errors={errors} "
          f"coverage={stops_with_rows}/{len(stop_ids)} ({coverage_pct}%) snapshot={snapshot_ts}")


if __name__ == "__main__":
    main()
