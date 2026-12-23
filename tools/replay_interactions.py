"""Offline remeasurement of formal and timed UI runs. Never connects to the device."""
import argparse
from itertools import pairwise
import json
from pathlib import Path

import frame_profile as fp
import gesture_timing as gt
from trial_evidence import inspect, require


FORMAL = ("glide", "left", "notices-48", "control-48", "desk-six", "done")
INTERACTIONS = ("control-eight", "notices-eight", "action-settings", "action-switcher-ease",
                "action-resume", "action-home", "action-today", "action-leave-today",
                "action-library", "action-library", "action-control", "done")
TRAINING = (*INTERACTIONS[:2], "desk-six", *INTERACTIONS[2:-2], "done")


def phases(touch, posts, stop):
    """Keep crossing intervals out of the within-phase maxima."""
    down, up = touch.down, touch.up
    require(down < up and (stop is None or down < stop < up), "drag stop outside contact")
    end = stop if stop is not None else up
    posts = tuple(posts)
    frames = touch.frames + posts
    require(all(down <= t <= up for t in touch.frames) and all(t > up for t in posts)
            and all(b > a for a, b in pairwise(frames)), "invalid completion order")
    moves = [t for t in touch.frames if t <= end]
    groups = {"move": [], "hold": [], "release": [], "cross": []}

    def phase(t):
        if t <= end:
            return "move"
        return "hold" if t <= up else "release"

    for a, b in pairwise(frames):
        which = phase(a) if phase(a) == phase(b) else "cross"
        groups[which].append((b-a, a-up))
    moving = gt.summary([gt.Touch(down, end, tuple(moves))])
    result = {
        "first_completion_us": frames[0]-down if frames else None,
        "first_after_up_us": posts[0]-up if posts else None,
        "across_lift_us": posts[0]-touch.frames[-1] if posts and touch.frames else None,
        "across_stop_us": next((b-a for a, b in pairwise(touch.frames) if a <= end < b), None),
        "move_fps": moving["contact_fps"], "move_frames": len(moves),
        "move_low_1_fps": moving["low_1_fps"], "move_low_1_samples": moving["low_1_samples"],
        "input_late_us": touch.input_late_us,
    }
    for name, gaps in groups.items():
        gap, offset = max(gaps, default=(None, None))
        result[name + "_max_us"] = gap
        result[name + "_intervals"] = len(gaps)
        result[name + "_over_12ms"] = sum(t >= 12000 for t, _ in gaps)
        if name == "move":
            result["move_gap_start_from_down_us"] = offset + up-down if gaps else None
        if name == "release":
            result["release_gap_start_after_up_us"] = offset
    return result


def action_name(sequence, command, schedule):
    # Intended destination only. Require independent frames for visual review.
    if command != "action-library":
        return command
    for i in (sequence, sequence-1):
        if (schedule.get(i-1), schedule.get(i), schedule.get(i+1)) == (
                "action-leave-today", "action-library", "action-library"):
            return "desktop-page-2" if i == sequence else "app-library"
    return "library-swipe-unknown"


def fetch_totals(lines):
    groups, _, _, fetch, version = fp.access_records(lines)
    if not fetch:
        return None
    paired = sorted(fetch.keys() & groups.keys())
    require(paired, "no timed fetch records")
    fields = fp.FETCH_FIELDS if version == 1 else fp.FETCH_FIELDS_V2
    holes = [(a+1, b-1) for a, b in pairwise([0, *paired]) if b > a+1]
    return dict(zip(fields, map(sum, zip(*(fetch[k] for k in paired))), strict=True),
                version=version, groups=len(paired), missing_ranges=holes,
                untimed=len(fetch.keys()-groups.keys()), access_without_fetch=len(groups.keys()-fetch.keys()))


def joined(evidence):
    # Only the final pre-touch snapshot must overlap the gesture capture.
    before = [ls for seq, ls in evidence.snapshots if not seq and any(gt.TRANSFER.search(l) for l in ls)]
    during = [ls for seq, ls in evidence.snapshots if seq]
    require(before and during, "missing gesture snapshots")
    return gt.join_snapshots([before[-1], *during])


