from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import logging
import math
import os
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TypedDict

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None  # type: ignore[assignment]

try:
    import redis
except ImportError:  # pragma: no cover
    redis = None  # type: ignore[assignment]

app = FastAPI(title="sgbustimings")
logger = logging.getLogger("sgbustimings")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
DB_URL = os.environ.get("DATABASE_URL", "")
REDIS_URL = os.environ.get("REDIS_URL", "")
DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
WEB_DIR = Path(os.environ.get("WEB_DIR", "/app/web"))
DATA_RAW_BASE = os.environ.get(
    "DATA_RAW_BASE", "https://raw.githubusercontent.com/hongyime/sgbustimings/data")
_remote_cache: dict[str, tuple[float, bytes]] = {}
# shortcut: TTL-only invalidation for cached history; 5 min staleness is fine for the chart.
HISTORY_CACHE_TTL = 300
EXPLORER_CACHE_TTL = 300
TREND_DAYS = 7
TREND_LEAD_MIN_MINUTES = 0.0
TREND_LEAD_MAX_MINUTES = 180.0
TREND_DIRECTION_MIN_SAMPLES = 20
TREND_DIRECTION_MIN_BUCKETS = 2
# Product window for recorded-prediction availability; hourly retention is deployment-configured.
FREQUENCY_DAYS = 90
DISPERSION_DAYS = 90
# A service needs this many valid recorded states before it gets any score, and
# this many before it is ranked. Below the first gate it is progress only.
CONSISTENCY_MIN_SCORE_SAMPLES = 7
CONSISTENCY_MIN_RANK_SAMPLES = 30
# Freshness bands for monitoring: 90 min is the 15-min cadence plus cron jitter;
# 1200 min (20 h) is the justified hard limit from observed Actions cron gaps.
MONITORING_FRESH_MINUTES = 90
MONITORING_STALE_MINUTES = 1200
DISPERSION_STALL_DAYS = 3
EXPLORER_DAYS = (7, 30, 90, 365)
PLANNING_BOUNDARY_VINTAGE = (
    "URA Master Plan 2025 planning areas (Dec 2025 data), data.gov.sg d_2cc750190544007400b2cfd5d7f53209, retrieved 2026-12-19"
)
POPULATION_DATASET_ID = "d_c5001956eb3cba0d6805f7c28f53d4db"
POPULATION_ROWS = 55
POPULATION_MISMATCH_NOTE = (
    "Population is GHS 2025 on URA MP2019 planning areas; geometry is URA MP2025. "
    "Name equality does not imply identical boundaries or spatial allocation. "
    "Per-10k values are a dual-vintage comparison only."
)
ACCESS_PROXY_NAME = "400 m straight-line stop-access proxy"
ACCESS_RADIUS_M = 400.0
ACCESS_DOES_NOT_MEAN = [
    "walking distance", "network distance", "catchment population",
    "service frequency", "vehicle location",
]
ACCESS_ZERO_HANDLING = (
    "A stop with no stop within 400 m still has a nearest-stop distance and counts as "
    "0 neighbours; nearest distance is null only when fewer than two stops have "
    "coordinates. Areas with no stops get null share and median; median is null when no "
    "stop in the area has a nearest distance. Share is over stops with coordinates. "
    "Neighbours come from the whole registry, so a stop outside every planning area can "
    "be a neighbour but appears in no area row."
)
EARTH_RADIUS_M = 6371008.8
# 400 m spans under 0.0036 deg of latitude and (near Singapore) longitude, so the
# 3x3 block of cells around a stop always contains every stop within the radius.
ACCESS_GRID_CELL_DEG = ACCESS_RADIUS_M / 111000.0
_explorer_areas: list[dict] | None = None
_stop_area: dict[str, str] | None = None
_registry_stop_area: dict[str, str] | None = None
_registry_area_counts: dict[str, int] | None = None
_population_cache: tuple[dict[str, dict], dict, str | None] | None = None
_stop_access_cache: dict[str, dict] | None = None


class DispersionHourRow(TypedDict):
    hour: str | None
    samples: int
    valid_samples: int | None
    coverage_share: float | None
    dispersion_recorded: bool
    min_lead_minutes: float | None
    stddev_lead_minutes: float | None
    p50_lead_minutes: float | None
    p90_lead_minutes: float | None


class ConsistencyRow(TypedDict):
    service_no: str
    samples: int
    hour_rows: int
    legacy_null_hours: int
    stops: int
    weighted_mean_stddev_minutes: float | None
    weighted_mean_p50_minutes: float | None
    weighted_mean_p90_minutes: float | None
    spread_p90_minus_p50_minutes: float | None
    relative_spread: float | None
    coverage_state: str
    rank: int | None


def planning_areas() -> list[dict]:
    global _explorer_areas
    if _explorer_areas is not None:
        return _explorer_areas
    areas: list[dict] = []
    try:
        features = json.loads(
            _data_file("planning_areas.geojson").read_text(encoding="utf-8")
        ).get("features") or []
    except Exception as exc:
        logger.warning("planning areas load failed err=%s", type(exc).__name__)
        features = []
    for feature in features:
        props = feature.get("properties") or {}
        geom = feature.get("geometry") or {}
        if geom.get("type") == "Polygon":
            polygons = [geom.get("coordinates") or []]
        elif geom.get("type") == "MultiPolygon":
            polygons = geom.get("coordinates") or []
        else:
            continue
        xs = [pt[0] for poly in polygons for ring in poly for pt in ring]
        ys = [pt[1] for poly in polygons for ring in poly for pt in ring]
        if not xs or not props.get("PLN_AREA_C"):
            continue
        areas.append({
            "name": props.get("PLN_AREA_N"),
            "code": props.get("PLN_AREA_C"),
            "region": props.get("REGION_N"),
            "polygons": polygons,
            "bbox": (min(xs), min(ys), max(xs), max(ys)),
        })
    _explorer_areas = areas
    return areas


def _in_ring(lng: float, lat: float, ring: list) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def planning_area_for(lng: float, lat: float) -> str | None:
    for area in planning_areas():
        x0, y0, x1, y1 = area["bbox"]
        if not (x0 <= lng <= x1 and y0 <= lat <= y1):
            continue
        for polygon in area["polygons"]:
            if polygon and _in_ring(lng, lat, polygon[0]) and not any(
                _in_ring(lng, lat, hole) for hole in polygon[1:]
            ):
                return area["code"]
    return None


