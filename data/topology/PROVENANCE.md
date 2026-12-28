# Bus topology snapshot - provenance and attribution

Vendored static topology for the Service topology view. These files are a pinned
snapshot of public bus stop and service data mirrored by BusRouter SG. They are
not live data and carry no ETA, arrival, frequency, reliability or vehicle
information - only stop identity, coordinates and ordered stop sequences.

## Vendored artifacts

| File | Bytes | SHA-256 |
|---|---:|---|
| `data/topology/stops.min.json` | 317,399 | `d277f9c51172fc89d816322683861de4fc27daa154bdd0e237555979a2dd3145` |
| `data/topology/services.min.json` | 256,786 | `91ec583529050452e2e8510ff2eafe0d23da6f78e690481585340cc36fd1b60f` |

Verify with:

```bash
sha256sum data/topology/stops.min.json data/topology/services.min.json
```

The backend re-computes both hashes at first request and refuses to serve
topology (HTTP 503) if either file differs from these pins. It also validates
the shape: 5,210 stops keyed by 5-character code with
`[longitude, latitude, name, road]`, and 605 services with `name` plus 1-2
ordered patterns (802 patterns total) whose stop codes all exist in
`stops.min.json`.

## Source, revision and retrieval

| Item | Value |
|---|---|
| Artifact URLs | <https://data.busrouter.sg/v1/stops.min.json>, <https://data.busrouter.sg/v1/services.min.json> |
| Upstream project | <https://github.com/cheeaun/busrouter-sg> |
| BusRouter SG revision | `e414a251b898453dac58b823ef1c66eb12592132` (branch `main`, package 3.0.0, no release tag) |
| Upstream data repository | <https://github.com/cheeaun/sgbusdata> |
| sgbusdata revision | `efd1499fd5bf7aa589d9450cb773b0c583c96901` |
| Retrieved | 2026-12-20 (snapshot download), research recorded 2026-12-21 |
| Research notes | `/tmp/sgbustopology-research.md` (session scratch, not committed) |

The mirror is mutable (Netlify, `cache-control: max-age=86400`) and publishes no
version metadata, so the hashes identify this snapshot only, not "latest". Do
not fetch these URLs at request time; re-pin deliberately by downloading,
verifying, and updating the hashes here and in `backend/app.py`.

## Shape

- `stops.min.json`: object of 5,210 entries, key = stop code, value =
  `[longitude, latitude, name, road]` (WGS84, coordinates rounded to 5 decimals).
- `services.min.json`: object of 605 entries keyed by service number
  (`"2"`, `"10"`, `"1N"`, ...), value = `{"name": string, "routes": [[stopCode, ...], ...]}`.
  Each inner array is one pattern in travel order (408 services have 1 pattern,
  197 have 2).

## Licence findings

This is an engineering reading of public terms, not legal advice.

- **BusRouter SG code** is MIT (`package.json`; the README links the MIT text).
  **Its data is not MIT**: the README states "Data © LTA © OneMap © OSM
  contributors. Everything else: MIT."
- **sgbusdata** has an MIT `LICENSE` for code but its README explicitly excludes
  `data/`: copyright remains with the providers (LTA bus stops/services and
  route files, OneMap-patched geometry, Citymapper patches, SimplyGo casing).
- **LTA terms conflict in tone**: the DataMall general Terms of Use restrict
  reproduction to personal, non-commercial use with prior written permission,
  while the LTA API Terms of Service say datasets are governed by the
  **Singapore Open Data Licence v1.0 (SODL)**. SODL is the specific open-data
  grant: worldwide, perpetual, royalty-free, non-exclusive use, copying,
  distribution, modification and adaptation, commercial or not, with a
  conspicuous attribution notice, no implied endorsement, and no sub-licence
  for downstream users.
- **OneMap / SLA terms** apply to OneMap-patched route geometry, which is
  **not vendored here** (these two files contain no route geometry). If
  geometry is ever added, OneMap permission or the Developer Agreement is
  required.
- **OpenStreetMap** data and tiles are ODbL: attribution "© OpenStreetMap
  contributors" for the basemap shown by Leaflet.
- The `data.busrouter.sg` mirror itself grants no licence; it is a convenience
  mirror. For maximum legal certainty, obtain `BusStops` / `BusRoutes` directly
  from LTA DataMall under SODL.

## Attribution

Required when these data are shown or redistributed:

> Bus data © Land Transport Authority of Singapore.
> Contains information from LTA bus stops and bus services data accessed on
> 2026-12-21 from LTA DataMall, which is made available under the terms of the
> Singapore Open Data Licence version 1.0
> (<https://data.gov.sg/open-data-licence>). Not endorsed by LTA.

Additional credits:

- Courtesy credit: BusRouter SG / cheeaun (<https://busrouter.sg>).
- Route geometry patches (not included here): © Singapore Land Authority /
  OneMap - only relevant if OneMap-patched geometry is ever used.
- Basemap: © OpenStreetMap contributors (ODbL), rendered by the Leaflet
  OpenStreetMap tile layer.

Do not label these data MIT, imply LTA/SLA endorsement, or redistribute
OneMap-derived geometry without permission.
