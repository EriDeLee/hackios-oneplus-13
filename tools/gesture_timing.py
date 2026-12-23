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


SCENES = {"desk-six": 6, "library-six": 6, "notices-eight": 8, "control-eight": 8,
          "desk-48": 48, "control-48": 48, "notices-48": 48,
          "glide": 1, "glide-inner": 1, "glide-600": 1}
# Diagnostic transitions are deliberately separate from the contact FPS CLI.
ACTIONS = {"action-settings": (1, 70), "action-home": (2, 240), "action-switcher": (3, 560),
           "action-card-left": (4, 360), "action-card-right": (5, 360), "action-resume": (6, 70),
           "action-list-down": (7, 380), "action-list-up": (8, 380), "action-library": (9, 350),
           "action-groups-down": (10, 400), "action-groups-up": (11, 400), "action-control": (12, 450),
           "action-notices": (13, 450), "action-dismiss": (14, 250),
           "action-icon-menu": (15, 750), "action-switcher-hold": (16, 990),
           "action-switcher-ease": (17, 990), "action-switcher-short": (18, 1130),
           "action-today": (19, 360), "action-leave-today": (20, 360), "action-groups-back": (21, 420),
           "action-camera": (22, 70)}
HOLDS_US = {3: (280000, 280000), 16: (340000, 650000), 17: (340000, 650000), 18: (480000, 650000)}
ACTION = re.compile(r"\bdodge-test: (action-id|drag-stop-us|observed-us) (\d+)\s*$")
CONTACT = re.compile(r"\bdodge-test: (down|up)-us (\d+)\s*$")
LATE = re.compile(r"\bdodge-test: touch-worst-us (\d+)\s*$")
# The loader appends a record atomically but may start it in the middle
# of another CPU's console line. Require the entire numeric suffix.
TRANSFER = re.compile(r"dodge: shown ((?:\d+ )+\d+)\s*$")
STAGES = re.compile(r"dodge: stages ((?:\d+ ){7}\d+)\s*$")


@dataclass(frozen=True)
class Touch:
    down: int
    up: int
    frames: tuple[int, ...]
    input_late_us: int | None = None

    def gaps(self):
        return [b - a for a, b in pairwise(self.frames)]


def join_snapshots(snapshots):
    """Join rolling logs only at an exact, complete transfer batch.

    The loader keeps a boot prefix followed by a moving tail. A matching
    batch number alone is not evidence of a common boot. Require the same
    IDs, absolute time and deltas, then let capture validate continuity.
    """
    merged = []
    prefix_records = None
    for lines in snapshots:
        if not merged:
            merged = list(lines)
            continue
        last = next(((i, match[1]) for i in range(len(merged) - 1, -1, -1)
                     if (match := TRANSFER.search(merged[i]))), None)
        if last is None:
            raise ValueError("no transfer batch at the end of the earlier snapshot")
        position, anchor = last
        lines = list(lines)
        overlap = [i for i, line in enumerate(lines)
                   if (match := TRANSFER.search(line)) and match[1] == anchor]
        if len(overlap) != 1:
            raise ValueError("ambiguous or missing snapshot overlap")
        # R72 and R74: a new stage or transfer batch was spliced onto
        # an unrelated line in the first snapshot's boot prefix. Its
        # timestamp is later than the last transfer in that snapshot.
        # Trim only if a later tail contains the exact same record.
        if prefix_records is None:
            last_us = sum(map(int, anchor.split()[4:]))
            prefix_records = {}
            for i, line in enumerate(merged[:position]):
                record = STAGES.search(line) or TRANSFER.search(line)
                if not record or not record.start():
                    continue
                fields = record[1].split()
                index = 6 if record.re is STAGES else 4
                if len(fields) > index and int(fields[index]) > last_us:
                    prefix_records.setdefault((record.re, record[1]), (i, record.start()))
        tail = lines[overlap[0] + 1:]
        if prefix_records:
            for line in tail:
                record = STAGES.search(line) or TRANSFER.search(line)
                if record and (record.re, record[1]) in prefix_records:
                    i, start = prefix_records.pop((record.re, record[1]))
                    merged[i] = merged[i][:start]
        # The trailer of a live read can end halfway through a contact
        # record. Use only its fully captured copy from the next snapshot.
        merged[position + 1:] = tail
    return merged


