"""Compare ordered contacts from two runs of one fixed action or gesture."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

import gesture_timing as timing
from motion_profile import motion


def paired(rows, value):
    """Only matched observations contribute to either median or the delta."""
    values = [(value(a), value(b)) for a, b in rows]
    both = [(a, b) for a, b in values if a is not None and b is not None]
    return {
        "pairs": len(both),
        "missing_before": sum(a is None for a, _ in values),
        "missing_after": sum(b is None for _, b in values),
        "before": median(a for a, _ in both) if both else None,
        "after": median(b for _, b in both) if both else None,
        "median_change": median(b - a for a, b in both) if both else None,
    }


def section(rows):
    result = {key: paired(rows, lambda item: item[key])
              for key in ("duration_us", "transfers", "first_us", "second_us", "longest_us", "edge_gap_us")}
    for index, name in enumerate(("before_totals", "after_totals")):
        items = [row[index] for row in rows]
        result[name] = {
            "empty": sum(not s["transfers"] for s in items),
            "internal_gaps": sum(s["internal_gaps"] for s in items),
            "at_least_12ms": sum(s["at_least_12ms"] for s in items),
            "at_least_25ms": sum(s["at_least_25ms"] for s in items),
            "at_least_50ms": sum(s["at_least_50ms"] for s in items),
            "max_internal_us": max((s["longest_us"] for s in items if s["internal_gaps"]), default=None),
        }
    return result


def opening_order(rows):
    """Keep a first-use penalty on the second reveal out of the later baseline."""
    result = {}
    for name, subset in (("first", rows[:1]), ("second", rows[1:2]), ("later", rows[2:])):
        if not subset:
            continue
        entry = {"contacts": len(subset)}
        for key in ("across_lift", "longest_from_320ms"):
            pairs = [(a.get("pull_end", {}).get(key, {}), b.get("pull_end", {}).get(key, {}))
                     for a, b in subset]
            summary = {field: paired(pairs, lambda r: r.get(field))
                       for field in ("interval_us", "begin_relative_us", "after_lift_us")}
            summary["before_swap_us"] = paired(pairs, lambda r: r.get("stages", {}).get("before_swap_us"))
            summary["record_before_swap_us"] = paired(
                pairs, lambda r: r.get("before_swap_commits", {}).get("observed_us", {}).get("record"))
            for i, side in enumerate(("before", "after")):
                observed = [p[i]["interval_us"] for p in pairs if p[i]]
                summary[side + "_at_least_50ms"] = sum(t >= 50000 for t in observed)
            entry[key] = summary
        result[name] = entry
    return result


def compare(before, after):
    if before["request"] != after["request"] or before["post_us"] != after["post_us"]:
        raise ValueError("different requests or post-release windows")
    if (before["observer_markers"] != after["observer_markers"] or
            (before["access"] is None) != (after["access"] is None)):
        raise ValueError("different observer coverage")
    groups = defaultdict(list)
    for i, (a, b) in enumerate(zip(before["actions"], after["actions"], strict=True), 1):
        if (a["contact"] != i or b["contact"] != i or ("hold" in a) != ("hold" in b) or
                a.get("direction") != b.get("direction") or a.get("first_in_direction") != b.get("first_in_direction")):
            raise ValueError("contact order, hold or direction mismatch")
        if ("first_submission" in a) != ("first_submission" in b):
            raise ValueError("cannot compare a GPU timeline against a timing-only capture")
        if "direction" in a:
            key = a["direction"] + ("_first" if a["first_in_direction"] else "_repeat")
        elif len(before["actions"]) == 1:
            key = "single"
        else:
            key = "first" if i == 1 else "repeat"
        groups[key].append((a, b))

    summaries = {}
    for key, rows in groups.items():
        one = rows[0][0]
        summary = {"contacts": len(rows), "input_late_us": paired(rows, lambda a: a["input_late_us"])}
        for part in ("touch", "hold", "post"):
            if part in one:
                summary[part] = section([(a[part], b[part]) for a, b in rows])
        phases = {}
        for phase in ("touch", "hold", "post", "crossing"):
            samples = [(a.get("preparation_phases", {}).get(phase, {}),
                        b.get("preparation_phases", {}).get(phase, {})) for a, b in rows]
            if any(a or b for a, b in samples):
                phases[phase] = {key: paired(samples, lambda item: item.get(key))
                                 for key in ("samples", "paging_samples", "prepare_us",
                                             "page_wait_us", "page_wait_calls", "below_wake_before")}
        if phases:
            summary["preparation_phases"] = phases
        # A completion already in flight at touch-down is not a response.
        # No matching stage record means unknown, not a negative result.
        for i, label in enumerate(("before", "after")):
            first = [pair[i]["first_transfer"] for pair in rows if pair[i]["first_transfer"] is not None]
            summary[label + "_first_transfer"] = {
                "recorded": len(first), "in_flight": sum(f["in_flight"] for f in first),
            }
        if "first_submission" in one:
            clients = sorted({name for row in rows for a in row for name in a["first_submission"]})
            summary["first_queued_us"] = {
                name: paired(rows, lambda a: a["first_submission"].get(name, {}).get("queued_us"))
                for name in clients
            }
        summaries[key] = summary
    result = {"request": before["request"], "post_us": before["post_us"], "groups": summaries}
    if "pull_first" in groups:
        result["pull_order"] = opening_order(groups["pull_first"] + groups.get("pull_repeat", []))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", choices=sorted(timing.SCENES.keys() | timing.ACTIONS.keys()))
    for side in ("before", "after"):
        parser.add_argument(side, type=Path)
        parser.add_argument(side + "_sequence", type=int)
        parser.add_argument("--" + side + "-next", type=Path, action="append", default=[])
    parser.add_argument("--post-ms", type=int)
    args = parser.parse_args()
    reports = []
    for side in ("before", "after"):
        paths = [getattr(args, side), *getattr(args, side + "_next")]
        lines = timing.join_snapshots(p.read_text("utf-8", errors="replace").splitlines() for p in paths)
        reports.append(motion(lines, getattr(args, side + "_sequence"), args.scene,
                              None if args.post_ms is None else 1000 * args.post_ms))
    print(json.dumps(compare(*reports), indent=2))
