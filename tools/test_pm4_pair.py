import unittest

from pm4_pair import report


PREFIX = "say 40 dodge-offscreen: a830-pair v1 "


def capture():
    rows = [PREFIX + "ready", PREFIX + "begin 1"]
    for shape, size in enumerate((0, 2, 4, 0, 2, 4)):
        for i, elapsed in enumerate((2400000, 2160, 2400, 2880, 1920)):
            rows.append(PREFIX + f"case 1 {shape} {i} {size} {int(i in (2, 3))} 240 2400 216 {elapsed}")
    return [*rows, PREFIX + "end 1 0"]


class PairTests(unittest.TestCase):
    def test_separate_sizes_widths_and_warmup(self):
        shapes = report(capture())["shapes"]
        self.assertEqual([s["index_bytes"] for s in shapes], [0, 2, 4] * 2)
        self.assertEqual(shapes[-1]["size"], "1440x3168")
        self.assertEqual(shapes[0]["through_completion"], {
            "mesa_median_us": 100, "native_median_us": 95, "median_paired_delta_us": -5, "native_faster": 2})
        self.assertEqual(shapes[0]["through_commit"]["native_faster"], 4)

    def test_no_timing_from_fallback_mixed_or_incomplete_boot(self):
        lines = capture()
        for bad in (lines[:-1], lines[1:], lines[:8] + lines[9:], lines + lines,
                    lines + ["GPU recovery completed; submissions resumed"],
                    [*lines[:-1], PREFIX + "end 1 19"]):
            with self.assertRaises(ValueError):
                report(bad)
        for old, new in (("say 40", "say 41"), ("case 1", "case 2"), ("240 2400", "2500 2400"),
                         ("0 2 0 1", "0 2 0 0"), ("0 2 0 1", "0 2 4 1")):
            bad = capture()
            bad[4] = bad[4].replace(old, new)
            with self.assertRaises(ValueError):
                report(bad)