def capture(lines, sequence, scene):
    """Parse one snapshot. Refuse missing batches, overlapping touches or stale sequence IDs."""
    return capture_motion(lines, sequence, scene, 0)[0]


class MissingReleaseCoverage(ValueError):
    """The contact may be complete while its requested release tail is not."""


def capture_motion(lines, sequence, scene, post_us):
    """Return contact, separate post-release completions and any stationary hold."""
    if not 0 <= post_us <= 900000:
        raise ValueError("invalid post-release window")
    events, stamps, batches, delays = [], [], [], []
    marks = []
    for line in lines:
        event = GESTURE.search(line)
        if event and int(event[2]) == sequence:
            events.append(event[1])
        elif event and events == ["begin"]:
            raise ValueError("another gesture interrupted the measurement")
        if events == ["begin"]:
            if any(s in line for s in ("dodge: direct stopped", "dodge: GPU terminal", "GPU recovery completed")):
                raise ValueError("direct presentation stopped during measurement")
            if match := ACTION.search(line):
                marks.append((match[1], int(match[2])))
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
    count = 1 if scene in ACTIONS else SCENES[scene]
    if events != ["begin", "complete"] or [s for s, _ in stamps] != ["down", "up"] * count:
        raise ValueError(f"incomplete {scene} sequence {sequence}")
    if delays and len(delays) != count:
        raise ValueError("incomplete input latency measurements")
    if any(a[1] >= b[1] for a, b in pairwise(stamps)):
        raise ValueError("non-monotonic contact times")
    start, finish = stamps[0][1], stamps[-1][1]
    stop = None
    if scene in ACTIONS:
        code, duration_ms = ACTIONS[scene]
        expected = ["action-id", "drag-stop-us", "observed-us"] if code in HOLDS_US else ["action-id", "observed-us"]
        if ([key for key, _ in marks] != expected or marks[0][1] != code or
                marks[-1][1] < finish + 900000 or not delays or delays[0] > 120000 or
                not 0 <= finish - start - duration_ms * 1000 <= 120000):
            raise ValueError("wrong action or incomplete observation")
        if code in HOLDS_US:
            stop = marks[1][1]
            moving, held = HOLDS_US[code]
            if stop - start < moving or finish - stop < held:
                raise ValueError("invalid switcher hold")
    elif marks:
        raise ValueError("an action is not a scored gesture")
    if scene == "glide-600" and (not 600_000_000 <= finish - start <= 600_120_000
                                 or len(delays) != 1 or delays[0] > 120_000):
        raise ValueError("missing or invalid ten-minute contact timing")
    finish += post_us
    if post_us and any(a[1] + post_us >= b[1] for a, b in zip(stamps[1::2], stamps[2::2])):
        raise ValueError("release window would include another contact")
    if not batches or batches[0][1][0] > start or batches[-1][1][-1] < finish:
        if post_us:
            raise MissingReleaseCoverage("need a later confirmed transfer to cover the release window")
        raise ValueError("capture must cover the first down and final release")
    for (i, a), (j, b) in pairwise(batches):
        if i >= j or a[-1] >= b[0]:
            raise ValueError("overlapping trace snapshots")
        if j != i + 1 and a[-1] < finish and b[0] > start:
            raise ValueError("missing direct frame batch")
    all_times = [t for _, times in batches for t in times]
    touches, posts = [], []
    for (_, down), (_, up) in zip(stamps[::2], stamps[1::2]):
        frames = all_times[bisect_left(all_times, down):bisect_right(all_times, up)]
        touches.append(Touch(down, up, tuple(frames), delays[len(touches)] if delays else None))
        posts.append(tuple(all_times[bisect_right(all_times, up):bisect_right(all_times, up + post_us)]))
    return touches, posts, stop


