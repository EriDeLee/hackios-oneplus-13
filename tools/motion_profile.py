"""Observe one UI transition and its release tail, never assign a contact FPS to a tap."""
import argparse
from bisect import bisect_right
from collections import Counter
from itertools import pairwise
import json
from pathlib import Path
import re

import frame_profile as frames
import gesture_timing as timing
import compositor_air
from dispatch_profile import partition
from driver_profile import icon_intervals, icon_records
from poster_profile import poster_passes


PRODUCER = re.compile(r"dodge: producer v1 ((?:\d+ ){7}\d+)\s*$")
TURN_CPU = re.compile(r"dodge: turn (\d+) at (\d+) cpu1 ((?:\d+ ){5}\d+)(?:\s|$)")
ICON_COMMIT = re.compile(r"annibalemetal\[iconservicesagent (\d+)\]: tl: cb (\d+) encode (\d+) "
                         r"refresh (\d+) flush (\d+) at (\d+)\s*$")
COMPOSITOR_GAP = compositor_air.GAP
RECORDING = compositor_air.RECORD
TEXTURE = re.compile(r"annibalemetal\[backboardd (\d+)\]: dodge: texture v1 ((?:\d+ ){11}\d+)\s*$")
MAKE = re.compile(r"\[backboardd (\d+)\] dodge: make v1 ((?:\d+ ){4}\d+)\s*$")
BACKDROP = re.compile(r"\bsay (\d+) SpringBoard: dodge: backdrop v1 ((?:\d+ ){8}\d+)\s*$")
RECORD_CALLS = ("texture", "surface", "buffer", "pipeline", "encoder", "draw", "release", "purge", "upload")
COMMIT_PHASES = ("before_request", "acquire_slot", "record", "enter_commit", "replay", "flush")
RUN_STATES = ("unavailable", "runnable", "stopped", "waiting", "uninterruptible", "halted")


def cpu_samples(lines):
    """Only numeric Mach observations. Never export the symbolized stack."""
    samples = {}
    for line in lines:
        if " cpu1 " not in line or not (m := TURN_CPU.search(line)):
            continue
        ms, at = int(m[1]), int(m[2])
        gesture, phase, began, cost, cpu, state = map(int, m[3].split())
        if (not 25 <= ms < 2000 or not gesture or phase > 2 or not 0 < began <= at or
                state >= len(RUN_STATES) or not state and cpu):
            raise ValueError("invalid SpringBoard thread observation")
        frames.unique(samples, at, (gesture, phase, began, cost, cpu, state))
    return sorted(samples.items())


def thread_windows(samples, span):
    """Only subtract adjacent samples of the same turn, gesture and phase.

    Thread time is accounted at scheduler boundaries. A counter catch-up
    larger than the observed wall interval is not a precise wait estimate.
    """
    result = []
    for (start, a), (end, b) in pairwise(samples):
        if start < span.down or end + b[3] > span.up or a[:3] != b[:3]:
            continue
        if not a[5] or not b[5] or max(a[3], b[3]) > 1000 or end - start > 50000:
            continue
        cpu = b[4] - a[4]
        if not 0 <= cpu <= end + b[3] - start + 2:
            continue
        result.append({"start_us": start, "turn_us": a[2], "wall_us": end - start, "cpu_us": cpu,
                       "read_uncertainty_us": max(a[3], b[3]) + 2,
                       "phase": ("contact", "release", "short_release")[a[1]],
                       "states": [RUN_STATES[a[5]], RUN_STATES[b[5]]]})
    return result


