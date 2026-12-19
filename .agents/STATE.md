# STATE

## 2026-12-19 - A2 population comparison shipped, pending CI (feat(access))
- Bundled `data/population_ghs2025.json` (`_meta` + exactly 55 SingStat GHS 2025 planning-area totals; CSV `Number`/`Total_Total`; subzone rows and grand Total excluded; the 6 `-` rows stay `population: null` + `nil_or_negligible`, never 0; `raw_csv_sha256` 93fdcf8a428d7a0815962a851625473a3f80767c8c55c355c6f9c39fffa94fad with basis, no self-hash) and added registry-only `GET /api/access` (no DB/Redis/archive): exact uppercase 55/55 name join, dual-vintage labels GHS2025/MP2019 vs MP2025 plus mismatch note and join counts; per area stops, population, source MP2019 name, mapping status and `stops_per_10k` only on a full join with positive population; malformed asset -> unavailable, name mismatch -> partial with all ratios null.
- UI: persistent `#populationNote`, Population/Stops-per-10k table columns with each ratio tagged `GHS2025/MP2019 vs MP2025`, detail fields; no population choropleth (service-diversity colours unchanged); an `/api/access` failure leaves Explorer working. `vercel.json` includes the asset; SPEC source columns corrected to `Number`/`Total_Total` and the non-null rule now requires a positive population.
- Proof: 55 unittest pass, 1 expected PG skip (9 new); html-validate clean; node --check OK; isolated fixture-server smoke - 55 rows, 49 tagged ratios + 6 n/a, 6 nil/negligible, 0 rendered as zero, 0 console messages, 390 px no page overflow, access-500 page keeps the explorer rows; warm p95 111 ms, peak 2.71 MiB.
- Next: A3 400 m straight-line stop-access proxy. Blockers: B3 BusRouter topology metadata (B1 resolved).

## 2026-12-19 - A1 Recorded ETA state board shipped (feat(eta))
- `web/index.html`: the selected-stop board is the Recorded ETA state view. `#boardMeta` shows snapshot date+time, source and "Prediction snapshot - not vehicle location."; loading/empty/error states show "No recorded snapshot" (or loading) plus source. Header/nav copy says ETA state; legacy `arrivals` ids kept; no vehicle map, marker or position API.
- `tests/test_frontend_markup.py`: board contract, forbidden position/confirmed-arrival claims, PWA-absence regression (no manifest link/file, no service worker).
- Proof: 46 unittest pass, 1 expected PG skip; html-validate clean; node --check on the inline JS OK; isolated local fixture-server browser smoke (no axe, no external injection) - heading/snapshot/source/disclaimer visible, 0 console errors, screenshots at 1280 and 390.

## 2026-12-19 - A-series spec checkpoint APPROVED (SPEC.md; no code)
- 1C resolved: population lens is a name-joined, explicitly dual-vintage comparison - GHS2025 population on URA MP2019 areas vs MP2025 geometry, exact uppercase names 55/55 both directions (user-verified; Singapore Open Data Licence user-verified). Raw stops/services primary; per-10k only with both vintage labels, visible mismatch note and raw counts; no spatial allocation, no choropleth, no boundary-identity claim. Bundled JSON = _meta + 55 area totals; invalid shape/count fails closed.
- 2B: the selected-stop board is the Recorded ETA state view (snapshot date+time, source, "Prediction snapshot - not vehicle location."); no vehicle map/marker/position API.
- 400 m straight-line stop-access proxy is a separately named lens (not walking distance, catchment, frequency or location). PWA stays deferred (absence regression assertion). BusRouter is a gated reference/topology candidate only (no MapLibre/deck/PMTiles/PWA).
- Next: A1 board contract + honesty/PWA tests, A2 population lens, A3 400 m proxy; A4 superseded, A5 gated. Nothing implemented yet.

## 2026-12-19 - Labeler trigger restored to pull_request (shipped 1b0388e)
- Template sync 64a12e8 put `.github/workflows/labeler.yml` back on `pull_request_target`, which GitHub blocks on this public repo (startup_failure with zero jobs, recorded earlier). Trigger changed back to `pull_request`; the job `if` (dependabot exclusion), permissions and steps are untouched, and the stale inline comment claiming pull_request_target is safer was dropped with the trigger. Known limit unchanged: fork PRs get a read-only token and are not labelled. YAML parses; no workflow uses pull_request_target anymore.

