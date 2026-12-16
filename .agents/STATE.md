# STATE

## 2026-12-16 - Cap 365 + range selector, Upstash Redis on Vercel, watchdog monitoring, never-seen triaged
- History cap 90→365 everywhere coupled: backend `le=365` (app.py), UI range selector 7/30/90/365
  threaded into loadChart+hint (web/index.html), PG retention default 90→365 (rollup.py, .env.example,
  rollup.yml now wired via `vars.PG_HOURLY_RETENTION_DAYS || '365'` — was an unwired shell var, always 90).
- Redis: Upstash creds were never persisted before (not Vercel/GH/.env/session history). User re-supplied
  2026-12-16; TCP `rediss://` set as Vercel prod REDIS_URL (REST creds unread by code). MUST rotate that
  Upstash password (pasted in chat), then swap env value. Hardened arrivals read: GET + corrupt-JSON both
  degrade to DB/git (was unwrapped → 500 risk). Local proof: health redis:true, 1st=git-data 2nd=source=redis.
- Watchdog (.github/workflows/watchdog.yml, */30): FAIL+summary if latest_snapshot age >75m (auto-dispatches
  collect.yml once via GH_PAT); FAIL if hourly_stats==0 on/after 2026-12-18 (first scheduled pg-hourly already
  SUCCEEDED 2026-12-16 run 49683567342, rolled_up=0 — nothing >2d old yet); FAIL if DB >350MB. counts.py PG
  mode prints db/arrivals/hourly size bytes.
- Never-seen triage (daytime probes 09:47 SGT): 116 left, 97.8% seen-7d (was 177/96.6% Dec 14). 12/14 sampled
  are LIVE (sparse industrial svcs 925/92/825… collector just hasn't rowed them daytime yet); 2/14 zero (03241
  zero at both midnight+daytime probes = dead candidate; 93171 single daytime zero). No new/construction stops
  (registry frozen 2026-12-13, bootstrap never re-run). Dec-14 "6/6 dead" was midnight artifact. Do NOT skip-list
  SERVICES stops; needs 2nd daytime zero before any skip set. Metric risk: only Dec-14 rollup exists — ages out
  of 7d seen-window ~Dec 22, never_seen will spike unless daily rollups accumulate / shards counted as seen.
- Browser check DONE locally (Playwright): 407 map clusters/5,210 stops, filter 5210→1 + ?stop= sync, range
  days=30 fetch 200, 0 console errors.
- Tests: 32 unittest OK (1 PG skipped); py_compile OK.
- Risks: git-mode days=365 = 365 sequential fetches (>20s local; prod DB-mode is 1 indexed query, git fallback
  at 365d may time out on Vercel). latest_snapshot ~6.5h stale at triage — watchdog red + collect re-dispatch
  is the failsafe proof. counts dispatch 49694124366 queued >12m (GH backlog).

## 2026-12-15 - Full-send v2: forever git archive + bounded 90d PG hot store
- Decisions (Bryan Q&A): git rollups = forever archive, never prune; Supabase/Postgres =
  bounded hourly hot store pruned to PG_HOURLY_RETENTION_DAYS (default 90, rollup.py
  --hourly-days); Redis cache-only expanded to git path; API days cap stays 90, UI asks 7.
- Landed: backend empty-DB fallthrough (history/stats), stats max snapshot, logging +
  /health git_data, Redis singleton+ping; collector contract validation + PK dedup;
  frontend esc()/Leaflet SRI/stop filter/clustered map; pinned deps + requirements-dev;
  workflows: collector DATABASE_URL env passthrough, pg-hourly job (skip-if-empty),
  squash verify step; README/SPEC/.env.example updated to match. Spec: .omo/plans/ (v2).
- Verified: 28 unittest OK in pinned venv (1 PG integration skipped, no TEST_DATABASE_URL);
  py_compile OK; local uvicorn+e2e_check OK (:18081, health git_data:true, source=git-data).
- ACTIVATED 2026-12-15: GH Actions DATABASE_URL refreshed + Vercel production env set and
  redeployed (dpl_DbPXfooqN3Bi746fm2bqg8xMsbJM); rows wiped (hourly_stats 40,871 + arrivals
  9,882 deleted, stops/services dims kept, DB 21MB -> 17MB after vacuum); collect shard0
  dispatch 49465458347 dual-wrote 4,948 fresh arrivals. Live: /health db:true, /api/stats
  source=db. hourly_stats stays 0 until daily pg-hourly aggregates raw older than 2d.
