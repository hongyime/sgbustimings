import copy
import json
import math
import os
import random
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
        backend_app._registry_stop_area = None
        backend_app._stop_access_cache = None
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


class StopAccessProxyTests(unittest.TestCase):
    M_PER_DEG_LAT = math.pi * 6371008.8 / 180

    def _stops(self, *coords):
        return {f"S{i:02d}": {"lat": lat, "lng": lng} for i, (lat, lng) in enumerate(coords)}

    def _north(self, metres, lat=1.3):
        return lat + metres / self.M_PER_DEG_LAT

    def test_399m_is_a_neighbour(self):
        lat2 = self._north(399)
        self.assertAlmostEqual(
            backend_app.haversine_m(1.3, 103.8, lat2, 103.8), 399.0, delta=0.01)
        out = backend_app.stop_access_metrics(self._stops((1.3, 103.8), (lat2, 103.8)))
        self.assertEqual(out["S00"]["neighbours_400m"], 1)
        self.assertEqual(out["S01"]["neighbours_400m"], 1)
        self.assertAlmostEqual(out["S00"]["nearest_m"], 399.0, delta=0.01)

    def test_401m_is_not_a_neighbour(self):
        lat2 = self._north(401)
        out = backend_app.stop_access_metrics(self._stops((1.3, 103.8), (lat2, 103.8)))
        self.assertEqual(out["S00"]["neighbours_400m"], 0)
        self.assertEqual(out["S01"]["neighbours_400m"], 0)
        self.assertAlmostEqual(out["S00"]["nearest_m"], 401.0, delta=0.01)

    def test_identical_coordinates_are_zero_metres_apart(self):
        out = backend_app.stop_access_metrics(self._stops((1.3, 103.8), (1.3, 103.8)))
        self.assertEqual(out["S00"]["nearest_m"], 0.0)
        self.assertEqual(out["S00"]["neighbours_400m"], 1)

    def test_nearest_beyond_400m_is_returned_not_null(self):
        lat2 = self._north(1000)
        out = backend_app.stop_access_metrics(self._stops((1.3, 103.8), (lat2, 103.8)))
        self.assertEqual(out["S00"]["neighbours_400m"], 0)
        self.assertAlmostEqual(out["S00"]["nearest_m"], 1000.0, delta=0.05)
        self.assertAlmostEqual(out["S01"]["nearest_m"], 1000.0, delta=0.05)

    def test_singleton_has_no_nearest_and_empty_returns_empty(self):
        out = backend_app.stop_access_metrics(self._stops((1.3, 103.8)))
        self.assertIsNone(out["S00"]["nearest_m"])
        self.assertEqual(out["S00"]["neighbours_400m"], 0)
        self.assertEqual(backend_app.stop_access_metrics({}), {})

    def test_grid_matches_brute_force_and_is_order_independent(self):
        rng = random.Random(7)
        stops = {f"R{i:03d}": {"lat": 1.15 + rng.random() * 0.45,
                              "lng": 103.6 + rng.random() * 0.45} for i in range(80)}
        points = [(sid, r["lat"], r["lng"]) for sid, r in stops.items()]
        first = backend_app.stop_access_metrics(stops)
        second = backend_app.stop_access_metrics(dict(reversed(list(stops.items()))))
        self.assertEqual(first, second)
        for sid, lat, lng in points:
            distances = [backend_app.haversine_m(lat, lng, o_lat, o_lng)
                         for oid, o_lat, o_lng in points if oid != sid]
            self.assertAlmostEqual(first[sid]["nearest_m"], min(distances), places=6)
            self.assertEqual(first[sid]["neighbours_400m"],
                             sum(1 for d in distances if d <= 400.0))

    def test_registry_metrics_cover_every_stop(self):
        metrics = backend_app.stop_access_metrics(backend_app.registry_stops())
        self.assertEqual(len(metrics), len(backend_app.registry_stops()))
        self.assertTrue(all(m["nearest_m"] is not None for m in metrics.values()))


class AccessProxyAggregateTests(unittest.TestCase):
    def test_proxy_meta_is_exact(self):
        out = backend_app.access()
        proxy = out["proxy"]
        self.assertEqual(proxy["name"], "400 m straight-line stop-access proxy")
        self.assertEqual(proxy["radius_m"], 400)
        self.assertEqual(proxy["method"], "haversine straight-line")
        self.assertEqual(proxy["does_not_mean"], [
            "walking distance", "network distance", "catchment population",
            "service frequency", "vehicle location"])
        self.assertTrue(proxy["zero_handling"])

    def test_area_aggregates_are_consistent_rounded_and_deterministic(self):
        backend_app._stop_access_cache = None
        first = backend_app.access()
        backend_app._stop_access_cache = None
        second = backend_app.access()
        self.assertEqual(first["areas"], second["areas"])
        metrics = backend_app.stop_access()
        mapping = backend_app.registry_stop_areas()
        expected_with = sum(1 for sid in mapping if metrics[sid]["neighbours_400m"] > 0)
        self.assertEqual(
            sum(a["stops_with_neighbour_400m"] for a in first["areas"]), expected_with)
        registry_total = len(backend_app.registry_stops())
        self.assertEqual(first["matched_stops"], len(mapping))
        self.assertEqual(first["unmatched_stops"], registry_total - len(mapping))
        for area in first["areas"]:
            self.assertLessEqual(area["stops_with_neighbour_400m"], area["stops"])
            if area["stops"] == 0:
                self.assertIsNone(area["share_with_neighbour_400m"])
                self.assertIsNone(area["median_nearest_stop_m"])
                continue
            self.assertEqual(area["share_with_neighbour_400m"],
                             round(area["stops_with_neighbour_400m"] / area["stops"], 3))
            self.assertGreaterEqual(area["share_with_neighbour_400m"], 0)
            self.assertLessEqual(area["share_with_neighbour_400m"], 1)
            self.assertEqual(area["median_nearest_stop_m"],
                             round(area["median_nearest_stop_m"], 1))
            self.assertGreater(area["median_nearest_stop_m"], 0)


if __name__ == "__main__":
    unittest.main()
