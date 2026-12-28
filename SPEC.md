# Spec: sgbustimings (deliverable 06)

Date: 2026-12-13 · Author: Sisyphus (grill with Bryan) · Status: REVIEW
Amended: 2026-12-19 · A-series (access lenses, ETA-state honesty, BusRouter gate) · Status: APPROVED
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

### A-series non-goals (locked 2026-12-19)

- **PWA**: deferred 2026-12-19, then explicitly requested for offline use on 2026-12-21
  (see P1). No push notifications; no BusRouter service-worker stack.
- **No claimed bus position or vehicle location** (locked 2B): `bus.getArrivals` returns ETA
  state, never coordinates. No bus markers, no "bus is here" copy, no ETA-derived position
  presented as fact.
- **No heavy map stack**: no MapLibre, deck.gl, PMTiles or BusRouter's PWA stack; the existing
  Leaflet + OpenStreetMap tile layer stays.
- **No walk-network distance, isochrones or catchment-population claims** from the 400 m proxy.
- **No silent cross-vintage normalization and no implied spatial allocation**: GHS 2025
  population (MP2019 planning areas) may be name-joined to MP2025 geometry only as an
  explicitly dual-vintage comparison with a visible mismatch note; never as a claim that
  boundaries are identical or that population is spatially allocated to MP2025 polygons.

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

## A-series amendment (2026-12-19): access lenses + ETA-state view

Locked decisions: **(1C, resolved 2026-12-19)** ship BOTH neighbourhood-access lenses -
planning-area + population as a name-joined, explicitly dual-vintage comparison
(`GHS2025/MP2019` population vs `MP2025` geometry), and a separately named 400 m straight-line
stop-access proxy; **(2B)** ship an ETA-state view only, never a claimed bus position or
location. PWA was deferred here and is revisited in P1 on the explicit offline-use request
of 2026-12-21.

### Domain terms (normative)

Not interchangeable, in code, API fields or UI copy.

| Term | Definition | Evidence the archive actually has |
|---|---|---|
| **Prediction snapshot** | One `bus.getArrivals` fetch for one stop at `snapshot_ts`, holding per service `seq` 1..3 with `eta`, `vehicle_type`, `load`. | `arrivals` rows sharing `(snapshot_ts, stop_id)`; `data/snapshots/<ts>.jsonl`; merged `latest.json`. |
| **Recorded ETA state** | One `(snapshot_ts, stop, service, seq)` record: the ETA timestamp the source claimed at that instant and its derived minutes-to-arrival. A claim recorded at a time, not a bus. | One `arrivals` row, or an `hourly_stats` aggregate. |
| **Inferred appearance** | A hypothesis that consecutive ETA states refer to the same approaching vehicle (e.g. a countdown decreasing across snapshots). Always labelled inferred; wrong whenever the source reassigns a `seq` slot. | Derived only; never stored or shown as fact. |
| **ETA elapsed** | `snapshot_ts > eta` for a recorded state. A clock fact. | Derived from a row. |
| **Confirmed arrival** | An arrival proven by observing a vehicle at the stop. **This archive cannot produce one** - it never observes vehicles, only ETAs. "Arrived" wording may only mean "ETA elapsed" and must say so. | None. |
| **Vehicle position** | Physical location of a bus at a time. Not available from this source. | None. |

Legacy identifiers: the `arrivals` table, the `/api/stops/{id}/arrivals` endpoint and the
"Arrivals board" label are storage/UI names for recorded ETA states. They never imply a
confirmed arrival or a vehicle position, and this amendment does not require renaming them.

### 2B - Recorded ETA state view (observable user-facing contract)

The existing selected-stop board is the **Recorded ETA state** view. For a selected stop it
always shows:

- the capture timestamp of the snapshot (`snapshot_ts` as date + time, not just `HH:MM`);
- the source actually served (`redis`, `db`, `git-data` or `latest.json`);
- the statement **"Prediction snapshot - not vehicle location."**

When no snapshot exists it shows "no recorded snapshot" with the source, never a fabricated
timestamp. Countdown badges remain derived from the recorded ETA and the capture time. There
is no vehicle map, vehicle marker or position API; the stop map shows stops only.

### C1 - Predicted wait trend (DB-only, 7 UTC days)

`GET /api/stops/{stop_id}/trend?service=<service_no>` summarizes the recorded ETA lead for
one **stop + service** over the last 7 UTC calendar days (today included, oldest first).
`service` is required and must be non-blank; missing or blank returns HTTP 422. The response
echoes the requested `service`, and both source queries filter on `service_no`, so services
are never blended. It is **DB-only**: it reads `arrivals` and `hourly_stats` from Postgres
through the existing `(stop_id, service_no, snapshot_ts)` / `(stop_id, service_no, hour)`
indexes and never falls back to git rollups, `latest.json` or Redis. Without a database it
returns `source = "unavailable"`, `insufficient_data = true`, seven empty buckets and
`direction = null`.

- Lead = `eta - snapshot_ts` in minutes. Raw `arrivals` rows with a lead outside
  **0..180** are excluded; `hourly_stats` rows are included only when their
  `avg_lead_minutes` is inside the same bounds, weighted by `samples`.
- Each UTC day bucket is the sample-weighted average of its included rows
  (`sum(avg * samples) / sum(samples)`), rounded to 2 decimals, or `null` when empty.
