# 06 — SG bus timings tracker: API probe, stop registry, storage tiers, full-stack design

**Date:** 2026-12-13 · **Type:** deep research + implementation · **Target:** https://www.bus.gov.sg/ · **Repo:** `hongyime/sgbustimings` · **For:** the takeover agent on L390 (`~/Projects/sgbustimings`) — start from SPEC.md tasks T1–T7 + §9 here.

---

## 1. TL;DR

- **`bus.getArrivals` works unauthenticated** (live-probed): one GET per stop returns every service with next 3 ETAs (ISO +08:00), vehicle type (SD/DD) and load (SEA/SDA/LSD). No key, no browser needed.
- **Stop registry solved without keys:** BusRouter SG's public DataMall mirror (`data.busrouter.sg/v1/raw/bus-stops.datamall.json`) — bootstrap script fetched **5,210 stops** live. Canonical DataMall `BusStops` API needs a free AccountKey (future option); data.gov.sg GeoJSON has codes/coords but no names; GTFS is a 320 MB zip — overkill.
- **Scale is the design driver:** all-stops every 15 min ≈ 500k API calls/day and ~1.7M seq=1 rows/day. Storage is tiered: **48h raw hot → hourly rollups kept**, collector inserts seq=1 only from Actions. Free hosted Postgres is a bootstrap ceiling (~500 MB), not the long-term home — see §6.
- **Stack is live:** Postgres + Redis + FastAPI backend + teal frontend (bus.gov.sg palette sampled: primary `#0F7A8F`, accents `#3B92A3`/`#6CAEBB`, alert `#DD5E5E`) with arrivals board, countdown-history chart and Leaflet network map. Collector→DB→API proven end-to-end on stop 54621.

## 2. Locked decisions (grills, 2026-12-13)

| Round | Decision | Picked |
|---|---|---|
| 1 | Scope | **All stops polling** (~5,210 stops) |
| 1 | Cadence | **Every 15 min / on-change** (snapshots timestamped at fetch) |
| 1 | Collector host | **GitHub Actions cron only** (`*/15`) |
| 1 | Deliverable shape | **Doc + deployed full stack** (frontend/backend/Postgres/Redis accounted) |
| 2 | Stop registry source | **BusRouter public JSON** — least dependencies, no key, script auto-downloads (no manual GeoJSON handling) |
| 2 | Retention | **Keep everything, tiered** — 48h raw seq=1 hot in PG → hourly rollups kept indefinitely (`scripts/rollup.py` daily) |
| 2 | Hosted DB | **New Supabase project `sgbustimings`** via `DATABASE_URL` secret (Bryan creates project + applies `db/schema.sql`) |
| 2 | Frontend v1 | **Both**: full stop page (board + history chart) **and** network map (Leaflet/OSM, learned from BusRouter) |

## 3. API inventory (live-probed)

| Endpoint | Result |
|---|---|
| `GET /api/trpc/bus.getArrivals?input={"json":{"stopId":"54621"}}` | ✅ 200 JSON: `result.data.json.{busStopCode,busStopName,services[].{serviceNo,originName,destinationName,arrivals.{next,next2,next3,nextType,nextLoad,...}}}` — stop 54621 "Blk 223": services 262/71, SD/DD, SEA |
| `bus.getBusStops`, `bus.getServices`, `bus.getBusStop` (guessed) | ❌ tRPC NOT_FOUND — real procedure names for lists/search undiscovered (Next.js/Turbopack SPA; chunks would need bundle mining — not needed given §4) |
| Homepage `/` | Next.js SPA shell, `robots noindex`, meta "Bus arrival information at your fingertips"; no sitemap.xml (HTML fallthrough). Palette sampled from inline SVG/CSS vars: teal `#0F7A8F` primary, `#3B92A3`, `#6CAEBB`, slate `#1F2935`, alert `#DD5E5E` |
| LTA DataMall `BusArrival` (`datamall2.mytransport.sg/ltaodataservice/BusArrival?BusStopCode=…`) | Documented alternative; needs free AccountKey header. Same underlying ETA/load data. Not used (key constraint) |

Load codes (LTA convention): `SEA` seats available, `SDA` standing available, `LSD` limited standing. Vehicle types: `SD` single-deck, `DD` double-deck, `BD` bendy.

## 4. Stop registry (R1 resolved)

| Source | Key needed | Contents | Verdict |
|---|---|---|---|
| **BusRouter mirror** `data.busrouter.sg/v1/raw/bus-stops.datamall.json` | **No** | BusStopCode, RoadName, Description (name), lat/lng — **5,210 stops fetched live** | ✅ **Chosen default** (`scripts/bootstrap_stops.py --source busrouter`) |
| LTA DataMall `BusStops` API | Free AccountKey | Canonical code/road/desc/coords, paginated | Future first-party option (secret in Actions) |
| data.gov.sg "LTA Bus Stop" GeoJSON | No | Codes + coords, **no names**, quarterly | Viable fallback; awkward download discovery |
| GTFS (MobilityDatabase mdb-3051 / thecrapone zip) | No | Full schedule zip ~320 MB | Overkill for a stop-code list |

## 5. Prior art

- **cheeaun/sgbusdata + BusRouter SG** — the mirror we bootstrap from; active since 2021, data from LTA map files + DataMall.
- **whenbus.app** — all 5,208 stops live board, DataMall-backed (stop data updated 2026-09-13).
- **Codestian/ha-lta** (Home Assistant), **ingStudiosOfficial/transitsg** (2026, DataMall webapp), **yeukfei02/singapore-bus-arrival** — DataMall-based, need keys. None do 15-min all-stops history collection — that's our gap to fill.

## 6. Scale, storage tiers, hosting