def classify(evidence):
    commands = tuple(evidence.schedule.values())
    if not commands or commands == ("done",):
        return "no-measured-gestures"
    if not all(evidence.info[k] for k in ("ready", "ltpo", "hz120", "closed", "telemetry_samples", "return_log")):
        return "partial"
    if commands in (TRAINING, FORMAL, INTERACTIONS) and any(not evidence.frames.get(i) for i in range(len(commands))):
        return "missing-frame"
    if commands == TRAINING:
        if any(r["event"] == "ui-pipelines-saved" for r in evidence.events):
            return "ui-training"
        return "training" if any(r["event"] == "ir3-saved" for r in evidence.events) else "training-no-cache"
    if commands not in (FORMAL, INTERACTIONS):
        return "partial"
    flags = evidence.config["transfer_inputs"]["cmdline"].split()
    profile = {"gpu_tl=1", "gpu_log=1", "xfm_log=1"} & set(flags)
    require(len(profile) in (0, 3), "mixed profiling flags")
    if profile:
        return "diagnostic"
    markers = ("tl: Q ", "dodge: AIR access ", "dodge: AIR fetch ", "dodge: compositor gap v1 ",
               "dodge: front time v1 ", "dodge: icon expiry v1 ")
    require(not any(any(tag in l for tag in markers) for _, lines in evidence.snapshots for l in lines),
            "profile records in timed run")
    return "formal" if commands == FORMAL else "timed-interactions"


def replay(folder, digest=None):
    return measure(folder, inspect(folder, digest))


def measure(folder, e):
    schedule = e.schedule
    result = {"run": folder.name.split("-winusb")[0], "actions": [], "evidence": e.info,
              "workload": classify(e)}
    air = [line for _, lines in e.snapshots for line in lines if "dodge: AIR " in line]
    if totals := fetch_totals(air):
        result["fetch_before_stop"] = totals
    if not any(name in gt.ACTIONS or name in gt.SCENES for name in schedule.values()):
        return result
    logs = joined(e)
    for seq, name in schedule.items():
        if name in gt.ACTIONS:
            window = 900000
            try:
                (touch,), (post,), stop = gt.capture_motion(logs, seq, name, window)
            except gt.MissingReleaseCoverage:
                # Never replace a missing 900 ms result with a shorter one.
                gt.capture(logs, seq, name)  # a missing contact is still an error
                result["actions"].append(dict(sequence=seq, name=action_name(seq, name, schedule),
                                              unscored=True, missing_release_us=window))
                result["incomplete_release"] = True
                continue
            item = phases(touch, post, stop)
            if name in ("action-settings", "action-resume", "action-icon-menu", "action-camera"):
                for key in list(item):
                    if key.startswith("move_"):
                        value = item.pop(key)
                        if "fps" not in key and "low_1" not in key:
                            item["press_" + key[5:]] = value
            if name == "action-library":
                short = phases(touch, tuple(t for t in post if t <= touch.up+350000), stop)
                item["release_350_max_us"] = short["release_max_us"]
            item["window_after_up_us"] = window
            spans = [gt.Touch(touch.down, touch.up+window, touch.frames+post)]
            item.update(gt.first_new_swap(logs, spans[0]))
            if name in ("action-settings", "action-resume"):
                since_lift = gt.first_new_swap(logs, spans[0], lift=touch.up)
                item.update({"lift_" + k.removeprefix("first_"): v for k, v in since_lift.items()})
        elif name in gt.SCENES:
            touches = gt.capture(logs, seq, name)
            spans = touches
            item = gt.summary(touches)
            if name.startswith(("control-", "notices-")):
                touches, posts, _ = gt.capture_motion(logs, seq, name, 350000)
                item["directions"] = gt.panel_stages(name, touches,
                    {s["contact"]: s for s in gt.first_stages(logs, touches)}, gt.slow_frames(logs, touches, 12000))
                item["first_pull"] = phases(touches[0], posts[0], None)
                item["first_pull"].update(gt.first_new_swap(logs, gt.Touch(
                    touches[0].down, touches[0].up + 350000, touches[0].frames + posts[0])))
                item["release_350_max_us"] = max((b-a for p in posts for a, b in pairwise(p)), default=None)
                item["across_lift_max_us"] = max((p[0]-t.frames[-1] for t, p in zip(touches, posts)
                                                  if p and t.frames), default=None)
        elif name == "done":
            continue
        elif name in ("left", "right", "home"):
            item = {"unscored": True}
            spans = []
        else:
            raise ValueError(f"unknown command {name}")
        if spans and totals:
            access = fp.access_stats(air, spans)
            item["fetch_groups"] = [x["group"] for x in access["fetch"]]
            item["fetch_groups_missing"] = access["fetch_groups_missing"]
        result["actions"].append(dict(sequence=seq, name=action_name(seq, name, schedule),
                                      destination_frames=len(e.frames.get(seq, ())), **item))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=int)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1]/"local"/"diagnostics")
    args = parser.parse_args()
    for run in args.runs:
        folders = list(args.root.glob(f"ramboot-23G90-r{run}-winusb-*"))
        if len(folders) != 1:
            parser.error(f"R{run}: expected one run directory, found {len(folders)}")
        print(json.dumps(replay(folders[0])))