def _map_stops_to_areas(stops_by_id: dict[str, dict]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for stop_id, row in stops_by_id.items():
        lat, lng = row.get("lat"), row.get("lng")
        if lat is None or lng is None:
            continue
        code = planning_area_for(float(lng), float(lat))
        if code:
            mapping[stop_id] = code
    return mapping


def stop_area_map() -> dict[str, str]:
    global _stop_area
    if _stop_area is None:
        stops_by_id, _ = merged_stops()
        _stop_area = _map_stops_to_areas(stops_by_id)
    return _stop_area


def registry_stop_areas() -> dict[str, str]:
    """Registry stop -> MP2025 area code, cached; /api/access never queries the DB."""
    global _registry_stop_area
    if _registry_stop_area is None:
        _registry_stop_area = _map_stops_to_areas(registry_stops())
    return _registry_stop_area


def registry_area_counts() -> dict[str, int]:
    global _registry_area_counts
    if _registry_area_counts is None:
        counts: dict[str, int] = {}
        for code in registry_stop_areas().values():
            counts[code] = counts.get(code, 0) + 1
        _registry_area_counts = counts
    return _registry_area_counts


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Exact great-circle distance in metres on the mean Earth sphere."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    a = min(1.0, max(0.0, a))
    return 2 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def stop_access_metrics(stops: dict[str, dict]) -> dict[str, dict]:
    """Per stop: nearest-stop distance (m) and count of other stops within 400 m.

    Spatial grid with expanding rings: exact haversine runs only on candidate cells,
    never on all pairs of the 5,210-stop registry. After ring k, any unvisited stop is
    more than k cells away, so the search stops once the best distance found is below
    that safe lower bound. Nearest stays null only with fewer than two valid stops.
    """
    points: list[tuple[str, float, float]] = []
    for stop_id in sorted(stops):
        row = stops[stop_id]
        lat, lng = row.get("lat"), row.get("lng")
        if lat is None or lng is None:
            continue
        points.append((stop_id, float(lat), float(lng)))
    if not points:
        return {}
    if len(points) == 1:
        return {points[0][0]: {"nearest_m": None, "neighbours_400m": 0}}
    buckets: dict[tuple[int, int], list[tuple[str, float, float]]] = {}
    for point in points:
        key = (math.floor(point[1] / ACCESS_GRID_CELL_DEG),
               math.floor(point[2] / ACCESS_GRID_CELL_DEG))
        buckets.setdefault(key, []).append(point)
    m_per_deg = math.pi * EARTH_RADIUS_M / 180
    min_cos = min(math.cos(math.radians(abs(lat))) for _, lat, _ in points)
    ring_bound_m = ACCESS_GRID_CELL_DEG * m_per_deg * min_cos
    metrics: dict[str, dict] = {}
    for stop_id, lat, lng in points:
        row = math.floor(lat / ACCESS_GRID_CELL_DEG)
        col = math.floor(lng / ACCESS_GRID_CELL_DEG)
        nearest: float | None = None
        neighbours = 0
        ring = 0
        while True:
            for d_row in range(-ring, ring + 1):
                for d_col in range(-ring, ring + 1):
                    if ring and max(abs(d_row), abs(d_col)) != ring:
                        continue
                    for other_id, other_lat, other_lng in buckets.get((row + d_row, col + d_col), ()):
                        if other_id == stop_id:
                            continue
                        distance = haversine_m(lat, lng, other_lat, other_lng)
                        if distance <= ACCESS_RADIUS_M:
                            neighbours += 1
                        if nearest is None or distance < nearest:
                            nearest = distance
            if nearest is not None and nearest <= ring * ring_bound_m:
                break
            ring += 1
        metrics[stop_id] = {"nearest_m": nearest, "neighbours_400m": neighbours}
    return metrics


def stop_access() -> dict[str, dict]:
    """Cached proxy metrics from the frozen registry: same input, same output."""
    global _stop_access_cache
    if _stop_access_cache is None:
        _stop_access_cache = stop_access_metrics(registry_stops())
    return _stop_access_cache


def population_asset() -> tuple[dict[str, dict], dict, str | None]:
    """(by uppercase name, _meta, error). Fails closed on invalid shape/count/names."""
    global _population_cache
    if _population_cache is not None:
        return _population_cache
    by_name: dict[str, dict] = {}
    meta: dict = {}
    error = None
    try:
        raw = json.loads(_data_file("population_ghs2025.json").read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("_meta"), dict) or not isinstance(raw.get("areas"), list):
            raise ValueError("expected {_meta: object, areas: list}")
        meta = raw["_meta"]
        for rec in raw["areas"]:
            if not isinstance(rec, dict):
                raise ValueError("record is not an object")
            name = rec.get("name")
            pop = rec.get("population")
            source_value = rec.get("source_value")
            status = rec.get("status")
            if not isinstance(name, str) or not name or name != name.strip().upper():
                raise ValueError(f"invalid name {name!r}")
            if name in by_name:
                raise ValueError(f"duplicate name {name}")
            if pop is None:
                if status != "nil_or_negligible" or source_value != "-":
                    raise ValueError(f"null population without the nil/negligible sentinel: {name}")
            elif not isinstance(pop, int) or isinstance(pop, bool) or pop <= 0:
                raise ValueError(f"invalid population for {name}: {pop!r}")
            by_name[name] = {
                "population": pop,
                "source_value": source_value,
                "status": status or ("reported" if pop is not None else "nil_or_negligible"),
            }
        if len(by_name) != POPULATION_ROWS:
            raise ValueError(f"expected {POPULATION_ROWS} planning-area totals, got {len(by_name)}")
    except Exception as exc:
        by_name, meta, error = {}, {}, f"invalid population asset: {exc}"
        logger.warning("population asset load failed err=%s", exc)
    _population_cache = (by_name, meta, error)
    return _population_cache


def fetch_remote(path: str, ttl: float = 300.0) -> bytes | None:
    hit = _remote_cache.get(path)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        with urllib.request.urlopen(f"{DATA_RAW_BASE}/{path}", timeout=20) as resp:
            body = resp.read()
    except Exception as exc:
        logger.warning("remote fetch failed path=%s err=%s", path, type(exc).__name__)
        return None
    _remote_cache[path] = (time.time(), body)
    return body


def remote_latest_rows() -> list[dict]:
    body = fetch_remote("latest.json", ttl=120.0)
    if not body:
        return []
    try:
        return json.loads(body.decode("utf-8")).get("arrivals") or []
    except Exception as exc:
        logger.warning("remote latest parse failed err=%s", type(exc).__name__)
        return []


def db_conn():
    if psycopg is None or not DB_URL:
        return None
    try:
        return psycopg.connect(DB_URL)
    except Exception as exc:
        logger.warning("database connect failed err=%s", type(exc).__name__)
        return None


_redis_client = None
_redis_tried = False


def redis_client():
    global _redis_client, _redis_tried
    if _redis_tried:
        return _redis_client
    _redis_tried = True
    if redis is None or not REDIS_URL:
        return None
    try:
        _redis_client = redis.from_url(
            REDIS_URL, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        return _redis_client
    except Exception as exc:
        logger.warning("redis client failed err=%s", type(exc).__name__)
        return None


def _cache_arrivals(client, stop_id: str, rows: list[dict]) -> None:
    if client is None:
        return
    try:
        client.setex(f"stop:{stop_id}:latest", 900, json.dumps(rows))
    except Exception as exc:
        logger.warning("redis cache set failed stop=%s err=%s", stop_id, type(exc).__name__)


def latest_rows() -> list[dict]:
    path = _data_file("latest.json")
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("arrivals") or []


def _data_file(name: str) -> Path:
    for candidate in (DATA_DIR / name, Path(__file__).resolve().parent.parent / "data" / name):
        if candidate.exists():
            return candidate
    return DATA_DIR / name


def registry_stops() -> dict[str, dict]:
    path = _data_file("stops.json")
    if not path.exists():
        return {}
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("registry stops parse failed err=%s", type(exc).__name__)
        return {}
    out: dict[str, dict] = {}
    for e in entries:
        if isinstance(e, dict) and e.get("stopId"):
            out[str(e["stopId"])] = {
                "stopId": str(e["stopId"]), "name": e.get("name"),
                "lat": e.get("lat"), "lng": e.get("lng"),
            }
    return out


def _git_ok() -> bool:
    hit = _remote_cache.get("latest.json")
    if hit and time.time() - hit[0] < 120:
        return True
    return bool(remote_latest_rows())


@app.get("/health")
def health() -> dict:
    conn = db_conn()
    db_ok = conn is not None
    if conn is not None:
        conn.close()
    redis_ok = False
    client = redis_client()
    if client is not None:
        try:
            redis_ok = bool(client.ping())
        except Exception as exc:
            logger.warning("redis ping failed err=%s", type(exc).__name__)
    return {"status": "ok", "db": db_ok, "redis": redis_ok, "git_data": _git_ok()}


def merged_stops() -> tuple[dict[str, dict], bool]:
    merged = registry_stops()
    conn = db_conn()
    if conn is None:
        return merged, False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT stop_id, name, lat, lng FROM stops ORDER BY stop_id")
            for r in cur.fetchall():
                row = {"stopId": r[0], "name": r[1], "lat": r[2], "lng": r[3]}
                base = merged.get(r[0])
                if base:
                    for key in ("lat", "lng"):
                        if row[key] is None:
                            row[key] = base[key]
                merged[r[0]] = row
    finally:
        conn.close()
    return merged, True


@app.get("/api/stops")
def stops() -> dict:
    merged, used_db = merged_stops()
    if merged:
        source = "db+registry" if used_db else "registry"
        return {"source": source, "stops": [merged[k] for k in sorted(merged)]}
    seen: dict[str, str | None] = {}
    for row in latest_rows():
        seen[row["stop_id"]] = row.get("stop_name")
    return {
        "source": "latest.json",
        "stops": [{"stopId": k, "name": v, "lat": None, "lng": None} for k, v in sorted(seen.items())],
    }


@app.get("/api/stops/{stop_id}/arrivals")
def arrivals(stop_id: str) -> dict:
    client = redis_client()
    if client is not None:
        try:
            cached = client.get(f"stop:{stop_id}:latest")
        except Exception as exc:
            logger.warning("redis cache get failed stop=%s err=%s", stop_id, type(exc).__name__)
            cached = None
        if cached:
            try:
                return {"source": "redis", "arrivals": json.loads(cached)}
            except Exception as exc:
                logger.warning("redis cache corrupt stop=%s err=%s", stop_id, type(exc).__name__)
    conn = db_conn()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT snapshot_ts, service_no, seq, eta, vehicle_type, load FROM arrivals "
                    "WHERE stop_id = %s AND snapshot_ts = (SELECT MAX(snapshot_ts) FROM arrivals WHERE stop_id = %s) "
                    "ORDER BY service_no, seq",
                    (stop_id, stop_id),
                )
                rows = [
                    {
                        "snapshot_ts": r[0].isoformat(),
                        "service_no": r[1],
                        "seq": r[2],
                        "eta": r[3].isoformat(),
                        "vehicle_type": r[4],
                        "load": r[5],
                    }
                    for r in cur.fetchall()
                ]
            if rows:
                _cache_arrivals(client, stop_id, rows)
                return {"source": "db", "arrivals": rows}
        finally:
            conn.close()
    rows = [r for r in remote_latest_rows() if r.get("stop_id") == stop_id]
    if rows:
        _cache_arrivals(client, stop_id, rows)
        return {"source": "git-data", "arrivals": rows}
    rows = [r for r in latest_rows() if r.get("stop_id") == stop_id]
    _cache_arrivals(client, stop_id, rows)
    return {"source": "latest.json", "arrivals": rows}


def git_history_rows(stop_id: str, service: str | None, days: int) -> list[dict]:
    rows: list[dict] = []
    seen: set[tuple] = set()
    for r in remote_latest_rows() or latest_rows():
        if r.get("stop_id") != stop_id or (service and r.get("service_no") != service):
            continue
        key = (r.get("snapshot_ts"), r.get("service_no"), r.get("seq"))
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "snapshot_ts": r.get("snapshot_ts"), "service_no": r.get("service_no"),
            "seq": r.get("seq"), "eta": r.get("eta"),
            "vehicle_type": r.get("vehicle_type"), "load": r.get("load"),
        })
    today = datetime.now(timezone.utc).date()
    for offset in range(days):
        day = today - timedelta(days=offset)
        body = fetch_remote(f"rollups/{day.isoformat()}.csv.gz", ttl=600.0)
        if not body:
            continue
        try:
            text = gzip.decompress(body).decode("utf-8")
        except Exception as exc:
            logger.warning("rollup decompress failed day=%s err=%s", day, type(exc).__name__)
            continue
        for rec in csv.DictReader(io.StringIO(text)):
            if rec.get("stop_id") != stop_id or (service and rec.get("service_no") != service):
                continue
            hour = datetime.fromisoformat(rec["hour"])
            rows.append({
                "snapshot_ts": rec["hour"], "service_no": rec["service_no"], "seq": 1,
                "eta": (hour + timedelta(minutes=float(rec["avg_lead_minutes"]))).isoformat(),
                "vehicle_type": None, "load": None, "rolled_up": True,
            })
    rows.sort(key=lambda r: (r["snapshot_ts"] or "", r["service_no"] or "", r["seq"] or 0))
    return rows


