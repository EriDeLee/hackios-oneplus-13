import unittest

from gesture_timing import capture, summary


class TimingTests(unittest.TestCase):
    def sample(self):
        lines = ["say 40 dodge-gestures: dodge-test: begin 7"]
        for n in range(6):
            start = 1000000 * (n + 1)
            if n == 0:
                lines.append(f"dodge: shown 1 1 4 4 {start - 100} 10100 8333 100000")
            elif n != 2:
                lines.append(f"dodge: shown {n + (n < 2)} 15 16 2 {start + 30000} 16667")
            lines.extend([f"dodge-test: down-us {start}", f"dodge-test: up-us {start + 400000}"])
        return lines + ["dodge-test: complete 7", "dodge: shown 6 19 19 1 6450000"]

    def test_slow_and_empty_swipes_count(self):
        touches = capture(self.sample(), 7, "desk-six")
        result = summary(touches)
        self.assertEqual(touches[0].gaps(), [8333, 100000])
        self.assertEqual(result["empty"], 1)
        self.assertEqual(result["contact_fps"], 4.58)
        self.assertEqual(result["over90"], 1)
        self.assertEqual(result["p95_ms"], 100.0)

    def test_reject_truncated_or_replayed_data(self):
        lines = self.sample()
        for invalid in (lines[:-1], lines + lines, lines[:4] + lines[5:], lines[1:]):
            with self.assertRaises(ValueError):
                capture(invalid, 7, "desk-six")

    def test_input_delay_is_separate_from_frame_time(self):
        lines = self.sample()
        labels = [f"dodge-test: touch-worst-us {us}" for us in (13, 8050, 6100, 9070, 17, 42)]
        with self.assertRaises(ValueError):
            capture(lines[:1] + labels[:-1] + lines[1:], 7, "desk-six")
        result = summary(capture(lines[:1] + labels + lines[1:], 7, "desk-six"))
        self.assertEqual((result["worst_input_late_ms"], result["max_ms"]), (9.07, 100.0))
