"""Measure completed direct transfers during the fixed 23G90 UI gestures."""
import argparse
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import pairwise
from math import ceil
from pathlib import Path
import re
import statistics

from display_windows import GESTURE


SCENES = {"desk-six": 6, "library-six": 6, "notices-eight": 8, "control-eight": 8}
CONTACT = re.compile(r"\bdodge-test: (down|up)-us (\d+)\s*$")
LATE = re.compile(r"\bdodge-test: touch-worst-us (\d+)\s*$")
TRANSFER = re.compile(r"\bdodge: shown ((?:\d+ )+\d+)\s*$")


@dataclass(frozen=True)
class Touch:
    down: int
    up: int
    frames: tuple[int, ...]
    input_late_us: int | None = None

    def gaps(self):
        return [b - a for a, b in pairwise(self.frames)]


def capture(lines, sequence, scene):
    """Parse one snapshot. Refuse missing batches, overlapping touches or stale sequence IDs."""
    events, stamps, batches, delays = [], [], [], []
    for line in lines:
        event = GESTURE.search(line)
        if event and int(event[2]) == sequence:
            events.append(event[1])
        if events == ["begin"]:
            if "dodge: direct stopped" in line or "dodge: GPU terminal" in line:
                raise ValueError("direct presentation stopped during measurement")
            if match := CONTACT.search(line):
                stamps.append((match[1], int(match[2])))
            if match := LATE.search(line):
                delays.append(int(match[1]))
        if match := TRANSFER.search(line):
            fields = [int(part) for part in match[1].split()]
            if len(fields) < 5:
                raise ValueError("truncated direct frame record")
            batch, first, last, count, t, *steps = fields
            if count != len(steps) + 1 or not 1 <= count <= 16 or not first or not last or min(steps, default=1) < 1:
                raise ValueError("invalid direct frame record")
            times = [t]
            for delta in steps:
                times.append(times[-1] + delta)
            batches.append((batch, times))
    if events != ["begin", "complete"] or [s for s, _ in stamps] != ["down", "up"] * SCENES[scene]:
        raise ValueError(f"incomplete {scene} sequence {sequence}")
    if delays and len(delays) != SCENES[scene]:
        raise ValueError("incomplete input latency measurements")
    if any(a[1] >= b[1] for a, b in pairwise(stamps)):
        raise ValueError("non-monotonic contact times")
    start, finish = stamps[0][1], stamps[-1][1]
    if not batches or batches[0][1][0] > start or batches[-1][1][-1] < finish:
        raise ValueError("capture must cover the first down and final release")
    for (i, a), (j, b) in pairwise(batches):
        if i >= j or a[-1] >= b[0]:
            raise ValueError("overlapping trace snapshots")
        if j != i + 1 and a[-1] < finish and b[0] > start:
            raise ValueError("missing direct frame batch")
    all_times = [t for _, times in batches for t in times]
    touches = []
    for (_, down), (_, up) in zip(stamps[::2], stamps[1::2]):
        frames = all_times[bisect_left(all_times, down):bisect_right(all_times, up)]
        touches.append(Touch(down, up, tuple(frames), delays[len(touches)] if delays else None))
    return touches


def summary(touches):
    intervals = sorted(g for touch in touches for g in touch.gaps())
    duration = sum(t.up - t.down for t in touches)
    frames = sum(len(t.frames) for t in touches)
    latency = [t.frames[0] - t.down for t in touches if t.frames]
    late = [t.input_late_us for t in touches if t.input_late_us is not None]
    # Idle time between gestures is excluded. The contact rate counts
    # the first/last partial intervals and even a touch with no frames.
    return {
        "touches": len(touches),
        "empty": len(touches) - len(latency),
        "frames": frames,
        "contact_us": duration,
        "contact_fps": round(frames * 1e6 / duration, 2),
        "interval_fps": round(len(intervals) * 1e6 / sum(intervals), 2) if intervals else None,
        "p95_ms": round(intervals[ceil(len(intervals) * .95) - 1] / 1000, 2) if intervals else None,
        "max_ms": round(max(intervals) / 1000, 2) if intervals else None,
        "over25": sum(g >= 25000 for g in intervals),
        "over50": sum(g >= 50000 for g in intervals),
        "over90": sum(g >= 90000 for g in intervals),
        "first_completion_ms": round(statistics.median(latency) / 1000, 2) if latency else None,
        "worst_input_late_ms": round(max(late) / 1000, 2) if late else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("scene", choices=SCENES)
    parser.add_argument("sequence", type=int)
    args = parser.parse_args()
    with args.log.open(encoding="utf-8", errors="replace") as source:
        sample = capture(source, args.sequence, args.scene)
    for name, subset in (("all", sample), ("out", sample[::2]), ("back", sample[1::2])):
        print(name, summary(subset))