def producer_samples(lines):
    """UI-thread samples only. Neither the CA phase nor bar work is an extra GPU delay."""
    samples = {}
    for line in lines:
        if "dodge: producer " not in line or not (m := PRODUCER.search(line)):
            continue
        role, seq, woke, before, done, layouts, bar, skipped = map(int, m[1].split())
        if (role not in (1, 2) or not 1 <= seq <= 2048 or not 0 < woke <= before <= done or
                bar > done - woke or (bar and not layouts) or (done - woke < 8000 and bar < 1000)):
            raise ValueError("invalid producer observation")
        frames.unique(samples, (role, seq), (woke, before, done, layouts, bar, skipped))
    prior = {}
    result = []
    for (role, seq), (woke, before, done, layouts, bar, skipped) in sorted(samples.items()):
        if woke < prior.get(role, 0):
            raise ValueError("overlapping producer samples: check for process restart")
        prior[role] = done
        result.append({"client": "SpringBoard" if role == 1 else "Preferences", "sequence": seq,
                       "woke_us": woke, "before_ca_us": before, "done_us": done,
                       "layout_calls": layouts, "layout_us": bar, "suppressed_before": skipped})
    return result


def sampled_turns(samples, span):
    """Only intersect each bracket with the observed wall-time range once."""
    result = []
    for s in samples:
        lo, hi = max(span.down, s["woke_us"]), min(span.up, s["done_us"])
        if lo >= hi:
            continue
        ca = max(lo, min(s["before_ca_us"], hi))
        result.append({**s, "start_relative_us": s["woke_us"] - span.down,
                       "pre_ca_overlap_us": ca - lo, "ca_band_overlap_us": hi - ca})
    return result


def recording_textures(rows, makes, start, end, pairs):
    """Match nested intervals on the recording thread, never by size or log order."""
    items, duration, prior = [], 0, start
    thread, total = next(iter(rows.values()))[:2]
    for i, (tid, count, begin, finish, w, h, fmt, usage, private, allocated) in sorted(rows.items()):
        if (not thread or tid != thread or count != total or not 1 <= i <= min(total, 16) or
                total > pairs[0] or not prior <= begin < finish <= end or finish - begin < 24000 or
                not w or not fmt or private > 1 or (private and (fmt != 115 or not usage & 4))):
            raise ValueError("invalid compositor texture sample")
        duration += finish - begin
        prior = finish
        subcalls = [{"request_bytes": size, "succeeded": bool(ok), "wall_us": round((done - ask) / 24, 3)}
                    for ask, (done, size, ok) in sorted(makes.get(tid, {}).items())
                    if begin <= ask < done <= finish]
        items.append(dict(index=i, width=w, height=h, format=fmt, usage=usage, private_fp16=bool(private),
                          allocated_bytes=allocated, begin_ticks=begin, end_ticks=finish,
                          wall_us=round((finish - begin) / 24, 3), observed_slow_requests=subcalls))
    if duration > pairs[1]:
        raise ValueError("compositor texture samples exceed recording")
    return {"total": total, "unobserved": total - len(items), "calls": items}