- Next: watch */15 dual-writes + daily pg-hourly 90d prune; rotate Supabase DB password and
  every token pasted in chat (both exposed in transcript 2026-12-15).

## 2026-12-14 - PROTOTYPE DONE + proven on Supabase (main @ 8811395+)
- UPDATE git-as-DB (Bryan decision): orphan `data` branch bootstrapped (a474103);
  collector --merge-latest/--raw-daily gz shards, rollup_git hourly CSV.gz, backend
  git-mode reads via raw.githubusercontent; workflows commit sharded data to the
  data branch (monthly orphan squash). Local sim + unit tests pass. Supabase no
  longer in Actions path; Vercel DATABASE_URL env no longer needed.
- Collector: shard cycle 0-3 proven ≥95.9% (4,996/5,210 stops with rows; per-shard
  95.5-96.5%, ~6 min poll each at conc 8). Repopulate shard-auto run 95.7%.
- Retention proof vs Supabase: rollup raw-days 0 → 40,871 hourly_stats rows,
  53,495 raw purged; final counts (run 49196461799): stops 5,168, services 482,
  arrivals 4,842 fresh, hourly_stats 40,871. Scheduled daily rollup uses raw-days 2.
- Backend/frontend verified live (host uvicorn :18081 + Playwright, 0 console
  errors, screenshot evidence); compose stack healthy container-side but this
  host's docker-proxy forwards no data host→container (machine issue, rerun
  compose proof after docker repair). Tests: 10 unittest + CI PG-service job green.
- Update 2026-12-14 later: scheduled collect DID fire (49215779360, 04:56Z
  success) though GitHub drops many `*/15` slots. Vercel: domains pointed at a
  deleted project (cert expired 2026-04-29); recreated project via CLI link,
  added vercel.json + api/index.py FastAPI function. Bryan must add DATABASE_URL
  to Vercel env (`vercel env add DATABASE_URL production`) — value lives only in
  GH Actions secret. Docker daemon restarted (other containers recovered) but
  host→container networking still broken (ping 100% loss; NordVPN suspect).
- Collector shard rotation shipped: scheduled runs poll crc32(stop_id) mod 4
  (time-slot shard, full 5,210-stop cycle hourly); manual dispatch shard=all|0-3.
  Evidence: conc-8 all-stops took 23m50s, 187 HTTP 429 (run 49186268720, completed).
  Collector prints coverage=<stops with rows>/<polled>. Local live smoke 54621 OK.
- Backend slice done (7894a83+): /api/stops merges registry (5,210 w/ coords)
  under DB rows; /history unions hourly_stats >48h; /stats counts arrivals+hourly.
  Verified live on host-network PG :5544 + uvicorn :18081 (docker bridge data path
  broken on this host — proxy accepts TCP, forwards nothing; compose containers
  themselves healthy via docker exec).
- Frontend slice done: Leaflet-before-app order, arrivals error state, default
  54621, snapshot-time hint, favicon. Playwright e2e vs host backend :18081 —
  board/map (5,210 markers)/chart render, 0 console errors, screenshot evidence.
- Tests slice done: 10 unittest tests (9 unit + integration vs ephemeral PG)
  pass locally; e2e_check.py green vs host backend; Playwright screenshot clean.
  CI now runs unit+integration(PG service)+live smoke+backend health on push/PR.
- CI 49192033878 green (unit 9 + integration on PG service + live smoke +
  backend health). rollup.yml now takes raw_days dispatch input for the
  forced retention proof.
- Next: CI watch on rollup commit, dispatch collect shards 0-3, counts baseline,
  rollup raw-days 0, counts (hourly grows / arrivals purged), shard repopulate.
- Do not stack duplicate collect runs — check `gh run list` first (concurrency group serializes).

## 2026-12-13 - scaffold + full-stack skeleton created (deliverable 06)
- Repo `hongyime/sgbustimings` created. Locked decisions (grill): ALL stops polling,
  every 15 min, GitHub Actions cron only, deployed full stack (Postgres + Redis +
  backend + frontend), bus.gov.sg teal palette/icons.
- Live-probed: `bus.getArrivals` tRPC works unauthenticated (stop 54621 → services 71/262,
  next×3 ISO ETAs + type/load). Guessed procedures getBusStops/getServices/getBusStop → NOT_FOUND.
