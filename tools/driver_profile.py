"""Summarize a single A830 log, without attributing untimed samples to gestures."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from frame_profile import COMPOSITOR, POSTER, owner, unique
from gesture_timing import join_snapshots


PREFIX = re.compile(r"\[([\w.]+) (\d+)\]:? (dodge: |annibaledrm\[\2\]: )")
SCHEDULE = re.compile(
    r"IR3 schedule ([01]) instructions (\d+)/(\d+) nops (\d+)/(\d+) ss (\d+)/(\d+) "
    r"sy (\d+)/(\d+) single (\d+)/(\d+) cost (\d+) us")
LOOP = re.compile(r"IR3 loop (?:v1|v2 ([01]) ([01])) ((?:\d+ ){12}\d+)")
PM4 = re.compile(r"PM4 shadow v1 (\d+) ([0124]) (\d+) ([0-3])")
PACKET_RESULTS = ("skipped", "matched", "different", "unreadable")
ICON_DRAW = re.compile(r"icon draw v1 (\d+) (\d+) (\d+) (\d+)")
EXPIRY = re.compile(r"icon expiry v1 ([01]) (\d+) (\d+) (\d+) (\d+)")
MESH = re.compile(r"AIR mesh 512 u16 (\d+) indices (\d+) total (\d+) peak (\d+) us")
STAGE = re.compile(
    r"poster stage (\d+) (\d+)x(\d+) count (\d+) instructions (\d+) nops (\d+) preamble (\d+) "
    r"regs (\d+) width (\d+) tex (\d+) sfu (\d+) ss (\d+) sy (\d+)")
STAGE_KEYS = ("width", "height", "elements", "instructions", "nops", "preamble", "regs",
              "wave", "texture", "sfu", "ss_estimate", "sy_estimate")
BIND = re.compile(r"AIR stages 8192 vertex (\d+) direct (\d+) plain (\d+)")
FRAGMENTS = re.compile(r"compact fragments 8192 bound (\d+) sampled (\d+)")
LAYOUT = re.compile(
    r"AIR native 8192 masked (\d+) shader (\d+) eligible (\d+) bound (\d+) initialized (\d+) "
    r"fp16 (\d+) imported (\d+) views (\d+)")
QUERY = re.compile(r"Metal memory queries (\d+) active (\d+) KiB")
RETRY = re.compile(r"surface close retries (\d+)")
COLD = re.compile(r"cold images v1 ((?:\d+ ){7}\d+) us")
TALLY = re.compile(r"calls in (\d+) ms, selector:calls/us((?: 0x[0-9a-f]+:\d+/\d+)+)")
SELECTORS = {0x09: "close", 0x42: "allocate", 0x43: "describe", 0x46: "submit",
             0x47: "wait", 0x7c: "caller_memory", 0x7e: "surface", 0xf0: "map", 0xf1: "unmap"}


def schedule_row(stats, m):
    take, ia, ib, na, nb, sa, sb, ya, yb, wa, wb, us = map(int, m.groups())
    if (not 384 <= ia <= 3072 or na > ia or nb > ib or ya < 32 or
            (take and (ib > ia or nb > na or ia - na != ib - nb or
                       sb > sa or yb > ya or wb > wa or na - nb + sa - sb + ya - yb < 4))):
        raise ValueError("inconsistent IR3 schedule report")
    stats["reported"] += 1
    stats["adopted"] += take
    stats["extra_compile_us"] += us
    stats["max_extra_us"] = max(stats["max_extra_us"], us)
    if take:
        stats["nops_removed"] += na - nb
        stats["ss_estimate_reduction"] += sa - sb
        stats["sy_estimate_reduction"] += ya - yb
        stats["single_estimate_reduction"] += wa - wb


def stage_row(samples, pid, m):
    seq, *fields = map(int, m.groups())
    width, height, _, instructions, nops, _, _, wave, tex, sfu, _, _ = fields
    if (not 1 <= seq <= 262144 or (seq > 32 and seq % 509) or not width or not height or
            wave != 64 or not instructions or nops + tex + sfu > instructions):
        raise ValueError("inconsistent A830 fragment sample")
    unique(samples, (pid, seq), tuple(fields))


def tallies(stats, m):
    # The shim swaps counters out of its table at each report. An absent
    # selector is different from a missing window. Calls may overlap.
    seen = set()
    for field in m[2].split():
        selector, values = field.split(":")
        key = int(selector, 16)
        count, cost = map(int, values.split("/"))
        if key > 255 or key in seen or not count:
            raise ValueError("bad driver call tally")
        seen.add(key)
        if key in SELECTORS:
            row = stats.setdefault(SELECTORS[key], Counter())
            row["calls"] += count
            row["us"] += cost
    stats["windows"] = stats.get("windows", 0) + 1


def cold_stats(samples):
    if not samples:
        return None
    out = Counter(reports=len(samples))
    for pages, seen, idle, cold, dropped, kib, us in samples.values():
        out["unknown_pressure"] += pages == 0xffffffff
        out["below_384_mib"] += pages < 384 * 64
        out["max_examined"] = max(out["max_examined"], seen)
        out["max_sampled_idle_kib"] = max(out["max_sampled_idle_kib"], idle)
        out["max_sampled_cold_kib"] = max(out["max_sampled_cold_kib"], cold)
        out["returned_objects"] += dropped
        out["returned_kib"] += kib
        out["reported_cost_us"] += us
        out["max_cost_us"] = max(out["max_cost_us"], us)
    return dict(out)


def loop_row(client, m):
    enabled, taken = int(m[1] or 0), int(m[2] or 0)
    values = list(map(int, m[3].split()))
    row = {"client": client, "extra_compile_us": values[-1]}
    if m[1] is not None:
        row.update(eligible=bool(enabled), adopted=bool(taken))
    for i, name in enumerate(("original", "candidate" if enabled else "diagnostic_only")):
        total, nops = values[2 * i:2 * i + 2]
        body_ops, padding, ss, sy = values[4 + 4 * i:8 + 4 * i]
        if not padding <= body_ops <= total or not padding <= nops <= total:
            raise ValueError("invalid single-loop program counts")
        row[name] = {"instructions": total, "nops": nops, "loop_instructions": body_ops,
                     "loop_nops": padding, "loop_ss_estimate": ss, "loop_single_sy_estimate": sy}
    old, na, new, nb, body_a, pa, sa, ya, body_b, pb, sb, yb, _ = values
    if ((enabled and client != POSTER) or (taken and (
            not enabled or pa - pb < 8 or na - nb < pa - pb or old - na != new - nb or
            body_a - pa != body_b - pb or sb > sa or yb > ya))):
        raise ValueError("inconsistent loop selection")
    return row


def packet_row(packets, client, pid, m):
    seq, width, count, outcome = map(int, m.groups())
    if (client != POSTER or not 1 <= seq <= 262144 or (seq > 32 and seq % 509) or
            count > 0xffffffff or (outcome and (width == 1 or not count or count % 3))):
        raise ValueError("invalid packet sample")
    unique(packets, (pid, seq), (width, count, PACKET_RESULTS[outcome]))


def packet_stats(packets, samples):
    groups = defaultdict(Counter)
    for key, (width, count, outcome) in packets.items():
        if key in samples and samples[key][2] != count:
            raise ValueError("packet and fragment disagree on draw length")
        group = groups[width, count]
        group[outcome] += 1
        if key not in samples:
            group["missing_stage"] += 1
    return [dict(index_bytes=width, elements=count, **counts)
            for (width, count), counts in sorted(groups.items())]


def icon_record(draws, expiry, client, pid, body):
    if m := ICON_DRAW.fullmatch(body):
        commit, tid, start, end = map(int, m.groups())
        if client != "iconservicesagent" or not tid or not start or end - start < 24000:
            raise ValueError("invalid icon draw interval")
        unique(draws, (pid, tid, start), (end, commit))
    elif m := EXPIRY.fullmatch(body):
        idle, count, tid, start, end = map(int, m.groups())
        if (client != "iconservicesagent" or not tid or not start or end < start or
                not count or (idle and count > 16)):
            raise ValueError("invalid icon expiry interval")
        unique(expiry, (pid, tid, start), (end, idle, count))
    else:
        return False
    return True


def icon_records(lines):
    draws, expiry = {}, {}
    for line in lines:
        if "dodge: icon " not in line or not (p := PREFIX.search(line)) or p[3] != "dodge: ":
            continue
        icon_record(draws, expiry, owner(p[1]), int(p[2]), line[p.end():].rstrip())
    return draws, expiry


def icon_intervals(draws, expiry):
    # Both reports use the same 24 MHz Mach timebase. Only a completed
    # synchronous retire on this thread, wholly inside this draw, counts.
    by_caller = defaultdict(list)
    for (pid, tid, start), (end, idle, count) in expiry.items():
        if not idle:
            by_caller[pid, tid].append((start, end, count))
    last = {}
    for (pid, tid, start), (end, commit) in sorted(draws.items(), key=lambda r: r[0][2]):
        if start < last.get((pid, tid), 0):
            raise ValueError("overlapping icon draws on one thread")
        last[pid, tid] = end
        closes = []
        previous = start
        for a, b, count in sorted(by_caller[pid, tid]):
            if start <= a and b <= end:
                if a < previous:
                    raise ValueError("overlapping synchronous close records")
                previous = b
                closes.append((a, b, count))
        yield start, end, commit, closes


def icon_stats(draws, expiry):
    if not draws and not expiry:
        return None
    batches = defaultdict(Counter)
    for (_, _, start), (end, idle, count) in expiry.items():
        totals = batches["idle_slice" if idle else "synchronous_close"]
        totals.update(batches=1, buffers=count, ticks=end-start)
        totals["max_ticks"] = max(totals["max_ticks"], end-start)
    for group in batches.values():
        group["us"] = round(group.pop("ticks") / 24, 3)
        group["max_us"] = round(group.pop("max_ticks") / 24, 3)
    rows = [{"commit": commit, "draw_us": round((end - start) / 24, 3),
             "observed_close_us": round(sum(b - a for a, b, _ in closes) / 24, 3),
             "observed_buffers": sum(count for _, _, count in closes)}
            for start, end, commit, closes in icon_intervals(draws, expiry)]
    return {"expiry": dict(batches), "draws_at_least_1ms": rows}


def report(lines):
    schedule, drm = defaultdict(Counter), defaultdict(dict)
    loop_trials = []
    mesh, bind, layout, fragments = Counter(), Counter(), Counter(), Counter()
    samples, queries, trims, retries = {}, {}, {}, Counter()
    packets, draws, expiry = {}, {}, {}
    partial = Counter()
    for line in lines:
        if not (p := PREFIX.search(line)):
            continue
        client = owner(p[1])
        pid = int(p[2])
        body = line[p.end():].rstrip()
        if p[3].startswith("annibaledrm"):
            if m := TALLY.fullmatch(body):
                tallies(drm[client], m)
            elif body.startswith("calls in "):
                partial["tally"] += 1
        elif m := SCHEDULE.fullmatch(body):
            schedule_row(schedule[client], m)
        elif m := LOOP.fullmatch(body):
            loop_trials.append(loop_row(client, m))
        elif m := PM4.fullmatch(body):
            packet_row(packets, client, pid, m)
        elif body.startswith(("icon expiry ", "icon draw ")):
            if not icon_record(draws, expiry, client, pid, body):
                partial["driver"] += 1
        elif m := MESH.fullmatch(body):
            u16, indices, total, peak = map(int, m.groups())
            if (client != POSTER or u16 > 512 or indices < 4096 * 512 or
                    not peak <= total <= peak * 512):
                raise ValueError("inconsistent poster mesh group")
            mesh.update(draws=512, u16=u16, u32=512 - u16, indices=indices, total_us=total)
            mesh["peak_us"] = max(peak, mesh["peak_us"])
        elif m := STAGE.fullmatch(body):
            if client != POSTER:
                raise ValueError("wrong client for poster stage")
            stage_row(samples, pid, m)
        elif m := BIND.fullmatch(body):
            vertex, direct, plain = map(int, m.groups())
            if client != COMPOSITOR or not direct <= vertex <= 8192 or plain > 8192:
                raise ValueError("inconsistent AIR binding group")
            bind.update(draws=8192, vertex=vertex, direct=direct, plain=plain)
        elif m := FRAGMENTS.fullmatch(body):
            bound, sampled = map(int, m.groups())
            if client != COMPOSITOR or not sampled <= bound <= 8192:
                raise ValueError("inconsistent compositor fragment bindings")
            fragments.update(draws=8192, compact=bound, with_texture=sampled)
        elif m := LAYOUT.fullmatch(body):
            masked, shader, eligible, bound, initialized, fp16, imported, views = map(int, m.groups())
            if (client != COMPOSITOR or not bound <= eligible <= shader <= masked <= 8192 or
                    max(initialized, fp16, imported, views) > 8192):
                raise ValueError("inconsistent native attachment group")
            layout.update(draws=8192, masked=masked, shader=shader, eligible=eligible, bound=bound,
                          initialized=initialized, fp16=fp16, imported=imported, views=views)
        elif m := QUERY.fullmatch(body):
            seq, kib = map(int, m.groups())
            if client != COMPOSITOR or not seq or seq & (seq - 1):
                raise ValueError("invalid Metal query milestone")
            unique(queries, (pid, seq), kib)
        elif m := RETRY.fullmatch(body):
            seq = int(m[1])
            if not seq or seq & (seq - 1):
                raise ValueError("invalid surface retry milestone")
            retries[client] = max(retries[client], seq)
        elif m := COLD.fullmatch(body):
            seq, pages, seen, idle, cold, count, kib, us = map(int, m[1].split())
            if (client != COMPOSITOR or not 1 <= seq <= 128 or pages > 0xffffffff or
                    (pages >= 384 * 64 and (seq > 1 or seen)) or seen > 64 or count > 4 or
                    not 1024 * count <= kib <= min(cold, 8192, count * 7168) or
                    cold > idle or idle > seen * 7168 or (count and (seen <= count or idle <= kib))):
                raise ValueError("inconsistent cold image report")
            unique(trims, (pid, seq), (pages, seen, idle, cold, count, kib, us))
        elif body.startswith(("IR3 schedule ", "IR3 loop ", "PM4 shadow ",
                              "AIR mesh ", "poster stage ", "AIR stages ", "AIR native 8192 ", "compact fragments ",
                              "Metal memory queries ", "surface close retries ", "cold images v1 ")):
            partial["driver"] += 1
    if mesh:
        mesh["mean_us"] = round(mesh["total_us"] / mesh["draws"], 3)
    # Keep the dense startup sample separate from periodic sampling. Two
    # different programs may have exactly the same compiler statistics.
    groups = defaultdict(Counter)
    for (_, seq), shape in samples.items():
        groups[shape]["first_32" if seq <= 32 else "periodic"] += 1
    return {
        "scope": "logged records only; CPU call durations can overlap",
        "driver_calls": dict(drm),
        "ir3_comparisons": dict(schedule),
        "ir3_loop_trials": loop_trials,
        "pm4_shadow": packet_stats(packets, samples),
        "icon_service": icon_stats(draws, expiry),
        "poster_mesh": dict(mesh) or None,
        "poster_stage_shapes": [dict(zip(STAGE_KEYS, shape, strict=True), **counts)
                                for shape, counts in sorted(groups.items())],
        "compositor_bindings": dict(bind) or None,
        "fragment_bindings": dict(fragments) or None,
        "native_two_target_draws": dict(layout) or None,
        "compositor_memory": {"query_milestone": max(seq for _, seq in queries),
                              "max_sampled_active_kib": max(queries.values())} if queries else None,
        "close_retry_milestone": dict(retries),
        "cold_images": cold_stats(trims),
        "incomplete_lines": dict(partial),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--next", type=Path, action="append", default=[])
    args = parser.parse_args()
    text = join_snapshots(p.read_text("utf-8", errors="replace").splitlines() for p in [args.log, *args.next])
    print(json.dumps(report(text), indent=2))