def compositor_gaps(lines, recordings=None):
    """Partition serial completions, allowing the next recording to start early."""
    rows, calls, textures, makes = {}, {}, {}, {}
    front = compositor_air.observations(lines) if recordings is not None else {}
    for line in lines:
        if recordings is not None and "dodge: texture v1 " in line and (m := TEXTURE.search(line)):
            serial, tid, i, *rest = map(int, m[2].split())
            frames.unique(textures.setdefault((int(m[1]), serial), {}), i, (tid, *rest))
            continue
        if recordings is not None and "dodge: make v1 " in line and (m := MAKE.search(line)):
            tid, ask, done, size, ok = map(int, m[2].split())
            if not tid or not 0 < ask < done or size < 8 << 20 or ok > 1:
                raise ValueError("invalid compositor allocation")
            frames.unique(makes.setdefault(int(m[1]), {}).setdefault(tid, {}), ask, (done, size, ok))
            continue
        if "dodge: record v1 " in line and (m := RECORDING.search(line)):
            serial, start, end, cpu, *pairs = map(int, m[2].split())
            if (not serial or not 0 < start < end or sum(pairs[1::2]) > end - start or
                    any(not n and t for n, t in zip(pairs[::2], pairs[1::2]))):
                raise ValueError("invalid compositor recording counters")
            frames.unique(calls, (int(m[1]), serial), (start, end, cpu, pairs))
            continue
        if "compositor gap v1 " not in line or not (m := COMPOSITOR_GAP.search(line)):
            continue
        serial, deferred, prev, *marks = map(int, m[2].split())
        if (not serial or deferred > 1 or not marks[0] or marks != sorted(marks) or
                not 0 < prev <= marks[3] or marks[-1] <= prev):
            raise ValueError("invalid compositor commit timestamps")
        frames.unique(rows, (int(m[1]), serial), (prev, deferred, marks))
    ordered = sorted(rows.values())
    for by_thread in makes.values():
        for events in by_thread.values():
            if any(events[a][0] > b for a, b in pairwise(sorted(events))):
                raise ValueError("overlapping compositor allocation")
    if len({pid for pid, _ in rows}) > 1 or any(a[2][-1] > b[0] for a, b in pairwise(ordered)):
        raise ValueError("overlapping or restarted compositor")
    for key, (start, end, cpu, pairs) in calls.items():
        if key not in rows:
            continue  # A rolling log may have only one half of the pair.
        _, deferred, marks = rows[key]
        if deferred or marks[1:3] != [start, end]:
            raise ValueError("compositor recording does not match commit")
        if recordings is not None:
            # An accounting catch-up at a scheduling boundary can exceed
            # the wall interval. Omit that CPU delta, never clamp it.
            other = end - start - sum(pairs[1::2]) - (front[key].ticks if key in front else 0)
            recordings.append({"commit": key[1], "begin_ticks": start, "end_ticks": end,
                               "wall_us": round((end - start) / 24, 3),
                               "thread_us": cpu if 0 < cpu * 24 <= end - start + 24 else None,
                               "unclassified_us": round(other / 24, 3),
                               "calls": {name: {"count": n, "wall_us": round(t / 24, 3)}
                                         for name, n, t in zip(RECORD_CALLS, pairs[::2], pairs[1::2], strict=True)
                                          if n}})
            if key in front:
                recordings[-1]["functions"] = front[key].summary()
            if key in textures:
                recordings[-1]["slow_textures"] = recording_textures(
                    textures[key], makes.get(key[0], {}), start, end, pairs)
    return ordered


def commit_ticks(gaps, left, right):
    """Intersect disjoint commit phases with a time span, not necessarily the displayed buffer."""
    phases = Counter()
    deferred_ticks = 0
    for previous, deferred, marks in gaps:
        lo, hi = max(previous, left), min(marks[-1], right)
        if lo >= hi:
            continue
        if deferred:
            # Shared-event wait and deferral can straddle the second
            # call to commit. Never label that time as recording.
            deferred_ticks += hi - lo
            continue
        for phase, mark in zip(COMMIT_PHASES, marks, strict=True):
            stop = min(hi, max(lo, mark))
            phases[phase] += stop - lo
            lo = stop
    if not phases and not deferred_ticks:
        return None
    return {"interval_us": round((right - left) / 24, 3),
            "observed_us": {k: round(v / 24, 3) for k, v in phases.items()},
            "deferred_us": round(deferred_ticks / 24, 3),
            "unobserved_us": round((right - left - sum(phases.values()) - deferred_ticks) / 24, 3)}


def commit_window(gaps, left, right):
    return commit_ticks(gaps, 24 * left, 24 * right)


def commit_overlap(gaps, touch):
    result = []
    for left, right in pairwise(touch.frames):
        if right - left >= 25000 and (row := commit_window(gaps, left, right)):
            result.append({"begin_relative_us": left - touch.down, **row})
    return result


def function_overlap(recordings, left, right):
    """Union of identified native calls, clipped to the pre-swap interval.

    Concurrent recordings can overlap. A missing digest (including a
    sub-millisecond call) contributes no known interval, not a zero cost.
    """
    spans = []
    for r in recordings:
        for a, b in r.get("functions", {}).get("intervals_ticks", ()):
            lo, hi = max(a, left * 24), min(b, right * 24)
            if lo < hi:
                spans.append((lo, hi))
    if not spans:
        return None
    ticks = cursor = 0
    for lo, hi in sorted(spans):
        ticks += max(0, hi - max(cursor, lo))
        cursor = max(cursor, hi)
    return {"calls_intersecting": len(spans), "observed_union_us": round(ticks / 24, 3)}