@app.get("/api/stops/{stop_id}/history")
def history(
    stop_id: str,
    service: str | None = None,
    days: int = Query(default=7, ge=1, le=365),
) -> dict:
    cache_key = f"history:{stop_id}:{service or ''}:{days}"
    client = redis_client()
    if client is not None:
        try:
            cached = client.get(cache_key)
            if cached:
                return json.loads(cached)
        except Exception as exc:
            logger.warning("redis history get failed key=%s err=%s", cache_key, type(exc).__name__)
    conn = db_conn()
    if conn is None:
        result = {"source": "git-rollups", "stop_id": stop_id,
                  "rows": git_history_rows(stop_id, service, days)}
    else:
        try:
            with conn.cursor() as cur:
                sql = (
                    "SELECT snapshot_ts, service_no, seq, eta, vehicle_type, load FROM arrivals "
                    "WHERE stop_id = %s AND snapshot_ts >= now() - (%s || ' days')::interval "
                )
                params: list = [stop_id, str(days)]
                if service:
                    sql += "AND service_no = %s "
                    params.append(service)
                sql += "ORDER BY snapshot_ts, service_no, seq"
                cur.execute(sql, params)
                rows = [
                    {
                        "snapshot_ts": r[0].isoformat(),
                        "service_no": r[1],
                        "seq": r[2],
                        "eta": r[3].isoformat(),
                        "vehicle_type": r[4],
                        "load": r[5],
                    }
                    for r in cur.fetchall()
                ]
                hourly_sql = (
                    "SELECT hour, service_no, avg_lead_minutes FROM hourly_stats "
                    "WHERE stop_id = %s AND hour >= now() - (%s || ' days')::interval "
                    "AND hour < now() - interval '48 hours' "
                )
                hourly_params: list = [stop_id, str(days)]
                if service:
                    hourly_sql += "AND service_no = %s "
                    hourly_params.append(service)
                hourly_sql += "ORDER BY hour, service_no"
                cur.execute(hourly_sql, hourly_params)
                for hour, service_no, avg_lead in cur.fetchall():
                    rows.append({
                        "snapshot_ts": hour.isoformat(),
                        "service_no": service_no,
                        "seq": 1,
                        "eta": (hour + timedelta(minutes=float(avg_lead))).isoformat(),
                        "vehicle_type": None,
                        "load": None,
                        "rolled_up": True,
                    })
                rows.sort(key=lambda r: (r["snapshot_ts"], r["service_no"], r["seq"]))
                if not rows:
                    result = {"source": "git-rollups", "stop_id": stop_id,
                              "rows": git_history_rows(stop_id, service, days)}
                else:
                    source = "db+hourly" if any(r.get("rolled_up") for r in rows) else "db"
                    result = {"source": source, "stop_id": stop_id, "rows": rows}
        finally:
            conn.close()
    if client is not None:
        try:
            client.setex(cache_key, HISTORY_CACHE_TTL, json.dumps(result))
        except Exception as exc:
            logger.warning("redis history set failed key=%s err=%s", cache_key, type(exc).__name__)
    return result


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def trend_buckets(now: datetime, arrival_rows: list, hourly_rows: list) -> list[dict]:
    """7 UTC day buckets, oldest first; sample-weighted recorded ETA lead per day."""
    today = _as_utc(now).date()
    days = [today - timedelta(days=offset) for offset in range(TREND_DAYS - 1, -1, -1)]
    acc = {
        day: {"samples": 0, "lead_sum": 0.0, "raw_samples": 0, "rollup_samples": 0}
        for day in days
    }
    for snapshot_ts, eta in arrival_rows:
        if not isinstance(snapshot_ts, datetime) or not isinstance(eta, datetime):
            continue
        lead = (eta - snapshot_ts).total_seconds() / 60.0
        if not (TREND_LEAD_MIN_MINUTES <= lead <= TREND_LEAD_MAX_MINUTES):
            continue
        bucket = acc.get(_as_utc(snapshot_ts).date())
        if bucket is not None:
            bucket["samples"] += 1
            bucket["raw_samples"] += 1
            bucket["lead_sum"] += lead
    for hour, samples, avg_lead in hourly_rows:
        if not isinstance(hour, datetime) or samples is None or avg_lead is None:
            continue
        samples = int(samples)
        avg_lead = float(avg_lead)
        if samples <= 0 or not (TREND_LEAD_MIN_MINUTES <= avg_lead <= TREND_LEAD_MAX_MINUTES):
            continue
        bucket = acc.get(_as_utc(hour).date())
        if bucket is not None:
            bucket["samples"] += samples
            bucket["rollup_samples"] += samples
            bucket["lead_sum"] += avg_lead * samples
    return [
        {
            "date": day.isoformat(),
            "samples": acc[day]["samples"],
            "raw_samples": acc[day]["raw_samples"],
            "rollup_samples": acc[day]["rollup_samples"],
            "weighted_avg_lead_minutes": (
                round(acc[day]["lead_sum"] / acc[day]["samples"], 2)
                if acc[day]["samples"] else None),
        }
        for day in days
    ]


def weighted_lead_slope(buckets: list[dict]) -> float | None:
    """Samples-weighted least-squares slope of bucket average over day index."""
    points = [
        (index, b["weighted_avg_lead_minutes"], b["samples"])
        for index, b in enumerate(buckets)
        if b["samples"] and b["weighted_avg_lead_minutes"] is not None
    ]
    total = sum(weight for _, _, weight in points)
    if total <= 0:
        return None
    mean_x = sum(x * weight for x, _, weight in points) / total
    mean_y = sum(y * weight for _, y, weight in points) / total
    denominator = sum(weight * (x - mean_x) ** 2 for x, _, weight in points)
    if denominator == 0:
        return None
    return sum(
        weight * (x - mean_x) * (y - mean_y) for x, y, weight in points
    ) / denominator


