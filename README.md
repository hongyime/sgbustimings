# sgbustimings

Historical Singapore bus timings: every stop polled on a 15-minute Actions cadence
(sharded ¼ per run under rate-limiting; full cycle hourly), stored, and plotted.
Built like `smucourses`/`uniqlosgproducts` (cron collector + tracked snapshots + web viewer),
extended to a full stack (Postgres + Redis + backend API + frontend) per `SPEC.md`.

## Architecture

```
GitHub Actions (cron */15) ──▶ scripts/collector.py ──▶ Postgres (arrivals history)
                                   │                      ▲
                                   └──▶ data/latest.json  │ (fallback when no DATABASE_URL)
Redis ◀── backend (FastAPI, backend/app.py) ──▶ web/index.html (bus.gov.sg teal theme)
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
- **Database:** Postgres 16 (`db/schema.sql`): `stops`, `services`, `arrivals` (snapshot_ts,
  stop, service, seq, eta, vehicle_type, load) + `hourly_stats` rollups. **Redis** caches
  latest arrivals per stop (15 min TTL). Retention keeps everything in tiers: raw 48h hot →
  hourly aggregates kept (`scripts/rollup.py`, daily); see SPEC/doc 06 for storage math.
- **Backend:** FastAPI (`backend/app.py`): `/health`, `/api/stops`, `/api/stops/{id}/arrivals`,
  `/api/stops/{id}/history`, `/api/stats`. Falls back to `data/latest.json` when DB is empty.
- **Frontend:** single-page `web/index.html` in bus.gov.sg's teal palette (#0F7A8F family)
  with a hand-drawn bus icon: stop picker, live arrivals board, and a countdown-history
  chart per stop/service.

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

`.github/workflows/collect.yml` runs every 15 minutes. Set the `DATABASE_URL` secret
(hosted Postgres, e.g. Neon/Supabase free tier) for history storage; without it the
workflow falls back to committing `data/latest.json` + `data/stops.json` snapshots.

Full research notes: `docs/research/06-sgbustimings.md` (filled in once API-ecosystem
research lands); product spec: `SPEC.md`.