- Built: `scripts/collector.py` (thread-pool poller, JSONL snapshots, optional PG insert),
  `scripts/bootstrap_stops.py` (GTFS stops.txt → data/stops.json; canonical GTFS URL still
  to confirm — R1 in SPEC.md), `db/schema.sql`, `docker-compose.yml` (db :5433, redis :6380,
  backend :18080), `backend/app.py` (FastAPI, Redis→DB→JSON fallback), `web/index.html`
  (teal theme, bus icon, board + history chart), Actions collect cron (*/15, DATABASE_URL-secret aware).
- Open: Bryan creates Supabase project `sgbustimings`, applies `db/schema.sql`, sets Actions secret `DATABASE_URL` (collector inserts seq=1; rollup purges raw >48h daily).
- Next: run collector smoke + compose proof, set DATABASE_URL secret for hosted PG,
  first full all-stops Actions cycle, confirm rate-limit behaviour.
- Proof (2026-12-13): collector smoke 6 rows for stop 54621; compose stack up
  (db/redis/backend healthy); DATABASE_URL insert + /api/stats|stops|arrivals|history
  all served from Postgres. First Actions all-stops run (2026-12-14): success but HTTP 429
throttling at concurrency 20 — 3,190/5,210 stops landed (13,192 seq=1 rows in Supabase);
collector hardened with Retry-After backoff and Actions concurrency lowered to 8. Template alignment applied (Apache-2.0 LICENSE,
  template AGENTS/standards/workflows/githooks; python CI kept ours).
- Open: `docs/research/06-sgbustimings.md` (API-ecosystem research running);
  canonical GTFS/stop-list URL (SPEC R1) gates the first all-stops cycle.
- Vercel deploy live 2026-12-14: python catch-all function serves / + /api/*; static rewrites removed. Pending Bryan: vercel env add DATABASE_URL (production) then redeploy.
- Workflows on data branch (group data-branch serialized): collect appends shards+latest, daily rollup_git retention, monthly orphan squash on the 1st; CI single discover step. Proof dispatch following this push.
- Fix deployed-code shadowing: backend prefers remote git-data over local latest; fossil data/latest.json removed from repo; vercel.json disables data-branch deployments. Verifying live endpoints + shard-1 merge next.
- rollup merge fix + unit test; dispatching collect shard=1 to prove cross-shard merge-latest on the data branch.
- Git-as-DB PROVEN 2026-12-14: data branch @5f7ca43; collect 49300310110/49303748670/49305434902/49306885404; rollup merge 49308256835 (19,009 rows); counts 49308375077. Live sgbustimings.hong-yi.me /api/* = git-data. Open issues unchanged: GH cron slot-dropping, L390 docker host networking, ?stop= deep-link.
- Frontend slice: ?stop= deep-link + first-stop default (no Blk 223); fallback-order tests added (19/19 suite). Browser picker-change check RAM-blocked on this host (evidence: load-time URL sync observed). Next: full 4-shard rerun + rollup merge proof on final code.
- RERUN PROOF 2026-12-14 (final code): shards 49312073686/49315434670/49317278303/49318764577 (94.9/94.9/93.9/92.6%), merged 4,901 stops; rollup merges 49320383311 (33,775 rows) + extra shard0 49320646350 + rollup 49322131131 (38,432 rows); counts 49322251773 (4891 stops, 19221 arrivals, 38432 hourly). Live stats git-data verified. Browser picker-change check RAM-blocked (host 190MB free); load-time URL sync DOM-verified.
- counts seen-tracking added (7d union + never_seen list, unit-tested). Dispatching counts to enumerate real never-seen stops and probing a sample against bus.gov.sg.
- Never-seen audit done: 177 stops never produced rows today; sampled 6/6 return zero services live (dead/withdrawn stops in registry). Seen-at-least-once = 96.6% and rising as cycles accumulate; counts dispatch re-lists never-seen each run. NordVPN thread closed: only ever a suspect for L390-local docker access, irrelevant to GitHub/Vercel production path.
- Paced collector shipped pending dispatch proof: shuffle + Pacer(--rate-per-sec 3 Actions) replaces tail-starvation retry behavior; dispatching shard0 to compare errors/coverage (baseline 22 err / 94.9%).
- Paced run proven: shard0 errors 53->22->0 with shuffle+pacing+shared cooldown. 83.6% coverage = midnight effect (empty fetches 213), not pacing regression; seen-7d held 96.6%/177. Next daytime cycle refills shard0 latest rows.