@app.get("/api/stops/{stop_id}/trend")
def trend(stop_id: str, service: str = Query(..., min_length=1)) -> dict:
    """DB-only 7-day predicted-wait trend for one stop+service; never falls back to git data."""
    service = service.strip()
    if not service:
        raise HTTPException(status_code=422, detail="service must not be blank")
    now = _now_utc()
    window_start = datetime.combine(
        now.date() - timedelta(days=TREND_DAYS - 1), datetime.min.time(), tzinfo=timezone.utc)
    arrival_rows: list = []
    hourly_rows: list = []
    source = "unavailable"
    conn = db_conn()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT snapshot_ts, eta FROM arrivals "
                    "WHERE stop_id = %s AND service_no = %s AND snapshot_ts >= %s",
                    (stop_id, service, window_start),
                )
                arrival_rows = cur.fetchall()
                cur.execute(
                    "SELECT hour, samples, avg_lead_minutes FROM hourly_stats "
                    "WHERE stop_id = %s AND service_no = %s AND hour >= %s",
                    (stop_id, service, window_start),
                )
                hourly_rows = cur.fetchall()
            source = "db"
        finally:
            conn.close()
    buckets = trend_buckets(now, arrival_rows, hourly_rows)
    samples = sum(b["samples"] for b in buckets)
    bucket_count = sum(1 for b in buckets if b["samples"])
    slope = weighted_lead_slope(buckets)
    gated = (
        samples >= TREND_DIRECTION_MIN_SAMPLES
        and bucket_count >= TREND_DIRECTION_MIN_BUCKETS
        and slope is not None
    )
    slope_value = round(slope, 3) if gated else None
    direction = None
    if slope_value is not None:
        direction = "rising" if slope_value > 0 else "falling" if slope_value < 0 else "flat"
    return {
        "source": source,
        "stop_id": stop_id,
        "service": service,
        "window_days": TREND_DAYS,
        "window_start": window_start.isoformat(),
        "bucket": "UTC day",
        "lead_bounds_minutes": [int(TREND_LEAD_MIN_MINUTES), int(TREND_LEAD_MAX_MINUTES)],
        "direction_gate": {
            "min_samples": TREND_DIRECTION_MIN_SAMPLES,
            "min_buckets": TREND_DIRECTION_MIN_BUCKETS,
        },
        "samples": samples,
        "raw_samples": sum(b["raw_samples"] for b in buckets),
        "rollup_samples": sum(b["rollup_samples"] for b in buckets),
        "bucket_count": bucket_count,
        "slope_minutes_per_day": slope_value,
        "direction": direction,
        "insufficient_data": direction is None,
        "methodology": (
            "Weighted average recorded ETA lead per UTC day over 7 days for one stop and "
            "service, from raw arrivals rows (lead 0-180 min) and hourly_stats averages "
            "weighted by their sample count; raw and rollup sample counts are reported "
            "separately per bucket. "
            "It describes the recorded prediction, not actual arrivals, wait reliability or "
            "vehicle location."
        ),
        "buckets": buckets,
    }


def frequency_hours(arrival_rows: list, hourly_rows: list) -> list[dict]:
    """24 UTC-hour buckets of recorded ETA prediction states; a state is not a bus."""
    acc = {
        hour: {"samples": 0, "raw_samples": 0, "rollup_samples": 0, "days": set()}
        for hour in range(24)
    }
    for snapshot_ts, eta in arrival_rows:
        if not isinstance(snapshot_ts, datetime) or not isinstance(eta, datetime):
            continue
        lead = (eta - snapshot_ts).total_seconds() / 60.0
        if not (TREND_LEAD_MIN_MINUTES <= lead <= TREND_LEAD_MAX_MINUTES):
            continue
        ts = _as_utc(snapshot_ts)
        bucket = acc[ts.hour]
        bucket["samples"] += 1
        bucket["raw_samples"] += 1
        bucket["days"].add(ts.date())
    for hour, samples, avg_lead in hourly_rows:
        if not isinstance(hour, datetime) or samples is None or avg_lead is None:
            continue
        samples = int(samples)
        avg_lead = float(avg_lead)
        if samples <= 0 or not (TREND_LEAD_MIN_MINUTES <= avg_lead <= TREND_LEAD_MAX_MINUTES):
            continue
        ts = _as_utc(hour)
        bucket = acc[ts.hour]
        bucket["samples"] += samples
        bucket["rollup_samples"] += samples
        bucket["days"].add(ts.date())
    return [
        {
            "utc_hour": hour,
            "samples": acc[hour]["samples"],
            "raw_samples": acc[hour]["raw_samples"],
            "rollup_samples": acc[hour]["rollup_samples"],
            "active_utc_days": len(acc[hour]["days"]),
            "avg_prediction_states_per_active_day": (
                round(acc[hour]["samples"] / len(acc[hour]["days"]), 2)
                if acc[hour]["days"] else None),
        }
        for hour in range(24)
    ]


@app.get("/api/stops/{stop_id}/frequency")
def frequency(stop_id: str, service: str = Query(..., min_length=1)) -> dict:
    """DB-only 90-day recorded-prediction availability per UTC hour for one stop+service."""
    service = service.strip()
    if not service:
        raise HTTPException(status_code=422, detail="service must not be blank")
    now = _now_utc()
    window_start = now - timedelta(days=FREQUENCY_DAYS)
    arrival_rows: list = []
    hourly_rows: list = []
    source = "unavailable"
    conn = db_conn()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT snapshot_ts, eta FROM arrivals "
                    "WHERE stop_id = %s AND service_no = %s AND snapshot_ts >= %s",
                    (stop_id, service, window_start),
                )
                arrival_rows = cur.fetchall()
                cur.execute(
                    "SELECT hour, samples, avg_lead_minutes FROM hourly_stats "
                    "WHERE stop_id = %s AND service_no = %s AND hour >= %s",
                    (stop_id, service, window_start),
                )
                hourly_rows = cur.fetchall()
            source = "db"
        finally:
            conn.close()
    hours = frequency_hours(arrival_rows, hourly_rows)
    samples = sum(h["samples"] for h in hours)
    return {
        "source": source,
        "stop_id": stop_id,
        "service": service,
        "window_days": FREQUENCY_DAYS,
        "window_start": window_start.isoformat(),
        "bucket": "UTC hour",
        "lead_bounds_minutes": [int(TREND_LEAD_MIN_MINUTES), int(TREND_LEAD_MAX_MINUTES)],
        "samples": samples,
        "raw_samples": sum(h["raw_samples"] for h in hours),
        "rollup_samples": sum(h["rollup_samples"] for h in hours),
        "hour_count": sum(1 for h in hours if h["samples"]),
        "insufficient_data": samples == 0,
        "methodology": (
            "Recorded ETA prediction states per UTC hour over a fixed 90-day window for one "
            "stop and service, from raw arrivals rows (lead 0-180 min) and hourly_stats "
            "averages weighted by their sample count; raw and rollup sample counts are "
            "reported separately per hour and active UTC days dedupe overlapping raw and "
            "hourly dates. Each sample is one of up to three ETA slots - a prediction state, "
            "not a bus. It does not measure bus frequency, headway, actual buses or arrivals, "
            "reliability, schedule adherence or vehicle location."
        ),
        "hours": hours,
    }


def dispersion_hours(rows: list) -> list[DispersionHourRow]:
    """Read hourly_stats dispersion verbatim; NULL stays NULL (not recorded, never 0)."""
    out: list[DispersionHourRow] = []
    for hour, samples, valid, low, stddev, p50, p90 in rows:
        samples_n = int(samples or 0)
        valid_n = None if valid is None else int(valid)
        out.append({
            "hour": _as_utc(hour).isoformat() if isinstance(hour, datetime) else None,
            "samples": samples_n,
            "valid_samples": valid_n,
            "coverage_share": (
                round(valid_n / samples_n, 3) if valid_n is not None and samples_n else None),
            "dispersion_recorded": valid_n is not None,
            "min_lead_minutes": None if low is None else float(low),
            "stddev_lead_minutes": None if stddev is None else float(stddev),
            "p50_lead_minutes": None if p50 is None else float(p50),
            "p90_lead_minutes": None if p90 is None else float(p90),
        })
    return out


