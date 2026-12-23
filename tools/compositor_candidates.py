"""Identify repeated native function stalls and isolate matching UI pipeline records.

No device or file writes. Log records provide timing and identity, never shader bytes.
The caller must verify the training build, receipt and the four-client outbox first.
"""
from itertools import pairwise
import struct

import compositor_air as air
import gesture_timing as gt
from pipeline_seed import UI_PIPELINE_CLIENTS, pipeline_count, pipeline_seeds
from replay_interactions import action_name, classify, joined
from trial_evidence import require


def observed_interval(costs, left, right):
    """Union of intersecting samples in 24 MHz ticks, not sum of call durations."""
    spans, seen = [], {}
    for cost in costs.values():
        for start, end, key, identity in cost.samples:
            lo, hi = max(start, left * 24), min(end, right * 24)
            if lo < hi:
                require(seen.setdefault(key, identity) == identity, "conflicting specialization")
                spans.append((lo, hi))
    cursor = ticks = 0
    for lo, hi in sorted(spans):
        ticks += max(0, hi - max(cursor, lo))
        cursor = max(cursor, hi)
    return seen, {"gap_us": right-left, "calls": len(spans),
                  "observed_union_us": round(ticks/24, 3) if spans else None}


def stall_candidates(evidence):
    """Predefined comparison windows, chosen independently of the function samples."""
    lines = joined(evidence)
    costs = air.observations(lines)
    require(costs, "no compositor function observations")
    found = {}
    for seq, command in evidence.schedule.items():
        scene = action_name(seq, command, evidence.schedule)
        if scene not in ("action-home", "app-library"):
            continue
        require(scene not in found and evidence.frames.get(seq), "ambiguous or missing scene")
        (touch,), (post,), _ = gt.capture_motion(lines, seq, command, 900000)
        if scene == "action-home":
            require(len(post) >= 2, "missing Home release")
            left, right = max(pairwise(post), key=lambda pair: pair[1]-pair[0])
        else:
            require(touch.frames and post, "no pair across Library lift")
            left, right = touch.frames[-1], post[0]
        rows, stats = observed_interval(costs, left, right)
        found[scene] = (rows, dict(stats, start_from_lift_us=left-touch.up))
    require(len(found) == 2, "incomplete Home/Library comparison")
    return found


def common_stalls(captures):
    """Require identical lookup and module identities in the same phase on separate boots."""
    trials = set()
    common, reports = {}, []
    for evidence in captures:
        trial = evidence.config["trial"]
        require(trial not in trials and evidence.info["pinned"] and classify(evidence) == "diagnostic",
                "expected distinct, complete, pinned diagnostic runs")
        trials.add(trial)
        current = stall_candidates(evidence)
        reports.append({scene: row for scene, (_, row) in current.items()})
        for scene, (rows, _) in current.items():
            if scene not in common:
                common[scene] = rows
            else:
                prior = common[scene]
                require(all(prior[k] == rows[k] for k in prior.keys() & rows.keys()), "conflicting recordings")
                common[scene] = {k: v for k, v in prior.items() if k in rows}
    require(len(trials) >= 2, "one boot cannot establish recurrence")
    selected = {}
    for scene in common.values():
        for k, v in scene.items():
            require(selected.setdefault(k, v) == v, "ambiguous cross-scene identity")
    return selected, reports


def _records(blob):
    """The caller has checked all boundaries and FNV checksums via pipeline_seeds."""
    pos = 16
    while pos < len(blob):
        size, key = struct.unpack_from("<I32s", blob, pos+4)
        yield key, blob[pos:pos+size]
        pos += size


def _bindings(index):
    return {key: (pipeline, (stage, size, digest)) for key, pipeline, digest, stage, size in
            struct.iter_unpack("<32s32s32sII", index[80:])}


def extend(original, published, targets, native_logs):
    """Add only verified unlinked records needed by repeated misses.

    Keep the old four clients byte-for-byte as prefixes. Rebuild both indexes
    from the SAME independent no-replay training boot, never from the paired
    slow-frame captures. Fail if any existing lookup is displaced or changes.
    """
    before, after = pipeline_seeds(original), pipeline_seeds(published)
    require(tuple(before) == tuple(after) == UI_PIPELINE_CLIENTS, "expected two four-client UI packets")
    require(all(after[k][0].startswith(before[k][0]) for k in before), "training changed a seed prefix")
    seed, grown = before["backboardd"][0], after["backboardd"][0]
    old = _bindings(air.build_index(seed, native_logs))
    old_modules, modules = air.pipeline_modules(seed), air.pipeline_modules(grown)
    missing = {k: identity for k, identity in targets.items() if identity not in old_modules}
    require(missing, "no missing modules")
    require(all(i in modules for i in missing.values()), "missing or ambiguous training module")
    wanted = {modules[i] for i in missing.values()}
    prior = {k for k, _ in _records(seed)}
    require(not prior & wanted, "cannot replace an existing pipeline")
    records = {}
    for key, body in _records(grown):
        if key in wanted:
            require(key not in records and not struct.unpack_from("<I", body, 56)[0],
                    "duplicate or linked training pipeline")
            records[key] = body
    require(records.keys() == wanted, "missing training pipeline")
    updated = seed + b"".join(records[k] for k in sorted(records))
    require(pipeline_count(updated) == before["backboardd"][1]+len(records), "pipeline count mismatch")
    index = air.build_index(updated, native_logs)
    new = _bindings(index)
    require(all(new.get(k) == row for k, row in old.items()), "existing function displaced")
    require(all(new.get(k) == (modules[i], i) for k, i in missing.items()), "no native training match")
    require(new.keys()-old.keys() == missing.keys(), "unrelated function added to index")
    clients = [updated, *(before[k][0] for k in UI_PIPELINE_CLIENTS[1:])]
    data = struct.pack("<8s4I", b"DODGEUI1", *map(len, clients)) + b"".join(clients)
    pipeline_seeds(data)
    return data, index
