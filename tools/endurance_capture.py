"""Finite host-side intake for a single glide-600. No device commands or retries."""
from bisect import bisect_left
import re

import gesture_timing as timing


BATTERY = re.compile(r"^op13-battery: live sample (\d+) SOC=(\d+)/10000 .*?temperature=(\d+)/100C")
DIRECT = re.compile(r"^dodge: direct \d+ confirmed \d+ reused \d+ mapped \d+ repeats (\d+) copy (\d+) failed")


def battery(lines):
    for line in reversed(lines):
        if match := BATTERY.search(line):
            number, soc, temp = map(int, match.groups())
            if not 4200 <= soc <= 10000 or not 0 < temp < 4000:
                raise ValueError("battery reserve or temperature")
            return number, soc, temp
    raise ValueError("missing battery telemetry")


def minutes(touch):
    """Disjoint counts; gaps crossing minute boundaries belong to their ending minute."""
    frames = touch.frames
    begin = 0
    result = []
    for minute in range(1, 11):
        end = len(frames) if minute == 10 else bisect_left(frames, touch.down + minute * 60_000_000)
        gaps = [frames[i] - frames[i - 1] for i in range(max(1, begin), end)]
        k = timing.tail_count(gaps, 100)
        result.append({"minute": minute, "frames": end - begin, "intervals": len(gaps),
                       "low_1_fps": round(k * 1e6 / sum(sorted(gaps)[-k:]), 2) if k else None,
                       "at_least_12ms": sum(v >= 12000 for v in gaps),
                       "max_us": max(gaps, default=None)})
        begin = end
    return result


class EnduranceCapture:
    """A lost overlap or a restarted helper invalidates this attempt for good."""

    def __init__(self, sequence, initial_lines):
        self.sequence = sequence
        self.last_battery, self.soc, self.temp = battery(initial_lines)
        self.peak = self.temp
        self.lines = []
        self.closed = False
        self.last_elapsed = -1

    def accept(self, snapshot, elapsed_s):
        if self.closed:
            raise ValueError("capture closed")
        self.closed = True
        if not self.last_elapsed < elapsed_s <= 615:
            raise ValueError("invalid or expired host clock")
        number, soc, temp = battery(snapshot)
        if number <= self.last_battery:
            raise ValueError("battery sample did not advance")
        self.last_battery, self.last_elapsed = number, elapsed_s
        self.peak = max(temp, self.peak)
        # The raw snapshots already live on the host. Keep only timing lines
        # and end markers here, not ten minutes of kernel and application text.
        keep = []
        for line in snapshot:
            if any(v in line for v in ("dodge: direct stopped", "dodge: GPU terminal", "dodge: test exit",
                                       "dodge-test: closed", "GPU recovery completed", "dodge: frame source changed")):
                raise ValueError("helper, display or GPU interrupted")
            if ("dodge: shown " in line or "dodge-test:" in line or "dodge: stages " in line or
                    line.startswith("dodge: direct ")):
                keep.append(line)
        self.lines = timing.join_snapshots([self.lines, keep])
        marks = [(i, m[1]) for i, line in enumerate(self.lines)
                 if (m := timing.GESTURE.search(line)) and int(m[2]) == self.sequence]
        events = [m for i, m in marks]
        if events not in (["begin"], ["begin", "complete"]):
            raise ValueError("lost, failed or repeated endurance sequence")
        for line in self.lines[marks[0][0] + 1:]:
            if "dodge-test: ready " in line:
                raise ValueError("helper restarted")
            if (m := DIRECT.match(line)) and any(map(int, m.groups())):
                raise ValueError("copy fallback or unconfirmed transfer")
        if events == ["begin"]:
            self.closed = False
            return None
        # The device reports the contact only on release. Require the last
        # partial transfer batch too; another read may be needed after 'complete'.
        release = next((int(m[2]) for line in reversed(self.lines)
                        if (m := timing.CONTACT.search(line)) and m[1] == "up"), None)
        last = next((m[1] for line in reversed(self.lines) if (m := timing.TRANSFER.search(line))), None)
        if release is not None and last and sum(map(int, last.split()[4:])) < release:
            self.closed = False
            return None
        touches = timing.capture(self.lines, self.sequence, "glide-600")
        return {"pass": timing.meets_110(touches), "all": timing.summary(touches),
                "minutes": minutes(touches[0]), "soc_percent": [self.soc / 100, soc / 100],
                "temperature_c": [self.temp / 100, temp / 100], "peak_c": self.peak / 100}