@app.get("/api/stops/{stop_id}/dispersion")
def dispersion(stop_id: str, service: str = Query(..., min_length=1)) -> dict:
    """DB-only 90-day hourly dispersion read for one stop+service; no git/latest fallback."""
    service = service.strip()
    if not service:
        raise HTTPException(status_code=422, detail="service must not be blank")
    now = _now_utc()
    window_start = now - timedelta(days=DISPERSION_DAYS)
    conn = db_conn()
    raw: list = []
    source = "unavailable"
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT hour, samples, valid_samples, min_lead_minutes, "
                    "stddev_lead_minutes, p50_lead_minutes, p90_lead_minutes "
                    "FROM hourly_stats WHERE stop_id = %s AND service_no = %s AND hour >= %s "
                    "ORDER BY hour",
                    (stop_id, service, window_start),
                )
                raw = cur.fetchall()
            source = "db"
        finally:
            conn.close()
    hours = dispersion_hours(raw)
    hour_rows = len(hours)
    with_dispersion = sum(1 for h in hours if (h["valid_samples"] or 0) > 0)
    legacy_null = sum(1 for h in hours if h["valid_samples"] is None)
    zero_valid = sum(1 for h in hours if h["valid_samples"] == 0)
    valid_total = sum(h["valid_samples"] or 0 for h in hours)
    samples = sum(h["samples"] for h in hours)
    return {
        "source": source,
        "stop_id": stop_id,
        "service": service,
        "window_days": DISPERSION_DAYS,
        "window_start": window_start.isoformat(),
        "bucket": "UTC hour",
        "lead_bounds_minutes": [int(TREND_LEAD_MIN_MINUTES), int(TREND_LEAD_MAX_MINUTES)],
        "null_meaning": (
            "NULL means not recorded - a row rolled up before dispersion existed or an "
            "hour with no valid recorded state. It is never zero and is never backfilled."
        ),
        "hour_rows": hour_rows,
        "hours_with_dispersion": with_dispersion,
        "legacy_null_hours": legacy_null,
        "zero_valid_hours": zero_valid,
        "samples": samples,
        "valid_samples": valid_total,
        "coverage": {
            "hour_rows": hour_rows,
            "hours_with_dispersion": with_dispersion,
            "legacy_null_hours": legacy_null,
            "hour_share_with_dispersion": (
                round(with_dispersion / hour_rows, 3) if hour_rows else None),
            "sample_share_valid": round(valid_total / samples, 3) if samples else None,
        },
        "insufficient_data": with_dispersion == 0,
        "methodology": (
            "Hourly recorded ETA prediction dispersion for one stop and service over a "
            "fixed 90-day window, read directly from hourly_stats: valid sample count, "
            "minimum, sample standard deviation, p50 and p90 of recorded leads inside "
            "0-180 minutes. Percentiles are PostgreSQL continuous percentiles; stddev is "
            "null below two valid states. Coverage is valid_samples / samples per hour. "
            "It describes recorded ETA predictions only - not actual bus arrivals or "
            "vehicle location, and not a measure of service reliability."
        ),
        "hours": hours,
    }


CONSISTENCY_SQL = (
    "SELECT service_no, "
    "COUNT(*) FILTER (WHERE valid_samples IS NOT NULL AND valid_samples > 0), "
    "COUNT(*) FILTER (WHERE valid_samples IS NULL), "
    "COALESCE(SUM(valid_samples), 0), "
    "COALESCE(SUM(valid_samples) FILTER (WHERE stddev_lead_minutes IS NOT NULL), 0), "
    "COALESCE(SUM(stddev_lead_minutes * valid_samples) "
    "FILTER (WHERE stddev_lead_minutes IS NOT NULL), 0), "
    "COALESCE(SUM(valid_samples) FILTER (WHERE p50_lead_minutes IS NOT NULL), 0), "
    "COALESCE(SUM(p50_lead_minutes * valid_samples) "
    "FILTER (WHERE p50_lead_minutes IS NOT NULL), 0), "
    "COALESCE(SUM(valid_samples) FILTER (WHERE p90_lead_minutes IS NOT NULL), 0), "
    "COALESCE(SUM(p90_lead_minutes * valid_samples) "
    "FILTER (WHERE p90_lead_minutes IS NOT NULL), 0), "
    "COUNT(DISTINCT stop_id) "
    "FROM hourly_stats WHERE hour >= now() - (%s || ' days')::interval "
    "GROUP BY service_no ORDER BY service_no"
)


def consistency_rows(raw: list) -> list[ConsistencyRow]:
    """Per-service dispersion summaries; the sample count decides the coverage state."""
    rows: list[ConsistencyRow] = []
    for (service, hours, legacy, samples, sd_w, sd_sum,
         p50_w, p50_sum, p90_w, p90_sum, stops) in raw:
        samples_n = int(samples or 0)
        mean_sd = round(sd_sum / sd_w, 2) if sd_w else None
        mean_p50 = round(p50_sum / p50_w, 2) if p50_w else None
        mean_p90 = round(p90_sum / p90_w, 2) if p90_w else None
        state = (
            "collecting" if samples_n < CONSISTENCY_MIN_SCORE_SAMPLES
            else "preliminary" if samples_n < CONSISTENCY_MIN_RANK_SAMPLES
            else "rankings"
        )
        rows.append({
            "service_no": service,
            "samples": samples_n,
            "hour_rows": int(hours or 0),
            "legacy_null_hours": int(legacy or 0),
            "stops": int(stops or 0),
            "weighted_mean_stddev_minutes": mean_sd,
            "weighted_mean_p50_minutes": mean_p50,
            "weighted_mean_p90_minutes": mean_p90,
            "spread_p90_minus_p50_minutes": (
                round(mean_p90 - mean_p50, 2)
                if mean_p90 is not None and mean_p50 is not None else None),
            "relative_spread": (
                round(mean_sd / mean_p50, 3)
                if mean_sd is not None and mean_p50 else None),
            "coverage_state": state,
            "rank": None,
        })
    return rows


@app.get("/api/consistency")
def consistency(days: int = Query(default=30, ge=1, le=365)) -> dict:
    """DB-only ETA-prediction consistency lab across services; no git/latest fallback."""
    now = _now_utc()
    window_start = now - timedelta(days=days)
    conn = db_conn()
    raw: list = []
    source = "unavailable"
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(CONSISTENCY_SQL, (str(days),))
                raw = cur.fetchall()
            source = "db"
        finally:
            conn.close()
    rows = consistency_rows(raw)
    ranked = sorted(
        (r for r in rows if r["coverage_state"] == "rankings"),
        key=lambda r: (r["relative_spread"] is None, r["relative_spread"] or 0,
                       r["weighted_mean_stddev_minutes"] or 0, r["service_no"]),
    )
    for index, row in enumerate(ranked, start=1):
        row["rank"] = index
    preliminary = sorted(
        (r for r in rows if r["coverage_state"] == "preliminary"),
        key=lambda r: (-r["samples"], r["service_no"]),
    )
    collecting = [r for r in rows if r["coverage_state"] == "collecting"]
    lab_state = "rankings" if ranked else "preliminary" if preliminary else "collecting"
    return {
        "source": source,
        "days": days,
        "window_start": window_start.isoformat(),
        "min_score_samples": CONSISTENCY_MIN_SCORE_SAMPLES,
        "min_rank_samples": CONSISTENCY_MIN_RANK_SAMPLES,
        "coverage": {
            "state": lab_state,
            "services_with_rows": len(rows),
            "services_with_score": len(ranked) + len(preliminary),
            "ranked_services": len(ranked),
            "preliminary_services": len(preliminary),
            "collecting_services": len(collecting),
            "samples": sum(r["samples"] for r in rows),
        },
        "suppressed_services": len(collecting),
        "rows": ranked + preliminary,
        "methodology": (
            "Per service over the window, from hourly_stats dispersion: valid recorded "
            "states, weighted mean within-hour stddev, p50 and p90, and relative spread "
            "(ratio of the weighted mean stddev to the weighted mean p50). Every score "
            "carries its sample count and window. Below 7 valid samples a service is "
            "collecting and is suppressed; 7-29 is preliminary; 30 or more is ranked. "
            "Lower relative spread means more consistent recorded ETA predictions - it "
            "says nothing about actual bus arrivals, service reliability or vehicle location."
        ),
    }


