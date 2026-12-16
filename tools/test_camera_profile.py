"""Capture order, sparse preview sampling and release checks, synthetic stamps only."""
import unittest

from camera_profile import profile


START = [
    "PHY5 inputs v1 1 1 1",
    "IFE domain v1 bank 6 slot 5 attr 0x1f300",
    "IFE translation v1 9 1 1802 1",
    "CSI baseline 0 0 0 0 0",
    "IFE layout v1 0x802b2240 0x5d0009b 2480 14415 0 0 WM0 0 header 0 status 0",
]
RESET = "sensor reset v1 1 3 0"
IDENTIFY = [
    "main camera GPIO115/116 id 0x9186 status 9 step 11 pending 0 verified 1",
    "camera standby verified 1 pending 0",
    "camera receiver verified 1 pending 0",
]
FINISH = [
    "WM drain v1 0x1 0 0 0 0 0 0 1", "IFE vacant v2 5 0x20300", "IFE detach v1 0 0 0 0 0x400 1",
    "CSID restore v1 1 0x32103 0x1 0 0 0x1 1", "PHY5 parked v1 0 0x1",
    "CPAS stop v1 1 0 0 1", "CPAS stop v1 0 0 0 1", "CSI shutdown v2 1 0 0 0 0 0 0",
]


def capture(mode):
    prefix = "dodge: "
    if mode == "frame":
        return [prefix + s.replace("1802", "901") for s in (
            *START, "IFE done v1 1 41000 0x2 0x400000 0xe11ff8 0x577 0 1492 0x2b09b0 0 0 0x12341234 1",
            *FINISH, "CSI fabric v1 12 1 0 0 0 0", "RAW10 pixels v1 1488 0 0 61 412 135 1",
            "IFE single v1 6 1 1 1 0 1", "PHY5 link v1 7 17 1 1 0 0 0 0 0 1", RESET,
            *IDENTIFY, "sensor burst v1 7 1 1 1 0 0 255 0 0 255 1 0 0")]
    n = 8 if mode == "video" else 54
    events = [] if n == 8 else [RESET, *IDENTIFY, "preview limits v2 1440 60000000 2000000",
                                "camera preview ready v1 1984 1488 2480 24"]
    events.extend(START)
    for i in [1, 2, 3, 4, 5, 6, 7, 8] + ([25, 49] if n == 54 else []):
        slot = (i - 1) & 1
        events.append(f"IFE video v1 {i} {slot} {0x400000 + slot * 0x8000:#x} {i*1000000} 1488 0 0 62 127 92 1")
    events.extend([*FINISH, RESET, f"IFE video end v1 {n} 17 9 6 1 1 0x2 0xe11ff8 0 0 1",
                   "video check v1 8 7000000 1 1 0" if n == 8 else "preview stopped v1 54 1 0 0"])
    result = [prefix + s for s in events]
    if n == 54:
        tag = "say 41 cameracaptured: dodge: media mode7 v3 "
        result.insert(6, tag + "profile 7 1984 1488")
        for seq, delivered in ((3, 1), (4, 2), (27, 24), (52, 48)):
            at = next(i for i, s in enumerate(result) if "WM drain" in s or
                      "IFE video v1" in s and int(s.split()[4]) > seq)
            result[at:at] = [tag + f"delivered {seq} 1920 1080",
                             tag + f"output {seq} {int.from_bytes(b'420v', 'big')} {delivered}"]
    return result


