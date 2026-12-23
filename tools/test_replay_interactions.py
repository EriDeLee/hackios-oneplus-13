from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gesture_timing import Touch, first_new_swap
from replay_interactions import INTERACTIONS, action_name, classify, fetch_totals, phases
from trial_evidence import Evidence, checked, check_power, gauges


class Replay(TestCase):
    def test_in_flight_completion_does_not_establish_post_input_submission(self):
        span = Touch(100, 400, (110, 250, 270))
        early = "dodge: stages 1 10 65 68 80 85 110 20"
        fresh = "dodge: stages 2 110 205 210 212 218 250 45"
        later = "dodge: stages 3 250 251 255 259 262 270 50"
        result = first_new_swap([early, fresh, later], span)
        self.assertTrue(result["first_in_flight"])
        self.assertEqual((result["first_new_submit_us"], result["first_new_completion_us"]), (105, 150))
        self.assertIsNone(first_new_swap([early, later], span)["first_new_completion_us"])
        self.assertIsNone(first_new_swap([fresh, later], span)["first_in_flight"])
        with self.assertRaises(ValueError):
            first_new_swap([early, fresh.replace("2 110", "2 111")], span)

    def test_slow_release_is_not_drag(self):
        r = phases(Touch(100, 300, (101, 110, 138, 220, 245)), (340, 491), 200)
        self.assertEqual((r["move_max_us"], r["hold_max_us"], r["release_max_us"]), (28, 25, 151))
        self.assertEqual(r["cross_max_us"], 95)
        self.assertEqual(r["release_gap_start_after_up_us"], 40)
        self.assertEqual((r["across_stop_us"], r["across_lift_us"]), (82, 95))

    def test_first_completion_may_follow_lift(self):
        row = phases(Touch(100, 170, ()), (258, 271), None)
        self.assertEqual(row["first_completion_us"], 158)
        self.assertEqual(row["first_after_up_us"], 88)
        self.assertIsNone(row["across_lift_us"])
        self.assertIsNone(row["move_low_1_fps"])
        with self.assertRaises(ValueError):
            phases(Touch(100, 170, (101, 124)), (169,), None)

    def test_workload_is_not_a_return_receipt(self):
        info = dict(ready=True, ltpo=True, hz120=True, closed=True, telemetry_samples=15, return_log=True)
        e = Evidence({"transfer_inputs": {"cmdline": "dodge_timing=1"}}, [], [], {1: "done"}, {}, info)
        self.assertEqual(classify(e), "no-measured-gestures")
        e.schedule = dict(enumerate(INTERACTIONS[:2], 1))
        self.assertEqual(classify(e), "partial")
        e.schedule = dict(enumerate(INTERACTIONS, 1))
        self.assertEqual(classify(e), "missing-frame")
        e.frames = {i: [{}] for i in range(len(INTERACTIONS))}
        self.assertEqual(classify(e), "timed-interactions")
        info["telemetry_samples"] = 0
        self.assertEqual(classify(e), "partial")

    def test_snapshot_integrity(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "log").write_bytes(b"altered")
            for name in ("log", "../log"):
                with self.assertRaises(ValueError):
                    checked(path, name, "0"*64)

    def test_duplicates_and_holes_are_not_extra_draws(self):
        rows = ["dodge: AIR access v1 4 100 200 64 0 30 1 6 4 3 0 0 0 9400 0 0 0",
                "dodge: AIR fetch v1 4 3 0 0 0 1 1 3 0"]
        counts = fetch_totals(rows * 2)
        self.assertEqual((counts["draws"], counts["missing_ranges"]), (3, [(1, 3)]))
        with self.assertRaises(ValueError):
            fetch_totals(rows + [rows[1].replace("4 3", "4 4")])

    def test_hot_or_missing_readings_cannot_be_hidden_by_a_later_good_sample(self):
        line = "op13-battery: live sample 1 SOC=8000/10000 voltage=4150000 uV current=0 uA temperature=3300/100C external=1"
        check_power(gauges([line, line]))
        with self.assertRaises(ValueError):
            check_power(gauges([]))
        with self.assertRaises(ValueError):
            check_power(gauges([line.replace("3300", "4000"), line.replace("sample 1", "sample 2")]))
        with self.assertRaises(ValueError):
            gauges([line, line.replace("3300", "3100")])

    def test_same_command_two_destinations(self):
        schedule = {8: "action-leave-today", 9: "action-library", 10: "action-library"}
        self.assertEqual(action_name(9, schedule[9], schedule), "desktop-page-2")
        self.assertEqual(action_name(10, schedule[10], schedule), "app-library")
        self.assertEqual(action_name(9, schedule[9], {9: schedule[9]}), "library-swipe-unknown")
        later = {n+1: name for n, name in schedule.items()}
        self.assertEqual(action_name(11, later[11], later), "app-library")
