import unittest

from endurance_capture import EnduranceCapture


def sample(n):
    return f"op13-battery: live sample {n} SOC=7600/10000 voltage=3900 temperature=2610/100C"


def snapshots(missing=()):
    start = 100_000_000
    stamps = [start - 3000]
    stamps.extend(start + i * 1_000_000 // 120 + 1000 for i in range(72000) if i not in missing)
    stamps.append(start + 600_003_000)
    batches = []
    for i in range(0, len(stamps), 16):
        chunk = stamps[i:i + 16]
        data = [1 + i // 16, i + 1, i + len(chunk), len(chunk), chunk[0]]
        data.extend(b - a for a, b in zip(chunk, chunk[1:]))
        batches.append("dodge: shown " + " ".join(map(str, data)))
    for i in range(50):
        begin = [] if i else ["dodge-test: begin 9"]
        yield [sample(i + 1), *begin, *batches[max(0, 90 * i - 20):90 * (i + 1)]]
    yield [sample(51), *batches[4480:], f"dodge-test: down-us {start}",
           f"dodge-test: up-us {start + 600_000_000}", "dodge-test: touch-worst-us 83",
           "dodge-test: complete 9"]


class EnduranceTests(unittest.TestCase):
    def test_full_record_and_bad_second_straddling_two_minutes(self):
        for missing in ((), range(35994, 36006)):
            run = EnduranceCapture(9, [sample(0)])
            for i, lines in enumerate(snapshots(missing), 1):
                result = run.accept(lines, i * 12)
                if i < 51:
                    self.assertIsNone(result)
            self.assertEqual(result["pass"], not missing)
            self.assertEqual(result["all"]["worst_second_fps"], 120 - len(missing))
            self.assertGreater(result["all"]["low_1_fps"], 110)
            self.assertEqual(sum(m["intervals"] for m in result["minutes"]), 71999 - len(missing))
            self.assertEqual(sum(m["at_least_12ms"] for m in result["minutes"]), int(bool(missing)))

    def test_interrupted_attempt_cannot_resume(self):
        first, second, third = list(snapshots())[:3]
        copy = "dodge: direct 2 confirmed 2 reused 0 mapped 0 repeats 1 copy 0 failed, avg TX 8300 us"
        for invalid in (first, third, second + ["dodge-test: ready 1"], second + [copy],
                        second + ["dodge-test: failed 9"], second + [sample(3).replace("2610", "4000")]):
            run = EnduranceCapture(9, [sample(0)])
            run.accept([copy, *first], 12)
            with self.assertRaises(ValueError):
                run.accept(invalid, 24)
            with self.assertRaisesRegex(ValueError, "closed"):
                run.accept(second, 36)

    def test_wait_for_final_transfer_batch_after_release(self):
        run = EnduranceCapture(9, [sample(0)])
        last = "dodge: shown 2 3 4 2 600000001 9000"
        trailer = ["dodge-test: down-us 1000", "dodge-test: up-us 600001000",
                   "dodge-test: touch-worst-us 10", "dodge-test: complete 9"]
        prefix = ["dodge-test: begin 9", "dodge: shown 1 1 2 2 100 9000"]
        self.assertIsNone(run.accept([sample(1), *prefix, *trailer], 600))
        result = run.accept([sample(2), *prefix, *trailer, last], 608)
        self.assertFalse(result["pass"])
        self.assertEqual(result["all"]["frames"], 2)