## 2026-12-19 - V1 Service Diversity Explorer implemented and shipped (57a61b3 on main)
- New DB-first `/api/explorer?days=7|30|90|365` (default 30): per URA planning area, distinct service_no observed at mapped stops in the window, plus observed_stops, first/last observation, source, per-area confidence (high/medium/none) and the methodology label. Aggregates arrivals + hourly_stats; Redis-cached 300s with the history pattern; no DB -> `source=unavailable, insufficient_data=true`, never latest.json. `/api/explorer/boundary` serves the authoritative URA MP25 GeoJSON (FileResponse, 1d cache). `vercel.json` includeFiles gained data/planning_areas.geojson.
- Boundary provenance: URA Master Plan 2025 Planning Area Boundary (No Sea), dataset d_2cc750190544007400b2cfd5d7f53209 from data.gov.sg (public poll-download, no auth), Singapore Open Data Licence v1.0, retrieved 2026-12-19; raw file unmodified, sha256 e6ecc1743de5c39ec154a30b3b8037896fbc6c5f863e10c7dbfd77de12706c9c. Assignment uses the unsimplified polygons.
- UI: Explorer is section 01 and first nav item; 55-area Leaflet polygon layer (no area labels, keyboard off on polygons), sequential single-hue `--div-0..4` scale, legend toggle (aria-expanded), one opaque detail surface (grid rail on desktop, stacked panel on mobile), full non-map area list table, ?days=&area= preserved alongside ?stop=. Stops map no longer auto-draws pins (explicit "Show all stops on map").
- Proof: 43 unittest pass (1 PG skip; 4 backend explorer contract tests + 3 frontend hook tests), html-validate clean, node --check OK, Playwright against local no-DB server (area select -> focused detail heading, URL sync, days change, legend toggle, lazy pins 404, axe WCAG AA 0 violations, 0 console errors, light/mobile/dark screenshots). NOT verified: real archive numbers in the explorer (no local DB), 365-day query cost, prod deploy (uncommitted). stop_area_map cold cost ~1.56s per serverless instance.

## 2026-12-18 - CodeQL action pin aligned after dependency merges
- Baseline fast-forwarded 3d5eef0 -> 1852c73 (five reviewed Dependabot action-only PRs merged). CodeQL run 50229318495 failed because init/analyze were on github/codeql-action 4.39.6 (8195958) while autobuild still pinned 4.38.2 (2892aa5); autobuild now uses the same 4.39.6 SHA. Only .github/workflows/codeql.yml changed (plus this state/journal). YAML parses (pyyaml), all three codeql-action pins are one SHA, old SHA count 0.

## 2026-12-18 - Labeler startup_failure fixed; CI/Vercel/DB sweep
- `Pull Request Labeler` had been `startup_failure` with zero jobs since 2026-12-13-ish: GitHub blocks `pull_request_target` on public repos by default (Actions event policy). Switched labeler.yml to `pull_request`; fork PRs get a read-only token and stay unlabelled (documented in the file). Dependabot PRs were already excluded by the job `if`.
- Sweep: collect-arrivals, rollup, watchdog (latest), auto-merge workflows all green; one watchdog failure 2026-12-17T20:15Z self-cleared (next run green) - watchdog is designed to fail red on staleness. Vercel: production Ready for 7f9acd5, data-branch previews skipped (Canceled). Supabase: /health db+redis+git_data true, /api/stats source=db.

## 2026-12-17 - Prod DB index + connection pool + deploy triage
- Added `arrivals_stop_service_time_idx (stop_id, service_no, snapshot_ts DESC)` to db/schema.sql and dispatched `.github/workflows/db-migrate.yml` (workflow_dispatch, psql CONCURRENTLY against the DATABASE_URL secret) to apply it to the prod Supabase DB without a table lock.
- REVERTED the `psycopg_pool` connection reuse 2026-12-18: prod `/health` went db:false and Vercel logs showed `database pool checkout failed err=PoolTimeout`, so pool config is unsafe in this frozen-thawed serverless runtime; direct `psycopg.connect` per request restored. db-migrate run 50076720027 created `arrivals_stop_service_time_idx` in prod (verified in pg_indexes output). Do not re-add a pool without proving it against the live function.
- Vercel failure emails were data-branch previews (orphan data branch has no app code); Ignored Build Step now skips them, newest data preview is Canceled not Error, production deployments Ready.

