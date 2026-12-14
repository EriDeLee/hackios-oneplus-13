"""Match native specialization results only to the recorded shader stage and payload."""
import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from air_variants import variant_seeds
from build_images import pipeline_count


def pipeline(vertex, fragment, linked):
    shape = bytes(1052)
    graph = struct.pack("<3I", 4, 0, 1) + b"root"
    graph += struct.pack("<4I", 4, 2, 1, len(linked)) + b"node" + bytes(12) + linked
    body = b"v" + vertex + b"f" + fragment + shape + graph
    record = struct.pack("<II32s5I", 0x48455243, 64 + len(body), bytes(32),
                         len(vertex), 1, len(fragment), 1, 1) + body
    checksum = 2166136261
    for byte in record:
        checksum = ((checksum ^ byte) * 16777619) & 0xffffffff
    return struct.pack("<8sII", b"ANNHARV1", 1052, 0) + record + struct.pack("<I", checksum)


class VariantTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "profile.log"
        self.vertex = b"BC\xc0\xde" + bytes(12)
        self.fragment = b"\xde\xc0\x17\x0b" + bytes(12)
        self.linked = self.vertex + bytes(4)
        self.seed = pipeline(self.vertex, self.fragment, self.linked)
        self.assertEqual(pipeline_count(self.seed), 1)

    def event(self, key, data, stage, cost=3000):
        return (f"say 29 SpringBoard: dodge: AIR variant v2 1234 {cost} {stage} {len(data)} "
                f"{key:064x} {hashlib.sha256(data).hexdigest()}\n").encode()

    def test_complete_matches_and_rolling_duplicates(self):
        self.path.write_bytes(self.event(1, self.vertex, 1) + self.event(2, self.fragment, 2) +
                              self.event(3, self.linked, 5) + self.event(4, self.vertex, 2) +
                              self.event(5, self.fragment, 2)[:-3])
        files = variant_seeds(self.seed, [self.path, self.path])
        self.assertEqual(list(files.values()), [self.vertex, self.fragment, self.linked])

    def test_no_other_process_or_payload(self):
        self.path.write_bytes(self.event(1, self.vertex, 1).replace(b"SpringBoard", b"Other") +
                              self.event(2, self.vertex + b"extra", 1))
        with self.assertRaisesRegex(ValueError, "no native"):
            variant_seeds(self.seed, [self.path])

    def test_contradictory_native_results(self):
        self.path.write_bytes(self.event(1, self.vertex, 1) + self.event(1, self.fragment, 2))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            variant_seeds(self.seed, [self.path])

    def test_longest_wait_first_with_a_fixed_bound(self):
        self.path.write_bytes(b"".join(self.event(i, self.vertex, 1, i) for i in range(47)))
        files = variant_seeds(self.seed, [self.path])
        self.assertEqual([int(key, 16) for key in files], list(range(46, 10, -1)))

    def test_interaction_beats_startup_even_when_contact_is_logged_later(self):
        startup = b"".join(self.event(i, self.vertex, 1, 100 + i) for i in range(40))
        drag = self.event(40, self.fragment, 2, 25).replace(b" 1234 ", b" 2000 ")
        panel = self.event(41, self.linked, 5, 10).replace(b" 1234 ", b" 3500 ")
        self.path.write_bytes(startup + drag + panel)
        later = self.path.with_name("later.log")
        later.write_bytes(panel + b"say 40 dodge-gestures: dodge-test: down-us 2000\n"
                          b"say 40 dodge-gestures: dodge-test: down-us 3000\n")
        for logs in ([self.path, later], [later, self.path]):
            files = variant_seeds(self.seed, logs)
            self.assertEqual([int(key, 16) for key in files], [40, 41, *range(39, 5, -1)])
