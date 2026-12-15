import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from collector import ContractError, Pacer, extract_stop_json, load_stops, rows_for, shard_of  # noqa: E402

TS = "2026-12-14T08:50:00+00:00"


def sample_stop():
    return {
        "busStopCode": "54621",
        "busStopName": "Blk 223",
        "services": [
            {
                "serviceNo": "71",
                "originName": "Origin",
                "destinationName": "Destination",
                "arrivals": {
                    "next": "2026-12-14T09:00:00+08:00",
                    "nextType": "DD",
                    "nextLoad": "SEA",
                    "next2": "2026-12-14T09:10:00+08:00",
                    "next2Type": "SD",
                    "next2Load": "SDA",
                    "next3": None,
                    "next3Type": None,
                    "next3Load": None,
                },
            }
        ],
    }


class RowsForTests(unittest.TestCase):
    def test_seq_filter_keeps_only_first(self):
        rows = rows_for(sample_stop(), TS, (1,))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["seq"], 1)

    def test_all_seqs_skips_missing_eta(self):
        rows = rows_for(sample_stop(), TS, (1, 2, 3))
        self.assertEqual([r["seq"] for r in rows], [1, 2])

    def test_type_and_load_passthrough(self):
        rows = rows_for(sample_stop(), TS, (1, 2))
        self.assertEqual((rows[0]["vehicle_type"], rows[0]["load"]), ("DD", "SEA"))
        self.assertEqual((rows[1]["vehicle_type"], rows[1]["load"]), ("SD", "SDA"))

    def test_identity_fields(self):
        row = rows_for(sample_stop(), TS, (1,))[0]
        self.assertEqual(row["snapshot_ts"], TS)
        self.assertEqual((row["stop_id"], row["service_no"]), ("54621", "71"))
        self.assertEqual((row["origin"], row["destination"]), ("Origin", "Destination"))

    def test_no_services(self):
        stop = {"busStopCode": "00000", "busStopName": "Nowhere", "services": []}
        self.assertEqual(rows_for(stop, TS, (1,)), [])


class ShardTests(unittest.TestCase):
    def test_deterministic_and_bounded(self):
        for sid in ("54621", "01012", "99999"):
            self.assertEqual(shard_of(sid, 4), shard_of(sid, 4))
            self.assertIn(shard_of(sid, 4), range(4))

    def test_load_stops_shard_filter(self):
        args = SimpleNamespace(
            stop_id=[], stops_file="data/stops.sample.json",
            max_stops=None, shards=1, shard=0,
        )
        ids, _ = load_stops(args)
        self.assertTrue(ids)
        args.shards, args.shard = 4, shard_of(ids[0], 4)
        sharded, _ = load_stops(args)
        self.assertEqual(sharded, [ids[0]])


class PacerTests(unittest.TestCase):
    def test_spacing_between_turns(self):
        pacer = Pacer(50)  # 20ms interval
        start = time.monotonic()
        for _ in range(15):
            pacer.wait_turn()
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.20)
        self.assertLess(elapsed, 2.0)

    def test_cooldown_blocks_until_tripped_time(self):
        pacer = Pacer(0)
        pacer.trip_cooldown(0.3)
        start = time.monotonic()
        pacer.wait_turn()
        self.assertGreaterEqual(time.monotonic() - start, 0.25)


class ContractTests(unittest.TestCase):
    def payload(self, doc):
        return {"result": {"data": {"json": doc}}}

    def test_valid_payload_passes(self):
        self.assertEqual(extract_stop_json(self.payload(sample_stop()))["busStopCode"], "54621")

    def test_missing_envelope_raises(self):
        with self.assertRaises(ContractError):
            extract_stop_json({"result": {}})

    def test_services_not_a_list_raises(self):
        with self.assertRaises(ContractError):
            extract_stop_json(self.payload({"services": {"71": {}}}))

    def test_arrivals_not_an_object_raises(self):
        with self.assertRaises(ContractError):
            extract_stop_json(self.payload({"services": [{"arrivals": ["next"]}]}))


if __name__ == "__main__":
    unittest.main()
