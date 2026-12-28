# Handoff - BusRouter topology snapshot + Service topology view (user item 4 / A5)

Date: 2026-12-21 (Asia/Singapore)
Status: implemented and locally verified, **uncommitted and unpushed** per instruction.
Other workers own the watchdog and lab/PWA files; none of those were overwritten.

## Scope

Deliver user item 4 in `/home/bryan/Projects/sgbustimings`:

1. Vendor only the two smallest topology artifacts after hash verification.
2. Provenance/attribution doc with revisions, URLs, hashes, retrieval, licence findings.
3. Hash/schema-verified backend API for one service's ordered stop topology, no ETA.
4. Compact, responsive, accessible topology UI on the existing Leaflet.
5. `vercel.json` includeFiles, SPEC/state/journal/evidence.
6. Tests: hash, schema, API, UI, plus a browser smoke.

## Files

| File | Change |
|---|---|
| `data/topology/stops.min.json` | New - vendored, 317,399 B |
| `data/topology/services.min.json` | New - vendored, 256,786 B |
| `data/topology/PROVENANCE.md` | New - provenance, licence findings, attribution |
| `backend/app.py` | Appended topology constants, loader, validator and two endpoints |
| `web/index.html` | Appended CSS, panel 06, nav link and topology JS (append-safe) |
| `vercel.json` | includeFiles now bundles both topology artifacts |
| `tests/test_topology.py` | New - 11 tests |
| `SPEC.md` | BusRouter gate status, A5 task, B3 blocker resolved |
| `.agents/STATE.md`, `.agents/JOURNAL.md`, this file | Evidence/handoff |

Shared but untouched: `scripts/watchdog.py`, `tests/test_watchdog.py`,
`.github/workflows/watchdog.yml`, `web/sw.js`, `web/manifest.webmanifest`,
`web/icons/`, `tests/test_read_surfaces.py`.

## Evidence

### Artifact verification

Source snapshot `/tmp/busrouter-data` (pinned in `/tmp/sgbustopology-research.md`):

```text
d277f9c51172fc89d816322683861de4fc27daa154bdd0e237555979a2dd3145  stops.min.json
91ec583529050452e2e8510ff2eafe0d23da6f78e690481585340cc36fd1b60f  services.min.json
```

Both match the brief exactly and the copies in `data/topology/` re-hash identically.
Shape checked before vendoring: 5,210 stops (5-char codes, `[lng, lat, name, road]`),
605 services, 802 patterns (1-2 per service, 2-105 stops each), 0 route stop codes
missing from the stop map.

### Backend

- `GET /api/topology/services` - snapshot metadata, 605 naturally sorted services with
  pattern counts.
- `GET /api/topology/services/{service}` - per pattern in travel order: `pattern`,
  `stop_count`, `stops[] = {stop_code, name, road, lat, lng}`; 404 for an unknown service.
- Both load through `topology_data()`: re-hash both vendored files against the pins,
  then schema-validate (counts and cross-references); any failure is HTTP 503. Cached
  after the first successful load. No DB, Redis or network access; no ETA/arrival/
  frequency/vehicle fields.

### Test and tool evidence

```bash
/tmp/sgbt-venv/bin/python -m unittest tests.test_topology -v   # 11 tests OK
/tmp/sgbt-venv/bin/python -m unittest discover -s tests        # Ran 125 tests, OK (skipped=6)
node --check /tmp/sgbt-inline.js                               # OK (inline script)
npx --yes html-validate web/index.html                         # clean
```

`tests/test_topology.py` covers: pinned hashes and byte sizes, schema counts and stop
references, provenance-doc contents, service-index sorting and pin metadata, one
service's ordered topology equal to upstream route arrays with no ETA keys, 404,
and fail-closed 503 for hash mismatch, missing artifact and schema violation, plus UI
hooks/lazy-request/non-live-non-ETA copy.

The 125-test full-suite run includes the concurrent workers' in-flight tests
(they appended to `backend/app.py` and `web/index.html` too, append-only; both
sets of additions coexist); it was green at the time of writing (6 skips).

### Browser smoke

Local `uvicorn backend.app:app` on 127.0.0.1:18081 with no DB/Redis and a dead
`DATA_RAW_BASE` (so only bundled assets served), driven with Playwright:

- Topology selector loaded 606 options (placeholder + 605 services).
- Selecting service `2`: 2 patterns, 132 ordered stop entries, 134 Leaflet paths
  (2 polylines + 132 stop markers), map initialised.
- Hint: `Service 2: 2 patterns, 132 ordered stop entries from the static BusRouter
  snapshot. Stop order only - not live, no ETA or arrival times.`
- 0 console errors; at 390 px no horizontal overflow, stop list collapses to one column,
  map height 320 px. Screenshots: `.playwright-mcp/topology-1280.png`,
  `.playwright-mcp/topology-390.png` (gitignored).

Server was stopped after the smoke.

## Not done / next

- No commit, no push, no deploy (explicit instruction).
- The snapshot was not re-downloaded live; the provided, hash-verified snapshot was used.
  The mirror is mutable, so any future refresh must re-pin hashes in
  `data/topology/PROVENANCE.md`, `backend/app.py` and `tests/test_topology.py`.
- Legal review of the SODL/OneMap reading in `PROVENANCE.md` is the owner's call.
