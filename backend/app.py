from __future__ import annotations

import json
import os
from pathlib import Path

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
DB_URL = os.environ.get("DATABASE_URL", "")
REDIS_URL = os.environ.get("REDIS_URL", "")
DATA_DIR = Path(os.environ.get("DATA_DIR", "/app/data"))
WEB_DIR = Path(os.environ.get("WEB_DIR", "/app/web"))


def db_conn():
    if psycopg is None or not DB_URL:
        return None
    try:
        return psycopg.connect(DB_URL)
    except Exception:
        return None


def redis_client():
    if redis is None or not REDIS_URL:
        return None
    try:
        return redis.from_url(REDIS_URL, decode_responses=True)
    except Exception:
        return None


def latest_rows() -> list[dict]:
    path = DATA_DIR / "latest.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("arrivals") or []


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "db": bool(db_conn()), "redis": bool(redis_client())}


@app.get("/api/stops")
def stops() -> dict:
    conn = db_conn()
    if conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT stop_id, name, lat, lng FROM stops ORDER BY stop_id")
                rows = [{"stopId": r[0], "name": r[1], "lat": r[2], "lng": r[3]} for r in cur.fetchall()]
            if rows:
                return {"source": "db", "stops": rows}
        finally:
            conn.close()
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
        cached = client.get(f"stop:{stop_id}:latest")
        if cached:
            return {"source": "redis", "arrivals": json.loads(cached)}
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
                if client is not None:
                    client.setex(f"stop:{stop_id}:latest", 900, json.dumps(rows))
                return {"source": "db", "arrivals": rows}
        finally:
            conn.close()
    rows = [r for r in latest_rows() if r["stop_id"] == stop_id]
    return {"source": "latest.json", "arrivals": rows}


@app.get("/api/stops/{stop_id}/history")
def history(
    stop_id: str,
    service: str | None = None,
    days: int = Query(default=7, ge=1, le=90),
) -> dict:
    conn = db_conn()
    if conn is None:
        raise HTTPException(status_code=503, detail="database not configured")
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
        return {"source": "db", "stop_id": stop_id, "rows": rows}
    finally:
        conn.close()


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
            return {
                "source": "db",
                "stops": stops_n,
                "services": services_n,
                "latest_snapshot": latest.isoformat() if latest else None,
            }
        finally:
            conn.close()
    rows = latest_rows()
    return {
        "source": "latest.json",
        "stops": len({r["stop_id"] for r in rows}),
        "services": len({r["service_no"] for r in rows}),
        "latest_snapshot": rows[0]["snapshot_ts"] if rows else None,
    }


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
