"""Partition a saved single-queue A830 trace. No device access or FPS scoring."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from itertools import pairwise
import json
from pathlib import Path
import re
from statistics import median

import frame_profile as frames
import gesture_timing as timing


CPU_CHANGE = re.compile(r"\btl: cf ([01]) (\d+) (\d+) at (\d+) t[01] w[01] o[01]\s*$")
GPU_VOTE = re.compile(r"AnnibaleGPU: GPU at (\d+) MHz, (\d+) speed changes since it started\s*$")
SHAPE = re.compile(r": (\d+) buffers, (\d+) big, (\d+) words\s*$")
PANEL = re.compile(r"dodge: grid control begin at (\d+) us (\d+) state 1 views 0 0\s*$")
COVER = re.compile(r"dodge: grid cover prepare at (\d+) us (\d+) state 1 views 0 0\s*$")
APPEAR = re.compile(r"dodge: grid cover appearance at (\d+) us (\d+) state [01] views 0 0\s*$")
DATE = re.compile(r"dodge: date v1 ((?:\d+ ){10}\d+)\s*$")
LUNAR = re.compile(r"dodge: lunar v1 ((?:\d+ ){4}\d+)\s*$")
DETAIL = re.compile(r"dodge: (panel cover|panel control|clock parts) (\d+) ((?:[a-z]+ \d+/\d+ ?)+)\s*$")
SLICES = {"panel cover": "bar appearance clock element footer",
          "panel control": "bar header provider page transition batch pocket metrics items children",
          "clock parts": "layout frames adaptive compact subtitle width maximum alpha rect"}
SPRINGBOARD = re.compile(r"\bsay (\d+) SpringBoard: dodge:")
BUS_TRACE = re.compile(r"dodge: (activity|GBIF|bus|partial) v1 (\d+(?: \d+)+)\s*$")


def bus_samples(lines, start, end):
    """Whole sampled windows only. Keep requested bandwidth and counters separate."""
    events = {k: {} for k in ("activity", "GBIF", "bus", "partial")}
    for line in lines:
        if "dodge: " not in line or not (m := BUS_TRACE.search(line)):
            continue
        kind = m[1]
        at, *data = map(int, m[2].split())
        if not start <= at <= end or len(data) != (4 if kind in ("bus", "partial") else 7):
            continue
        frames.unique(events[kind], at, tuple(data))
    windows, votes = [], []
    for at, (level, peak, word, same) in sorted(events["bus"].items()):
        ab = word >> 16
        if (not 1 <= level <= 14 or not 1 <= peak <= 11 or word & 255 != peak or
                ((word >> 8) & 255) != bool(ab) or ab >= 65535 or same > 1 or same and not ab):
            raise ValueError("invalid GMU bandwidth request")
        votes.append({"at_us": at, "level": level, "peak_index": peak,
                      "average_code": ab or None, "bandwidth_only": bool(same)})
    prior = 0
    for at, (us, span, active, samples, rejected, load, level) in sorted(events["activity"].items()):
        # Both end and elapsed were independently truncated to microseconds.
        if not us or us > at or at - us < prior - 1 or not 1 <= level <= 14 or active > span or (
                bool(active) != bool(samples) or load > 1000 or load and (rejected or not samples)):
            raise ValueError("invalid GPU activity interval")
        prior = at
        if at - us <= start:
            continue
        row = {"end_us": at, "duration_us": us, "level": level, "jobs": samples,
               "rejected": rejected, "span_ticks": span, "active_ticks": active,
               "load_permille": load if samples and not rejected else None}
        if at in events["partial"]:
            empty, tick, longer, used = events["partial"][at]
            rest = rejected - empty - tick - longer
            if not rejected or rest < 0 or used > 1000 or (used and (longer or rest or rejected * 4 > samples)):
                raise ValueError("invalid partial GMU activity")
            # Keep the full-window load missing even when a lower bound
            # was usable. Wall time is reported truncated to microseconds.
            if used:
                hi = min(1000, active * 10000000 // 192 // (us * 1000))
                lo = min(1000, active * 10000000 // 192 // (us * 1000 + 999))
                if not lo <= used <= hi:
                    raise ValueError("partial load not accounted for by accepted activity")
            row["partial"] = {"empty": empty, "over_by_one": tick, "over_by_more": longer,
                              "invalid": rest, "floor_permille": used or None}
        if at in events["GBIF"]:
            elapsed, r0, r1, w0, w1, s0, s1 = events["GBIF"][at]
            if abs(elapsed - us) <= 1 and at - elapsed >= start:
                row["gbif"] = {"read_beats": [r0, r1], "write_beats": [w0, w1], "starved": [s0, s1]}
        windows.append(row)
    return {"windows": windows, "acknowledged_requests": votes}


def cpu_requests(lines, start, end):
    """Accepted governor requests between first down and last up, including gaps."""
    changes = [{}, {}]
    for line in lines:
        if match := CPU_CHANGE.search(line):
            domain, level, mhz, at = map(int, match.groups())
            if start <= at < end:
                if not mhz:
                    raise ValueError("invalid CPU frequency")
                frames.unique(changes[domain], at, (level, mhz))
    result = []
    for events in changes:
        # A rolling log can keep boot lines but lose the last pre-contact change.
        # Do not extrapolate from that prefix, or mistake a request for a clock reading.
        current, last = "unknown", start
        elapsed = Counter()
        for at, (_, mhz) in sorted(events.items()):
            elapsed[current] += at - last
            current, last = str(mhz), at
        elapsed[current] += end - last
        result.append({"changes": len(events), "us_by_mhz": dict(elapsed)})
    return result


def stable_shapes(lines, trace, start, end):
    """Same request on both sides of Q..R, not a measured hardware frequency."""
    if not trace.jobs:
        return []
    reports, issued, retired, shapes = [], {}, {}, {}
    for i, line in enumerate(lines):
        if m := GPU_VOTE.search(line):
            mhz, changes = map(int, m.groups())
            if reports and (changes < reports[-1][2] or
                            (changes == reports[-1][2] and mhz != reports[-1][1])):
                raise ValueError("inconsistent GPU clock reports")
            reports.append((i, mhz, changes))
        elif m := frames.QUEUE.search(line):
            fence = int(m[1])
            shape = tuple(map(int, SHAPE.search(m[0]).groups()))
            if shape[1] > shape[0]:
                raise ValueError("invalid submission shape")
            frames.unique(shapes, fence, shape)
            # Enclose all copies of duplicated records in a rolling snapshot.
            issued.setdefault(fence, i)
        elif m := frames.RETIRE.search(line):
            retired[int(m[1])] = i
    positions = [r[0] for r in reports]
    by_shape = defaultdict(lambda: defaultdict(list))
    for job in trace.jobs:
        if not start <= job.queued < end or job.client not in (frames.POSTER, frames.COMPOSITOR):
            continue
        a, b = issued[job.fence], retired[job.fence]
        lo, hi = bisect_left(positions, a) - 1, bisect_right(positions, b)
        if a >= b or lo < 0 or hi == len(reports) or reports[lo][1:] != reports[hi][1:]:
            continue
        by_shape[job.client, shapes[job.fence]][reports[lo][1]].append(job.end - job.start)
    return [{"client": client, "buffers": shape[0], "big": shape[1], "words": shape[2],
             "by_mhz": {str(mhz): {"jobs": len(v), "median_us": median(v)}
                        for mhz, v in sorted(bins.items())}}
            for (client, shape), bins in sorted(by_shape.items()) if len(bins) > 1]


def panel_samples(lines, cover):
    """Synchronous inclusive timings. Only compare records with the same start stamp."""
    calls, appearances, dates, serials, lunar = {}, {}, {}, {}, {}
    details = {name: {} for name in SLICES}
    pids = set()
    for line in lines:
        if "dodge: " not in line:
            continue
        if m := (COVER if cover else PANEL).search(line):
            frames.unique(calls, int(m[1]), int(m[2]))
        elif cover and (m := APPEAR.search(line)):
            frames.unique(appearances, int(m[1]), int(m[2]))
        elif cover and (m := DATE.search(line)):
            at, index, calls_n, total, alt, alt_us, patterns, pattern_us, compared, mismatch, hits = map(int, m[1].split())
            if (not at or not 1 <= index <= 64 or (not calls_n and (total or alt or patterns)) or
                    (not alt and alt_us) or (not patterns and pattern_us) or alt_us > total + 1 or
                    pattern_us > total + 1 or compared + hits > patterns or mismatch > compared or
                    (hits and index < 3)):
                raise ValueError("invalid date pattern observation")
            frames.unique(serials, index, at)
            frames.unique(dates, at, dict(pull=index, subtitle_calls=calls_n, subtitle_us=total,
                                          alternate_calls=alt, alternate_us=alt_us, pattern_calls=patterns,
                                          pattern_us=pattern_us, comparisons=compared, mismatches=mismatch, reused=hits))
        elif cover and (m := LUNAR.search(line)):
            at, index, checked, failed, used = map(int, m[1].split())
            if (not at or not 1 <= index <= 64 or not checked + used or failed > min(checked, 1)
                    or (used and (index < 3 or failed))):
                raise ValueError("invalid lunar formatter observation")
            frames.unique(serials, index, at)
            frames.unique(lunar, at, (index, checked, failed, used))
        elif (m := DETAIL.search(line)) and (m[1] == "panel control") != cover:
            slices = re.findall(r"([a-z]+) (\d+)/(\d+)", m[3])
            if " ".join(s[0] for s in slices) != SLICES[m[1]]:
                continue  # Earlier builds may have only part of this layout.
            if any(not int(n) and int(us) for _, n, us in slices):
                raise ValueError("duration without a panel call")
            row = {k: {"calls": int(n), "us": int(us)} for k, n, us in slices}
            frames.unique(details[m[1]], int(m[2]), row)
        else:
            continue
        if pid := SPRINGBOARD.search(line):
            pids.add(int(pid[1]))
    if len(pids) > 1 or any(a[1] >= b[1] for a, b in pairwise(sorted(serials.items()))):
        raise ValueError("overlapping or restarted panel measurements")
    for at, (index, checked, failed, used) in lunar.items():
        if at not in dates:
            continue  # The matching date record may have rolled off the log.
        if dates[at]["pull"] != index or checked + used > dates[at]["alternate_calls"]:
            raise ValueError("lunar formatter counts do not match the date record")
        dates[at]["lunar"] = dict(comparisons=checked, mismatches=failed, reused=used)
    return calls, appearances, dates, details


def panel_pulls(lines, trace, pulls, cover):
    """The first compositor Q after synchronous panel setup, not necessarily a response."""
    calls, appearances, dates, details = panel_samples(lines, cover)
    submitted = [j for j in trace.jobs if j.client == frames.COMPOSITOR]
    queue_times = [j.queued for j in submitted]
    result = []
    for t in pulls:
        row = {}
        result.append(row)
        starts = [at for at in calls if t.down <= at < t.up]
        if len(starts) != 1:
            continue
        at, = starts
        done = at + calls[at]
        if done > t.up:
            continue
        row.update(entry_us=at - t.down, setup_us=done - at)
        if cover:
            if at in dates:
                if dates[at]["subtitle_us"] > calls[at] + 1:
                    raise ValueError("date measurement exceeds panel setup")
                row["date"] = dates[at]
            nested = [a for a, us in appearances.items() if at <= a and a + us <= done + 1]
            if len(nested) == 1:
                a, = nested
                row["appearance_us"] = appearances[a]
                for name, output in (("panel cover", "inside_appearance"), ("clock parts", "inside_clock")):
                    if a in details[name]:
                        row[output] = details[name][a]
        elif at in details["panel control"]:
            row["inside_setup"] = details["panel control"][at]
        i = bisect_left(queue_times, done)
        if i == len(submitted) or submitted[i].queued >= t.up:
            continue
        job = submitted[i]
        row.update(return_to_q_us=job.queued - done, down_to_q_us=job.queued - t.down)
        if trace.clock["mode"] == "bracketed":
            row["busy_before_q_us"] = sum(us for _, us in trace.intersect(t.down, job.queued))
            if job.start >= job.queued:
                row["q_to_start_us"] = job.start - job.queued
    return result


def control_pulls(lines, trace, pulls):
    return panel_pulls(lines, trace, pulls, False)


def partition(trace, start, end):
    """Split (start,end] once at each adjacent EOP, queue log and SOP."""
    if not trace.jobs or not trace.ends[0] <= start <= end <= trace.jobs[-1].start:
        raise ValueError("missing GPU edge coverage")
    counts = Counter()
    for i in range(bisect_right(trace.ends, start), len(trace.jobs)):
        job = trace.jobs[i]
        previous = trace.ends[i - 1]
        if previous >= end:
            break
        # Q is logged *after* queue publication. It can even follow SOP.
        # An older job still executing at Q already accounts for that wall time.
        mark = min(job.start, max(previous, job.queued))
        for label, a, b in (("before_q", previous, mark), ("after_q", mark, job.start),
                            (job.client, job.start, job.end)):
            counts[label] += max(0, min(end, b) - max(start, a))
    if sum(counts.values()) != end - start:
        raise ValueError("unaccounted GPU time")
    return +counts


def summarize(trace, queued, stages, spans):
    result = {"windows": len(spans), "duration_us": sum(b - a for a, b, _ in spans),
              "transfers": sum(len(stamps) for _, _, stamps in spans)}
    if not trace.jobs or trace.clock["mode"] != "bracketed":
        return result
    wall, older, slow = Counter(), Counter(), Counter()
    idle, ahead = [], []
    late_logs = 0
    margin = (trace.clock["width_us"] + 1) // 2 + 1
    for start, end, stamps in spans:
        wall.update(partition(trace, start, end))
        for i in range(bisect_left(queued, start), bisect_left(queued, end)):
            job = trace.jobs[i]
            # Bin by earlier, not-yet-ended submissions at the Q log. Around
            # a clock boundary, leave the depth undecided rather than rounding.
            low = bisect_right(trace.ends, job.queued - margin, 0, i)
            high = bisect_right(trace.ends, job.queued + margin, 0, i)
            older[str(i - low) if low == high and i else "unknown"] += 1
            if job.queued > job.start:
                late_logs += 1
            elif low == i and i:
                idle.append(job.start - job.queued)
            if job.client == frames.COMPOSITOR:
                ahead.append(sum(us for j, us in trace.intersect(job.queued, job.start)
                                 if j.client == frames.POSTER))
        for _, finish in pairwise(stamps):
            row = stages.get(finish)
            if not row:
                continue
            phases = timing.interval_stages(row)
            right = finish - phases["transfer_us"] - phases["launch_us"]
            left = right - phases["gpu_wait_us"]
            slow["intervals"] += 1
            slow["wait_us"] += right - left
            slow["after_q_us"] += partition(trace, left, right)["after_q"]
            source = trace.describe(row, phases)["source"]
            if not source or source["client"] != frames.COMPOSITOR:
                continue
            slow["matched_compositor"] += 1
            job = trace.by_fence[source["fence"]]
            # Only one frame's actual source. Unlike per-job queue overlap,
            # these disjoint internal waits can be added without double counting.
            a, b = max(left, job.queued), min(right, job.start)
            poster = sum(us for j, us in trace.intersect(a, b) if j.client == frames.POSTER)
            slow["poster_ahead_us"] += poster
            slow["with_poster_ahead"] += poster > 0
    result.update(wall_us=dict(wall), older_at_q=dict(older), q_after_start=late_logs,
                  idle_submissions=len(idle),
                  idle_q_to_start_median_us=median(idle) if idle else None,
                  compositor_submissions=len(ahead), with_poster_ahead=sum(u > 0 for u in ahead),
                  poster_ahead_median_us=median(ahead) if ahead else None, logged_slow=dict(slow))
    return result


def profile(lines, sequence, scene, post_us=None):
    if post_us is None:
        post_us = 900000 if scene in timing.ACTIONS else 0
    touches, posts, stop = timing.capture_motion(lines, sequence, scene, post_us)
    spans = [timing.Touch(t.down, t.up + post_us, t.frames + p) for t, p in zip(touches, posts)]
    trace = frames.Timeline(lines, spans)
    queued = [job.queued for job in trace.jobs]
    stages = {r["end_us"]: r for r in timing.slow_frames(lines, spans, 12000)}
    groups = defaultdict(list)
    for i, (t, post) in enumerate(zip(touches, posts)):
        if len(touches) == 1:
            group = "single"
        else:
            direction = ("pull", "dismiss") if scene.startswith(("control-", "notices-")) else ("odd", "even")
            group = direction[i % 2] + ("_first" if i < 2 else "_repeat")
        cut = bisect_right(t.frames, stop) if stop else len(t.frames)
        groups[group + "_touch"].append((t.down, stop or t.up, t.frames[:cut]))
        if stop:
            groups[group + "_hold"].append((stop, t.up, t.frames[cut:]))
        if post_us:
            groups[group + "_post"].append((t.up, t.up + post_us, post))
    start, end = touches[0].down, touches[-1].up
    # Frequency comparisons include gaps, but exclude both cold directions.
    first = touches[2] if len(touches) > 2 else touches[0]
    report = {"scene": scene, "sequence": sequence, "post_us": post_us, "clock": trace.clock,
              "scene_us_with_gaps": end - start, "cpu_requests": cpu_requests(lines, start, end),
              "bus_with_gaps_and_tail": bus_samples(lines, start, end + post_us),
              "stable_shapes_with_gaps": stable_shapes(lines, trace, first.down, end + post_us),
              "groups": {k: summarize(trace, queued, stages, v) for k, v in groups.items()}}
    if scene.startswith("control-") or scene == "action-control":
        report["control_pulls"] = control_pulls(lines, trace, touches[::2])
    elif scene.startswith("notices-") or scene == "action-notices":
        report["notice_pulls"] = panel_pulls(lines, trace, touches[::2], True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("scene", choices=sorted(timing.SCENES.keys() | timing.ACTIONS.keys()))
    parser.add_argument("sequence", type=int)
    parser.add_argument("--next", type=Path, action="append", default=[])
    parser.add_argument("--post-ms", type=int)
    args = parser.parse_args()
    lines = timing.join_snapshots(path.read_text("utf-8", errors="replace").splitlines()
                                  for path in [args.log, *args.next])
    print(json.dumps(profile(lines, args.sequence, args.scene,
                             args.post_ms * 1000 if args.post_ms is not None else None), indent=2))