class CameraProfileTests(unittest.TestCase):
    def test_each_ownership_boundary_is_required(self):
        for mode in ("frame", "video", "preview"):
            lines = capture(mode)
            self.assertEqual(profile(lines, mode)["reset_reads"], 3)
            for i, line in enumerate(lines):
                if "dodge: media" in line:
                    continue
                with self.subTest(mode=mode, i=i), self.assertRaises(ValueError):
                    profile(lines[:i] + lines[i + 1:], mode)
            for old, new in (("0x20300", "0x300006e"), ("0x400 1", "0x402 1"),
                             ("slot 5", "slot 7"), ("1 3 0", "1 0 0"), ("inputs v1 1 1 1", "inputs v1 1 1 0")):
                with self.subTest(mode=mode, field=old), self.assertRaises(ValueError):
                    profile([l.replace(old, new) for l in lines], mode)
            with self.assertRaises(ValueError):
                profile(lines + lines, mode)

    def test_historical_frame_cannot_substitute_for_new_reset_and_supply_readback(self):
        lines = [l for l in capture("frame") if "inputs v1" not in l and "sensor reset" not in l]
        self.assertEqual(profile(lines, "frame", historical=True)["pixels"]["mean_minus_black"], 71)
        with self.assertRaises(ValueError):
            profile(lines, "frame")
        for invalid in ("0x12341233", "0x12340000"):
            with self.assertRaises(ValueError):
                profile([l.replace("0x12341234", invalid) for l in lines], "frame", historical=True)

    def test_eight_frames_need_distinct_slots_order_guards_and_the_same_elapsed_ticks(self):
        lines = capture("video")
        stats = profile(lines, "video")
        self.assertEqual(len(stats["raw_samples"]), 8)
        self.assertAlmostEqual(stats["sampled_span_us"], 7e6 / 24, places=3)
        for a, b in (("0x408000", "0x400000"), ("2 1 0x408000", "2 0 0x400000"),
                     ("3000000", "2000000"), ("1488 0 0", "1488 0 1"), ("1488 0 0", "1487 1 0"),
                     ("check v1 8 7000000", "check v1 8 7100000"), ("0xe11ff8", "0xe11ff9")):
            with self.subTest(field=a), self.assertRaises(ValueError):
                profile([l.replace(a, b) for l in lines], "video")

    def test_failure_before_first_frame_preserves_the_pending_resource(self):
        failed = ["dodge: CSI shutdown v2 0 0 0 0 0 0 0",
                  "dodge: IFE video end v1 0 0 0 0 1 0 0 0 0 0x200 0",
                  "dodge: video check v1 0 0 0 0 1"]
        with self.assertRaisesRegex(ValueError, "0 frames: link step 0, DMA step 0, writer step 0, pending 0x200"):
            profile(failed, "video")

    def test_sampled_delivery_is_not_the_sensor_count(self):
        lines = capture("preview")
        stats = profile(lines, "preview")
        self.assertEqual((stats["frames"], stats["preview"]["last_confirmed_count"]), (54, 48))
        self.assertEqual([s["frame"] for s in stats["raw_samples"]][-2:], [25, 49])
        self.assertEqual(stats["preview"]["reports"][0]["format"], "420v")
        for old, new in (("output 27", "output 28"), ("delivered 4", "delivered 3"),
                         ("52 ", "55 "), ("1920", "8193"), ("mode7 v3", "mode7 v2"),
                         ("54 1 0 0", "54 1 0 1"), ("cameracaptured", "SpringBoard")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                profile([l.replace(old, new) for l in lines], "preview")
        last = next(i for i, s in enumerate(lines) if "output 52 " in s)
        for bad in (lines[:last] + lines[last + 1:], [*lines[:last], lines[last].replace("41", "44", 1), *lines[last+1:]],
                    [*lines[:last-1], *lines[last+1:], *lines[last-1:last+1]],
                    [*lines[:7], *lines[last-1:last+1], *lines[7:last-1], *lines[last+1:]],
                    [*lines, "say 41 cameracaptured: dodge: media mode7 v3 isp-error 54 1 0"]):
            with self.assertRaises(ValueError):
                profile(bad, "preview")

    def test_frame_limit_closes_hardware_before_the_last_callback(self):
        lines = capture("preview")
        start = next(i for i, s in enumerate(lines) if "IFE video v1" in s)
        stop = next(i for i, s in enumerate(lines) if "WM drain" in s)
        result = lines[:start]
        tag = "say 41 cameracaptured: dodge: media mode7 v3 "
        for i in range(1, 1441):
            if i <= 8 or i % 24 == 1:
                slot = (i - 1) & 1
                result.append(f"dodge: IFE video v1 {i} {slot} {0x400000 + 0x8000 * slot:#x} "
                              f"{6000000000 + i * 1000000} 1488 0 0 66 742 210 1")
            if i == 1440:
                result.extend(s.replace("v1 54 ", "v1 1440 ") for s in lines[stop:])
            if i <= 2 or i % 24 == 0:
                result.extend([tag + f"delivered {i} 1280 720", tag + f"output {i} {int.from_bytes(b'x420', 'big')} {i}"])
        stats = profile(result, "preview")
        self.assertEqual(len(stats["raw_samples"]), 67)
        self.assertEqual(stats["preview"]["last_confirmed_count"], 1440)
        self.assertEqual(len(stats["preview"]["reports"]), 62)
