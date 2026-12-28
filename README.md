# sgbustimings

Historical Singapore bus timings: every stop polled on a 15-minute Actions cadence
(sharded ¼ per run under rate-limiting; full cycle hourly), stored, and plotted.
Built like `smucourses`/`uniqlosgproducts` (cron collector + tracked snapshots + web viewer),
extended to a full stack (Postgres + Redis + backend API + frontend) per `SPEC.md`.

## Architecture

```
GitHub Actions (cron */15) ──▶ scripts/collector.py ──▶ git `data` branch (FOREVER archive:
                                   gz shards -> hourly rollups, never pruned, monthly squash)
                                   └─▶ Postgres hourly hot store (BOUNDED 90d, optional,
                                       only when DATABASE_URL secret is set; pruned daily)
Redis (cache-only) ◀── backend (FastAPI, backend/app.py) ──▶ web/index.html (teal theme)
Backend read order: Redis cache -> Postgres (if configured) -> git-data -> local files.
```

- **Source API:** `GET https://www.bus.gov.sg/api/trpc/bus.getArrivals?input={"json":{"stopId":"<id>"}}`
  (unauthenticated; live-probed 2026-12-13 — per service: next 3 ETAs as ISO timestamps,
  vehicle type SD/DD, load code).
- **Collector:** `scripts/collector.py` polls all stops in `data/stops.json` with a thread
  pool, writes `data/latest.json` + `data/snapshots/<ts>.jsonl`, and inserts into Postgres
  when `DATABASE_URL` is set. Smoke: `python scripts/collector.py --stop-id 54621`.
- **Stop registry:** `scripts/bootstrap_stops.py` defaults to BusRouter SG's public DataMall
  mirror (no key needed; 5,210 stops live-verified) → `data/stops.json`. GTFS zip also
  supported via `--source gtfs --url ...`. `data/stops.sample.json` is a one-stop fixture.
- **Storage:** the git `data` branch is the forever archive — gzipped day-shards
  (`shards/<date>.jsonl.gz`, raw kept 2 days) rolled into `rollups/<date>.csv.gz` hourly
  aggregates that are **never pruned** (`scripts/rollup_git.py`, daily; monthly orphan
  squash bounds git pack size, not data). Postgres 16 (`db/schema.sql`) is an optional
  **bounded 90-day** hourly hot store for fast queries: when `DATABASE_URL` is set the
  collector dual-writes and `scripts/rollup.py` prunes `hourly_stats` older than
  `PG_HOURLY_RETENTION_DAYS` (default 90) so it stays inside free-tier-sized limits.
  **Redis** is cache-only (latest arrivals per stop, 15 min TTL), never a store of record.
- **Backend:** FastAPI (`backend/app.py`): `/health`, `/api/stops`, `/api/stops/{id}/arrivals`,
  `/api/stops/{id}/history`, `/api/stops/{id}/trend`, `/api/stops/{id}/frequency`,
  `/api/stops/{id}/dispersion`, `/api/consistency`, `/api/monitoring`, `/api/stats`.
  Falls back to `data/latest.json` when DB is empty (the dispersion/consistency/monitoring
  DB sections report `unavailable` instead - they never invent values).
- **Frontend:** single-page `web/index.html` in bus.gov.sg's teal palette (#0F7A8F family)
  with a hand-drawn bus icon: stop picker, recorded ETA state board, consistency lab,
  monitoring panel, and a countdown-history chart per stop/service. Installable PWA
  (`web/manifest.webmanifest`, `web/sw.js`): saved stop/service views stay usable offline
  behind a stale badge that carries the last known ETA snapshot.

## Sitemap (frontend)

Single-page app, three sections on one page:
- `/` — stats strip, stop picker + live arrivals board, history chart
- State is in-page (selected stop/service); deep-linking per stop is a later addition.

## Run locally

```bash
docker compose up -d --build        # db :5433, redis :6380, backend+frontend :18080
pip install -r requirements.txt
DATABASE_URL=postgresql://bus:bus@localhost:5433/bus python scripts/collector.py --stop-id 54621
python scripts/bootstrap_stops.py   # fetch all stops (BusRouter, no key)
# open http://localhost:18080
```

## GitHub Actions collector

`.github/workflows/collect.yml` runs every 15 minutes and commits shards to the `data`
branch (the forever archive). Optionally set the `DATABASE_URL` secret (hosted Postgres,
e.g. Supabase) to enable the bounded 90-day hourly hot store (`rollup.yml` pg-hourly job);
without it everything still works in git-only mode. See `.env.example` for variable names.

Full research notes: `docs/research/06-sgbustimings.md` (filled in once API-ecosystem
research lands); product spec: `SPEC.md`.