def _monitoring_age_minutes(now: datetime, value) -> float | None:
    if not isinstance(value, datetime):
        return None
    return round((now - _as_utc(value)).total_seconds() / 60.0, 1)


def _freshness_state(age_minutes: float | None) -> str:
    if age_minutes is None:
        return "unknown"
    if age_minutes <= MONITORING_FRESH_MINUTES:
        return "fresh"
    if age_minutes <= MONITORING_STALE_MINUTES:
        return "lagging"
    return "stale"


@app.get("/api/monitoring")
def monitoring() -> dict:
    """Visible operations status: freshness, coverage, DB size, retention, dispersion."""
    now = _now_utc()
    registry_n = len(registry_stops())
    thresholds = {"fresh": MONITORING_FRESH_MINUTES, "stale": MONITORING_STALE_MINUTES}
    collection: dict = {
        "status": "unavailable",
        "source": "unavailable",
        "latest_snapshot": None,
        "age_minutes": None,
        "registry_stops": registry_n,
        "observed_stops": None,
        "coverage_share": None,
        "coverage_basis": "unavailable",
        "arrivals_rows": None,
        "thresholds_minutes": thresholds,
    }
    database: dict = {"status": "unavailable", "reason": "DATABASE_URL is not configured."}
    retention: dict = {"status": "unavailable", "reason": "DATABASE_URL is not configured."}
    dispersion: dict = {"status": "unavailable", "reason": "DATABASE_URL is not configured."}
    source = "unavailable"
    conn = db_conn()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT MAX(snapshot_ts), MIN(snapshot_ts), COUNT(*), "
                    "COUNT(DISTINCT stop_id) FILTER "
                    "(WHERE snapshot_ts > now() - interval '75 minutes') FROM arrivals")
                latest_ts, oldest_ts, arrivals_n, recent_stops = cur.fetchone()
                cur.execute(
                    "SELECT MIN(hour), MAX(hour), COUNT(*), "
                    "COUNT(*) FILTER (WHERE valid_samples IS NOT NULL), "
                    "COALESCE(SUM(valid_samples), 0), "
                    "MAX(hour) FILTER (WHERE valid_samples IS NOT NULL) FROM hourly_stats")
                hourly_min, hourly_max, hourly_n, dispersion_rows, valid_sum, dispersion_max = (
                    cur.fetchone())
                cur.execute(
                    "SELECT pg_database_size(current_database()), "
                    "pg_total_relation_size('arrivals'), "
                    "pg_total_relation_size('hourly_stats')")
                db_size, arrivals_size, hourly_size = cur.fetchone()
            source = "db"
            age = _monitoring_age_minutes(now, latest_ts)
            recent_n = int(recent_stops or 0)
            collection = {
                "status": _freshness_state(age) if latest_ts is not None else "empty",
                "source": "db",
                "latest_snapshot": latest_ts.isoformat() if latest_ts else None,
                "age_minutes": age,
                "registry_stops": registry_n,
                "observed_stops": recent_n,
                "coverage_share": round(recent_n / registry_n, 3) if registry_n else None,
                "coverage_basis": "distinct stops with raw arrivals in the last 75 minutes",
                "arrivals_rows": int(arrivals_n or 0),
                "thresholds_minutes": thresholds,
            }
            database = {
                "status": "ok",
                "db_size_bytes": int(db_size or 0),
                "arrivals_size_bytes": int(arrivals_size or 0),
                "hourly_stats_size_bytes": int(hourly_size or 0),
            }
            observed_days = (
                round((_as_utc(hourly_max) - _as_utc(hourly_min)).total_seconds() / 86400.0, 1)
                if hourly_min is not None and hourly_max is not None else None)
            retention = {
                "status": "observed" if hourly_n else "empty",
                "hourly_rows": int(hourly_n or 0),
                "hourly_min_hour": _as_utc(hourly_min).isoformat() if hourly_min else None,
                "hourly_max_hour": _as_utc(hourly_max).isoformat() if hourly_max else None,
                "observed_retention_days": observed_days,
                "oldest_raw_snapshot": oldest_ts.isoformat() if oldest_ts else None,
                "rollup_last_run": {
                    "status": "unavailable",
                    "reason": (
                        "Rollup run results are printed to Actions logs only and are not "
                        "stored; only their retained output (hourly_stats rows and pruned "
                        "raw arrivals) is observable here."
                    ),
                },
            }
            days_since = (
                round((now - _as_utc(dispersion_max)).total_seconds() / 86400.0, 1)
                if dispersion_max is not None else None)
            dispersion_state = (
                "no_data" if not hourly_n
                else "accumulating" if days_since is not None
                and days_since <= DISPERSION_STALL_DAYS
                else "stalled")
            dispersion = {
                "status": dispersion_state,
                "hourly_rows": int(hourly_n or 0),
                "rows_with_dispersion": int(dispersion_rows or 0),
                "legacy_null_rows": int((hourly_n or 0) - (dispersion_rows or 0)),
                "valid_samples": int(valid_sum or 0),
                "latest_dispersion_hour": (
                    _as_utc(dispersion_max).isoformat() if dispersion_max else None),
                "days_since_dispersion": days_since,
                "share_with_dispersion": (
                    round(dispersion_rows / hourly_n, 3) if hourly_n else None),
                "thresholds": {"stalled_after_days": DISPERSION_STALL_DAYS},
                "failure_paths": [
                    "database unavailable -> status unavailable, never estimated",
                    "query failure -> status error with the reason",
                    "legacy rows stay null - never backfilled or counted as zero",
                ],
            }
        except Exception as exc:
            logger.warning("monitoring database query failed err=%s", type(exc).__name__)
            reason = f"database query failed: {type(exc).__name__}"
            database = {"status": "error", "reason": reason}
            retention = {"status": "error", "reason": reason}
            dispersion = {"status": "error", "reason": reason}
            collection = dict(collection, status="error", reason=reason)
        finally:
            conn.close()
    if source != "db":
        rows = remote_latest_rows()
        git_source = "git-data"
        if not rows:
            rows = latest_rows()
            git_source = "latest.json"
        if rows:
            latest = max((r.get("snapshot_ts") for r in rows if r.get("snapshot_ts")),
                         default=None)
            latest_dt = datetime.fromisoformat(latest) if latest else None
            age = _monitoring_age_minutes(now, latest_dt)
            observed = len({r.get("stop_id") for r in rows if r.get("stop_id")})
            source = git_source
            collection = {
                "status": _freshness_state(age),
                "source": git_source,
                "latest_snapshot": latest,
                "age_minutes": age,
                "registry_stops": registry_n,
                "observed_stops": observed,
                "coverage_share": round(observed / registry_n, 3) if registry_n else None,
                "coverage_basis": "distinct stops in the latest merged snapshot",
                "arrivals_rows": len(rows),
                "thresholds_minutes": thresholds,
            }
    return {
        "generated_at": now.isoformat(),
        "source": source,
        "collection": collection,
        "rate_limit": {
            "status": "unavailable",
            "signal": None,
            "reason": (
                "No rate-limit data is recorded. The collector handles HTTP 429s in "
                "memory and logs them to Actions output only; no counter is stored in "
                "Postgres, Redis or the archive, so none is reported here."
            ),
        },
        "database": database,
        "retention": retention,
        "dispersion": dispersion,
    }


