import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = str(ROOT / "backend")
ASSET = ROOT / "data" / "population_ghs2025.json"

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


class AccessEndpointTests(unittest.TestCase):
    def _use_asset(self, payload):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(payload, handle)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        original = backend_app._data_file
        self.addCleanup(setattr, backend_app, "_data_file", original)
        backend_app._data_file = (
            lambda name: Path(handle.name) if name == "population_ghs2025.json" else original(name))
        backend_app._population_cache = None
        self.addCleanup(setattr, backend_app, "_population_cache", None)

    def _real_asset(self):
        return json.loads(ASSET.read_text(encoding="utf-8"))

    def test_valid_join_is_55_of_55_dual_vintage(self):
        out = backend_app.access()
        pv = out["population_vintage"]
        self.assertEqual(pv["mapping_status"], "name-joined-dual-vintage")
        self.assertEqual(pv["join_result"]["population_rows"], 55)
        self.assertEqual(pv["join_result"]["geometry_areas"], 55)
        self.assertEqual(pv["join_result"]["unmatched_population"], 0)
        self.assertEqual(pv["join_result"]["unmatched_geometry"], 0)
        self.assertEqual(out["unmatched_population_areas"], [])
        self.assertEqual(out["unmatched_geometry_areas"], [])
        self.assertEqual(len(out["areas"]), 55)
        self.assertEqual(out["geometry_vintage"], "MP2025")
        self.assertIn("MP2019", pv["area_vintage"])
        self.assertIn("MP2025", pv["mismatch_note"])
        self.assertIn("MP2019", pv["mismatch_note"])
        self.assertEqual(pv["dataset_id"], "d_c5001956eb3cba0d6805f7c28f53d4db")
        self.assertEqual(pv["source_columns"], {"area": "Number", "population": "Total_Total"})
        self.assertRegex(pv["raw_csv_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(out["matched_stops"], sum(a["stops"] for a in out["areas"]))
        stem = next(a for a in out["areas"] if a["population"] and a["stops"])
        self.assertEqual(
            stem["stops_per_10k"],
            round(stem["stops"] * 10000 / stem["population"], 2))

    def test_dash_sentinel_preserved_as_null_never_zero(self):
        out = backend_app.access()
        nil = [a for a in out["areas"] if a["population_status"] == "nil_or_negligible"]
        self.assertEqual(len(nil), 6)
        for area in nil:
            self.assertIsNone(area["population"])
            self.assertEqual(area["population_source_value"], "-")
            self.assertIsNone(area["stops_per_10k"])
        self.assertNotIn(0, [a["population"] for a in out["areas"]])
        reported = [a for a in out["areas"] if a["population_status"] == "reported"]
        self.assertEqual(len(reported), 49)
        self.assertTrue(all(a["population"] > 0 for a in reported))

    def test_malformed_asset_fails_closed(self):
        base = self._real_asset()
        variants = {}
        short = copy.deepcopy(base); short["areas"] = short["areas"][:-1]; variants["count 54"] = short
        dup = copy.deepcopy(base); dup["areas"][1]["name"] = dup["areas"][0]["name"]; variants["duplicate name"] = dup
        lower = copy.deepcopy(base); lower["areas"][0]["name"] = lower["areas"][0]["name"].lower(); variants["lowercase name"] = lower
        null = copy.deepcopy(base); null["areas"][0]["population"] = None; variants["null without sentinel"] = null
        bad = copy.deepcopy(base); bad["areas"][0]["population"] = "158720"; variants["string population"] = bad
        shape = copy.deepcopy(base); shape["areas"] = {}; variants["areas not a list"] = shape
        for label, payload in variants.items():
            with self.subTest(label):
                self._use_asset(payload)
                out = backend_app.access()
                self.assertEqual(out["population_vintage"]["mapping_status"], "unavailable")
                self.assertTrue(out["population_vintage"]["error"])
                self.assertEqual(len(out["areas"]), 55)
                self.assertTrue(all(a["population"] is None for a in out["areas"]))
                self.assertTrue(all(a["stops_per_10k"] is None for a in out["areas"]))
                self.assertEqual(out["source"], "registry")

    def test_name_mismatch_is_partial_reported_and_ratios_null(self):
        payload = self._real_asset()
        replaced = payload["areas"][0]["name"]
        payload["areas"][0]["name"] = "NOT A REAL AREA"
        self._use_asset(payload)
        out = backend_app.access()
        pv = out["population_vintage"]
        self.assertEqual(pv["mapping_status"], "partial")
        self.assertIn("NOT A REAL AREA", out["unmatched_population_areas"])
        self.assertEqual(len(out["unmatched_geometry_areas"]), 1)
        self.assertEqual(pv["join_result"]["unmatched_population"], 1)
        self.assertEqual(pv["join_result"]["unmatched_geometry"], 1)
        self.assertTrue(all(a["stops_per_10k"] is None for a in out["areas"]))
        unmatched = next(a for a in out["areas"] if a["name"] == replaced)
        self.assertIsNone(unmatched["population"])
        self.assertEqual(unmatched["population_mapping_status"], "unmatched")

    def test_no_db_or_redis_query(self):
        def boom(*args, **kwargs):
            raise AssertionError("access must not touch the DB, Redis or merged stops")

        backend_app.db_conn = boom
        backend_app.redis_client = boom
        backend_app.merged_stops = boom
        backend_app._registry_area_counts = None
        out = backend_app.access()
        self.assertEqual(out["source"], "registry")
        self.assertGreater(out["matched_stops"], 0)

    def test_asset_meta_provenance_and_name_set(self):
        asset = self._real_asset()
        meta = asset["_meta"]
        self.assertEqual(meta["source_columns"], {"area": "Number", "population": "Total_Total"})
        self.assertEqual(meta["records"], 55)
        self.assertRegex(meta["raw_csv_sha256"], r"^[0-9a-f]{64}$")
        self.assertIn("raw CSV", meta["raw_csv_sha256_basis"])
        self.assertIn("not a self-hash", meta["raw_csv_sha256_basis"])
        self.assertNotIn("normalized_sha256", meta)
        self.assertNotIn("checksum_basis", meta)
        records = asset["areas"]
        self.assertEqual(len({r["name"] for r in records}), 55)
        self.assertNotIn(0, [r["population"] for r in records])
        for record in records:
            if record["source_value"] == "-":
                self.assertIsNone(record["population"])
                self.assertEqual(record["status"], "nil_or_negligible")
        geometry = json.loads((ROOT / "data" / "planning_areas.geojson").read_text(encoding="utf-8"))
        names = {f["properties"]["PLN_AREA_N"].strip().upper() for f in geometry["features"]}
        self.assertEqual({r["name"] for r in records}, names)


if __name__ == "__main__":
    unittest.main()
