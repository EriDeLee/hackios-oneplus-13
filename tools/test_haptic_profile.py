import unittest

from gesture_timing import Touch
from haptic_profile import onsets, profile


def trial():
    return ["dodge: haptic input v1 1 2000000 2021248 5 5 0 0",
            "dodge: haptic timing v1 1 2013166 2050126",
            "dodge: haptic burst v1 3 1 3 49 36960 1 1 0",
            "dodge: haptic stop v2 1 1 3 0 0 0 0 0x80 0x1 1",
            "dodge: haptic exit v1 3 1 1280 1 0",
            "dodge: haptic PCM ready 48000 Hz 7690 us 2400 mV cap 128"]


class HapticTests(unittest.TestCase):
    def test_phase_edges_use_independent_onsets(self):
        lines = trial()
        report = profile(lines + lines)
        self.assertEqual(report["inputs"][0]["first_to_drive_us"], 13166)
        self.assertEqual(report["drives"][0]["through_release_us"], 36960)
        self.assertIsNone(report["partial_waits"])
        self.assertEqual(report["hal_cumulative"], [])
        result = onsets(report, Touch(1800000, 2013166, ()), 2000000)
        self.assertEqual(result["hold"], {"input_groups": [1], "drive_events": []})
        self.assertEqual(result["release"], {"input_groups": [], "drive_events": [1]})
        lines[0] = lines[0].replace("5 5 0 0", "5 4 0 1")
        self.assertIsNone(profile(lines)["inputs"][0]["first_to_drive_us"])

    def test_missing_or_failed_delivery_is_not_a_clean_zero(self):
        lines = trial()
        for i in range(len(lines)):
            with self.assertRaises(ValueError):
                profile(lines[:i] + lines[i+1:])
        for i, before, after in ((0, "5 5", "5 3"), (1, "2050126", "2050127"), (2, "49", "129"),
                                 (3, "0x1 1", "0x81 1"), (4, "1280 1 0", "1280 0 2")):
            with self.assertRaises(ValueError):
                profile(lines[:i] + [lines[i].replace(before, after)] + lines[i+1:])
        with self.assertRaises(ValueError):
            profile(lines + [lines[1].replace("2013166", "2013167")])

    def test_audio_counters_never_stand_in_for_actuator_feedback(self):
        first = "dodge: actuator path v1 10000 1 2 3 4 5 6"
        last = "dodge: actuator path v1 20000 2 3 4 5 6 7"
        lines = [trial()[-1], "dodge: haptic exit v1 3 0 0 1 0", last, first, first]
        report = profile(lines + ["dodge: haptic wait v1 8 1"])
        self.assertEqual(report["partial_waits"], {"blocks": 8, "timeouts": 1})
        self.assertEqual(report["hal_cumulative"][-1]["above_threshold"], 7)
        self.assertFalse(report["drives"])
        with self.assertRaisesRegex(ValueError, "restarted"):
            profile(lines + ["dodge: actuator path v1 30000 2 3 4 0 6 9"])
        with self.assertRaisesRegex(ValueError, "wait"):
            profile(lines + ["dodge: haptic wait v1 2 3"])

    def test_voiced_log_cap_is_not_silence(self):
        lines = [trial()[-1], "dodge: haptic exit v1 3 0 0 1 0"]
        lines += [f"dodge: haptic input v1 {i} {i*40000} {i*40000} 1 0 1 0" for i in range(1, 33)]
        result = onsets(profile(lines), Touch(1280000, 1290000, ()))
        self.assertEqual(result["moving"]["input_groups"], [32])
        self.assertIsNone(result["release"]["input_groups"])
