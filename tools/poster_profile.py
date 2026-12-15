"""Join sampled IR3 metadata to whole GPU render passes in a motion trace."""
from bisect import bisect_right
from collections import Counter, defaultdict
import re

from driver_profile import PM4, PREFIX, STAGE, STAGE_KEYS, packet_row, stage_row
from frame_profile import POSTER, SAMPLED, STORE, owner, unique


LINK = re.compile(r"poster link v1 (\d+) (\d+) (\d+) (\d+)")
RANGE = re.compile(r"poster range v1 (\d+) (incomplete|\d+ \d+ \d+)")


def following_use(trace, job, sid):
    """The link identifies the batch's single output after the final BO merge."""
    if (not sid or job.fence not in trace.refs or trace.refs[job.fence][0] != 1 or
            not (trace.roles.get(job.fence) or {}).get(sid, 0) & STORE):
        return None
    client, roles = trace.next_single_surface(job)
    bits = (roles or {}).get(sid, 0)
    if not bits:
        return "unknown"
    if client == "compositor" and bits & SAMPLED:
        return "compositor_sampler"
    if client == "poster":
        if bits & STORE:
            return "poster_store_and_sample" if bits & SAMPLED else "poster_store"
        if bits & SAMPLED:
            return "poster_sampler"
    return "unknown"


def poster_passes(lines, trace, touches, post_us, stop=None):
    """A pass can contain more draws than the one whose program was sampled.

    Use the submission's queue time to select a cohort. The GPU duration
    belongs to the entire pass, including tile operations, even if it
    crosses an input edge. Do not add it to the containing job's time.
    """
    if not trace.jobs:
        return None
    stages, ranges, links, packets = {}, {}, {}, {}
    for line in lines:
        if "dodge: poster " not in line and "dodge: PM4 shadow " not in line:
            continue
        if not (p := PREFIX.search(line)):
            continue
        if owner(p[1]) != POSTER or p[3] != "dodge: ":
            continue
        pid = int(p[2])
        body = line[p.end():].rstrip()
        if m := PM4.fullmatch(body):
            packet_row(packets, POSTER, pid, m)
            continue
        if m := STAGE.fullmatch(body):
            stage_row(stages, pid, m)
            continue
        if m := LINK.fullmatch(body):
            tag, fence, draws, sid = map(int, m.groups())
            if not 0 < fence < 1 << 27 or not 0 < draws <= 0xffffffff or sid > 0xffffffff:
                raise ValueError("invalid poster pass link")
            unique(links, (pid, tag), (fence, draws, sid))
        elif m := RANGE.fullmatch(body):
            tag = int(m[1])
            times = None if m[2] == "incomplete" else tuple(map(int, m[2].split()))
            if times and (not times[0] or times[1] + times[2] > times[0]):
                raise ValueError("invalid poster pass durations")
            unique(ranges, (pid, tag), times)
        else:
            continue
        if not 1 <= tag <= 262144 or (tag > 32 and tag % 509):
            raise ValueError("invalid poster sample tag")
    if not links:
        return None

    downs = [t.down for t in touches]
    grouped = defaultdict(list)
    for key, (fence, draws, sid) in links.items():
        if fence in trace.by_fence:
            grouped[fence].append((key, draws, sid))
    missing, samples = Counter(), []
    for fence, rows in sorted(grouped.items()):
        job = trace.by_fence[fence]
        if job.client != POSTER or len(rows) > 4 or len({r[0][0] for r in rows}) != 1:
            raise ValueError("poster samples inconsistent with submission")
        index = bisect_right(downs, job.queued) - 1
        if index < 0 or job.queued >= touches[index].up + post_us:
            continue
        touch = touches[index]
        phase = "post" if job.queued >= touch.up else "hold" if stop and job.queued >= stop else "touch"
        duration = sum(ranges[key][0] for key, _, _ in rows if ranges.get(key))
        # Different counters truncate to microseconds at the two job edges.
        # A discordant clock or overlapping ranges cannot support attribution.
        if duration > (job.end - job.start + 2) * 1000:
            missing["outside_job_budget"] += len(rows)
            continue
        for key, draws, sid in rows:
            if key not in stages:
                missing["missing_stage"] += 1
                continue
            if not ranges.get(key):
                missing["incomplete_range" if key in ranges else "missing_range"] += 1
                continue
            total, loads, stores = ranges[key]
            # The comparison describes this one sampled draw, even when a
            # single render-pass timestamp covers multiple draw packets.
            packet = None
            if key in packets:
                width, count, outcome = packets[key]
                if count != stages[key][2]:
                    raise ValueError("packet and fragment disagree on draw length")
                packet = {"index_bytes": width, "result": outcome}
            samples.append({
                "contact": index + 1, "queued_during": phase, "queued_us": job.queued - touch.down,
                "fence": fence, "draws_in_pass": draws, "pass_ns": total,
                "tile_load_ns": loads, "tile_store_ns": stores,
                "stage_sample": dict(zip(STAGE_KEYS, stages[key], strict=True)),
                "sampled_packet": packet,
                "sampling": "first_32" if key[1] <= 32 else "periodic",
                "next_output_use": following_use(trace, job, sid),
            })
    return {"linked_passes": samples, "excluded": dict(missing)}