def worst_second(touches):
    """Minimum completions in (start, start + 1 s] within a single contact.

    The count can only fall when a completion passes the left edge. Check
    those edges and the initial window, including periods with no frames.
    Never join independent swipes across their idle time.
    """
    worst = None
    for touch in touches:
        last = touch.up - 1_000_000
        if touch.down > last:
            continue
        times = touch.frames
        left = bisect_right(times, touch.down)
        count = bisect_right(times, touch.down + 1_000_000) - left
        candidate = (count, touch.down)
        for i in range(left, bisect_right(times, last)):
            count = bisect_right(times, times[i] + 1_000_000, lo=i + 1) - (i + 1)
            if count < candidate[0]:
                candidate = (count, times[i])
        if worst is None or candidate < worst:
            worst = candidate
    return worst


def tail_count(intervals, divisor):
    return (len(intervals) + divisor - 1) // divisor


def meets_110(touches):
    """Check one uninterrupted contact, without rounding a borderline rate up."""
    if len(touches) != 1 or touches[0].up - touches[0].down < 600_000_000:
        return False
    gaps = sorted(touches[0].gaps())
    n = tail_count(gaps, 100)
    return bool(n and 110 * sum(gaps[-n:]) <= n * 1_000_000 and worst_second(touches)[0] >= 110)


