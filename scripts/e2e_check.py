#!/usr/bin/env python3
"""E2E check against a running backend: endpoints return the seeded stop/service.

Usage: BASE_URL=http://127.0.0.1:18080 python scripts/e2e_check.py
(Seed first: DATABASE_URL=... python scripts/collector.py --stop-id 54621 --seqs 1)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:18080").rstrip("/")


def get(path: str) -> dict:
    with urllib.request.urlopen(f"{BASE}{path}", timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    health = get("/health")
    assert health["status"] == "ok", health
    stops = get("/api/stops")
    assert any(s["stopId"] == "54621" for s in stops["stops"]), "seeded stop 54621 missing"
    assert any(s["lat"] is not None for s in stops["stops"]), "no stop coordinates"
    arrivals = get("/api/stops/54621/arrivals")
    assert arrivals["arrivals"], "no arrivals for seeded stop"
    history = get("/api/stops/54621/history?days=7")
    assert history["rows"], "no history rows"
    stats = get("/api/stats")
    assert stats["stops"] >= 1 and stats["services"] >= 1, stats
    with urllib.request.urlopen(f"{BASE}/", timeout=30) as resp:
        html = resp.read().decode("utf-8")
    assert "SG Bus Timings" in html and 'id="map"' in html and 'id="chart"' in html, "frontend shell incomplete"
    assert 'id="stopFilter"' in html, "stop filter missing"
    assert 'integrity="sha256-' in html, "Leaflet SRI missing"
    assert "const esc =" in html, "HTML escape helper missing"
    print(f"E2E OK base={BASE} health={health} stats={stats}")


if __name__ == "__main__":
    sys.exit(main())
