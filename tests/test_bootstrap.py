import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from bootstrap_stops import parse_busrouter, parse_gtfs_text  # noqa: E402


class BusRouterTests(unittest.TestCase):
    def test_mapping(self):
        data = [
            {"BusStopCode": "54621", "Description": "Blk 223", "RoadName": "Ave 10",
             "Latitude": 1.3659, "Longitude": 103.8377},
            {"BusStopCode": "01012", "Description": "", "Latitude": 1.2968, "Longitude": 103.8525},
            {"Description": "no code", "Latitude": 1.0, "Longitude": 2.0},
        ]
        stops = parse_busrouter(data)
        self.assertEqual(len(stops), 2)
        self.assertEqual(stops[0], {"stopId": "54621", "name": "Blk 223", "lat": 1.3659, "lng": 103.8377})
        self.assertIsNone(stops[1]["name"])


class GtfsTests(unittest.TestCase):
    def test_mapping_prefers_stop_code(self):
        text = (
            "stop_id,stop_code,stop_name,stop_lat,stop_lon\n"
            "90001,54621,Blk 223,1.3659,103.8377\n"
            "90002,,No Code Stop,1.3000,103.8000\n"
            "90003,01012,,,\n"
        )
        stops = parse_gtfs_text(text)
        self.assertEqual([s["stopId"] for s in stops], ["54621", "90002", "01012"])
        self.assertEqual(stops[0]["name"], "Blk 223")
        self.assertAlmostEqual(stops[0]["lat"], 1.3659)
        self.assertIsNone(stops[2]["name"])
        self.assertIsNone(stops[2]["lat"])


if __name__ == "__main__":
    unittest.main()