def summary(touches):
    if not touches:
        raise ValueError("no measured contacts")
    intervals = sorted(g for touch in touches for g in touch.gaps())
    duration = sum(t.up - t.down for t in touches)
    frames = sum(len(t.frames) for t in touches)
    latency = [t.frames[0] - t.down for t in touches if t.frames]
    late = [t.input_late_us for t in touches if t.input_late_us is not None]
    # Average the durations of the slowest ceil(N/100) intervals, then
    # invert. A percentile or averaging per-frame rates hides long stalls.
    n1, n01 = tail_count(intervals, 100), tail_count(intervals, 1000)
    worst = worst_second(touches)
    edges = [max(t.frames[0] - t.down, t.up - t.frames[-1]) if t.frames else t.up - t.down for t in touches]
    # Idle time between gestures is excluded. The contact rate counts
    # the first/last partial intervals and even a touch with no frames.
    return {
        "touches": len(touches),
        "empty": len(touches) - len(latency),
        "frames": frames,
        "contact_us": duration,
        "low_1_fps": round(n1 * 1e6 / sum(intervals[-n1:]), 2) if n1 else None,
        "low_1_samples": n1,
        "low_0_1_fps": round(n01 * 1e6 / sum(intervals[-n01:]), 2) if n01 else None,
        "low_0_1_samples": n01,
        "worst_second_fps": worst[0] if worst else None,
        "worst_second_start_us": worst[1] if worst else None,
        "max_edge_wait_ms": round(max(edges) / 1000, 2),
        "max_first_completion_ms": round(max(latency) / 1000, 2) if latency else None,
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


def _stage_records(lines, wanted):
    seen = set()
    for line in lines:
        match = STAGES.search(line)
        if not match:
            continue
        swap, prev, submitted, entered, ready, started, end, sample = map(int, match[1].split())
        if end not in wanted:
            continue
        if end in seen or not (0 < prev < end and 0 < submitted <= entered <= ready <= started <= end
                               and 0 < sample <= end):
            raise ValueError("duplicate or unordered display stages")
        seen.add(end)
        yield swap, prev, submitted, entered, ready, started, end, sample


def slow_frames(lines, touches, minimum_us=22000):
    """Timings for logged long frame pairs wholly inside a contact.

    The queue receives the next image while the previous scan may still
    be active. Report time *before* the new swap only when positive.
    The remaining stages are untrimmed, so they can overlap the prior scan.
    """
    pairs = {b: a for touch in touches for a, b in pairwise(touch.frames) if b - a >= minimum_us}
    for swap, prev, submitted, entered, ready, started, end, sample in _stage_records(lines, pairs):
        if pairs[end] != prev:
            raise ValueError("stage record differs from confirmed transfer pair")
        yield {
            "swap": swap, "end_us": end, "interval_us": end - prev,
            "before_swap_us": max(0, submitted - prev),
            "queue_us": entered - submitted, "gpu_wait_us": ready - entered,
            "launch_us": started - ready, "transfer_us": end - started, "input_age_us": end - sample,
        }


def first_stages(lines, touches):
    """Partition the wait to each recorded first completion, cutting off pre-contact work."""
    first = {t.frames[0]: (i, t.down) for i, t in enumerate(touches, 1) if t.frames}
    for swap, prev, submitted, entered, ready, started, end, _ in _stage_records(lines, first):
        contact, down = first[end]
        if prev >= down:
            raise ValueError("earlier transfer inside recorded first-completion wait")
        # A swap already in flight is not evidence of an input response.
        request, queue, gpu, launch = (max(down, t) for t in (submitted, entered, ready, started))
        yield {
            "contact": contact, "swap": swap, "wait_us": end - down, "in_flight": submitted < down,
            "before_swap_us": request - down, "queue_us": queue - request,
            "gpu_wait_us": gpu - queue, "launch_us": launch - gpu, "transfer_us": end - launch,
        }


def first_new_swap(lines, touch, *, lift=None):
    """First completion requested since down or lift. Missing intermediate stages break the proof."""
    result = {"first_in_flight": None, "first_new_submit_us": None, "first_new_completion_us": None}
    edge = touch.down if lift is None else lift
    if not touch.down <= edge <= touch.up:
        raise ValueError("edge outside observed span")
    # The frame exactly at lift is counted as a contact frame, never twice.
    frames = touch.frames if lift is None else touch.frames[bisect_right(touch.frames, lift):]
    if not frames:
        return result
    stages = {row[6]: row for row in _stage_records(lines, set(frames))}
    previous = None
    for end in frames:
        if end not in stages:
            break
        _, prev, submitted, *_ = stages[end]
        if previous is None:
            if prev > edge or (lift is None and prev == edge):
                raise ValueError("missing earlier completion after edge")
            if lift is not None and touch.frames[0] <= edge and prev != touch.frames[bisect_right(touch.frames, edge)-1]:
                raise ValueError("wrong last completion before lift")
            result["first_in_flight"] = submitted < edge
        elif prev != previous:
            raise ValueError("nonconsecutive transfer in first-swap chain")
        if submitted >= edge:
            result.update(first_new_submit_us=submitted-edge, first_new_completion_us=end-edge)
            break
        previous = end
    return result


PHASES = ("before_swap", "queue", "gpu_wait", "launch", "transfer")


def interval_stages(row):
    """Intersect stages with (previous transfer, this transfer], excluding overlapped work."""
    # Work backwards from this transfer. Work completed during the
    # previous transfer is already accounted for in that earlier frame.
    remaining = row["interval_us"]
    durations = {}
    for phase in reversed(PHASES):
        key = phase + "_us"
        durations[key] = min(row[key], remaining)
        remaining -= durations[key]
    if remaining:
        raise ValueError("unaccounted time in transfer interval")
    return durations


def tail_pairs(touches):
    """Select the slowest 1% before looking at diagnostic coverage."""
    pairs = sorted(((b - a, b) for t in touches for a, b in pairwise(t.frames)),
                   key=lambda item: (-item[0], item[1]))
    return pairs[:tail_count(pairs, 100)]


def tail_stages(touches, rows, *, clip=False):
    """Attribute only captured members of the slowest 1%, never substitute other frames."""
    tail = tail_pairs(touches)
    index = {(r["interval_us"], r["end_us"]): r for r in rows}
    captured = [index[key] for key in tail if key in index]
    result = {"captured": len(captured), "total": len(tail)}
    if clip:
        captured = [interval_stages(row) for row in captured]
    for phase in PHASES:
        times = [r[phase + "_us"] for r in captured]
        result[phase + "_mean_ms"] = round(statistics.mean(times) / 1000, 2) if times else None
    return result


def panel_stages(scene, touches, leading, rows):
    """Separate each direction's first trial from repeats, keeping the original contact IDs.

    A transfer already in flight can finish just after touch-down. It
    counts toward observed FPS but cannot date the panel's response.
    """
    if scene not in ("control-48", "notices-48", "control-eight", "notices-eight") or len(touches) != SCENES[scene]:
        raise ValueError("expected a complete alternating panel run")
    rows = tuple(rows)  # slow_frames also supplies a one-pass iterator.
    report = {}
    for start, name in ((0, "pull"), (1, "dismiss")):
        for first, indices in ((True, [start]), (False, range(start + 2, len(touches), 2))):
            group = [touches[i] for i in indices]
            recorded = [leading[i + 1] for i in indices if i + 1 in leading]
            fresh = [r for r in recorded if not r["in_flight"]]
            measured = summary(group)
            report[("first_" if first else "repeat_") + name] = {
                "contacts": len(group), "empty": measured["empty"],
                "contact_fps": measured["contact_fps"], "low_1_fps": measured["low_1_fps"],
                "first_missing": len(group) - measured["empty"] - len(recorded),
                "first_in_flight": len(recorded) - len(fresh),
                "first_requested_during_touch": len(fresh),
                "first_wait_median_ms": round(statistics.median(r["wait_us"] for r in fresh) / 1000, 3)
                if fresh else None,
                "first_before_swap_median_ms": round(statistics.median(r["before_swap_us"] for r in fresh) / 1000, 3)
                if fresh else None,
                "tail": tail_stages(group, rows, clip=True),
            }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("scene", choices=SCENES)
    parser.add_argument("sequence", type=int)
    parser.add_argument("--next", dest="more", action="append", type=Path, default=[],
                        help="next overlapping log from the same boot; repeat in time order")
    parser.add_argument("--stages", action="store_true", help="print recorded long-frame stage times (R45+)")
    args = parser.parse_args()
    lines = join_snapshots(path.read_text(encoding="utf-8", errors="replace").splitlines()
                           for path in [args.log, *args.more])
    sample = capture(lines, args.sequence, args.scene)
    if args.scene == "glide-600":
        print("10 min drag, 1% Low and every rolling second >= 110:", meets_110(sample))
    for name, subset in (("all", sample), ("out", sample[::2]), ("back", sample[1::2])):
        if name == "all" or (len(sample) > 1 and subset):
            print(name, summary(subset))
    if args.stages:
        leading = {r["contact"]: r for r in first_stages(lines, sample)}
        waits = [(t.frames[0] - t.down, i) for i, t in enumerate(sample, 1) if t.frames]
        print("first completion coverage", len(leading), "of", len(waits))
        if waits:
            wait, contact = max(waits)
            print("longest first completion", contact, wait, "us", leading.get(contact))
        rows = list(slow_frames(lines, sample, minimum_us=12000))
        print("stage coverage >=12 ms", len(rows), "of", sum(g >= 12000 for t in sample for g in t.gaps()))
        print("slowest 1% stages", tail_stages(sample, rows))
        print("slowest 1% inside interval", tail_stages(sample, rows, clip=True))
        if args.scene.startswith(("control-", "notices-")):
            for label, values in panel_stages(args.scene, sample, leading, rows).items():
                print(label, values)
        for row in rows:
            print(row)
