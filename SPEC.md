# Spec: sgbustimings (deliverable 06)

Date: 2026-12-13 · Author: Sisyphus (grill with Bryan) · Status: REVIEW
Research evidence: `docs/research/06-sgbustimings.md`.

## Problem

Singapore bus arrival predictions are ephemeral — bus.gov.sg shows the next buses now, but
nobody keeps the history. Without a time series you cannot audit prediction accuracy, spot
chronically optimistic/pessimistic services, or study load patterns over time.

## Goal

Collect historical timings for **all** SG bus stops every **15 minutes** via a GitHub Actions
cron collector, store them in Postgres (Redis hot cache), and plot them in a webapp styled
with bus.gov.sg's teal palette and bus icon: per-stop live board plus per-service countdown
history charts.

## Non-Goals

- Sub-minute polling or a permanently running local collector (locked: Actions cron only).
- Turn-by-turn journey planning or fare logic.
- Publishing raw snapshot JSON to git when a database is configured (git is the fallback store only).

## Design

- **Collector** (`scripts/collector.py`, stdlib only + optional psycopg): polls
  `GET bus.gov.sg/api/trpc/bus.getArrivals` for every stop in `data/stops.json`
  (thread pool, Retry-After-aware 429 backoff ×4), normalises next/next2/next3 into arrival rows
  (snapshot_ts, stop, service, seq, eta, vehicle_type, load), writes `data/latest.json`
  + `data/snapshots/<ts>.jsonl`, and inserts into Postgres when `DATABASE_URL` is set.
  Throttle relief (2026-12-14): scheduled runs shard by `crc32(stop_id) mod 4`
  (1/4 stops per 15-min slot, full cycle 60 min, `--shards 4 --shard N`); manual
  dispatch `shard=all` polls every stop. Each run prints `coverage=<stops with
  rows>/<polled> (%)` — target ≥95% per full cycle. Evidence: all-stops at
  concurrency 8 took 23m50s with 187 HTTP 429 errors (run 49186268720) — over cadence.
- **Stop registry**: bootstrapped from GTFS `stops.txt` by `scripts/bootstrap_stops.py`
  (canonical GTFS URL: open item R1 below — collector never guesses a source).
- **Database**: Postgres (`db/schema.sql`): `stops`, `services`, `arrivals` with
  (stop, snapshot) and (service, snapshot) indexes. **Redis**: latest-arrivals cache per stop.
- **Backend** (`backend/app.py`, FastAPI): `/health`, `/api/stops`,
  `/api/stops/{id}/arrivals` (Redis→DB→JSON fallback chain), `/api/stops/{id}/history`,
  `/api/stats`. Serves the frontend at `/`.
- **Frontend** (`web/index.html`): single page, bus.gov.sg teal (#0F7A8F family sampled
  from their CSS/SVG), hand-drawn bus icon, stop picker, arrivals board with countdown
  badges, canvas history chart (predicted minutes-to-arrival vs snapshot time).
- **Hosting**: GitHub Actions cron `*/15` collects. **Storage decision revised 2026-12-14
  (Bryan): git-as-DB** — collector appends gz shards + merged `latest.json` to the orphan
  `data` branch (`shards/<date>.jsonl.gz`, raw 48h → `rollups/<date>.csv.gz` hourly via
  `scripts/rollup_git.py`, monthly orphan squash bounds history); backend reads via
  `raw.githubusercontent.com` when no `DATABASE_URL`. Revised 2026-12-15: Postgres/Supabase
  reinstated as a **bounded 90-day hourly hot store** (optional `DATABASE_URL` secret,
  `scripts/rollup.py` prunes hourly_stats daily); git rollups remain the forever archive.
  No GHCR publishing (local builds).

## Invariants