def pull_gap(touch, left, right, rows, trace, gaps, recordings):
    """Keep the entire pair, even when the finger lifts before the next transfer."""
    row = {"begin_relative_us": left - touch.down, "end_relative_us": right - touch.down,
           "interval_us": right - left, "after_lift_us": max(0, right - touch.up)}
    if right not in rows:
        return row
    r = rows[right]
    if r["interval_us"] != right - left:
        raise ValueError("wrong panel transfer pair")
    phases = timing.interval_stages(r)
    row["stages"] = phases
    cut = left + phases["before_swap_us"]
    if cut > left:
        if observed := commit_window(gaps, left, cut):
            row["before_swap_commits"] = observed
        if functions := function_overlap(recordings, left, cut):
            row["before_swap_functions"] = functions
        if trace.jobs and trace.clock["mode"] == "bracketed":
            row["before_swap_wall_us"] = dict(partition(trace, left, cut))
    if trace.jobs and trace.describe(r, phases)["source"]:
        row["compositor_ending_at_source"] = trace.ending_submissions(r)
    return row


def pull_end(touch, post, rows, trace, gaps, recordings=()):
    """Select by time and duration before examining GPU or driver coverage."""
    result = {}
    if touch.frames and post:
        result["across_lift"] = pull_gap(touch, touch.frames[-1], post[0], rows, trace, gaps, recordings)
    pairs = [(a, b) for a, b in pairwise(touch.frames + post[:1]) if a >= touch.down + 320000]
    if pairs:
        left, right = max(pairs, key=lambda p: p[1] - p[0])
        result["longest_from_320ms"] = pull_gap(touch, left, right, rows, trace, gaps, recordings)
        result["pairs_from_320ms"] = len(pairs)
    return result


def backdrop_samples(lines):
    """Main-thread lookups only. A render is included inside the lookup, never additive."""
    samples = {}
    producers = set()
    for line in lines:
        if "dodge: producer v1 1 " in line and (m := re.search(r"\bsay (\d+) SpringBoard: dodge: producer v1 1 ", line)):
            producers.add(int(m[1]))
        if "dodge: backdrop v1 " not in line or not (m := BACKDROP.search(line)):
            continue
        pid = int(m[1])
        seq, warm, style, start, end, count, render, valid, same = map(int, m[2].split())
        if (not pid or not 1 <= seq <= 128 or warm > 1 or style > 30 or not 0 < start < end or
                render > end - start or (not count and render) or valid > 1 or same > 1 or
                ((warm or same) and style != 14) or (same and (warm or not valid or seq == 1))):
            raise ValueError("invalid backdrop sample")
        frames.unique(samples, (pid, seq), (start, end, warm, style, count, render, valid, same))
    ordered = [v for _, v in sorted(samples.items())]
    if ((samples and len(producers | {pid for pid, seq in samples}) > 1) or sum(v[2] for v in ordered) > 1 or
            any(a[1] > b[0] for a, b in pairwise(ordered))):
        raise ValueError("overlapping or restarted backdrop sampling")
    warmup = next((v for v in ordered if v[2]), None)
    if warmup and any(v[7] and (not warmup[6] or v[0] < warmup[1]) for v in ordered):
        raise ValueError("backdrop comparison contradicts recorded warmup")
    return [{"begin_ticks": a, "end_ticks": b, "warmup": bool(warm), "style": style,
             "lookup_us": round((b - a) / 24, 3), "renders": count,
             "render_inside_lookup_us": round(render / 24, 3), "image": bool(valid),
             "same_image_as_warmup": bool(same), "warmup_recorded": warmup is not None}
            for a, b, warm, style, count, render, valid, same in ordered]


