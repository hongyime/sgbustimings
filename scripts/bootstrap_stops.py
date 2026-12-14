#!/usr/bin/env python3
"""Bootstrap data/stops.json (stop registry).

Default source (no key, updated by BusRouter SG from LTA DataMall):
  https://data.busrouter.sg/v1/raw/bus-stops.datamall.json
  -> [{"BusStopCode": "54621", "RoadName": ..., "Description": <name>, "Latitude": ..., "Longitude": ...}]

Alternative: --source gtfs --url <gtfs.zip> reads stops.txt from a GTFS zip
(stop_code preferred as stopId). Canonical LTA DataMall BusStops API
(datamall2.mytransport.sg/ltaodataservice/BusStops) needs a free AccountKey;
use --source datamall --url <url> --account-key <key> if you prefer first-party.
Output entries: {"stopId": ..., "name": ..., "lat": ..., "lng": ...}
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import urllib.request
import zipfile
from pathlib import Path

BUSROUTER_URL = "https://data.busrouter.sg/v1/raw/bus-stops.datamall.json"


def parse_busrouter(data: list) -> list[dict]:
    return [
        {
            "stopId": str(row["BusStopCode"]),
            "name": row.get("Description") or None,
            "lat": row.get("Latitude"),
            "lng": row.get("Longitude"),
        }
        for row in data
        if row.get("BusStopCode")
    ]


def from_busrouter(url: str) -> list[dict]:
    with urllib.request.urlopen(url, timeout=120) as resp:  # noqa: S310 - operator/bookmarked URL
        data = json.loads(resp.read().decode("utf-8"))
    return parse_busrouter(data)


def parse_gtfs_text(text: str) -> list[dict]:
    stops = []
    for row in csv.DictReader(io.StringIO(text)):
        stop_id = (row.get("stop_code") or row.get("stop_id") or "").strip()
        if not stop_id:
            continue
        stops.append(
            {
                "stopId": stop_id,
                "name": (row.get("stop_name") or "").strip() or None,
                "lat": float(row["stop_lat"]) if row.get("stop_lat") else None,
                "lng": float(row["stop_lon"]) if row.get("stop_lon") else None,
            }
        )
    return stops


def from_gtfs(url: str) -> list[dict]:
    with urllib.request.urlopen(url, timeout=300) as resp:  # noqa: S310 - operator-supplied URL
        archive = zipfile.ZipFile(io.BytesIO(resp.read()))
    stops_name = next(n for n in archive.namelist() if n.endswith("stops.txt"))
    return parse_gtfs_text(archive.read(stops_name).decode("utf-8-sig"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["busrouter", "gtfs"], default="busrouter")
    parser.add_argument("--url", default="", help="override source URL (GTFS zip or BusRouter JSON)")
    parser.add_argument("--out", type=Path, default=Path("data/stops.json"))
    args = parser.parse_args()

    if args.source == "busrouter":
        stops = from_busrouter(args.url or BUSROUTER_URL)
    else:
        url = args.url or os.environ.get("GTFS_URL", "")
        if not url:
            raise SystemExit("GTFS URL required: pass --url or set GTFS_URL")
        stops = from_gtfs(url)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(stops, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"source={args.source} stops={len(stops)} -> {args.out}")


if __name__ == "__main__":
    main()
