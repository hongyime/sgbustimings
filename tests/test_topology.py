import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = str(ROOT / "backend")
TOPOLOGY_DIR = ROOT / "data" / "topology"
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
PINNED = {
    "stops.min.json": "d277f9c51172fc89d816322683861de4fc27daa154bdd0e237555979a2dd3145",
    "services.min.json": "91ec583529050452e2e8510ff2eafe0d23da6f78e690481585340cc36fd1b60f",
}

_saved_env = {}
backend_app = None


def setUpModule():
    global backend_app
    for key in ("DATABASE_URL", "REDIS_URL"):
        _saved_env[key] = os.environ.pop(key, None)
    sys.path.insert(0, BACKEND_DIR)
    sys.modules.pop("app", None)
    import app as fresh_app

    backend_app = fresh_app


def tearDownModule():
    sys.modules.pop("app", None)
    for key, value in _saved_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _artifact(name):
    return json.loads((TOPOLOGY_DIR / name).read_text(encoding="utf-8"))


def _keys(obj):
    if isinstance(obj, dict):
        yield from obj
        for value in obj.values():
            yield from _keys(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _keys(value)


class TopologyArtifactTests(unittest.TestCase):
    def test_vendored_hashes_and_sizes_match_the_pins(self):
        for key, meta in backend_app.TOPOLOGY_ARTIFACTS.items():
            with self.subTest(key):
                body = (TOPOLOGY_DIR / meta["file"]).read_bytes()
                self.assertEqual(hashlib.sha256(body).hexdigest(), PINNED[meta["file"]])
                self.assertEqual(hashlib.sha256(body).hexdigest(), meta["sha256"])
                self.assertEqual(len(body), meta["bytes"])

    def test_schema_counts_and_stop_references(self):
        stops = _artifact("stops.min.json")
        services = _artifact("services.min.json")
        self.assertEqual(len(stops), 5210)
        self.assertEqual(len(services), 605)
        self.assertEqual(sum(len(v["routes"]) for v in services.values()), 802)
        for code, row in stops.items():
            self.assertEqual(len(code), 5)
            self.assertEqual(len(row), 4)
            self.assertIsInstance(row[0], float)
            self.assertIsInstance(row[1], float)
        missing = {
            code for entry in services.values() for route in entry["routes"]
            for code in route if code not in stops
        }
        self.assertEqual(missing, set())
        self.assertTrue(all(entry["name"].strip() for entry in services.values()))

    def test_provenance_doc_records_revisions_hashes_and_attribution(self):
        doc = (TOPOLOGY_DIR / "PROVENANCE.md").read_text(encoding="utf-8")
        for needle in (
            "e414a251b898453dac58b823ef1c66eb12592132",
            "efd1499fd5bf7aa589d9450cb773b0c583c96901",
            "https://data.busrouter.sg/v1/stops.min.json",
            PINNED["stops.min.json"],
            PINNED["services.min.json"],
            "Singapore Open Data Licence",
            "Land Transport Authority",
            "OneMap",
            "OpenStreetMap",
            "Not endorsed by LTA",
        ):
            self.assertIn(needle, doc)


class TopologyApiTests(unittest.TestCase):
    def setUp(self):
        backend_app._topology_cache = None
        self.addCleanup(setattr, backend_app, "_topology_cache", None)

    def test_service_index_is_sorted_and_carries_pins(self):
        out = backend_app.topology_services()
        self.assertEqual(out["source"], "busrouter-v1")
        self.assertEqual(out["service_count"], 605)
        self.assertEqual(len(out["services"]), 605)
        self.assertEqual(
            out["snapshot"]["artifacts"]["stops"]["sha256"], PINNED["stops.min.json"])
        self.assertEqual(
            out["snapshot"]["artifacts"]["services"]["sha256"], PINNED["services.min.json"])
        self.assertEqual(
            out["snapshot"]["revisions"]["busrouter_sg"],
            "e414a251b898453dac58b823ef1c66eb12592132")
        numbers = [row["service"] for row in out["services"]]
        self.assertLess(numbers.index("2"), numbers.index("10"))
        self.assertIn("2B", numbers)

    def test_one_service_returns_ordered_stop_topology_without_eta(self):
        stops = _artifact("stops.min.json")
        services = _artifact("services.min.json")
        out = backend_app.topology_service("2")
        self.assertEqual(out["service"], "2")
        self.assertEqual(out["name"], services["2"]["name"])
        self.assertEqual(out["pattern_count"], len(services["2"]["routes"]))
        for pattern in out["patterns"]:
            expected = services["2"]["routes"][pattern["pattern"]]
            self.assertEqual([s["stop_code"] for s in pattern["stops"]], expected)
            self.assertEqual(pattern["stop_count"], len(expected))
            for entry in pattern["stops"]:
                self.assertEqual(
                    set(entry), {"stop_code", "name", "road", "lat", "lng"})
                self.assertEqual(entry["lat"], stops[entry["stop_code"]][1])
                self.assertEqual(entry["lng"], stops[entry["stop_code"]][0])
        forbidden = {
            "eta", "snapshot_ts", "arrivals", "minutes", "vehicle_type", "load", "seq",
        }
        self.assertEqual(set(_keys(out)) & forbidden, set())
        self.assertIn("no ETA", out["methodology"])

    def test_unknown_service_is_not_found(self):
        with self.assertRaises(backend_app.HTTPException) as ctx:
            backend_app.topology_service("NOT-A-SERVICE")
        self.assertEqual(ctx.exception.status_code, 404)

    def test_hash_mismatch_fails_closed(self):
        handle = tempfile.NamedTemporaryFile("wb", suffix=".json", delete=False)
        handle.write(b'{"10009": [103.8, 1.28, "X", "Y"]}')
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        original = backend_app._data_file
        self.addCleanup(setattr, backend_app, "_data_file", original)
        backend_app._data_file = (
            lambda name: Path(handle.name) if name == "topology/stops.min.json" else original(name))
        with self.assertRaises(backend_app.HTTPException) as ctx:
            backend_app.topology_data()
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("SHA-256", ctx.exception.detail)

    def test_missing_artifact_fails_closed(self):
        original = backend_app._data_file
        self.addCleanup(setattr, backend_app, "_data_file", original)
        backend_app._data_file = lambda name: Path("/nonexistent") / name
        with self.assertRaises(backend_app.HTTPException) as ctx:
            backend_app.topology_data()
        self.assertEqual(ctx.exception.status_code, 503)

    def test_schema_violation_fails_closed(self):
        raw = _artifact("stops.min.json")
        raw["10009"] = [103.8, 1.28]
        original = backend_app._topology_artifact
        self.addCleanup(setattr, backend_app, "_topology_artifact", original)
        backend_app._topology_artifact = (
            lambda key: json.dumps(raw).encode() if key == "stops" else original(key))
        with self.assertRaises(backend_app.HTTPException) as ctx:
            backend_app.topology_data()
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("schema", ctx.exception.detail)


class TopologyMarkupTests(unittest.TestCase):
    def test_hooks_selector_and_lazy_request(self):
        for hook in ("topologyService", "topologyHint", "topologyList", "topologyMap"):
            self.assertIn(f'id="{hook}"', HTML)
        self.assertIn('id="topology"', HTML)
        self.assertIn("/api/topology/services", HTML)
        self.assertIn("/api/topology/services/${encodeURIComponent(service)}", HTML)
        self.assertIn("L.polyline(", HTML)
        self.assertIn("L.featureGroup()", HTML)
        self.assertIn('$("#topologyService").onchange', HTML)
        self.assertIn("async function loadTopology", HTML)

    def test_non_live_non_eta_copy_and_no_position_claims(self):
        markup = HTML[HTML.index('<section class="panel" id="topology"'):HTML.index("</main>")]
        self.assertIn('aria-labelledby="topology-heading"', markup)
        self.assertIn('role="status"', markup)
        self.assertIn('aria-live="polite"', markup)
        self.assertIn('<select id="topologyService"', markup)
        self.assertIn('class="map topology-map"', markup)
        start = HTML.index("// Service topology")
        js = HTML[start:HTML.index("initTopology();", start) + len("initTopology();")]
        lowered = (markup + js).lower()
        self.assertIn("not live", lowered)
        self.assertIn("no eta", lowered)
        for claim in ("live arrivals", "bus position", "bus location",
                      "vehicle position", "vehicle location", "real-time"):
            self.assertNotIn(claim, lowered)
        for forbidden in ("/arrivals", "snapshot_ts", "minutes", ".eta"):
            self.assertNotIn(forbidden, js)


if __name__ == "__main__":
    unittest.main()