## 2026-12-17 - History Redis cache + Vercel data-branch deploy errors triaged
- `/api/stops/{id}/history` now caches its full response in Redis (`history:{stop}:{service}:{days}`, 300s TTL, corrupt/raising cache falls through to DB) because Redis previously cached only arrivals and every chart view re-queried Postgres. Unit test covers cache hit; suite 36 pass, 1 PG skip.
- Vercel failure emails: the failing deployments were `data`-branch previews (collector pushes every 15 min; orphan branch has no app code -> PYTHON_ENTRYPOINT_NOT_FOUND). Project Ignored Build Step `[ "$VERCEL_GIT_COMMIT_REF" = "data" ]` is now set and the newest data-branch deployment is Canceled/skipped, not Error. Production deployments all Ready; live site byte-identical to main 66cbc81.
- Cross-browser + a11y pass (Playwright 1.66 on the live site): chromium/firefox/webkit all render (404 map pins, 10 arrivals rows, stats OK), 0 console errors each, axe-core WCAG 2.1 A/AA 0 violations each, keyboard focus order sane (skip link -> nav -> select -> filter -> service). Real screen-reader listening test (Orca/NVDA) not automatable headless; axe + a11y tree is the automated ceiling.

## 2026-12-16 - Cap 365 + range selector, Upstash Redis on Vercel, watchdog monitoring, never-seen triaged
- History cap 90→365 everywhere coupled: backend `le=365` (app.py), UI range selector 7/30/90/365
  threaded into loadChart+hint (web/index.html), PG retention default 90→365 (rollup.py, .env.example,
  rollup.yml now wired via `vars.PG_HOURLY_RETENTION_DAYS || '365'` — was an unwired shell var, always 90).
- Redis: Upstash creds were never persisted before (not Vercel/GH/.env/session history). User re-supplied
  2026-12-16; TCP `rediss://` set as Vercel prod REDIS_URL (REST creds unread by code). MUST rotate that
  Upstash password (pasted in chat), then swap env value. Hardened arrivals read: GET + corrupt-JSON both
  degrade to DB/git (was unwrapped → 500 risk). Prod+local verified: redis:true, arrivals source=redis.
- Watchdog (.github/workflows/watchdog.yml, */30): FAIL+summary if latest_snapshot age >75m (auto-dispatches
  collect.yml once via GH_PAT); FAIL if hourly_stats==0 on/after 2026-12-18 (first scheduled pg-hourly already
  SUCCEEDED 2026-12-16 run 49683567342, rolled_up=0 — nothing >2d old yet); FAIL if DB >350MB. counts.py PG
  mode prints db/arrivals/hourly size bytes. First dispatch 49696378997 queued >5m (GH backlog).
- Never-seen triage (daytime probes 09:47 SGT): 116 left, 97.8% seen-7d (was 177/96.6% Dec 14). 12/14 sampled
  are LIVE (sparse industrial svcs 925/92/825… collector just hasn't rowed them daytime yet); 2/14 zero (03241
  zero at both midnight+daytime probes = dead candidate; 93171 single daytime zero). No new/construction stops
  (registry frozen 2026-12-13, bootstrap never re-run). Dec-14 "6/6 dead" was midnight artifact. Do NOT skip-list
  SERVICES stops (needs 2nd daytime zero). Metric risk: only Dec-14 rollup exists; ages out of 7d window
  ~Dec 22 unless daily rollups accumulate.
- Browser DONE (local+live Playwright): 407 clusters, filter+?stop= sync, days=30 200, 0 errors.
- Tests: 32 unittest OK (1 PG skipped); py_compile OK.
- Risks: git-mode days=365 = 365 sequential fetches (>20s local; prod DB-mode is 1 indexed query, git fallback
  at 365d may time out on Vercel). latest_snapshot ~6.5h stale at triage — watchdog red + collect re-dispatch
  is the failsafe proof. counts dispatch 49694124366 queued >12m (GH backlog).
