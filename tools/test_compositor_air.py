import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from pipeline_seed import pipeline_count
from compositor_air import build_index, observations
from motion_profile import compositor_gaps


def packet(vertex, fragment):
    fields = [vertex, b"v", fragment, b"f", bytes(1052), bytes(4)]
    digest = hashlib.sha256(b"".join(struct.pack("<Q", len(x)) + x for x in fields)).digest()
    body = b"v" + vertex + b"f" + fragment + fields[4]
    record = struct.pack("<II32s5I", 0x48455243, 64 + len(body), digest,
                         len(vertex), 1, len(fragment), 1, 0) + body
    h = 2166136261
    for byte in record:
        h = (h ^ byte) * 16777619 & 0xffffffff
    return struct.pack("<8sII", b"ANNHARV1", 1052, 0) + record + struct.pack("<I", h)


class CompositorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "profile"
        self.vertex = b"BC\xc0\xde" + bytes(range(16))
        self.fragment = b"\xde\xc0\x17\x0b" + bytes(range(100))
        self.seed = packet(self.vertex, self.fragment)
        self.assertEqual(pipeline_count(self.seed), 1)
        prefix = "annibalemetal[backboardd 33]: dodge: "
        self.gap = prefix + "compositor gap v1 7 0 20000 23000 24000 336000 338000 340000 344000"
        self.record = prefix + "record v1 7 24000 336000 1300 2 48000" + " 0 0" * 8
        self.cost = prefix + "front time v1 7 1234 12 3 240000 2 216000 0"
        self.down = "say 40 dodge-gestures: dodge-test: down-us 1000"
        self.keys = [f"say 33 backboardd: dodge: front key v1 1234 12 {a} {b} {i} {len(data)} "
                     f"{3-i:064x} {hashlib.sha256(data).hexdigest()}"
                     for i, a, b, data in [(1, 26000, 50000, self.vertex), (2, 52000, 244000, self.fragment)]]
        self.lines = [self.down, self.gap, self.record, self.cost, *self.keys]

    def index(self, lines, seed=None):
        self.log.write_bytes(("\n".join(lines) + "\n").encode())
        return build_index(seed or self.seed, [self.log, self.log])

    def test_pairing_respects_boot_thread_and_command_window(self):
        rows = []
        compositor_gaps(self.lines + self.lines, rows)
        row, = rows
        self.assertEqual(row["unclassified_us"], 1000)
        self.assertEqual(row["functions"]["native_us"], 10000)
        self.assertEqual(row["functions"]["captured_us"], 9000)
        self.assertNotIn(self.keys[0].split()[-1], str(row))
        self.assertFalse(observations([self.cost, self.gap]))
        for old, new in (("52000", "46000"), (" 12 52000", " 12 25000"),
                         ("1234 12", "4321 12"), ("say 33", "say 34")):
            with self.assertRaises(ValueError):
                self.index(self.lines[:-1] + [self.keys[1].replace(old, new)])
        for bad in (self.cost.replace("1234 12", "1234 0"),
                    self.cost.replace("240000", "280000"), self.cost.replace("216000", "215999"),
                    self.cost.replace("3 240000", "1 240000"), self.cost[:-1] + "1"):
            with self.assertRaises(ValueError):
                self.index([self.down, self.gap, self.record, bad, *self.keys])

    def test_no_names_or_modules_in_index_and_exact_stage_matching(self):
        raw = self.index(self.lines)
        self.assertEqual(raw, self.index(list(reversed(self.lines))))
        magic, size, count, seed, digest = struct.unpack_from("<8sII32s32s", raw)
        self.assertEqual((magic, size, count), (b"DGFRONT1", len(self.seed), 2))
        self.assertEqual(seed, hashlib.sha256(self.seed).digest())
        self.assertEqual(digest, hashlib.sha256(raw[80:]).digest())
        self.assertNotIn(self.fragment, raw)
        for i, (stage, data) in enumerate([(2, self.fragment), (1, self.vertex)]):
            row = struct.unpack_from("<32s32s32sII", raw, 80 + i * 104)
            self.assertEqual(row, ((i + 1).to_bytes(32, "big"), self.seed[24:56],
                                   hashlib.sha256(data).digest(), stage, len(data)))
        swapped = packet(self.fragment, self.vertex)
        with self.assertRaisesRegex(ValueError, "no complete"):
            self.index(self.lines, swapped)
        with self.assertRaisesRegex(ValueError, "key mismatch"):
            self.index(self.lines, self.seed[:24] + bytes(32) + self.seed[56:])
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.index(self.lines[:-1] + [self.keys[1].replace(f"{1:064x}", f"{2:064x}")])

    def test_reject_orphaned_and_pre_gesture_samples(self):
        for i in range(4):
            with self.assertRaises(ValueError):
                self.index(self.lines[:i] + self.lines[i + 1:])
        with self.assertRaises(ValueError):
            self.index([self.down.replace("1000", "12000"), *self.lines[1:]])
        raw = self.index([self.down.replace("1000", "2000"), *self.lines[1:]])
        self.assertEqual(len(raw), 184)
        self.assertEqual(raw[80:112], (1).to_bytes(32, "big"))

    def test_pair_native_boots_without_joining_their_recording_clocks(self):
        complete = self.index(self.lines)
        second = self.log.with_name("second")
        second.write_text(("\n".join(self.lines) + "\n").replace("1234 ", "5678 "), encoding="ascii")
        primary = self.index(self.lines[:-1])
        self.assertEqual(len(primary), 184)
        self.assertEqual(build_index(self.seed, [self.log], paired_logs=[second]), complete)
        self.assertEqual(build_index(self.seed, [second], paired_logs=[self.log]), complete)
        with self.assertRaisesRegex(ValueError, "separate"):
            build_index(self.seed, [self.log], paired_logs=[self.log])
        other = second.read_text("ascii")
        for bad in (other + "annibalemetal[backboardd 33]: dodge: compositor AIR hits 1\n",
                    other.replace(hashlib.sha256(self.vertex).hexdigest(), "0" * 64),
                    other.replace("front time v1 7", "front time v1 17")):
            second.write_text(bad, encoding="ascii")
            with self.assertRaises(ValueError):
                build_index(self.seed, [self.log], paired_logs=[second])
        self.assertEqual(self.index(self.lines[:-1]), primary)

    def test_pair_rejects_conflicting_unresolved_key_and_combined_overflow(self):
        second = self.log.with_name("other-boot")
        self.index(self.lines)
        other = ("\n".join(self.lines) + "\n").replace("1234 ", "5678 ")
        # A shared vertex still resolves. An unknown fragment for the same
        # specialization must not disappear silently during module selection.
        old = hashlib.sha256(self.fragment).hexdigest()
        second.write_text(other.replace(old, "0" * 64), encoding="ascii")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            build_index(self.seed, [self.log], paired_logs=[second])

        fragment = b"BC\xc0\xde" + bytes(600 << 10)
        seed = packet(self.vertex, fragment)
        original = f"2 {len(self.fragment)} {1:064x} {old}"
        def render(key):
            return f"2 {len(fragment)} {key:064x} {hashlib.sha256(fragment).hexdigest()}"
        first = [line.replace(original, render(1)) for line in self.lines]
        self.assertEqual(len(self.index(first, seed)), 80 + 2 * 104)
        second.write_text(other.replace(original, render(3)), encoding="ascii")
        self.assertEqual(len(build_index(seed, [second])), 80 + 2 * 104)
        with self.assertRaisesRegex(ValueError, "budget"):
            build_index(seed, [self.log], paired_logs=[second])