- Coverage is auditable: every bucket and the response totals carry `raw_samples`
  (individual `arrivals` rows) and `rollup_samples` (samples behind `hourly_stats`
  averages) alongside the single combined weighted average. Rollups cannot expose
  percentile or per-sample variation, and this split makes that loss visible.
- Direction gate: a direction is reported only with **at least 20 samples across at
  least 2 non-empty buckets**. The slope is the samples-weighted least-squares slope
  of bucket average over day index; `rising` / `falling` / `flat` follow its sign, and
  `slope_minutes_per_day` is `null` when the gate fails.
- This is recorded prediction data only. It is **not** actual arrivals, wait
  reliability, service frequency or vehicle location, and the UI must say so.

API contract:

```json
{
  "source": "db | unavailable",
  "stop_id": "54621",
  "service": "71",
  "window_days": 7,
  "window_start": "<UTC ISO timestamp>",
  "bucket": "UTC day",
  "lead_bounds_minutes": [0, 180],
  "direction_gate": {"min_samples": 20, "min_buckets": 2},
  "samples": 0,
  "raw_samples": 0,
  "rollup_samples": 0,
  "bucket_count": 0,
  "slope_minutes_per_day": null,
  "direction": "rising | falling | flat | null",
  "insufficient_data": true,
  "methodology": "<recorded-ETA-lead text with the not-actual-arrivals/reliability clause>",
  "buckets": [{"date": "YYYY-MM-DD", "samples": 0, "raw_samples": 0,
               "rollup_samples": 0, "weighted_avg_lead_minutes": null}]
}
```

UI: a table-first "Predicted wait trend" block inside the Recorded ETA state panel with
one row per UTC day (day, samples, weighted average lead), a direction or
insufficient-data line, and a caption carrying the disclaimer. No trend chart, and no
copy claiming actual arrivals, wait reliability, on-time performance or vehicle location.
A failed request shows an error with retry. The block resets to "select a service" when the
stop changes or no service is available, and it fetches only after a service is selected.

### C2 - Recorded prediction availability by hour (DB-only, 90 UTC days)

`GET /api/stops/{stop_id}/frequency?service=<service_no>` answers only one question: **in
which UTC hours has this service had recorded ETA prediction states at this stop?** It is
never bus frequency, headway, an actual bus count or arrival count, reliability, schedule
adherence or vehicle location, and it carries no buses-per-five-minutes estimate.
`service` is required and must be non-blank; missing or blank returns HTTP 422. The response
echoes the requested `service`, and both source queries filter on `service_no`, so services
are never blended. It is **DB-only**: raw `arrivals` and `hourly_stats` are queried
separately for one `(stop_id, service_no, time)` over a fixed **90-day UTC window** (a
product window; hourly retention is deployment-configured, so no specific retention default
is assumed) through the existing indexes, and it never falls back to git rollups,
`latest.json` or Redis. Without a database it returns `source = "unavailable"`,
`insufficient_data = true` and 24 zero/null UTC-hour rows.

- Each sample is one recorded ETA prediction state - one of up to three ETA slots in a
  snapshot - never a bus. The C1 lead filter applies unchanged: raw `arrivals` rows with
  `eta - snapshot_ts` outside **0..180** minutes are excluded, and `hourly_stats` rows are
  included only when their `avg_lead_minutes` is inside the same bounds, weighted by
  `samples`.
- 24 rows, UTC hours 00..23, each with `samples` (raw rows + hourly samples),
  `raw_samples`, `rollup_samples`, `active_utc_days` (distinct UTC dates in that hour;
  dates present in both raw and hourly data are counted once) and
  `avg_prediction_states_per_active_day` (`samples / active_utc_days`, 2 decimals, or
  `null` when the hour has no active days).
- Raw rows are short-lived (~2 days) and `hourly_stats` replaces older raw data, so the
  per-row raw/rollup split makes coverage visible. No observation denominator, percentage,
  missing state, bus, headway or arrival is invented.

API contract:

```json
{
  "source": "db | unavailable",
  "stop_id": "54621",
  "service": "71",
  "window_days": 90,
  "window_start": "<UTC ISO timestamp>",
  "bucket": "UTC hour",
  "lead_bounds_minutes": [0, 180],
  "samples": 0,
  "raw_samples": 0,
  "rollup_samples": 0,
  "hour_count": 0,
  "insufficient_data": true,
  "methodology": "<recorded-prediction-state availability text with the not-actual-buses/arrivals/frequency/headway clause>",
  "hours": [{"utc_hour": 0, "samples": 0, "raw_samples": 0, "rollup_samples": 0,
             "active_utc_days": 0, "avg_prediction_states_per_active_day": null}]
}
```

UI: a compact table block titled exactly **"Recorded prediction availability by hour"**
inside the Recorded ETA state panel, after the trend block and before the service buttons.
Columns: UTC hour, Samples, Raw rows, Rollup samples, Active UTC days, Avg prediction
states/active day. The caption and hint state that these are recorded ETA prediction states
and not actual buses, arrivals, frequency or headway. No chart; the existing horizontal
scroll handles mobile. The block resets on stop change, fetches only after a service is
selected through the same service selection, and keeps the stale-token and retry patterns.
A failed request shows an error with retry.

### D1 - Hourly prediction dispersion foundation (data tier only)

`hourly_stats` gains five **nullable** valid-prediction dispersion fields, populated by
`scripts/rollup.py` in the same insert that already writes `samples`, `avg_lead_minutes`
and `max_lead_minutes`:

