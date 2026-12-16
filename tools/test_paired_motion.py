import copy
import unittest

from gesture_timing import Touch
from motion_profile import motion, preparation_phases
from paired_motion import compare, paired
from test_frame_profile import job
from test_motion_profile import tap


class PairedTests(unittest.TestCase):
    def test_page_wait_follows_prepare_not_queue_time_and_keeps_missing_evidence(self):
        # The buffer first appears in a submission after lift but finished
        # wiring exactly at lift. Only the first run has its VM wait sample.
        lines = tap() + ["tl: R clock ao 90000 mach 91000", "dodge: ao 996000 997000 997001",
                         *job(1, "backboardd", 970000, 980000, 982000),
                         *job(2, "backboardd", 1100000, 1102000, 1104000),
                         *job(3, "Other", 2010000, 2012000, 2014000),
                         "dodge: scratch 2 1 0 37748736 1040000 1072000",
                         "dodge: map v2 2 1040000 1070100 1070200 1070400 1071900 1072000 120",
                         "dodge: wire v1 2 1040000 1040020 1040100 1040200 1070000"]
        paging = "dodge: paging v1 2 1040200 1070000 1900 47 28000 1400 128 128 1500 2000"
        before = motion(lines + [paging], 10, "action-settings")
        after = motion(lines, 10, "action-settings")
        phases = compare(before, after)["groups"]["single"]["preparation_phases"]
        self.assertEqual(list(phases), ["touch"])
        self.assertEqual(phases["touch"]["prepare_us"]["before"], 29800)
        self.assertEqual(phases["touch"]["page_wait_us"]["missing_after"], 1)
        self.assertIsNone(phases["touch"]["page_wait_us"]["median_change"])
        zero = motion(lines + [paging.replace("47 28000", "0 0")], 10, "action-settings")
        delta = compare(before, zero)["groups"]["single"]["preparation_phases"]["touch"]
        self.assertEqual(delta["page_wait_us"]["median_change"], -28000)

    def test_no_prorating_at_switcher_hold_or_release(self):
        samples = [
            {"begin_us": a, "end_us": b, "prepare_us": b - a,
             "paging": {"page_wait_us": b - a - 1, "page_wait_calls": 1, "free_before": 1, "wake_pages": 2}}
            for a, b in ((100, 120), (115, 140), (120, 155), (160, 180), (170, 190))]
        result = preparation_phases(samples, Touch(100, 170, ()), 120)
        self.assertEqual({k: p["page_wait_us"] for k, p in result.items()},
                         {"touch": 19, "hold": 34, "crossing": 43, "post": 19})
        samples[1]["paging"] = None
        partial = preparation_phases(samples, Touch(100, 170, ()), 120)["crossing"]
        self.assertEqual((partial["samples"], partial["paging_samples"]), (2, 1))
        self.assertIsNone(partial["below_wake_before"])
        self.assertIsNone(partial["page_wait_us"])

    def test_missing_pairs_and_median_of_differences(self):
        stats = paired([(None, 300), (2, 450), (300, 400), (200, 100), (850, None)], lambda n: n)
        self.assertEqual(stats, {"pairs": 3, "missing_before": 1, "missing_after": 1,
                                 "before": 200, "after": 400, "median_change": 100})

    def test_tap_preserves_unobserved_edges(self):
        a = motion(tap(), 10, "action-settings")
        b = motion([s for s in tap() if "dodge: stages " not in s], 10, "action-settings")
        s = compare(a, b)["groups"]["single"]
        self.assertEqual(s["before_first_transfer"], {"recorded": 1, "in_flight": 1})
        self.assertEqual(s["after_first_transfer"], {"recorded": 0, "in_flight": 0})
        self.assertEqual(s["post"]["edge_gap_us"]["before"], 60000)
        self.assertEqual(s["post"]["longest_us"]["before"], 134000)
        # Transfers at 1,005,000 and 1,070,000 us. The latter is exactly
        # at lift and belongs to the touch, not the subsequent animation.
        self.assertEqual(s["touch"]["second_us"]["before"], 70000)
        self.assertIsNone(s["touch"]["edge_gap_us"]["median_change"])
        for edit in ({"request": "action-resume"}, {"post_us": 350000}, {"observer_markers": ["Preferences"]}):
            with self.assertRaises(ValueError):
                compare(a, b | edit)
        b["actions"][0]["first_submission"] = {}
        with self.assertRaisesRegex(ValueError, "timeline"):
            compare(a, b)

    def test_empty_contacts_and_panel_directions_stay_visible(self):
        lines = ["dodge-test: begin 7"]
        for i in range(8):
            when = 1000000 + 900000 * i
            lines += [f"dodge-test: down-us {when}", f"dodge-test: up-us {when + 300000}",
                      f"dodge: shown {i+1} 1 3 3 {when-1} 10001 20000"]
        lines += ["dodge-test: complete 7", "dodge: shown 9 4 4 1 9000000"]
        a = motion(lines, 7, "notices-eight")
        altered = [s.replace("2799999 10001 20000", "2799999 340001 20000") for s in lines]
        b = motion(altered, 7, "notices-eight")
        g = compare(a, b)["groups"]
        self.assertEqual([g[k]["contacts"] for k in ("pull_first", "pull_repeat", "dismiss_first", "dismiss_repeat")],
                         [1, 3, 1, 3])
        self.assertEqual(g["pull_repeat"]["touch"]["longest_us"]["pairs"], 2)
        self.assertEqual(g["pull_repeat"]["touch"]["after_totals"]["empty"], 1)
        self.assertEqual(g["pull_repeat"]["post"]["after_totals"]["empty"], 2)
        self.assertEqual(g["dismiss_repeat"]["touch"]["after_totals"]["empty"], 0)
        order = compare(a, b)["pull_order"]
        self.assertEqual(order["second"]["across_lift"]["interval_us"]["missing_after"], 1)
        self.assertEqual(order["later"]["contacts"], 2)
        wrong = copy.deepcopy(b)
        wrong["actions"][2]["direction"] = "dismiss"
        with self.assertRaises(ValueError):
            compare(b, wrong)

    def test_separate_second_pull_even_if_it_ends_after_lift(self):
        def report(edge):
            lines = ["dodge-test: begin 7"]
            for i in range(8):
                down = 1000000 + 950000 * i
                gap = edge if i == 2 else 20000
                lines.extend([f"dodge-test: down-us {down}", f"dodge-test: up-us {down + 450000}",
                              f"dodge: shown {i+1} 1 5 5 {down-1} 5001 375000 {gap} 20000"])
            lines.extend(["dodge-test: complete 7", "dodge: shown 9 6 6 1 9000000"])
            return motion(lines, 7, "control-eight")
        order = compare(report(60000), report(100000))["pull_order"]
        pair = order["second"]["longest_from_320ms"]
        self.assertEqual(pair["interval_us"]["median_change"], 40000)
        self.assertEqual(pair["after_lift_us"]["after"], 30000)
        self.assertEqual(order["later"]["longest_from_320ms"]["interval_us"]["median_change"], 0)
        self.assertEqual(pair["record_before_swap_us"]["pairs"], 0)
