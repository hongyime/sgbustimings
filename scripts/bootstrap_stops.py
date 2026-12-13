#!/usr/bin/env python3
"""Bootstrap data/stops.json (stop registry) from a GTFS static zip's stops.txt.

Usage: python scripts/bootstrap_stops.py --url <gtfs.zip URL> [--out data/stops.json]
      or set GTFS_URL in the environment.

The canonical public GTFS URL is recorded in SPEC.md/research doc once confirmed;
until then this takes the URL explicitly so the collector never guesses a source.
Output entries: {"stopId": <stop_code or stop_id>, "name": ..., "lat": ..., "lng": ...}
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("GTFS_URL", ""), help="GTFS zip URL (or env GTFS_URL)")
    parser.add_argument("--out", type=Path, default=Path("data/stops.json"))
    args = parser.parse_args()
    if not args.url:
        raise SystemExit("GTFS URL required: pass --url or set GTFS_URL (see SPEC.md open items)")

    with urllib.request.urlopen(args.url, timeout=120) as resp:  # noqa: S310 - operator-supplied URL
        archive = zipfile.ZipFile(io.BytesIO(resp.read()))
    stops_name = next(n for n in archive.namelist() if n.endswith("stops.txt"))
    text = archive.read(stops_name).decode("utf-8-sig")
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
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(stops, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"stops={len(stops)} -> {args.out}")


if __name__ == "__main__":
    main()