- All-stops run: 5,210 GETs; at concurrency 20 ≈ 90 s–4 min per Actions run (fits the 15-min window). ~500k calls/day to bus.gov.sg — **rate-limit/ToS posture unknown**; bounded concurrency + retries, watch first runs' error counts (collector prints `errors=`; workflow logs are the monitor). Shard rotation (¼ stops/run) is the documented fallback if throttled.
- Rows: seq=1 only from Actions ≈ 1.7M rows/day (~200–260 MB/day with indexes). Tiers (`scripts/rollup.py`, daily):
  - **Hot:** raw seq=1 for 48h (chart history + board).
  - **Rollups:** `hourly_stats` avg/max lead minutes per stop/service/hour — kept indefinitely (~35 MB/day ⇒ free tier exhausts in weeks; this is expected — see hosting).
  - Raw JSONL snapshots also written locally by the collector (gitignored `data/snapshots/`).
- **Hosting:** Supabase free project is the bootstrap DB (500 MB ceiling — weeks, not months, at full scale). Upgrade paths: Supabase Pro, or self-hosted Postgres on L390 reached from Actions via a Tailscale GitHub Action. Redis (local compose / Upstash later) is a cache only — losing it degrades to DB/JSON reads, never data loss.

## 7. Architecture (as built)

```
Actions cron */15 ─▶ collector.py (thread-pool, --seqs 1) ─▶ Postgres (hot→rollup tiers)
                          │                                        ▲
                          └──▶ data/latest.json (fallback)         │
Redis ◀── backend/app.py (FastAPI) ──▶ web/index.html (board + chart + Leaflet map)
                 /api/stops · /api/stops/{id}/arrivals (Redis→DB→JSON) · /history · /stats
bootstrap_stops.py ─▶ data/stops.json (5,210 stops, BusRouter; GTFS optional)
```

Frontend sitemap (single page): header (bus icon + stats strip) → stop picker + arrivals board → network map (circle pins, click-to-load) → countdown-history chart per stop/service. Deep-linking (`?stop=`) is a later addition.

## 8. Verification (2026-12-13, this machine)

- Collector smoke stop 54621: 6 rows (all seqs) / 2 rows (seq=1) ✓
- Bootstrap: **5,210 stops** from BusRouter ✓ (54621 → "Blk 223" + coords ✓)
- Compose stack: db/redis/backend healthy; `/health` db+redis true; insert + `/api/stats|stops|arrivals|history` served from Postgres with lat/lng ✓
- Rollup proof (`--raw-days 0`, dev DB): 26 hourly rows aggregated, raw purged, then seq=1 repopulated ✓
- CI: py_compile + live one-stop collector smoke on PR/push (`.github/workflows/ci.yml`)

## 9. Continuation checklist for the L390 agent

1. `cd ~/Projects/sgbustimings && git pull` (hooks: `git config core.hooksPath githooks`).
2. Bryan: create Supabase project `sgbustimings` → apply `db/schema.sql` → set repo Actions secret `DATABASE_URL`. (Until then Actions falls back to committing `data/latest.json`.)
3. Dispatch the `collect` workflow manually once; watch error counts (rate-limit check §6). Then confirm `rollup-retention` daily run aggregates + purges.
4. `docker compose up -d --build` on L390; verify `:18080/health` + map pins render (needs `data/stops.json` — committed).
5. Optional follow-ups (SPEC): history endpoint over rollups for >48h charts; shard-rotation if throttled; GTFS stop_times for schedule-vs-actual analysis.

## 10. Risks

- bus.gov.sg tRPC is an undocumented frontend API — procedures/payloads can change anytime; collector fails loud (V1) and the JSON shape is isolated in `rows_for`.
- 500k req/day from GitHub Actions IPs may throttle/block — monitored via collector `errors=` + workflow logs; fallbacks: shard rotation, lower concurrency (§6).
- Free-tier Postgres ceiling (§6) — plan upgrade or L390 self-host before rollups outgrow it.
- GeoJSON/DataMall-derived stop names © LTA via BusRouter — attribution retained in README/spec; no redistribution concerns beyond that.

## 11. Ground-truth honesty (2026-12-21): observed arrival is not derivable

Question: can this archive produce an observed-arrival ground truth (a bus actually at
the stop) to score ETA predictions against? Three distinct evidence attempts, all negative:

1. **Upstream payload** - `scripts/collector.py` (`extract_stop_json`, `rows_for`): the
   `bus.getArrivals` tRPC response exposes per service `next`/`next2`/`next3` ETA
   timestamps, vehicle type and load. There is no vehicle id, coordinate, odometer or
   arrival event in the payload.
2. **Stored data** - `db/schema.sql` and the collector's `COMPACT_KEYS`: `arrivals` rows
   are `(snapshot_ts, stop_id, service_no, seq, eta, vehicle_type, load)`, and
   `hourly_stats` aggregates those predictions (samples, avg/max lead, dispersion
   percentiles). The git shards/rollups carry the same fields. No observation column
   exists anywhere in the stores.
3. **Read surfaces** - `backend/app.py` routes (`/arrivals`, `/history`, `/trend`,
   `/frequency`, `/dispersion`, `/consistency`, `/monitoring`): every value derives from
   recorded ETA states. The closest facts are *ETA elapsed* (`snapshot_ts > eta`, a clock
   fact) and *inferred appearance* (a hypothesis about the same vehicle, never shown as
   fact). `SPEC.md` section 2B defines a confirmed arrival as something this archive
   cannot produce.

Conclusion: not derivable, so no prototype and no score were built. Scoring predictions
against a fabricated "arrival" would be dishonest; only a future source that observes
vehicles could supply ground truth.
