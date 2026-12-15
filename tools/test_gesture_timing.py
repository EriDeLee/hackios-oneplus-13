import unittest

from gesture_timing import (
    Touch, capture, first_stages, interval_stages, join_snapshots, meets_110, panel_stages, slow_frames, summary,
    tail_stages,
)


class TimingTests(unittest.TestCase):
    def test_panel_repeats_keep_empty_contacts_and_exclude_in_flight_from_latency(self):
        touches = [Touch(t, t + 100000, (t + 10000, t + 30000)) for t in range(100000, 900000, 100000)]
        touches[4] = Touch(500000, 600000, ())
        lines = [
            "dodge: stages 1 99000 101000 102000 103000 104000 110000 105000",
            "dodge: stages 5 290000 299000 301000 302000 304000 310000 305000",
            "dodge: stages 7 390000 407000 407100 407200 408000 410000 406000",
            "dodge: stages 8 410000 423000 423100 423200 424000 430000 421000",
        ]
        first = {r["contact"]: r for r in first_stages(lines, touches)}
        report = panel_stages("notices-eight", touches, first, slow_frames(lines, touches, 12000))
        pull = report["repeat_pull"]
        self.assertEqual((pull["contacts"], pull["empty"], pull["first_missing"], pull["first_in_flight"]),
                         (3, 1, 1, 1))
        self.assertIsNone(pull["first_wait_median_ms"])
        self.assertEqual(pull["tail"]["captured"], 0)
        dismiss = report["repeat_dismiss"]
        self.assertEqual((dismiss["first_requested_during_touch"], dismiss["first_before_swap_median_ms"]), (1, 7))
        self.assertEqual(dismiss["tail"]["before_swap_mean_ms"], 13)
        with self.assertRaises(ValueError):
            panel_stages("control-48", touches, first, [])

    def test_low_uses_slowest_durations_not_percentiles_or_average_rates(self):
        times = tuple(range(0, 1_000_000, 10_000)) + (1_010_000, 1_110_000)
        result = summary([Touch(0, 1_110_000, times)])
        self.assertEqual(result["low_1_samples"], 2)
        self.assertEqual(result["low_1_fps"], 16.67)
        self.assertEqual(result["low_0_1_fps"], 10)
        self.assertEqual(result["max_ms"], 100)

    def test_worst_second_can_straddle_aligned_windows(self):
        times = (100_000, 300_000, 400_000, 1_350_000, 1_550_000, 1_650_000)
        result = summary([Touch(0, 2_000_000, times)])
        self.assertEqual(result["worst_second_fps"], 1)
        self.assertEqual(result["worst_second_start_us"], 300_000)
        self.assertEqual(result["max_edge_wait_ms"], 350)

    def test_short_contacts_never_bridge_idle_and_empty_ones_remain_visible(self):
        a = Touch(0, 600_000, (100_000, 110_000))
        b = Touch(5_000_000, 5_600_000, (5_200_000, 5_210_000))
        result = summary([a, b])
        self.assertEqual(result["low_1_fps"], 100)
        self.assertIsNone(result["worst_second_fps"])
        self.assertEqual(summary([Touch(1, 1_000_001, ())])["worst_second_fps"], 0)
        self.assertIsNone(summary([Touch(1, 1_000_001, ())])["low_1_fps"])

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

    def test_overlapping_swap_and_unrelated_frame(self):
        lines = self.sample()
        touches = capture(lines, 7, "desk-six")
        early = "dodge: stages 4 1018333 1014000 1015000 1100000 1101000 1118333 1118000"
        unrelated = "dodge: stages 6 1118333 1490000 1491100 1492000 1493000 1500000 1497000"
        row, = slow_frames([early, unrelated], touches)
        self.assertEqual((row["before_swap_us"], row["gpu_wait_us"], row["interval_us"]), (0, 85000, 100000))
        clipped = interval_stages(row)
        self.assertEqual((clipped["queue_us"], clipped["gpu_wait_us"]), (0, 81667))
        self.assertEqual(sum(clipped.values()), row["interval_us"])
        self.assertEqual(tail_stages(touches, [row], clip=True)["gpu_wait_mean_ms"], 81.67)
        for bad in ([early, early], [early.replace("1101000", "1099000")]):
            with self.assertRaises(ValueError):
                list(slow_frames(bad, touches))

    def test_console_prefix_but_never_reconstruct_a_damaged_batch(self):
        lines = self.sample()
        expected = capture(lines, 7, "desk-six")
        lines[4] = "a" + lines[4]  # R49 batch 566: "adodge: shown ..."
        self.assertEqual(capture(lines, 7, "desk-six"), expected)
        lines[4] = lines[4].replace(" 16667", " 16console667")
        with self.assertRaises(ValueError):
            capture(lines, 7, "desk-six")

    def test_rolling_log_requires_exact_overlap_before_accepting_a_long_run(self):
        lines = self.sample()
        early = lines[:8] + ["dodge-test: down-us 3"]
        late = ["boot prefix", *lines[4:]]
        joined = join_snapshots([early, late])
        self.assertEqual(capture(joined, 7, "desk-six"), capture(lines, 7, "desk-six"))
        for bad in (late[2:], [late[1], *late], [late[1].replace("16667", "16668"), *late[2:]]):
            with self.assertRaises(ValueError):
                join_snapshots([early, bad])

    def test_missing_slowest_stage_does_not_use_next_fastest(self):
        touches = [Touch(0, 170_000, (10_000, 40_000, 160_000))]
        lines = ["dodge: stages 2 10000 18000 19000 29000 30000 40000 39000"]
        result = tail_stages(touches, slow_frames(lines, touches))
        self.assertEqual((result["captured"], result["total"]), (0, 1))
        self.assertIsNone(result["gpu_wait_mean_ms"])
        lines.append("dodge: stages 3 40000 122000 123000 148000 150000 160000 159000")
        self.assertEqual(tail_stages(touches, slow_frames(lines, touches))["gpu_wait_mean_ms"], 25)

    def test_spliced_future_stage_requires_exact_copy_after_overlap(self):
        anchor = "dodge: shown 410 1 2 2 10000 8000"
        stage = "dodge: stages 3 18000 20000 21000 27000 28000 43000 41000"
        first = ["boot prefix" + stage, anchor]
        second = [anchor, stage, "dodge: shown 411 3 3 1 43000"]
        touches = [Touch(0, 50000, (10000, 18000, 43000))]
        joined = join_snapshots([first, second])
        self.assertEqual(joined, ["boot prefix", *second])
        self.assertEqual(list(slow_frames(joined, touches))[0]["interval_us"], 25000)
        for bad in ([anchor, stage.replace("21000", "22000")], [anchor, stage, stage]):
            with self.assertRaises(ValueError):
                list(slow_frames(join_snapshots([first, bad]), touches))
        self.assertEqual(join_snapshots([first, [anchor]]), first)

    def test_spliced_future_batch_does_not_inflate_or_hide_missing_frames(self):
        lines = self.sample()
        first = ["date prefix" + lines[4], *lines[:4]]
        joined = join_snapshots([first, lines[1:]])
        self.assertEqual(joined, ["date prefix", *lines])
        self.assertEqual(capture(joined, 7, "desk-six"), capture(lines, 7, "desk-six"))
        for late in (lines[1:4] + lines[5:],
                     lines[1:4] + [lines[4].replace("16667", "16668")] + lines[5:],
                     lines[1:5] + lines[4:]):
            with self.assertRaises(ValueError):
                capture(join_snapshots([first, late]), 7, "desk-six")

    def test_first_completion_cuts_off_idle_and_work_before_down(self):
        touches = [Touch(100_000, 120_000, (108_000,)), Touch(200_000, 250_000, ()),
                   Touch(400_000, 800_000, (686_210, 702_880))]
        lines = ["dodge: stages 2 10000 88000 89000 102000 103000 108000 107000",
                 "dodge: stages 9 346920 667650 667660 673510 673570 686210 681210"]
        early, cold = first_stages(lines, touches)
        self.assertTrue(early["in_flight"])
        self.assertEqual((early["before_swap_us"], early["queue_us"], early["gpu_wait_us"]), (0, 0, 2000))
        self.assertFalse(cold["in_flight"])
        self.assertEqual((cold["contact"], cold["before_swap_us"], cold["gpu_wait_us"]), (3, 267650, 5850))
        for row in (early, cold):
            self.assertEqual(sum(v for k, v in row.items() if k.endswith("_us") and k != "wait_us"), row["wait_us"])
        self.assertEqual(summary(touches)["max_first_completion_ms"], 286.21)
        self.assertFalse(list(slow_frames(lines, touches)))
        with self.assertRaises(ValueError):
            list(first_stages([lines[1].replace("346920", "410000")], touches))

    def test_ten_minute_rate_requires_both_unrounded_tail_and_continuity(self):
        frames = tuple(range(0, 600_000_001, 8333))
        self.assertTrue(meets_110([Touch(0, 600_000_000, frames)]))
        self.assertFalse(meets_110([Touch(0, 599_999_999, frames)]))
        # Missing the opening 120 ms hurts the first second but not the interval statistic.
        self.assertFalse(meets_110([Touch(0, 600_000_000, frames[15:])]))
        # A slowest interval of 9091 us rounds to 110.00. A <110 rate still fails.
        stream = tuple(t for i in range(70_000) if (t := i * 8800 + (i // 90) * 291) <= 600_000_000)
        sample = [Touch(0, 600_000_000, stream)]
        result = summary(sample)
        self.assertEqual(result["low_1_fps"], 110.00)
        self.assertGreaterEqual(result["worst_second_fps"], 110)
        self.assertFalse(meets_110(sample))
