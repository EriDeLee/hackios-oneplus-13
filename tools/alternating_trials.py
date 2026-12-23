"""Compare alternating, independently verified PJZ110 timing runs. No winner by pooled FPS."""
from datetime import datetime
from statistics import median

from replay_interactions import classify, measure
from trial_evidence import gauges, one, require


def conditions(evidence):
    cfg = evidence.config
    raw = cfg["transfer_inputs"]
    args = raw["cmdline"].split()
    require({"dodge_sb=7", "dodge_perf=21", "cpus=4", "cpufreq_mhz=2500", "adreno8_speed=14",
             "metal=1", "dodge_gestures=1"} <= set(args), "different UI or system options")
    flags = sorted(k for k in args if not k.startswith("dodge_utc="))
    return (raw["kernel_sha256"], raw["system_sha256"], cfg["boot_sha256"], cfg["commit"],
            cfg["requested_scale"], cfg["gpu_max_mhz"], cfg["speed_bin"], cfg["soc_id"], cfg["soc_revision"],
            cfg["display"], cfg["adaptive_refresh"], cfg["direct_display"], tuple(flags),
            tuple(evidence.schedule.items()))


def observation(folder, evidence, meta):
    """Call after the component and receipt verifier. Never print the boot arguments."""
    name = classify(evidence)
    require(evidence.info["pinned"] and name in ("formal", "timed-interactions"), "not a complete timing run")
    require(meta["transfer_inputs"] == evidence.config["transfer_inputs"] and
            meta["kernel_build"]["commit"] == evidence.config["commit"] and
            meta["graphics_mode"] == "timed" and meta["display_proof"]["run"] > 0 and
            meta["graphics_build"] == meta["gesture_build"] == meta["air_build"], "unmatched components")
    report = measure(folder, evidence)
    require(not report.get("incomplete_release"), "missing release observation")
    config = conditions(evidence)
    before = [line for seq, lines in evidence.snapshots if not seq for line in lines]
    samples = gauges(before)
    require(samples, "no pre-contact battery telemetry")
    soc, _, temp, _ = samples[max(samples)]
    flags = ("Control initial header prepared", "Switcher Home cache requested", "Cover date pattern reused",
             "Cover lunar formatter reused", "Control initial header consumed")
    observed = tuple(any(tag in line for _, lines in evidence.snapshots for line in lines) for tag in flags)
    require(all(observed[:4]) and (name == "formal" or observed[-1]), "UI options not observed")
    renewed = bool(meta.get("renew_control_header"))
    renewal = tuple(any(tag in line for _, lines in evidence.snapshots for line in lines) for tag in
                    ("Control renewed header prepared", "Control renewed header consumed"))
    require(renewal == (renewed, renewed) and (not renewed or (name == "formal" and not observed[-1])),
            "unverified control header renewal")
    display = (meta["display_build"], meta["display_proof"]["run"], meta["display_proof"]["artifact_zip_sha256"])
    arm = (meta["graphics_build"]["artifact_zip_sha256"], meta["air_uuid"], meta["compositor_index"],
           tuple(sorted(meta["ir3_seed"].items())), renewed, meta["transfer_inputs"]["root_sha256"])
    return {"trial": evidence.config["trial"], "time": datetime.fromisoformat(one(evidence.events, "run-ack")["time"]),
            "config": (name, config, display, observed), "arm": arm, "temperature_c": temp/100,
            "charge_percent": soc/100, "peak_c": evidence.info["max_battery_c"], "actions": report["actions"]}


def _metrics(row):
    for name in ("contact_fps", "low_1_fps", "low_0_1_fps", "worst_second_fps", "worst_input_late_ms",
                 "max_edge_wait_ms", "max_first_completion_ms", "release_350_max_us", "across_lift_max_us",
                 "move_fps", "move_low_1_fps", "first_completion_us", "first_after_up_us", "input_late_us",
                 "first_new_submit_us", "first_new_completion_us", "lift_new_submit_us", "lift_new_completion_us",
                 "move_max_us", "hold_max_us", "across_stop_us", "across_lift_us", "release_max_us"):
        if row.get(name) is not None:
            yield name, row[name]
    for part, values in row.get("directions", {}).items():
        for field in ("contact_fps", "low_1_fps", "first_wait_median_ms"):
            if values.get(field) is not None:
                yield part + "_" + field, values[field]
    if "first_pull" in row:
        for field in ("first_completion_us", "first_new_submit_us", "first_new_completion_us",
                      "across_lift_us", "release_max_us"):
            if row["first_pull"][field] is not None:
                yield "first_pull_" + field, row["first_pull"][field]


def compare(rows, *, max_start_delta_c, max_peak_delta_c, max_charge_delta):
    """Keep every raw per-boot result and reject mismatches before taking paired medians."""
    require(len(rows) >= 4 and not len(rows) % 2, "at least two complete alternating pairs are required")
    require(len({r["trial"] for r in rows}) == len(rows), "reused trial")
    require(all(a["time"] < b["time"] for a, b in zip(rows, rows[1:])), "nonchronological runs")
    require(rows[0]["arm"] != rows[1]["arm"] and all(r["arm"] == rows[i % 2]["arm"]
                                                     for i, r in enumerate(rows)), "not alternating A/B")
    require(all(r["config"] == rows[0]["config"] for r in rows), "different conditions or action schedule")
    require(all(r["actions"] for r in rows), "empty measurement")
    limits = (("temperature_c", max_start_delta_c), ("peak_c", max_peak_delta_c),
              ("charge_percent", max_charge_delta))
    for name, limit in limits:
        require(limit >= 0 and max(r[name] for r in rows)-min(r[name] for r in rows) <= limit,
                "unmatched " + name)
    result = []
    for group in zip(*(r["actions"] for r in rows), strict=True):
        first = group[0]
        require(all((r["name"], r["sequence"], r.get("unscored")) ==
                    (first["name"], first["sequence"], first.get("unscored")) for r in group),
                "action or coverage mismatch")
        if first.get("unscored"):
            require(first["name"] == "left", "missing measured action")
            continue
        values = [dict(_metrics(r)) for r in group]
        require(all(values), "no measured metrics")
        report = {}
        for metric in sorted(set().union(*values)):
            raw = [v.get(metric) for v in values]
            deltas = [round(b-a, 4) for a, b in zip(raw[::2], raw[1::2]) if a is not None and b is not None]
            report[metric] = {"ordered": raw, "paired_b_minus_a": deltas,
                              "median_change": median(deltas) if len(deltas)*2 == len(rows) else None}
        result.append({"name": first["name"], "sequence": first["sequence"], "metrics": report})
    return {"pairs": len(rows)//2, "conditions": [{k: r[k] for k, _ in limits} for r in rows], "actions": result}
