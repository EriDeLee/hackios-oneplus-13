"""Read a single PJZ110 iOS haptic trial, including its shutdown records."""
import argparse
from itertools import pairwise
import json
from pathlib import Path
import re

from frame_profile import unique
from gesture_timing import ACTIONS, capture_motion, join_snapshots


RECORD = re.compile(r"\bdodge: (haptic (?:input v1|timing v1|stop v2|burst v1|exit v1|wait v1)|"
                    r"actuator path v1) ((?:0x[0-9a-f]+|\d+)(?: (?:0x[0-9a-f]+|\d+))*)\s*$")
FIELDS = {"haptic input v1": 7, "haptic timing v1": 3, "haptic stop v2": 10, "haptic burst v1": 8,
          "haptic exit v1": 5, "haptic wait v1": 2, "actuator path v1": 7}
HAL = ("reopens", "muted", "missing", "incomplete_write", "below_threshold", "above_threshold")
PCM_READY = "dodge: haptic PCM ready 48000 Hz 7690 us 2400 mV cap 128"


def records(lines):
    groups = {name: {} for name in FIELDS}
    ready = False
    for line in lines:
        if line.rstrip().endswith(PCM_READY):
            ready = True
            continue
        if not (m := RECORD.search(line)):
            continue
        values = tuple(int(s, 0) for s in m[2].split())
        name = m[1]
        if len(values) != FIELDS[name]:
            raise ValueError(f"incomplete {name}")
        if name in ("haptic wait v1", "haptic exit v1"):
            unique(groups[name], 0, values)
            continue
        if name == "haptic burst v1":
            if values[0] != 3:
                raise ValueError("expected iOS actuator mode")
            values = values[1:]
        if not values[0]:
            raise ValueError(f"invalid {name} index")
        unique(groups[name], values[0], values[1:])
    if not ready:
        raise ValueError("missing PJZ110 PCM readiness record")
    return groups


def profile(lines):
    groups = records(lines)
    if not groups["haptic exit v1"]:
        raise ValueError("need the iOS haptic shutdown record")
    mode, events, frames, released, pending = groups["haptic exit v1"][0]
    if mode != 3 or released != 1 or pending:
        raise ValueError("incomplete iOS haptic shutdown")
    timing, bursts, stops, voices = (groups["haptic " + name] for name in
                                     ("timing v1", "burst v1", "stop v2", "input v1"))
    if events > 32 or any(sorted(rows) != list(range(1, events + 1)) for rows in (timing, bursts, stops)):
        raise ValueError("need matching drive timing, burst and stop records through exit")
    if len(voices) > 32 or sorted(voices) != list(range(1, len(voices) + 1)) or (events and not voices):
        raise ValueError("missing voiced input records")

    drives = []
    for i, (begin, end) in sorted(timing.items()):
        cycles, amp, duration, ok, restored, dropped = bursts[i]
        ack, polls, power, fault, emergency, remaining, enabled, play, verified = stops[i]
        if (not 0 < begin < end or end - begin != duration or not 1 <= cycles <= 6 or not 1 <= amp <= 128 or
                ok != 1 or restored != 1 or ack != 1 or not 1 <= polls <= 3 or power & 3 or fault or
                emergency or remaining or enabled not in (0, 128) or play >= 128 or verified != 1):
            raise ValueError("invalid drive interval or incomplete actuator restoration")
        if drives and (begin < drives[-1]["end_us"] or dropped < drives[-1]["dropped_total"]):
            raise ValueError("overlapping or restarted actuator stream")
        drives.append({"event": i, "begin_us": begin, "end_us": end, "through_release_us": duration,
                       "cycles": cycles, "peak": amp, "stop_polls": polls, "dropped_total": dropped})

    inputs = []
    for i, (begin, end, active, accepted, power, rest) in sorted(voices.items()):
        if (not 0 < begin <= end or not active or active != accepted + power + rest or
                end - begin > (active - 1) * 32000 or
                (inputs and begin <= inputs[-1]["last_us"] + 32000)):
            raise ValueError("inconsistent voiced input groups")
        # An aggregate group can contain multiple drives. Only quote a
        # first-onset difference when every block was accepted and no
        # previous burst was still playing at the first observed input.
        starts = [v for v in drives if begin <= v["begin_us"] <= end + 32000]
        clean = active == accepted and not any(v["begin_us"] < begin < v["end_us"] for v in drives)
        inputs.append({"group": i, "first_us": begin, "last_us": end, "voiced": active, "accepted": accepted,
                       "unpowered": power, "resting": rest, "nearby_drives": [v["event"] for v in starts],
                       "first_to_drive_us": starts[0]["begin_us"] - begin if clean and starts else None})
    if sum(v["accepted"] for v in inputs) > frames:
        raise ValueError("more accepted blocks than PCM frames")
    waits = groups["haptic wait v1"].get(0)
    if waits and waits[1] > waits[0]:
        raise ValueError("invalid partial wait count")
    counters = sorted(groups["actuator path v1"].items())
    if any(any(x > y for x, y in zip(a, b)) for (_, a), (_, b) in pairwise(counters)):
        raise ValueError("actuator HAL restarted")
    return {"pcm_frames": frames, "drives": drives, "inputs": inputs, "input_limit_reached": len(inputs) == 32,
            "partial_waits": dict(zip(("blocks", "timeouts"), waits)) if waits else None,
            "hal_cumulative": [{"ticks": t, **dict(zip(HAL, counts, strict=True))} for t, counts in counters]}


def onsets(report, touch, stop=None):
    """Do not attribute silent periods or the rest of an input group to an action."""
    edges = [("moving", touch.down, stop or touch.up)]
    if stop is not None:
        edges.append(("hold", stop, touch.up))
    edges.append(("release", touch.up, touch.up + 900000))
    result = {}
    for name, lo, hi in edges:
        # The kernel only retains the first 32 groups. An empty list
        # beyond that horizon would be mistaken for measured silence.
        clipped = report["input_limit_reached"] and hi > report["inputs"][-1]["last_us"] + 32001
        groups = [r["group"] for r in report["inputs"] if lo <= r["first_us"] < hi]
        result[name] = {"input_groups": None if clipped else groups,
                        "drive_events": [r["event"] for r in report["drives"] if lo <= r["begin_us"] < hi]}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--next", action="append", type=Path, default=[])
    parser.add_argument("--action", choices=sorted(ACTIONS))
    parser.add_argument("--sequence", type=int)
    args = parser.parse_args()
    if bool(args.action) != (args.sequence is not None):
        parser.error("--action and --sequence must be used together")
    data = join_snapshots(path.read_text("utf-8", errors="replace").splitlines()
                          for path in [args.log, *args.next])
    result = profile(data)
    if args.action:
        (contact,), _, hold = capture_motion(data, args.sequence, args.action, 900000)
        result["onsets"] = onsets(result, contact, hold)
    print(json.dumps(result, indent=2))
