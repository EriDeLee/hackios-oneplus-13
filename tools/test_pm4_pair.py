import unittest
from unittest.mock import Mock

from pm4_pair import report
from ramboot import request_offscreen_pair


PREFIX = "say 40 dodge-offscreen: a830-pair v1 "


def capture():
    rows = [PREFIX + "ready", PREFIX + "begin 1"]
    for shape, size in enumerate((0, 2, 4, 0, 2, 4)):
        for i, elapsed in enumerate((2400000, 2160, 2400, 2880, 1920)):
            rows.append(PREFIX + f"case 1 {shape} {i} {size} {int(i in (2, 3))} 240 2400 216 {elapsed}")
    return [*rows, PREFIX + "end 1 0"]


class PairTests(unittest.TestCase):
    def test_fixed_request_is_separate_from_staging_and_never_retried(self):
        ready = "\n".join([PREFIX + "ready", "dodge: AA569 120 Hz confirmed",
                           "dodge: LTPO demand transfers verified",
                           "s3910: t=40.000s reports=0 bad=0 others=0 active=0 irq=1",
                           "op13-battery: live sample 11 SOC=8200/10000 voltage=4151000 uV "
                           "current=408000 uA temperature=2240/100C external=1 status=2"])
        def peer(log, reply):
            loader = Mock()
            loader.getvar.side_effect = {"product": "xnuloader", "version-bootloader": "dodge-ram-24",
                                         "result": "running 1"}.__getitem__
            loader.read_staged.return_value = log.encode()
            loader.command.side_effect = ["", reply]
            return loader
        for bad in (ready + "\n" + PREFIX + "begin 1", ready.replace("reports=0", "reports=1"),
                    ready.replace("8200", "4100"), ready.replace("2240", "4000"), ready.replace("external=1", "external=0"),
                    ready.replace("ready", "end 1 0"), ready + "\nGPU recovery completed"):
            loader = peer(bad, "1")
            with self.assertRaises(RuntimeError):
                request_offscreen_pair(loader)
            loader.command.assert_called_once_with("oem log")
        for reply in ("1", "2", OSError("link lost")):
            loader = peer(ready, reply)
            if reply == "1":
                request_offscreen_pair(loader)
            else:
                with self.assertRaises((RuntimeError, OSError)):
                    request_offscreen_pair(loader)
            self.assertEqual([c.args[0] for c in loader.command.call_args_list], ["oem log", "oem sh dodge-test a830-pair"])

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
