import unittest

from alternating_trials import compare


def trials():
    return [dict(time=i, arm=i % 2, trial=i, config="matched", temperature_c=28, peak_c=32,
                 charge_percent=67-i, actions=[{"sequence": 4, "name": "action-switcher-ease",
                                              "move_max_us": value, "release_max_us": 40000-value}])
            for i, value in enumerate((33000, 25000, 24000, 26000))]


class Alternation(unittest.TestCase):
    limits = dict(max_start_delta_c=2, max_peak_delta_c=2, max_charge_delta=5)

    def test_phases_and_pairs_are_separate(self):
        rows = trials()
        metrics = compare(rows, **self.limits)["actions"][0]["metrics"]
        self.assertEqual(metrics["move_max_us"]["paired_b_minus_a"], [-8000, 2000])
        self.assertEqual(metrics["release_max_us"]["median_change"], 3000)
        rows[1]["actions"][0]["release_max_us"] = None
        metrics = compare(rows, **self.limits)["actions"][0]["metrics"]
        self.assertIsNone(metrics["release_max_us"]["median_change"])

    def test_reject_unpaired_or_unmatched_runs(self):
        with self.assertRaises(ValueError):
            compare(trials()[:2], **self.limits)
        for key, value in (("arm", 1), ("config", "profiled"), ("temperature_c", 31),
                           ("peak_c", 35), ("charge_percent", 51), ("time", 1), ("trial", 1)):
            rows = trials()
            rows[2][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                compare(rows, **self.limits)
        for replacement in ([], [{"name": "action-switcher-ease", "sequence": 4}],
                            [{"name": "action-resume", "sequence": 4, "release_max_us": 22500}]):
            rows = trials()
            rows[0]["actions"] = replacement
            with self.assertRaises(ValueError):
                compare(rows, **self.limits)