| Field | Definition |
|---|---|
| `valid_samples` | Count of valid recorded ETA states in the hour. |
| `min_lead_minutes` | Minimum valid lead. |
| `stddev_lead_minutes` | Sample standard deviation (n-1) of valid leads; null below 2 valid states. |
| `p50_lead_minutes` | Continuous 50th percentile of valid leads. |
| `p90_lead_minutes` | Continuous 90th percentile of valid leads. |

- **Valid** means `eta - snapshot_ts` in **0..180 minutes inclusive** - exactly the C1/C2
  lead filter. `samples`, `avg_lead_minutes` and `max_lead_minutes` keep their existing
  meaning over ALL recorded states, so the invalid tail stays visible in `max` while the
  dispersion fields stay bounded.
- Percentiles are PostgreSQL `percentile_cont` (linear interpolation between order
  statistics); with one valid state `p50 = p90 = min_lead_minutes` and
  `stddev_lead_minutes` is null.
- Integrity: the named CHECK constraint `hourly_stats_dispersion_check` accepts
  `valid_samples` NULL (legacy/unknown), requires all four summaries NULL when it is 0,
  and when it is >0 requires non-null `min_lead_minutes` / `p50_lead_minutes` /
  `p90_lead_minutes` inside 0..180 with `min <= p50 <= p90`, plus a NULL or non-negative
  stddev. The UP migration adds it inside an idempotent `DO` block as **NOT VALID**, so
  historical rows are never validated or rejected while new writes are checked; DOWN
  drops the constraint before the columns.
- NULL means **not recorded** - a row rolled up before this foundation, or an hour with no
  valid states - never 0 or a fabricated value. Existing rows are not backfilled (their
  raw arrivals are already pruned), and `ON CONFLICT DO NOTHING` keeps the first rollup of
  an hour.
- Migration: `db/migrations/2026-12-19-hourly-dispersion.up.sql` (additive,
  idempotent `ADD COLUMN IF NOT EXISTS`) and `...down.sql` (operator-only reversal,
  idempotent `DROP COLUMN IF EXISTS` of only these five; destructive for their values and
  touches nothing else). The `db-migrate` workflow applies the **UP** file only, manually
  via `workflow_dispatch`; GitHub Actions has no path to execute DOWN, and no production
  migration is run as part of this change. An operator applies DOWN by hand with
  `psql -f` when a rollback is explicitly wanted.
- Scope: **no API or UI reads these fields yet**; the collector, Redis usage and stores
  are unchanged. Data foundation only.

### D2 - Hourly dispersion read API (DB-only, 90 UTC days)

`GET /api/stops/{stop_id}/dispersion?service=<service_no>` reads the D1 fields back for one
stop + service over the same fixed 90-day product window as C2. `service` is required and
non-blank (422 otherwise), both filters use stop + service, and it never falls back to git
rollups, `latest.json` or Redis. Without a database: `source = "unavailable"`, empty hours
and null coverage shares.

- Each UTC-hour row carries `samples`, `valid_samples`, `coverage_share`
  (`valid_samples / samples`, null when not computable), `dispersion_recorded`
  (`valid_samples is not null`) and the four D1 summaries passed through unchanged.
- **NULL is not recorded** (a row rolled up before D1, or no valid state) and is never
  coerced to 0, backfilled or counted as a valid sample. `valid_samples = 0` is a recorded
  zero and stays distinguishable.
- Coverage metadata: `hour_rows`, `hours_with_dispersion` (`valid_samples > 0`),
  `legacy_null_hours`, `zero_valid_hours`, total `samples` / `valid_samples`,
  `hour_share_with_dispersion`, `sample_share_valid`; `insufficient_data` when no hour has
  a valid state.
- Percentiles are per-hour continuous percentiles and cannot be pooled honestly into a
  window percentile, so none is invented. Recorded ETA prediction dispersion only - not
  actual arrivals or vehicle location, and not a measure of service reliability.

```json
{
  "source": "db | unavailable", "stop_id": "54621", "service": "71",
  "window_days": 90, "window_start": "<UTC ISO>", "bucket": "UTC hour",
  "lead_bounds_minutes": [0, 180], "null_meaning": "<never zero, never backfilled>",
  "hour_rows": 0, "hours_with_dispersion": 0, "legacy_null_hours": 0,
  "zero_valid_hours": 0, "samples": 0, "valid_samples": 0,
  "coverage": {"hour_rows": 0, "hours_with_dispersion": 0, "legacy_null_hours": 0,
               "hour_share_with_dispersion": null, "sample_share_valid": null},
  "insufficient_data": true, "methodology": "<...>",
  "hours": [{"hour": "<UTC ISO>", "samples": 0, "valid_samples": null,
             "coverage_share": null, "dispersion_recorded": false,
             "min_lead_minutes": null, "stddev_lead_minutes": null,
             "p50_lead_minutes": null, "p90_lead_minutes": null}]
}
```

### D3 - ETA-prediction consistency lab (DB-only)

`GET /api/consistency?days=<1..365>` (default 30) aggregates `hourly_stats` dispersion per
service over the window: valid samples, hour rows, legacy null hours, distinct stops,
sample-weighted mean stddev / p50 / p90, `spread_p90_minus_p50_minutes` (difference of the
means) and `relative_spread` (weighted mean stddev / weighted mean p50 - a ratio of means,
lower = more consistent recorded predictions).