@app.get("/api/explorer/boundary")
def explorer_boundary():
    path = _data_file("planning_areas.geojson")
    if not path.exists():
        raise HTTPException(status_code=404, detail="planning boundary asset missing")
    return FileResponse(path, media_type="application/geo+json",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/api/explorer")
def explorer(days: int = 30) -> dict:
    if days not in EXPLORER_DAYS:
        raise HTTPException(status_code=400, detail="days must be one of 7, 30, 90, 365")
    cache_key = f"explorer:diversity:{days}"
    client = redis_client()
    if client is not None:
        try:
            cached = client.get(cache_key)
            if cached:
                return json.loads(cached)
        except Exception as exc:
            logger.warning("redis explorer get failed key=%s err=%s", cache_key, type(exc).__name__)
    areas = planning_areas()
    mapping = stop_area_map()
    buckets = {
        area["code"]: {"services": set(), "stops": set(), "first": None, "last": None}
        for area in areas
    }
    source = "unavailable"
    excluded_rows = 0
    rows: list = []
    conn = db_conn()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT stop_id, service_no, MIN(snapshot_ts), MAX(snapshot_ts) FROM arrivals "
                    "WHERE snapshot_ts >= now() - (%s || ' days')::interval "
                    "GROUP BY stop_id, service_no", (str(days),))
                rows = cur.fetchall()
                cur.execute(
                    "SELECT stop_id, service_no, MIN(hour), MAX(hour) FROM hourly_stats "
                    "WHERE hour >= now() - (%s || ' days')::interval "
                    "GROUP BY stop_id, service_no", (str(days),))
                rows += cur.fetchall()
            source = "db"
        finally:
            conn.close()
    for stop_id, service_no, first_ts, last_ts in rows:
        bucket = buckets.get(mapping.get(stop_id))
        if bucket is None:
            excluded_rows += 1
            continue
        bucket["services"].add(service_no)
        bucket["stops"].add(stop_id)
        if first_ts is not None:
            bucket["first"] = first_ts if bucket["first"] is None else min(bucket["first"], first_ts)
        if last_ts is not None:
            bucket["last"] = last_ts if bucket["last"] is None else max(bucket["last"], last_ts)
    window_start = datetime.now(timezone.utc) - timedelta(days=days)
    out_areas = []
    for area in areas:
        bucket = buckets[area["code"]]
        first = bucket["first"]
        if first is not None and first.tzinfo is None:
            first = first.replace(tzinfo=timezone.utc)
        if source != "db" or not bucket["stops"]:
            confidence = "none"
        elif first is not None and first <= window_start + timedelta(days=1):
            confidence = "high"
        else:
            confidence = "medium"
        out_areas.append({
            "name": area["name"],
            "code": area["code"],
            "region": area["region"],
            "distinct_services": len(bucket["services"]),
            "observed_stops": len(bucket["stops"]),
            "first_observation": bucket["first"].isoformat() if bucket["first"] else None,
            "last_observation": bucket["last"].isoformat() if bucket["last"] else None,
            "confidence": confidence,
        })
    result = {
        "source": source,
        "insufficient_data": source != "db",
        "days": days,
        "boundary_vintage": PLANNING_BOUNDARY_VINTAGE,
        "methodology": (
            "Distinct service_no observed at any mapped stop inside each URA planning area within the "
            "lookback window, from the recorded archive. This is archive coverage only - not frequency, "
            "reliability or real-time vehicle location."
        ),
        "confidence_label": (
            "high = archive spans the window; medium = partial window; none = no archive rows"
        ),
        "matched_stops": len(mapping),
        "excluded_service_rows": excluded_rows,
        "areas": out_areas,
    }
    if client is not None:
        try:
            client.setex(cache_key, EXPLORER_CACHE_TTL, json.dumps(result))
        except Exception as exc:
            logger.warning("redis explorer set failed key=%s err=%s", cache_key, type(exc).__name__)
    return result


@app.get("/api/access")
def access() -> dict:
    """Registry-only population comparison and 400 m proxy: no DB, no Redis, no archive query."""
    areas = planning_areas()
    population, pop_meta, pop_error = population_asset()
    geometry: dict[str, dict] = {}
    duplicate_geometry = 0
    for area in areas:
        key = str(area.get("name") or "").strip().upper()
        if key in geometry:
            duplicate_geometry += 1
            continue
        geometry[key] = area
    unmatched_population = sorted(set(population) - set(geometry))
    unmatched_geometry = sorted(set(geometry) - set(population))
    join_complete = (
        pop_error is None and not unmatched_population and not unmatched_geometry
        and not duplicate_geometry
        and len(population) == POPULATION_ROWS and len(geometry) == POPULATION_ROWS
    )
    mapping_status = "unavailable" if pop_error else (
        "name-joined-dual-vintage" if join_complete else "partial")
    counts = registry_area_counts()
    matched_stops = sum(counts.values())
    registry_total = len(registry_stops())
    proxy_by_area: dict[str, list[dict]] = {}
    for stop_id, code in registry_stop_areas().items():
        metric = stop_access().get(stop_id)
        if metric is not None:
            proxy_by_area.setdefault(code, []).append(metric)
    out_areas = []
    for key, area in geometry.items():
        entry = population.get(key)
        pop = entry["population"] if entry else None
        area_status = (
            "unavailable" if pop_error
            else "unmatched" if entry is None
            else "name-joined-dual-vintage" if join_complete
            else "partial"
        )
        stops_n = counts.get(area["code"], 0)
        stops_per_10k = None
        if join_complete and pop is not None and pop > 0:
            stops_per_10k = round(stops_n * 10000 / pop, 2)
        proxy_rows = proxy_by_area.get(area["code"], [])
        nearest_values = [m["nearest_m"] for m in proxy_rows if m["nearest_m"] is not None]
        with_neighbour = sum(1 for m in proxy_rows if m["neighbours_400m"] > 0)
        out_areas.append({
            "code": area["code"],
            "name": area["name"],
            "region": area["region"],
            "stops": stops_n,
            "stops_with_neighbour_400m": with_neighbour,
            "share_with_neighbour_400m": (
                round(with_neighbour / len(proxy_rows), 3) if proxy_rows else None),
            "median_nearest_stop_m": (
                round(statistics.median(nearest_values), 1) if nearest_values else None),
            "population": pop,
            "population_source_value": entry["source_value"] if entry else None,
            "population_status": entry["status"] if entry else (
                "unavailable" if pop_error else "unmatched"),
            "population_area_mp2019": key if entry else None,
            "population_mapping_status": area_status,
            "stops_per_10k": stops_per_10k,
        })
    out_areas.sort(key=lambda a: a["name"] or "")
    result = {
        "source": "registry" if registry_total else "unavailable",
        "boundary_vintage": PLANNING_BOUNDARY_VINTAGE,
        "geometry_vintage": "MP2025",
        "population_vintage": {
            "name": "SingStat GHS 2025",
            "area_vintage": "URA MP2019 planning areas",
            "label": "GHS2025/MP2019",
            "dataset_id": POPULATION_DATASET_ID,
            "publisher": pop_meta.get("publisher"),
            "retrieved": pop_meta.get("retrieved"),
            "licence": pop_meta.get("licence"),
            "source_columns": pop_meta.get("source_columns"),
            "raw_csv_sha256": pop_meta.get("raw_csv_sha256"),
            "join_method": "exact uppercase planning-area name",
            "join_result": {
                "population_rows": len(population),
                "geometry_areas": len(geometry),
                "unmatched_population": len(unmatched_population),
                "unmatched_geometry": len(unmatched_geometry),
                "duplicate_geometry_names": duplicate_geometry,
            },
            "mapping_status": mapping_status,
            "mismatch_note": POPULATION_MISMATCH_NOTE,
        },
        "proxy": {
            "name": ACCESS_PROXY_NAME,
            "radius_m": int(ACCESS_RADIUS_M),
            "method": "haversine straight-line",
            "does_not_mean": list(ACCESS_DOES_NOT_MEAN),
            "zero_handling": ACCESS_ZERO_HANDLING,
        },
        "matched_stops": matched_stops,
        "unmatched_stops": max(0, registry_total - matched_stops),
        "unmatched_population_areas": unmatched_population,
        "unmatched_geometry_areas": unmatched_geometry,
        "areas": out_areas,
    }
    if pop_error:
        result["population_vintage"]["error"] = pop_error
    return result


@app.get("/api/stats")
def stats() -> dict:
    conn = db_conn()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM stops")
                stops_n = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM services")
                services_n = cur.fetchone()[0]
                cur.execute("SELECT MAX(snapshot_ts) FROM arrivals")
                latest = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM arrivals")
                arrivals_n = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM hourly_stats")
                hourly_n = cur.fetchone()[0]
            if stops_n or services_n or arrivals_n or hourly_n:
                return {
                    "source": "db",
                    "stops": stops_n,
                    "services": services_n,
                    "arrivals": arrivals_n,
                    "hourly_stats": hourly_n,
                    "latest_snapshot": latest.isoformat() if latest else None,
                }
        finally:
            conn.close()
    rows = remote_latest_rows()
    source = "git-data" if rows else "latest.json"
    if not rows:
        rows = latest_rows()
    return {
        "source": source,
        "stops": len({r["stop_id"] for r in rows}),
        "services": len({r["service_no"] for r in rows}),
        "arrivals": len(rows),
        "hourly_stats": 0,
        "latest_snapshot": max(
            (r.get("snapshot_ts") for r in rows if r.get("snapshot_ts")), default=None),
    }


WEB_ASSET_TYPES = {
    "manifest.webmanifest": "application/manifest+json",
    "sw.js": "text/javascript",
    "icons/icon-192.png": "image/png",
    "icons/icon-512.png": "image/png",
}


