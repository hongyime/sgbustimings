# Handoff - read surfaces, PWA, monitoring, ground truth (2026-12-21)

No verdict language: this lists what changed and what was run.

## Scope

User items 2, 3, 5, 6, 8 only. The watchdog workflow/script/tests were not touched
(another worker owns them). No commit, push or deploy. No R2, Redis change, new DB,
new ETA source, or fabricated/backfilled data.

## Exact changes

- `backend/app.py`
  - `GET /api/stops/{stop_id}/dispersion?service=` (DB-only, 90-day window): reads
    `hourly_stats` `samples, valid_samples, min_lead_minutes, stddev_lead_minutes,
    p50_lead_minutes, p90_lead_minutes`; per-row `coverage_share` and
    `dispersion_recorded`; totals `hour_rows, hours_with_dispersion, legacy_null_hours,
    zero_valid_hours, samples, valid_samples`; `coverage` shares; `null_meaning`;
    `insufficient_data`; methodology clause (recorded predictions, not actual arrival
    reliability or vehicle location). NULL passes through unchanged and is never
    backfilled. Typed with `DispersionHourRow` (TypedDict).
  - `GET /api/consistency?days=1..365` (DB-only): per-service aggregation of the
    dispersion fields; sample-weighted mean stddev/p50/p90; `relative_spread` =
    weighted mean stddev / weighted mean p50; coverage states `collecting` (<7,
    suppressed), `preliminary` (7-29), `rankings` (>=30, ranked); `suppressed_services`;
    `min_score_samples`, `min_rank_samples`; lab `coverage.state`. Typed with
    `ConsistencyRow`.
  - `GET /api/monitoring`: collection freshness/coverage (DB first, git/latest fallback
    for freshness only; thresholds fresh <= 90 min, lagging <= 1200, stale beyond);
    `rate_limit` explicitly unavailable with a reason (no stored 429 data anywhere);
    `database` sizes; `retention` observed range plus rollup-last-run unavailable;
    `dispersion` accumulation (3-day stall threshold) with stated failure paths.
    A query failure yields `status: error` with the exception name.
  - Static routes for `/manifest.webmanifest`, `/sw.js` (no-cache) and
    `/icons/icon-192.png|icon-512.png`.
- `web/index.html`
  - Manifest/theme-color/apple-touch-icon links; offline/stale badge in the board meta.
  - Saved views (save/load/remove, localStorage, max 20, warmed for offline), install
    button, service-worker update prompt.
  - Consistency lab panel (06) and Monitoring panel (07); nav links; the concurrently
    added Service topology panel was renumbered 06 -> 08 so section indexes follow DOM
    order.
  - JS: `fetchJson` records `X-SGBus-Cache`; stale/offline badge with the persisted
    last-known ETA snapshot; SW registration with updatefound/controllerchange handling;
    consistency and monitoring renderers with retry hooks.
- `web/manifest.webmanifest`, `web/sw.js`, `web/icons/icon-192.png`,
  `web/icons/icon-512.png` (PNGs generated locally, valid PNG headers).
- `vercel.json`: bundles the manifest, SW and icons alongside the existing files.
- `tests/test_frontend_markup.py`: replaced the PWA-absence assertions with manifest/SW
  wiring, cache-first shell / network-first API, saved views/offline badge/update prompt,
  consistency-lab states and monitoring markup assertions.
- `tests/test_read_surfaces.py` (new): 16 unit tests - dispersion null/coverage handling,
  stop+service scoping, 422s; consistency collecting/preliminary/rankings, suppression,
  ranking order, legacy nulls, day bounds; monitoring no-DB, git fallback, DB sections,
  stale/stalled, empty, error path, no fabricated rate limit.
- `tests/test_integration.py`: 3 PG tests (bus_test) - dispersion reads real rows and
  leaves legacy NULLs untouched, consistency aggregates and suppresses, monitoring
  sections from real queries.
- `SPEC.md`: PWA non-goal revisited; D2, D3, P1, M1, G1 sections; read-surface tasks;
  acceptance 10-14; verification rows; offline-cache risk.
- `docs/research/06-sgbustimings.md` §11: ground-truth honesty evidence.
- `README.md`: new endpoints and PWA line.

## Ground-truth honesty (item 8)

Three evidence attempts, all negative: upstream payload has no vehicle/arrival event;
stores have no observation column (Postgres, git shards, rollups); every read route
derives from recorded ETA states. Closest facts: ETA elapsed (clock) and inferred
appearance (hypothesis). No prototype and no score were built.

## Commands run

- `python -m unittest discover -s tests` with
  `TEST_DATABASE_URL=postgresql://bus:bus@localhost:5433/bus_test`: 125 tests OK.
- `python -m py_compile backend/app.py`: OK.
- `node --check web/sw.js`: OK.
- `python -m json.tool web/manifest.webmanifest`: OK.
- Inline script syntax checked with `node --check` after extraction: OK.
- `html-validate` on `web/index.html`: see STATE entry (result recorded there).

## Left over

- No commit/push/deploy.
- `.agents/STATE.md` was over the 12 KB hook cap from concurrent entries; the four
  oldest sections were moved to `.agents/handoffs/2026-12-21-state-archive-2026-12-19-a-series.md`.