- Three coverage states by valid samples per service: **< 7 collecting** (suppressed, no
  score returned), **7-29 preliminary** (score shown, not ranked), **>= 30 rankings**
  (ranked by relative spread, then stddev, then service).
- Lab state: `rankings` if any service is ranked, else `preliminary` if any is scored,
  else `collecting`. Every returned row carries samples, hour rows and stops; the window is
  in the response and in every row's state cell. Suppressed services are excluded from
  `rows` and counted in `suppressed_services`.
- No DB: `source = "unavailable"`, lab state `collecting`, no rows. Recorded ETA
  prediction dispersion only - never actual bus arrivals, service reliability or vehicle
  location.

```json
{
  "source": "db | unavailable", "days": 30, "window_start": "<UTC ISO>",
  "min_score_samples": 7, "min_rank_samples": 30,
  "coverage": {"state": "collecting | preliminary | rankings",
               "services_with_rows": 0, "services_with_score": 0,
               "ranked_services": 0, "preliminary_services": 0,
               "collecting_services": 0, "samples": 0},
  "suppressed_services": 0,
  "rows": [{"service_no": "71", "samples": 0, "hour_rows": 0, "legacy_null_hours": 0,
            "stops": 0, "weighted_mean_stddev_minutes": null,
            "weighted_mean_p50_minutes": null, "weighted_mean_p90_minutes": null,
            "spread_p90_minus_p50_minutes": null, "relative_spread": null,
            "coverage_state": "preliminary", "rank": null}],
  "methodology": "<...>"
}
```

UI: an "ETA-prediction consistency lab" panel with a 7/30/90-day selector, a state line
naming the window and thresholds, and a table (rank, service, samples, hours, stops, mean
stddev, mean p50, mean p90, relative spread, state · window). No row under 7 samples is
rendered, and no copy presents it as a measure of how reliably buses arrive.

### P1 - Installable PWA with saved views and offline fallback

The deferred PWA non-goal is revisited on the explicit offline-use request of 2026-12-21.
Scope: saved stop/service views stay usable offline, with clearly stale data.

- **Assets**: `web/manifest.webmanifest` (name, standalone, `start_url`/`scope` `/`,
  theme `#087d8f`, 192/512 PNG icons in `web/icons/`), `web/sw.js` served from the root
  scope with `no-cache`, and the shell/manifest/icons served by the backend.
- **Service worker**: cache-first for the same-origin app shell/static assets;
  network-first for `/api/*` GETs, falling back to the last cached response on failure and
  marking it `X-SGBus-Cache: stale` (only OK responses are cached; cross-origin requests
  are untouched). Activation deletes old cache versions and claims clients; a
  `SKIP_WAITING` message activates a waiting worker.
- **Saved views**: `{stopId, stopName, service, savedAt}` list in `localStorage` (max 20,
  deduped by stop + service) with load/remove. Saving and startup warm the arrivals call
  and, for a service, trend/frequency/history into the service-worker cache. The last
  viewed stop is remembered.
- **Offline/stale badge**: shown when `navigator.onLine` is false or a stale API response
  was served, carrying the last known ETA snapshot timestamp (persisted). It never shows a
  fabricated timestamp.
- **Install/update**: `beforeinstallprompt` is captured and offered as an "Install app"
  button (`appinstalled` clears it); `updatefound`/`statechange` shows a Refresh prompt,
  Refresh activates the waiting worker, and `controllerchange` reloads once (loop-guarded).
- **Honesty**: offline data is labelled stale/last known; the recorded-ETA disclaimer and
  V7 (never a vehicle position or confirmed arrival) are unchanged.

### M1 - Monitoring status surface

`GET /api/monitoring` (rendered by a Monitoring panel) reports only observable values:

- **collection**: latest snapshot, age, freshness state with explicit thresholds
  (`fresh <= 90 min`, `lagging <= 1200 min`, `stale` beyond; 90 min = 15-min cadence plus
  jitter, 1200 min = the justified hard limit from observed Actions cron gaps), registry
  stops, observed stops, coverage share and its basis, raw rows. DB first; without a DB the
  git/`latest.json` snapshot serves freshness only.
- **rate_limit**: always an explicit `unavailable` with a reason, because the collector
  handles HTTP 429s in memory and only logs them - no counter is stored in Postgres, Redis
  or the archive. No number is invented; a limiter state may only appear if real stored
  data ever exists.
- **database**: `pg_database_size` plus `arrivals`/`hourly_stats` relation sizes (DB only).
- **retention**: hourly min/max/count, observed retention days, oldest raw snapshot. The
  rollup's last-run result is `unavailable` (printed to Actions logs, not stored) while its
  retained output is observable.
- **dispersion**: rows with/without dispersion, legacy null rows, valid samples, latest
  dispersion hour, days since, share; state `accumulating` when the latest dispersion hour
  is within 3 days, `stalled` otherwise, `no_data` when `hourly_stats` is empty; failure
  paths are stated.
- **Failure paths**: a query failure makes the affected sections `error` with the
  exception name; nothing is estimated. No DB: `unavailable` with a reason.

### G1 - Ground-truth honesty: observed arrival is not derivable

Question: can the archive produce an observed-arrival ground truth to score ETA
predictions against? Three distinct evidence attempts, all negative:

1. **Upstream payload** (`scripts/collector.py`, `extract_stop_json`/`rows_for`):
   `bus.getArrivals` returns per service `next`/`next2`/`next3` ETA timestamps, vehicle
   type and load only - no vehicle id, coordinates or arrival event.
2. **Stored data** (`db/schema.sql`; collector `COMPACT_KEYS`): `arrivals` rows are
   `(snapshot_ts, stop_id, service_no, seq, eta, vehicle_type, load)`; `hourly_stats`
   aggregates those predictions (samples, avg/max lead, D1 percentiles). No observation
   column exists in Postgres, the git shards or the rollups.
3. **Read surfaces** (`backend/app.py` routes): arrivals, history, trend, frequency,
   dispersion and consistency all derive from recorded ETA states. The closest facts are
   **ETA elapsed** (`snapshot_ts > eta`, a clock fact) and **inferred appearance** (a
   hypothesis, never shown as fact). SPEC 2B defines a confirmed arrival as something this
   archive cannot produce.

Conclusion: not derivable, so no prototype and no score were built. Scoring predictions
against a fabricated "arrival" would be dishonest; only a future source that observes
vehicles could supply ground truth.

### Lens A - planning-area + population (resolved: name-joined, dual-vintage)

- Geometry: existing MP2025 planning areas (`data/planning_areas.geojson`, URA Master Plan 2025,
  55 areas; raw file unmodified, provenance and sha256 in `.agents/STATE.md`).
- Stops: `data/stops.json` assigned by point-in-polygon (existing `planning_area_for`,
  unsimplified polygons).
- Population: SingStat GHS 2025 planning-area totals, dataset
  `d_c5001956eb3cba0d6805f7c28f53d4db` (`Number` / `Total_Total`), joined by **exact uppercase area
  name**. User-verified 2026-12-19: 55 population rows, all 55 names match the MP2025 GeoJSON
  names, 0 unmatched in each direction.
- **Dual-vintage rule (resolved 1C)**: population is `GHS2025/MP2019`; geometry is `MP2025`.
  Name equality is a join, **not** boundary identity and **not** spatial allocation.
  - `population_mapping_status = "name-joined-dual-vintage"` when the join has 0 unmatched in
    both directions; otherwise `"partial"` and ratios are `null` for unmatched areas.
  - Raw services and stops stay primary. `stops_per_10k` (and any client-side
    `services_per_10k`) is allowed only when the response carries both vintage labels, a
    visible mismatch note, the raw population and the coverage counts.
  - Every area shows: population, the source MP2019 area name, stops, and stops-per-10k.
  - No population choropleth: painting population onto MP2025 polygons would imply allocation.
  - Unmatched areas on either side are reported, never dropped.
- **Bundled asset shape**: `data/population_ghs2025.json` contains `_meta` plus exactly the 55
  uppercase planning-area totals - no geometry, subzones or other columns. `_meta` carries
  publisher, dataset ID, population vintage, area vintage, retrieved date, licence URL/name and
  sha256. The backend fails closed (`source=unavailable`, population and ratios `null`) on an
  invalid JSON shape, duplicate or missing names, or any count other than 55.

### Lens B - 400 m straight-line stop-access proxy

- Exact product name: **"400 m straight-line stop-access proxy"**.
- Method: haversine straight-line distance between stop coordinates; radius 400 m.
- Per stop: nearest-stop distance and neighbour count within 400 m. Per area: stops with at
  least one neighbour within 400 m (count and share) and median nearest-stop distance.
- It is a stop-proximity/density proxy. It is **not** walking distance, network distance,
  catchment population, service frequency or vehicle location, and the UI must say so next
  to the name.

### Data sources, vintages and mismatch handling

| Asset | Source | Vintage | Gate |
|---|---|---|---|
| `data/planning_areas.geojson` | URA via data.gov.sg `d_2cc750190544007400b2cfd5d7f53209` | MP2025 | Provenance + sha256 recorded; served by `/api/explorer/boundary`. |
| `data/stops.json` | BusRouter SG public mirror of LTA DataMall | Registry frozen 2026-12-13 | Re-bootstrap is a versioned event, not a routine fetch. |
| `data/population_ghs2025.json` | SingStat GHS 2025, dataset `d_c5001956eb3cba0d6805f7c28f53d4db` (`Number` / `Total_Total`) | Population areas = URA MP2019 | Bundled 2026-12-19 (A2, B1 resolved): 55 rows; the 55/55 name match and the Singapore Open Data Licence (free reuse) are user-verified 2026-12-19. `_meta` carries publisher, dataset id, population/area vintage, retrieved date, licence URL/name and the raw CSV sha256. Bundled shape = `_meta` + the 55 area totals only; invalid shape/count fails closed. |
| Area join | Exact uppercase planning-area name | GHS2025/MP2019 vs MP2025 | **Resolved**: name-joined dual-vintage comparison only; no mapping file, no allocation weights, no boundary-identity claim. |

Mismatch rules: population is joined only by exact uppercase name, never by code or fuzzy
match; if either dataset is re-vintaged, the join counts are re-verified before ratios
reappear; every response names both vintages and carries the mismatch note; no field may
describe population as allocated to MP2025 polygons.

### BusRouter SG - reference/topology candidate (gated)

BusRouter SG (cheeaun) is already the stop-registry reference. It is a **candidate** for
route/shape topology only, under this gate:

1. Record dataset URL, retrieval date, version/commit or file hash, licence and attribution
   ("Bus data © LTA, via BusRouter SG / cheeaun"; OSM where applicable).
2. Pin one version: no unversioned `latest` fetch at collector or request time; a derived
   topology artefact must be reproducible from the recorded version + checksum.
3. No UI or API consumes topology until (1)-(2) are recorded and the derived artefact passes
   a diff check against the pinned source.
4. Rejected: MapLibre, deck.gl, PMTiles and BusRouter's PWA/service-worker stack.

Status (2026-12-21): gate passed and A5 delivered. The smallest topology artifacts are
vendored from the pinned snapshot - `data/topology/stops.min.json` (317,399 B, sha256
`d277f9c51172fc89d816322683861de4fc27daa154bdd0e237555979a2dd3145`) and
`data/topology/services.min.json` (256,786 B, sha256
`91ec583529050452e2e8510ff2eafe0d23da6f78e690481585340cc36fd1b60f`) - with provenance and
attribution in `data/topology/PROVENANCE.md` (BusRouter SG `e414a25...` / sgbusdata
`efd1499...`, retrieved 2026-12-20; LTA data under SODL v1.0, not MIT; OneMap-patched
geometry not included; OSM basemap attribution). Hashes are verified again at request time.

### Service topology API + UI (A5, 2026-12-21)

`GET /api/topology/services` lists the 605 pinned services (naturally sorted, with pattern
counts). `GET /api/topology/services/{service}` returns one service's patterns in travel
order - array order is the order, pattern indexes align with upstream `services.min.json` -
each stop carrying code, name, road and lat/lng, plus snapshot revision/hash metadata.
Both endpoints re-verify the pinned SHA-256 of both artifacts before serving (HTTP 503 on
mismatch or a missing file), validate the schema (5,210 stops, 605 services, 802 patterns,
every route stop known; HTTP 503 on violation), never query the DB, Redis or the network,
and carry no ETA, arrival, frequency, reliability or vehicle fields.

UI: a compact "Service topology" panel with a service selector, a lazy per-service request,
an ordered stop list per pattern and a Leaflet overlay (polyline plus stop markers), always
labelled as static stop order - not live and not ETA. `vercel.json` bundles both artifacts.

### API contract - `GET /api/access` (new, read-only, no DB)

```json
{
  "source": "registry | unavailable",
  "boundary_vintage": "<same URA MP2025 string as /api/explorer>",
  "geometry_vintage": "MP2025",
  "population_vintage": {
    "name": "SingStat GHS 2025",
    "area_vintage": "URA MP2019 planning areas",
    "label": "GHS2025/MP2019",
    "dataset_id": "d_c5001956eb3cba0d6805f7c28f53d4db",
    "join_method": "exact uppercase planning-area name",
    "join_result": {"population_rows": 55, "geometry_areas": 55, "unmatched_population": 0, "unmatched_geometry": 0},
    "mapping_status": "name-joined-dual-vintage | partial | unavailable",
    "mismatch_note": "Population is GHS 2025 on URA MP2019 planning areas; geometry is URA MP2025. Name equality does not imply identical boundaries or spatial allocation. Per-10k values are a dual-vintage comparison only."
  },
  "proxy": {
    "name": "400 m straight-line stop-access proxy",
    "radius_m": 400,
    "method": "haversine straight-line",
    "does_not_mean": ["walking distance", "network distance", "catchment population", "service frequency", "vehicle location"]
  },
  "matched_stops": 0,
  "unmatched_stops": 0,
  "unmatched_population_areas": [],
  "areas": [{
    "code": "<MP2025 PLN_AREA_C>",
    "name": "<MP2025 PLN_AREA_N>",
    "region": "<REGION_N>",
    "stops": 0,
    "stops_with_neighbour_400m": 0,
    "share_with_neighbour_400m": 0.0,
    "median_nearest_stop_m": 0.0,
    "population": null,
    "population_area_mp2019": null,
    "population_mapping_status": "name-joined-dual-vintage | partial | unmatched | unavailable",
    "stops_per_10k": null
  }]
}
```

Shares are fractions 0..1 (3 decimals); distances are metres (1 decimal); `population` is an
integer or null. `stops_per_10k` is non-null only when `mapping_status` is
`name-joined-dual-vintage`, the mismatch note is present, raw counts are present and the
population is a positive number (a `-` source value is preserved as null with
`population_status = "nil_or_negligible"`, never coerced to zero). No field
carries an allocation weight. `/api/explorer` and `/api/explorer/boundary` keep their current
contracts. `/api/access` adds no archive query; the UI joins it to explorer data by MP2025 area
code.

## Invariants

- V1: Every collector run ends with a complete `latest.json` or a loud failure (no partial writes).
- V2: Row identity is (snapshot_ts, stop_id, service_no, seq); re-runs never duplicate a snapshot_ts batch.
- V3: Backend never hard-depends on Redis or DB being populated — JSON fallback serves the board.
- V4: Polling stays serial-per-stop-pool courtesy-bounded (bounded concurrency, retry ×2, 20 s timeout).
- V5: No credentials in repo; DB connection only via `DATABASE_URL` env/secret.
- V6: Every access figure names both vintages; the name join is a dual-vintage comparison only - never spatial allocation or a claim that MP2019 and MP2025 boundaries are identical.
- V7: The product renders and states recorded ETA state only - never a vehicle position or a confirmed arrival it cannot prove.
- V8: The 400 m proxy is always labelled "400 m straight-line stop-access proxy" and never presented as walking distance or population catchment.