def backdrop_window(sample, turns, gaps, touch):
    """Concurrent observations on two processes, not extra time spent by the lookup."""
    a, b = sample["begin_ticks"], sample["end_ticks"]
    overlaps = []
    for turn in turns:
        if turn["client"] != "SpringBoard":
            continue
        lo, hi = max(a, 24 * turn["woke_us"]), min(b, 24 * turn["done_us"])
        if hi <= lo:
            continue
        cut = max(lo, min(hi, 24 * turn["before_ca_us"]))
        overlaps.append({"sequence": turn["sequence"], "pre_ca_us": round((cut - lo) / 24, 3),
                         "ca_band_us": round((hi - cut) / 24, 3)})
    return {**sample, "begin_from_lift_us": round((a - 24 * touch.up) / 24, 3),
            "main_turn_overlap": overlaps, "compositor_overlap": commit_ticks(gaps, a, b)}


def icon_commits(lines):
    """The existing marker is emitted after flush. It is not a draw endpoint."""
    commits = {}
    for line in lines:
        if "tl: cb " in line and (m := ICON_COMMIT.search(line)):
            pid, commit, encode, refresh, flush, at = map(int, m.groups())
            if not at or encode + flush > at or refresh > encode:
                raise ValueError("invalid icon commit")
            frames.unique(commits, (pid, commit), (at, encode, refresh, flush))
    return sorted((at, commit, encode, refresh, flush)
                  for (_, commit), (at, encode, refresh, flush) in commits.items())