def _web_asset(name: str) -> Path | None:
    for base in (WEB_DIR, Path(__file__).resolve().parent.parent / "web"):
        candidate = base / name
        if candidate.exists():
            return candidate
    return None


def _web_asset_response(name: str, cache_control: str):
    path = _web_asset(name)
    if path is None:
        raise HTTPException(status_code=404, detail=f"{name} not bundled")
    return FileResponse(path, media_type=WEB_ASSET_TYPES[name],
                        headers={"Cache-Control": cache_control})


@app.get("/manifest.webmanifest")
def manifest():
    return _web_asset_response("manifest.webmanifest", "public, max-age=3600")


@app.get("/sw.js")
def service_worker():
    return _web_asset_response("sw.js", "no-cache")


@app.get("/icons/{name}")
def icon(name: str):
    if name not in ("icon-192.png", "icon-512.png"):
        raise HTTPException(status_code=404, detail="icon not found")
    return _web_asset_response(f"icons/{name}", "public, max-age=86400")


@app.get("/")
def index() -> FileResponse:
    for candidate in (WEB_DIR / "index.html",
                      Path(__file__).resolve().parent.parent / "web" / "index.html"):
        if candidate.exists():
            return FileResponse(candidate)
    raise HTTPException(status_code=404, detail="frontend not bundled")


# --- Service topology (static BusRouter SG snapshot; no ETA, no live data) ---

TOPOLOGY_SOURCE_URL = "https://data.busrouter.sg/v1/"
TOPOLOGY_RETRIEVED = "2026-12-20"
TOPOLOGY_REVISIONS = {
    "busrouter_sg": "e414a251b898453dac58b823ef1c66eb12592132",
    "sgbusdata": "efd1499fd5bf7aa589d9450cb773b0c583c96901",
}
TOPOLOGY_ARTIFACTS = {
    "stops": {
        "file": "stops.min.json",
        "sha256": "d277f9c51172fc89d816322683861de4fc27daa154bdd0e237555979a2dd3145",
        "bytes": 317399,
    },
    "services": {
        "file": "services.min.json",
        "sha256": "91ec583529050452e2e8510ff2eafe0d23da6f78e690481585340cc36fd1b60f",
        "bytes": 256786,
    },
}
TOPOLOGY_STOP_COUNT = 5210
TOPOLOGY_SERVICE_COUNT = 605
TOPOLOGY_PATTERN_COUNT = 802
_topology_cache: tuple[dict, dict] | None = None


def topology_snapshot() -> dict:
    """Pinned snapshot metadata: source, revisions and per-artifact hashes."""
    return {
        "source": f"BusRouter SG v1 data snapshot ({TOPOLOGY_SOURCE_URL})",
        "retrieved": TOPOLOGY_RETRIEVED,
        "revisions": dict(TOPOLOGY_REVISIONS),
        "artifacts": {
            key: {
                "file": f"data/topology/{meta['file']}",
                "sha256": meta["sha256"],
                "bytes": meta["bytes"],
            }
            for key, meta in TOPOLOGY_ARTIFACTS.items()
        },
        "licence_note": (
            "Bus data © LTA. LTA data via DataMall is under the Singapore Open Data "
            "Licence v1.0; not endorsed by LTA. See data/topology/PROVENANCE.md."
        ),
    }


def _topology_artifact(key: str) -> bytes:
    """Read one vendored artifact and enforce its pinned SHA-256."""
    meta = TOPOLOGY_ARTIFACTS[key]
    path = _data_file(f"topology/{meta['file']}")
    if not path.exists():
        raise HTTPException(
            status_code=503, detail=f"topology artifact {meta['file']} is not bundled")
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != meta["sha256"]:
        raise HTTPException(
            status_code=503,
            detail=f"topology artifact {meta['file']} failed its pinned SHA-256 check")
    return body


def _topology_stops(raw) -> dict[str, dict]:
    if not isinstance(raw, dict) or len(raw) != TOPOLOGY_STOP_COUNT:
        raise ValueError(f"expected {TOPOLOGY_STOP_COUNT} stops")
    stops: dict[str, dict] = {}
    for code, row in raw.items():
        if not isinstance(code, str) or len(code) != 5:
            raise ValueError(f"invalid stop code {code!r}")
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError(f"stop {code} is not a 4-element array")
        lng, lat, name, road = row
        for value in (lng, lat):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"stop {code} has non-numeric coordinates")
        if not isinstance(name, str) or not isinstance(road, str):
            raise ValueError(f"stop {code} has non-string name/road")
        stops[code] = {
            "stop_code": code, "name": name, "road": road,
            "lat": float(lat), "lng": float(lng),
        }
    return stops


def _topology_services(raw, stops: dict[str, dict]) -> dict[str, dict]:
    if not isinstance(raw, dict) or len(raw) != TOPOLOGY_SERVICE_COUNT:
        raise ValueError(f"expected {TOPOLOGY_SERVICE_COUNT} services")
    services: dict[str, dict] = {}
    patterns = 0
    for service, entry in raw.items():
        if not isinstance(service, str) or not service:
            raise ValueError(f"invalid service key {service!r}")
        if not isinstance(entry, dict):
            raise ValueError(f"service {service} is not an object")
        name, routes = entry.get("name"), entry.get("routes")
        if not isinstance(name, str) or not name:
            raise ValueError(f"service {service} has no name")
        if not isinstance(routes, list) or not routes:
            raise ValueError(f"service {service} has no patterns")
        ordered: list[list[str]] = []
        for route in routes:
            if not isinstance(route, list) or len(route) < 2:
                raise ValueError(f"service {service} has a pattern shorter than 2 stops")
            if any(not isinstance(code, str) or code not in stops for code in route):
                raise ValueError(f"service {service} references an unknown stop")
            ordered.append(route)
        patterns += len(ordered)
        services[service] = {"name": name, "routes": ordered}
    if patterns != TOPOLOGY_PATTERN_COUNT:
        raise ValueError(f"expected {TOPOLOGY_PATTERN_COUNT} patterns, got {patterns}")
    return services


def topology_data() -> tuple[dict, dict]:
    """Hash- and schema-verified (stops, services); fails closed, cached after load."""
    global _topology_cache
    if _topology_cache is not None:
        return _topology_cache
    try:
        stops = _topology_stops(json.loads(_topology_artifact("stops")))
        services = _topology_services(json.loads(_topology_artifact("services")), stops)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("topology artifact validation failed err=%s", exc)
        raise HTTPException(
            status_code=503,
            detail=f"topology artifacts failed schema validation: {exc}") from exc
    _topology_cache = (stops, services)
    return _topology_cache


def _service_sort_key(service: str) -> tuple[int, str]:
    digits = ""
    for char in service:
        if not char.isdigit():
            break
        digits += char
    return (int(digits) if digits else 10 ** 6, service)


@app.get("/api/topology/services")
def topology_services() -> dict:
    """List the services in the pinned topology snapshot (static, no ETA)."""
    _, services = topology_data()
    return {
        "source": "busrouter-v1",
        "snapshot": topology_snapshot(),
        "service_count": len(services),
        "note": "Static route topology only - no ETA, arrival, frequency or vehicle data.",
        "services": [
            {
                "service": service,
                "name": services[service]["name"],
                "patterns": len(services[service]["routes"]),
            }
            for service in sorted(services, key=_service_sort_key)
        ],
    }


@app.get("/api/topology/services/{service}")
def topology_service(service: str) -> dict:
    """One service's ordered stop topology per pattern; array order is travel order."""
    stops, services = topology_data()
    entry = services.get(service)
    if entry is None:
        raise HTTPException(
            status_code=404, detail=f"service {service} is not in the topology snapshot")
    patterns = [
        {
            "pattern": position,
            "stop_count": len(route),
            "stops": [stops[code] for code in route],
        }
        for position, route in enumerate(entry["routes"])
    ]
    return {
        "source": "busrouter-v1",
        "snapshot": topology_snapshot(),
        "service": service,
        "name": entry["name"],
        "pattern_count": len(patterns),
        "patterns": patterns,
        "methodology": (
            "Ordered stop sequence for each pattern of one service, in travel order, from "
            "the pinned BusRouter SG / LTA snapshot; array order is the order and pattern "
            "indexes align with the upstream services.min.json. Static topology only - no "
            "ETA, arrival time, frequency, reliability or vehicle data."
        ),
    }