- V1: Every collector run ends with a complete `latest.json` or a loud failure (no partial writes).
- V2: Row identity is (snapshot_ts, stop_id, service_no, seq); re-runs never duplicate a snapshot_ts batch.
- V3: Backend never hard-depends on Redis or DB being populated — JSON fallback serves the board.
- V4: Polling stays serial-per-stop-pool courtesy-bounded (bounded concurrency, retry ×2, 20 s timeout).
- V5: No credentials in repo; DB connection only via `DATABASE_URL` env/secret.

## Tasks

- T1: Collector (all-stops polling, JSONL snapshots, optional PG insert) — `scripts/collector.py` (done)
- T2: Stop registry bootstrap — `scripts/bootstrap_stops.py` defaults to BusRouter SG public DataMall mirror (no key; live-verified 5,210 stops), GTFS zip via `--source gtfs` (done, R1 resolved)
- T3: Schema + compose stack (Postgres, Redis, backend) — `db/schema.sql`, `docker-compose.yml`, `backend/` (done)
- T4: Frontend (teal theme, bus icon, board + history chart + Leaflet network map) — `web/index.html` (done)
- T5: Actions collector cron (15 min, DB-secret aware JSON fallback) — `.github/workflows/collect.yml` (done)
- T6: Research doc 06 — `docs/research/06-sgbustimings.md` (done 2026-12-13)
- T7: Retention tiers — git rollups kept forever (`scripts/rollup_git.py`); PG hourly bounded to 90d with daily prune (`scripts/rollup.py --hourly-days`, bounds Supabase free-tier growth that doc 06 flagged as 'weeks, not months' under keep-forever PG)
- R1: Canonical stop-list source — RESOLVED 2026-12-13: BusRouter public JSON (no key); DataMall BusStops API remains the first-party alternative if a free AccountKey is ever registered

## Verification

| Check | How |
|---|---|
| Collector smoke | `python scripts/collector.py --stop-id 54621` → rows in `data/latest.json` |
| DB path | same with `DATABASE_URL` → rows in Postgres; `/api/stops/54621/arrivals` returns them |
| Backend | `GET /health`, `/api/stats`, `/api/stops` on :18080 |
| CI | `.github/workflows/ci.yml`: py_compile + live one-stop collector smoke |
| Cron | Actions `collect` run every 15 min; JSON-fallback commits only when no DB secret |

## Risks

- All-stops × 15-min polling from GitHub Actions IPs may rate-limit or be blocked: **observed
  2026-12-14** — HTTP 429 within seconds at concurrency 20 (3,190/5,210 stops landed).
  Collector backs off on 429 (Retry-After-aware, jittered); all-stops at concurrency 8
  still took 23m50s with 187 errors (96.4% fetch success, run 49186268720), exceeding the
  15-min cadence and starving the tail of the stop list. **Decision 2026-12-14: shard
  rotation** — each scheduled run polls hash(stop_id) mod 4 == time-slot shard at
  concurrency 8 (seq=1); full 5,210-stop cycle completes hourly with far fewer 429s.
  Manual dispatch supports `shard=all|0|1|2|3`. Per-stop freshness becomes ~60 min
  worst case (was 15 min nominal, but never achieved under throttling).
  **Proof 2026-12-14:** shard cycle 0–3 = 95.9% of 5,210 stops with rows
  (per-shard 95.5–96.5%); forced rollup `--raw-days 0` aggregated 40,871
  hourly_stats rows and purged 53,495 raw arrivals in Supabase.
  Pacing (2026-12-14): attempt order shuffled per run and request starts capped
  globally (3/s in Actions) with a shared 429 cooldown — previously fixed registry
  order starved the same tail stops every cycle. Paced shard-0 proof: errors
  53→22→0 across runs (the paced run's 83.6% coverage is confounded by its
  midnight-SGT timing when services wind down; judge pacing by errors= and
  seen-at-least-once coverage, not single-cycle coverage at night).
- Git fallback snapshots at full-network scale are large — Postgres is the intended primary store (V3 JSON is dev/fallback only).
- Actions cron jitter (5–15 min) makes "15-min cadence" approximate — acceptable for the locked design; history timestamps are taken at fetch time, never assumed.