## Tasks

- T1: Collector (all-stops polling, JSONL snapshots, optional PG insert) — `scripts/collector.py` (done)
- T2: Stop registry bootstrap — `scripts/bootstrap_stops.py` defaults to BusRouter SG public DataMall mirror (no key; live-verified 5,210 stops), GTFS zip via `--source gtfs` (done, R1 resolved)
- T3: Schema + compose stack (Postgres, Redis, backend) — `db/schema.sql`, `docker-compose.yml`, `backend/` (done)
- T4: Frontend (teal theme, bus icon, board + history chart + Leaflet network map) — `web/index.html` (done)
- T5: Actions collector cron (15 min, DB-secret aware JSON fallback) — `.github/workflows/collect.yml` (done)
- T6: Research doc 06 — `docs/research/06-sgbustimings.md` (done 2026-12-13)
- T7: Retention tiers — git rollups kept forever (`scripts/rollup_git.py`); PG hourly bounded to 90d with daily prune (`scripts/rollup.py --hourly-days`, bounds Supabase free-tier growth that doc 06 flagged as 'weeks, not months' under keep-forever PG)
- R1: Canonical stop-list source — RESOLVED 2026-12-13: BusRouter public JSON (no key); DataMall BusStops API remains the first-party alternative if a free AccountKey is ever registered

### A-series tasks (2026-12-19; A2 done, A3 in progress, A4 superseded, A5 gated)

- A0: Definitions — the glossary above is normative for all new fields and copy. Blocked-by: none.
- A1: ETA-state honesty + Recorded ETA state view (2B) — make the selected-stop board the
  explicit Recorded ETA state view per the 2B contract; rename position/confirmed-arrival
  wording (legacy `arrivals` identifiers may stay).
  Files: `web/index.html`, `backend/app.py`, `tests/test_frontend_markup.py`,
  `tests/test_backend_fallback.py`.
  Acceptance: for any selected stop the board shows capture `snapshot_ts` (date + time),
  `source` and "Prediction snapshot - not vehicle location."; when empty it shows "no recorded
  snapshot" plus source; no new vehicle map, marker or position API; the forbidden-term test
  fails on position/confirmed-arrival claims and on any marker representing a vehicle (stop
  markers stay allowed); PWA-absence assertion (no manifest link or file, no service-worker
  registration or file).
  Visual proof: Playwright screenshot of the board at 390 px and 1280 px, light and dark,
  showing timestamp + source + disclaimer; 0 console errors.
  Blocked-by: A0.
- A2: Population provenance + dual-vintage lens — DONE 2026-12-19 (commit 6d3d88a):
  `data/population_ghs2025.json` with `_meta`; `/api/access` joins by exact uppercase name
  (55/55, 0 unmatched) with both vintage labels, the mismatch note, raw counts and
  `stops_per_10k`; the note renders next to every per-10k value; 55/55 contract test in
  `tests/test_access.py`. Blocked-by: B1, A0 (both resolved).
- A3: 400 m proxy — per-stop nearest distance/neighbours and per-area aggregates; Leaflet
  `L.circle` radius 400 for the selected stop with the exact lens name; unit test with 399/401 m
  fixtures. Blocked-by: A0.
- A4: SUPERSEDED 2026-12-19 by the name-joined dual-vintage decision (1C) — no mapping file,
  no allocation weights. Kept only as the record that a boundary-correspondence mapping was
  considered and is not required.
- A5: DONE 2026-12-21 - topology artifacts vendored and verified, provenance recorded,
  `GET /api/topology/services[/{service}]` hash/schema-checked, Service topology panel
  (ordered list + Leaflet overlay, non-live/non-ETA). Blocked-by: B3 (resolved).
- A6: Proof + rollout — run the gates below and deploy in rollout order. Blocked-by: A1-A3
  (A5 optional).

### Read-surface tasks (2026-12-21; the watchdog track is excluded - owned elsewhere)

- D2: dispersion read API with typed rows and coverage/null metadata - done.
- D3: consistency lab API + UI with the 7/30 sample gates - done.
- P1: PWA, saved views, offline/stale badge, install and update prompts - done.
- M1: monitoring endpoint + panel - done.
- G1: ground-truth honesty evidence - done, no prototype (not derivable).

## Verification

| Check | How |
|---|---|
| Collector smoke | `python scripts/collector.py --stop-id 54621` → rows in `data/latest.json` |
| DB path | same with `DATABASE_URL` → rows in Postgres; `/api/stops/54621/arrivals` returns them |
| Backend | `GET /health`, `/api/stats`, `/api/stops` on :18080 |
| CI | `.github/workflows/ci.yml`: py_compile + live one-stop collector smoke |
| Dispersion read API | `GET /api/stops/54621/dispersion?service=71`; unit fixtures + PG integration (`tests/test_read_surfaces.py`, `tests/test_integration.py`) |
| Consistency lab | `GET /api/consistency?days=30`; collecting/preliminary/rankings fixtures |
| PWA | manifest/SW markup tests; the SW marks cache fallbacks stale |
| Monitoring | `GET /api/monitoring`; unavailable/error paths asserted, no invented rate-limit value |
| Cron | Actions `collect` run every 15 min; JSON-fallback commits only when no DB secret |