def icon_window(commits, intervals, touch, post, span, trace):
    reports = [{"commit": commit, "report_relative_us": at - span.down,
                "encode_us": encode, "refresh_inside_encode_us": refresh, "flush_us": flush}
               for at, commit, encode, refresh, flush in commits if span.down <= at < span.up]
    draws = []
    for start, end, commit, closes in intervals:
        if end <= span.down * 24 or start >= span.up * 24:
            continue
        row = {"commit": commit, "start_relative_us": round((start - 24 * span.down) / 24, 3),
               "draw_us": round((end - start) / 24, 3), "observed_close_batches": len(closes)}
        if touch.frames and post and closes:
            # Clip to the release-crossing transfer gap. Retain only whole
            # microseconds when intersecting the 24 MHz and GPU clocks.
            overlaps = [(max(touch.frames[-1], (a + 23) // 24), min(post[0], b // 24))
                        for a, b, _ in closes]
            overlaps = [(a, b) for a, b in overlaps if a < b]
            row["close_in_lift_gap_us"] = sum(b - a for a, b in overlaps)
            if trace.jobs and trace.clock["mode"] == "bracketed":
                row["close_in_lift_gap_before_q_us"] = sum(
                    partition(trace, a, b)["before_q"] for a, b in overlaps)
        draws.append(row)
    return {"commit_reports": reports, "timed_draws": draws} if reports or draws else None


def segment(start, end, stamps, earlier, rows, trace):
    """Edges, crossing interval and wholly internal intervals are separate."""
    pairs = [(b - a, b) for a, b in pairwise(stamps)]
    worst = max(pairs, key=lambda item: item[0], default=None)
    result = {
        "duration_us": end - start,
        "transfers": len(stamps),
        "first_us": stamps[0] - start if stamps else None,
        "second_us": stamps[1] - start if len(stamps) >= 2 else None,
        "last_us": stamps[-1] - start if stamps else None,
        "edge_gap_us": stamps[0] - earlier if stamps and earlier is not None else None,
        "internal_gaps": len(pairs),
        "at_least_12ms": sum(dt >= 12000 for dt, _ in pairs),
        "at_least_25ms": sum(dt >= 25000 for dt, _ in pairs),
        "at_least_50ms": sum(dt >= 50000 for dt, _ in pairs),
        "logged_slow_gaps": sum(t in rows for _, t in pairs),
        "longest_us": worst[0] if worst else None,
        "worst_end_us": worst[1] - start if worst else None,
    }
    # A long transfer gap spanning the lift isn't a wholly post-release
    # pause. Report its complete duration and the portion after the edge.
    for key, t in (("edge", stamps[0] if stamps else None), ("worst", worst[1] if worst else None)):
        if t not in rows:
            continue
        row = rows[t]
        stages = timing.interval_stages(row)
        result[key + "_stages"] = stages
        if trace.jobs:
            result[key + "_gpu"] = trace.describe(row, stages)
    if trace.jobs:
        gpu = Counter()
        for job, us in trace.intersect(start, end):
            gpu[job.client] += us
        result["gpu_us"] = dict(gpu)
        result["poster_submissions"] = trace.poster_references(start, end)
    return result


def preparation_phases(items, touch, stop):
    """Use the prepare edges, not the later submission time. Never split a wait counter."""
    groups = {}
    for item in items:
        begin, end = item["begin_us"], item["end_us"]
        if end <= (stop or touch.up):
            phase = "touch"
        elif begin >= touch.up:
            phase = "post"
        elif stop is not None and begin >= stop and end <= touch.up:
            phase = "hold"
        else:
            phase = "crossing"
        groups.setdefault(phase, []).append(item)

    result = {}
    for phase, samples in groups.items():
        observations = [s["paging"] for s in samples if s["paging"] is not None]
        complete = len(observations) == len(samples)
        # The kernel retains one longest slow allocation per submission.
        # Totals are per-call time, not unique wall time or total memory use.
        result[phase] = {
            "samples": len(samples),
            "prepare_us": sum(s["prepare_us"] for s in samples),
            "paging_samples": len(observations),
            "page_wait_us": sum(p["page_wait_us"] for p in observations) if complete else None,
            "page_wait_calls": sum(p["page_wait_calls"] for p in observations) if complete else None,
            "below_wake_before": sum(p["free_before"] < p["wake_pages"] for p in observations) if complete else None,
        }
    return result


def tap_release(lines, span, lift, samples, cpu, trace, gaps, recordings):
    """Bracket the delay to a *new* swap request. Overlapping producer and GPU views are not additive."""
    result = timing.first_new_swap(lines, span, lift=lift)
    delay = result["first_new_submit_us"]
    if not delay:
        return result
    end = lift + delay
    region = timing.Touch(lift, end, ())
    result["sampled_main_turns"] = sampled_turns(samples, region)
    result["springboard_thread_windows"] = thread_windows(cpu, region)
    result["compositor"] = commit_window(gaps, lift, end)
    result["functions"] = function_overlap(recordings, lift, end)
    if trace.jobs and trace.clock["mode"] == "bracketed":
        result["wall_us"] = dict(partition(trace, lift, end))
        # Q timestamps are host-side observations, not GPU start times.
        # A job queued here can finish after the swap request. Its clipped
        # execution time is part of wall_us, never an additional delay.
        result["queue_reports"] = [
            {"client": job.client, "from_lift_us": job.queued-lift,
             "words": trace.words[job.fence],
             "busy_in_window_us": max(0, min(end, job.end)-max(lift, job.start))}
            for job in trace.jobs if lift <= job.queued < end
        ]
    return result


def motion(lines, sequence, scene, post_us=None):
    """The requested action is a label, never evidence of the page reached."""
    if post_us is None:
        post_us = 900000 if scene in timing.ACTIONS else 350000
    if post_us <= 0:
        raise ValueError("a release observation needs a positive duration")
    touches, posts, stop = timing.capture_motion(lines, sequence, scene, post_us)
    spans = [timing.Touch(t.down, t.up + post_us, t.frames + p) for t, p in zip(touches, posts)]
    trace = frames.Timeline(lines, spans)
    rows = {r["end_us"]: r for r in timing.slow_frames(lines, spans, 12000)}
    first = {r["contact"]: r for r in timing.first_stages(lines, spans)}
    samples = producer_samples(lines)
    cpu = cpu_samples(lines)
    recordings = []
    gaps = compositor_gaps(lines, recordings)
    backdrops = backdrop_samples(lines)
    commits = icon_commits(lines)
    icons = list(icon_intervals(*icon_records(lines)))
    actions = []
    for i, (touch, post, span) in enumerate(zip(touches, posts, spans), 1):
        moving = touch.frames
        if stop is not None:
            moving = moving[:bisect_right(moving, stop)]
        entry = {
            "contact": i, "down_us": touch.down, "up_us": touch.up,
            "input_late_us": touch.input_late_us, "first_transfer": first.get(i),
            "touch": segment(touch.down, stop or touch.up, moving, None, rows, trace),
            "post": segment(touch.up, span.up, post, touch.frames[-1] if touch.frames else None, rows, trace),
            "sampled_main_turns": sampled_turns(samples, span),
            "springboard_thread_windows": thread_windows(cpu, span),
            "icon_service": icon_window(commits, icons, touch, post, span, trace),
            "long_gap_commits": commit_overlap(gaps, touch),
        }
        # Whole calls only; never prorate counts or wall time at contact
        # boundaries or when a recording overlaps the preceding commit.
        if recordings:
            entry["recordings"] = [r for r in recordings if 24 * span.down <= r["begin_ticks"] and
                                   r["end_ticks"] <= 24 * span.up]
        if trace.wiring:
            entry["preparations"] = trace.preparations(span)
            entry["preparation_phases"] = preparation_phases(entry["preparations"], touch, stop)
        if backdrops:
            entry["backdrop"] = [backdrop_window(r, entry["sampled_main_turns"], gaps, touch)
                                 for r in backdrops if 24 * span.down <= r["begin_ticks"] and
                                 r["end_ticks"] <= 24 * span.up]
        if i in first and not first[i]["in_flight"] and first[i]["before_swap_us"]:
            edge = commit_window(gaps, touch.down, touch.down + first[i]["before_swap_us"])
            if edge:
                entry["before_first_swap"] = edge
        if scene in ("action-settings", "action-resume"):
            entry["tap_release"] = tap_release(lines, span, touch.up, samples, cpu, trace, gaps, recordings)
        if stop is not None:
            entry["hold"] = segment(stop, touch.up, touch.frames[len(moving):],
                                    moving[-1] if moving else None, rows, trace)
        if scene.startswith(("control-", "notices-")):
            entry["direction"] = "pull" if i % 2 else "dismiss"
            entry["first_in_direction"] = i <= 2
            if i % 2:
                entry["pull_end"] = pull_end(touch, post, rows, trace, gaps, recordings)
        if trace.jobs:
            # Only a GPU submission, not proof of a new app frame on screen.
            submitted = {}
            for job in trace.jobs:
                if job.queued > span.up:
                    break
                if job.queued >= touch.down and job.client in ("SpringBoard", "Preferences", "iconservicesagent", frames.COMPOSITOR):
                    if job.client not in submitted:
                        submitted[job.client] = {"queued_us": job.queued - touch.down,
                                                 "retired_us": job.end - touch.down}
            entry["first_submission"] = submitted
        actions.append(entry)
    ready = [name for name in ("SpringBoard", "Preferences")
             if any(f"dodge-display: {name} main loop timing ready" in line for line in lines)]
    return {"request": scene, "sequence": sequence, "post_us": post_us, "observer_markers": ready,
            "backdrop_warmup_before_scene": [r for r in backdrops if r["warmup"] and
                                               r["end_ticks"] <= 24 * touches[0].down],
            "poster_passes": poster_passes(lines, trace, touches, post_us, stop),
            "access": frames.access_stats(lines, spans), "actions": actions}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("log", type=Path)
    p.add_argument("scene", choices=sorted(timing.SCENES.keys() | timing.ACTIONS.keys()))
    p.add_argument("sequence", type=int)
    p.add_argument("--next", type=Path, action="append", default=[])
    p.add_argument("--post-ms", type=int)
    args = p.parse_args()
    text = timing.join_snapshots(path.read_text("utf-8", errors="replace").splitlines()
                                 for path in [args.log, *args.next])
    print(json.dumps(motion(text, args.sequence, args.scene,
                            args.post_ms * 1000 if args.post_ms is not None else None), indent=2))
