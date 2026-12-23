import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from compositor_air import Costs
from compositor_candidates import extend, observed_interval
from pipeline_seed import pipeline_seeds
from test_compositor_air import packet


def bundle(*clients):
    return struct.pack("<8s4I", b"DODGEUI1", *map(len, clients)) + b"".join(clients)


class Candidates(unittest.TestCase):
    def test_duration_clips_calls_and_does_not_count_overlap_twice(self):
        calls = ((24*90, 24*130, b"first", 1), (24*120, 24*180, b"second", 2),
                 (24*170, 24*200, b"third", 3))
        costs = {i: Costs(1, 0, 1, 0, 0, (sample,)) for i, sample in enumerate(calls)}
        keys, stats = observed_interval(costs, 100, 170)
        self.assertEqual(set(keys), {b"first", b"second"})
        self.assertEqual(stats["observed_union_us"], 70)
        self.assertIsNone(observed_interval(costs, 300, 320)[1]["observed_union_us"])

    def test_only_needed_pipeline_survives_and_original_is_not_displaced(self):
        vertex = b"BC\xc0\xde" + bytes(range(16))
        new = b"BC\xc0\xde" + bytes(range(60))
        seed = packet(vertex, b"BC\xc0\xdeold")
        extra = packet(vertex, new)[16:]
        unrelated = packet(vertex, b"BC\xc0\xdeother")[16:]
        original = bundle(*([seed]*4))
        published = bundle(seed+unrelated+extra, seed+extra, seed, seed)
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory)/"training"
            rows = [
                "say 40 dodge-gestures: dodge-test: down-us 1000",
                "annibalemetal[backboardd 33]: dodge: compositor gap v1 7 0 20000 23000 24000 336000 338000 340000 344000",
                "annibalemetal[backboardd 33]: dodge: record v1 7 24000 336000 1300 2 48000" + " 0 0"*8,
                "annibalemetal[backboardd 33]: dodge: front time v1 7 1234 12 3 240000 2 216000 0",
                f"say 33 backboardd: dodge: front key v1 1234 12 26000 50000 1 {len(vertex)} "
                f"{1:064x} {hashlib.sha256(vertex).hexdigest()}",
                f"say 33 backboardd: dodge: front key v1 1234 12 52000 244000 2 {len(new)} "
                f"{2:064x} {hashlib.sha256(new).hexdigest()}",
            ]
            log.write_bytes(("\n".join(rows)+"\n").encode())
            targets = {int(2).to_bytes(32, "big"): (2, len(new), hashlib.sha256(new).digest())}
            out, index = extend(original, published, targets, [log])
            self.assertEqual(out, bundle(seed+extra, seed, seed, seed))
            self.assertEqual(len(index), 80+2*104)
            self.assertEqual(pipeline_seeds(out)["backboardd"][1], 2)
            for bad in (original, published[:-1], bundle(seed+extra+extra, seed, seed, seed),
                        bundle(seed+extra, packet(vertex, new), seed, seed)):
                with self.assertRaises(ValueError):
                    extend(original, bad, targets, [log])
            with self.assertRaisesRegex(ValueError, "native training"):
                extend(original, published, {bytes(32): next(iter(targets.values()))}, [log])