## A-series acceptance criteria

1. Glossary: UI copy and new API fields use recorded/predicted ETA wording; the legacy `arrivals` identifiers never imply a confirmed arrival; the forbidden-term test passes.
2. `/api/access` returns every MP2025 planning area with `population_mapping_status`; `stops_per_10k` is non-null only when both vintage labels, the mismatch note, raw population and coverage counts are present and the population is a positive number.
3. Wherever population appears, "MP2019" is named; wherever area geometry is named, "MP2025" is named.
4. Population join: exactly 55 population rows against 55 MP2025 areas, exact uppercase name match 55/55 in both directions (0 unmatched each), no allocation-weight field, and no population value used to color MP2025 polygons; a mismatch is reported, never dropped.
5. Proxy unit test: stops at 399 m are neighbours, at 401 m are not, identical coordinates give 0 m; output is deterministic.
6. No position claims: no marker layer representing a vehicle (stop markers stay allowed) and no copy matching `/bus (location|position)|live bus map|where is the bus/i`.
7. `/api/explorer` and `/api/explorer/boundary` contracts unchanged (existing tests pass).
8. Full suite: existing 43 unittest (1 PG skip) plus the new tests pass; no CI workflow change.
9. Selected-stop board always shows capture timestamp, source and "Prediction snapshot - not vehicle location." (or "no recorded snapshot" + source when empty); no vehicle map, marker or position API.
10. PWA presence: manifest link and file with 192/512 icons, root-scope service worker
    registration and file; cache-first shell, network-first API with a stale-marked cache
    fallback; saved views, offline badge, install and update prompt hooks exist. No push
    notifications. The board still shows the recorded-ETA disclaimer.
11. D2: dispersion rows pass NULL through unchanged (never 0), report raw/rollup coverage,
    and no percentile is pooled across hours.
12. D3: collecting (< 7) rows are suppressed, 7-29 rows are preliminary and unranked,
    >= 30 rows are ranked; every rendered score shows samples and the window; no copy
    presents it as a measure of how reliably buses arrive.
13. M1: rate limit is `unavailable` with a reason unless real stored data exists; DB size,
    retention output and dispersion accumulation are reported only from real queries;
    a query failure is an explicit error, never an estimate.
14. G1: no API or UI claims an observed arrival, and no score is computed against one.

## A-series proof gates (all required before A6 is done)

- **Performance**: `/api/access` warm p95 < 250 ms and peak < 5 MB on the local dataset; no DB
  query in its request path; the 365-day explorer cost is unchanged. Record cold-start cost if
  measured on Vercel.
- **Security**: no new secrets or env vars; population/boundary assets are public and bundled
  (`vercel.json` includeFiles), never fetched at request time; no new user input, external
  origin or CORS change; all interpolated strings keep the existing `esc()`.
- **Accessibility**: axe-core WCAG 2.1 A/AA 0 violations in light and dark; lens toggle and
  area list keyboard reachable; the 400 m circle is decorative (`aria-hidden`) or has an
  accessible name; tables keep captions and `th scope`; status regions stay polite.
- **Visual proof**: Playwright screenshots at 390 px and 1280 px, light and dark, showing the
  population column + both vintage labels + mismatch note, the 400 m circle and the legend;
  0 console errors; existing sections unchanged. Assert the Leaflet circle radius is exactly
  400 and that no population value colors a planning-area polygon.

## A-series rollout order

1. A1 Recorded ETA state board contract + honesty/forbidden-claim/PWA tests (no data, no new endpoint).
2. A2 population provenance, name-joined dual-vintage lens (55/55), mismatch note, per-10k only under that label.
3. A3 400 m proxy + circle.
4. A4 superseded (no mapping or allocation step).
5. A5 BusRouter topology spike behind its gate (no deploy).
6. A6 gates, then deploy backend (`/api/access`) first and frontend second; the frontend
   degrades to "population unavailable" if the endpoint fails. No DB migration.

## A-series blockers

- **B1**: RESOLVED 2026-12-19 (A2, commit 6d3d88a) - `data/population_ghs2025.json` is
  bundled with `_meta` (publisher, dataset id, vintages, retrieved date, licence, raw CSV
  sha256) and the 55 planning-area totals; 55/55 exact uppercase name match.
- **B2**: RESOLVED 2026-12-19 - exact uppercase name join replaces the mapping; per-10k is allowed under the dual-vintage labels and mismatch note.
- **B3**: RESOLVED 2026-12-21 (A5) - BusRouter revisions, artifact URLs/hashes, retrieval date and licence findings are recorded in `data/topology/PROVENANCE.md`; the snapshot is reproducible from those pins and passes hash + schema checks.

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
- A-series display risks: a per-10k value can be misread as population spatially allocated to
  MP2025 polygons or as proof the boundaries are identical (mitigated: dual-vintage labels,
  visible mismatch note, raw counts primary, no choropleth); the 400 m straight-line proxy
  overstates access because it ignores barriers and the walking network (mitigated: exact name
  plus the "does not mean" list). No new source can silently replace either: the vintage rule
  and the glossary are invariants V6-V8.
- Offline PWA cache risk: a cached ETA board can outlive its data. Mitigated by the stale
  badge with the last-known snapshot timestamp, network-first API reads, and never caching
  error responses; the cache is not a store of record.
