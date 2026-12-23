"""Join confirmed transfers to the serial A830 diagnostic timeline. No device access."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
import json
from pathlib import Path
import re
from statistics import median

import gesture_timing as timing


QUEUE = re.compile(r"tl: Q (\d+) (\S+) at (\d+): (\d+) buffers, (\d+) big, (\d+) words\s*$")
RETIRE = re.compile(r"tl: R (\d+) ctx (\d+) sub \d+ sop (\d+) eop (\d+)\s*$")
CLOCK = re.compile(r"tl: R clock ao (\d+) mach (\d+)\s*$")
SAMPLE = re.compile(r"dodge: ao (\d+) (\d+) (\d+)\s*$")
REFS = re.compile(r"dodge: refs (\d+) (\d+) (\d+) (\d+)\s*$")
ROLES = re.compile(r"dodge: roles (\d+) (incomplete|(?:\d+ ){7}\d+)\s*$")
SAMPLED, STORE, CLEARED, RESTORE, SYSMEM = 1, 2, 4, 8, 16
SOURCE = re.compile(r"dodge: source (\d+) (\d+) (\d+) (\d+) (\d+)\s*$")
SCRATCH = re.compile(r"dodge: scratch (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)\s*$")
MAP = re.compile(r"dodge: map v([12]) ((?:\d+ ){6}\d+)(?: (\d+))?\s*$")
MAP_PHASES = ("before_relock_us", "relock_us", "reserve_handle_us", "map_pages_us", "publish_finish_us")
WIRE = re.compile(r"dodge: wire v1 ((?:\d+ ){5}\d+)\s*$")
WIRE_PHASES = ("lookup_and_reap_us", "descriptor_and_retry_us", "ownership_us", "prepare_us", "after_prepare_us")
PAGING = re.compile(r"dodge: paging v1 ((?:\d+ ){10}\d+)\s*$")
ACCESS = re.compile(r"dodge: AIR access v1 ((?:\d+ ){16}\d+)\s*$")
FETCH = re.compile(r"dodge: AIR fetch v1 ((?:\d+ ){8}\d+)\s*$")
FETCH_V2 = re.compile(r"dodge: AIR fetch v2 ((?:\d+ ){14}\d+)\s*$")
FETCH_FIELDS = ("draws", "single_color", "single_sample", "first_load",
                "after_clear", "same_op", "after_write", "incomplete")
# v1 field names are retained for archived reports. Neither version
# observes Metal load actions or the values returned by the GPU.
FETCH_FIELDS_V2 = ("root_ops", "single_color", "single_color_one_sample", "first_use",
                   "after_clear", "same_op", "after_write", "incomplete",
                   "slots", "untracked_slots", "view_slots", "physical_one_sample_slots",
                   "single_first_use", "clear_in_op")
AIR_OWNER = re.compile(r"\[([^\s\]]+) (\d+)\] dodge: AIR (?:access|fetch|follow|fp16) v")
ACCESS_FIELDS = ("flushes", "incomplete", "operations", "roots", "reads", "writes",
                 "raw", "war", "waw", "pairs", "root_kib", "pair_kib",
                 "released_initialized_kib", "released_pending_zero_kib")
FP16 = re.compile(r"dodge: AIR fp16 v1 ((?:\d+ ){13}\d+)\s*$")
FP16_FIELDS = ("requests", "create_us", "plans", "planned_kib", "backed", "backed_kib", "drops",
               "dropped_kib", "failures", "back_us")
FOLLOW = re.compile(r"dodge: AIR follow v1 ((?:\d+ ){10}\d+)\s*$")
FOLLOW_FIELDS = ("follow_pairs", "next_read", "next_clear", "next_partial_write",
                 "ended_before_next_use", "follow_unknown", "follow_overflow", "follow_pending",
                 "next_read_kib", "ended_before_next_use_kib")
POSTER = "MercuryPosterExtension"
COMPOSITOR = "backboardd"


def owner(name):
    # proc_selfname may truncate. Never publish other process names or raw log text.
    for known in (POSTER, COMPOSITOR, "SpringBoard", "Preferences", "WidgetRenderer_Default",
                  "iconservicesagent", "cameracaptured"):
        if name == known or (len(name) >= 12 and known.startswith(name)):
            return known
    return "other"


def unique(table, key, value):
    if table.setdefault(key, value) != value:
        raise ValueError("conflicting trace records; check reset, wrap or mixed boots")


def surface_roles(payload):
    if payload == "incomplete":
        return None
    fields = list(map(int, payload.split()))
    roles = {}
    for i, (sid, bits) in enumerate(zip(fields[::2], fields[1::2])):
        if not sid and not bits:
            continue
        if (not 0 < sid <= 0xffffffff or sid in roles or len(roles) != i or
                not 0 < bits < 32 or (bits & (CLEARED | RESTORE | SYSMEM) and not bits & STORE)):
            raise ValueError("invalid surface role")
        roles[sid] = bits
    if not roles:
        raise ValueError("empty surface role")
    return roles


def _fetch_counts(version, match):
    seq, *counts = map(int, match[1].split())
    roots, one, single, first, clear, same, written, invalid = counts[:8]
    if (not seq or max(seq, *counts) > 0xffffffff or invalid > 64 or
            not single <= one <= roots or not clear <= written <= roots or
            first + written > roots or same > roots or (invalid == 64 and roots)):
        raise ValueError("invalid AIR framebuffer-fetch counters")
    if version == 2:
        slots, untracked, views, physical, single_first, folded = counts[8:]
        if (max(roots, views) > slots - untracked or not single <= physical <= slots or
                single_first > min(single, first) or folded > same or folded + first > roots or
                (invalid == 64 and slots)):
            raise ValueError("invalid AIR fetch coverage")
    return seq, counts


def access_records(lines):
    """Deduplicate within one compositor lifetime, before applying scene bounds."""
    groups, follow, fp16 = {}, {}, {}
    fetch = {}
    version = None
    owners = set()
    for line in lines:
        if "dodge: AIR " not in line:
            continue
        if client := AIR_OWNER.search(line):
            owners.add((client[1], int(client[2])))
            if client[1] != COMPOSITOR or not int(client[2]) or len(owners) != 1:
                raise ValueError("mixed AIR access owners")
        if "dodge: AIR fp16 " in line and (m := FP16.search(line)):
            seq, mode, *counts, peak, pending = map(int, m[1].split())
            requests, creation, plans, planned, backed, allocated, drops, dropped, failures, spent = counts
            if (not seq or mode > 1 or plans > requests or (not requests and creation) or
                    (not mode and any(counts[2:] + [peak, pending])) or
                    not 0 <= pending <= 131072 or (0 < pending < 8192) or
                    any(not 8192 * n <= size <= 49152 * n for n, size in
                        ((plans, planned), (backed, allocated), (drops, dropped))) or
                    not peak <= spent <= peak * (backed + failures)):
                raise ValueError("invalid AIR fp16 counters")
            unique(fp16, seq, (mode, counts, peak, pending))
            continue
        if "dodge: AIR fetch " in line:
            m = FETCH.search(line) or FETCH_V2.search(line)
            if not m:
                raise ValueError("malformed AIR fetch record")
            current = 1 if m.re is FETCH else 2
            if version and version != current:
                raise ValueError("mixed AIR fetch versions")
            version = current
            seq, counts = _fetch_counts(version, m)
            unique(fetch, seq, counts)
            continue
        if "dodge: AIR follow " in line and (m := FOLLOW.search(line)):
            seq, *outcomes = map(int, m[1].split())
            pairs, read, _, _, ended, _, _, pending, read_kib, ended_kib = outcomes
            if (not seq or not 1 <= pairs <= 2048 or sum(outcomes[1:8]) != pairs or pending > 64 or
                    read_kib < 8192 * read or ended_kib < 8192 * ended or
                    bool(read_kib) != bool(read) or bool(ended_kib) != bool(ended)):
                raise ValueError("invalid AIR follow counters")
            unique(follow, seq, outcomes)
            continue
        if "dodge: AIR access " not in line or not (m := ACCESS.search(line)):
            continue
        seq, begin, end, *counts = map(int, m[1].split())
        n, invalid, ops, roots, reads, writes, raw, war, waw, pairs, kib, paired = counts[:12]
        if (not seq or not 0 < begin < end or n != 64 or invalid > n or
                (invalid == n and ops) or roots > 64 * (n - invalid) or
                roots > reads + writes or max(reads, writes) > min(64, roots) * ops or
                max(raw, war) > min(reads, writes) or waw > writes or
                pairs * 2 > min(roots, writes) or pairs > reads or
                kib < roots * 8192 or paired < pairs * 8192 or paired * 2 > kib or
                bool(roots) != bool(kib) or bool(pairs) != bool(paired)):
            raise ValueError("invalid AIR access counters")
        unique(groups, seq, (begin, end, counts))
    prior_end = prior_seq = 0
    for seq, (begin, end, counters) in sorted(groups.items()):
        if begin < prior_end or (prior_seq and seq == prior_seq + 1 and begin != prior_end):
            raise ValueError("inconsistent AIR access timeline")
        prior_end, prior_seq = end, seq
        if seq in fetch:
            f = fetch[seq]
            if (f[7] != counters[1] or f[0] > counters[4] or f[3] > counters[3] or
                    f[5] > counters[5] or f[6] > counters[6] or
                    (version == 2 and f[8] > 8 * counters[2])):
                raise ValueError("AIR fetch does not match the access group")
    return groups, follow, fp16, fetch, version


def access_stats(lines, touches):
    """Only whole 64-flush groups inside a scene. Never prorate across touches."""
    groups, follow, fp16, fetch, version = access_records(lines)
    if not groups:
        if fetch:
            raise ValueError("AIR fetch without access timestamps")
        return None
    if len({row[0] for row in fp16.values()}) > 1:
        raise ValueError("mixed AIR fp16 trials")
    # A layout may live across many groups. Conserve actual layout bytes,
    # not BO cache bucket sizes. Never infer a release in a missing group.
    for seq, (_, counts, _, pending) in fp16.items():
        if seq == 1 or seq - 1 in fp16:
            prior = fp16[seq - 1][-1] if seq > 1 else 0
            if pending != prior + counts[3] - counts[5] - counts[7]:
                raise ValueError("unbalanced AIR fp16 timeline")
    scene, contact = Counter(), Counter()
    fp16_rows, fetch_rows = [], []
    prior_end = prior_seq = missing = boundary = 0
    downs = [t.down for t in touches]
    for seq, (begin, end, counts) in sorted(groups.items()):
        if prior_seq and prior_end >= downs[0] and begin <= touches[-1].up:
            missing += seq - prior_seq - 1
        prior_end, prior_seq = end, seq
        if end <= downs[0] or begin >= touches[-1].up:
            continue
        if begin < downs[0] or end > touches[-1].up:
            boundary += 1
            continue
        values = dict(zip(ACCESS_FIELDS, counts, strict=True), duration_us=end - begin)
        i = bisect_right(downs, begin) - 1
        if seq in fetch:
            fields = FETCH_FIELDS if version == 1 else FETCH_FIELDS_V2
            fetch_rows.append(dict(zip(fields, fetch[seq], strict=True), group=seq,
                                   begin_us=begin, end_us=end,
                                   contact=i + 1 if end <= touches[i].up else None))
        if seq in fp16:
            mode, counters, peak, pending = fp16[seq]
            fp16_rows.append(dict(zip(FP16_FIELDS, counters, strict=True), group=seq, begin_us=begin,
                                  end_us=end, late=bool(mode), peak_back_us=peak, pending_end_kib=pending))
        if seq in follow:
            observed = dict(zip(FOLLOW_FIELDS, follow[seq], strict=True))
            if (observed["follow_pairs"] != values["pairs"] or
                    observed["next_read_kib"] + observed["ended_before_next_use_kib"] > values["pair_kib"]):
                raise ValueError("AIR follow does not match the access group")
            values.update(observed)
        elif values["pairs"]:
            values["pairs_without_follow_record"] = values["pairs"]
        scene.update(values)
        if end <= touches[i].up:
            contact.update(values)
    report = {"scene_with_gaps": dict(scene) or None, "single_contact_groups": dict(contact) or None,
              "boundary_groups_excluded": boundary, "interior_groups_missing": missing}
    if fp16:
        report["fp16"] = fp16_rows
        report["fp16_groups_missing"] = scene["flushes"] // 64 - len(fp16_rows)
    if fetch:
        report["fetch_version"] = version
        report["fetch"] = fetch_rows
        report["fetch_groups_missing"] = scene["flushes"] // 64 - len(fetch_rows)
        report["fetch_untimed_excluded_in_trace"] = len(fetch.keys() - groups.keys())
    return report


@dataclass(frozen=True)
class Job:
    fence: int
    client: str
    queued: int
    start: int
    end: int


def clock_offset(anchors, samples):
    if len(anchors) != 1:
        raise ValueError("expected a single GPU clock correlation")
    anchor, = anchors
    if not samples:
        return anchor, {"mode": "boot anchor only", "samples": 0}
    # Each sample brackets the hardware counter read. Both clocks truncate
    # to microseconds, so allow a microsecond on either side.
    if any(hi < lo for _, lo, hi in samples):
        raise ValueError("reversed clock bracket")
    low = max(lo - ao - 1 for ao, lo, _ in samples)
    high = min(hi - ao + 1 for ao, _, hi in samples)
    if low > high:
        raise ValueError("GPU and display clocks have no common offset")
    offset = (low + high) // 2
    return offset, {"mode": "bracketed", "samples": len(samples),
                    "width_us": high - low, "boot_delta_us": offset - anchor}


class Timeline:
    def __init__(self, lines, touches):
        queued, retired, self.refs, self.sources, self.words = {}, {}, {}, {}, {}
        self.scratch, self.roles, self.mapping, self.wiring, self.paging = {}, {}, {}, {}, {}
        anchors, samples = set(), set()
        for line in lines:
            if "tl: Q " in line and (m := QUEUE.search(line)):
                unique(queued, int(m[1]), (owner(m[2]), int(m[3])))
                if int(m[5]) > int(m[4]):
                    raise ValueError("invalid GPU submission size")
                unique(self.words, int(m[1]), int(m[6]))
            elif "tl: R " in line and (m := RETIRE.search(line)):
                seq, ctx, start, end = map(int, m.groups())
                if ctx != 1 or not 0 < seq < 1 << 27:
                    raise ValueError("requires the single-context A830 profile")
                unique(retired, seq, (start, end))
            elif "tl: R clock " in line and (m := CLOCK.search(line)):
                anchors.add(int(m[2]) - int(m[1]))
            elif "dodge: ao " in line and (m := SAMPLE.search(line)):
                samples.add(tuple(map(int, m.groups())))
            elif "dodge: refs " in line and (m := REFS.search(line)):
                fence, count, mask, outside = map(int, m.groups())
                if mask >= 1 << 32 or mask.bit_count() + outside > count:
                    raise ValueError("invalid surface history")
                unique(self.refs, fence, (count, mask, outside))
            elif "dodge: roles " in line and (m := ROLES.search(line)):
                fence = int(m[1])
                if not 0 < fence < 1 << 27:
                    raise ValueError("invalid surface role fence")
                unique(self.roles, fence, surface_roles(m[2]))
            elif "dodge: source " in line and (m := SOURCE.search(line)):
                swap, end, sid, seed, fence = map(int, m.groups())
                unique(self.sources, (swap, end), (sid, seed, fence))
            elif "dodge: scratch " in line and (m := SCRATCH.search(line)):
                fence, count, missed, size, start, end = map(int, m.groups())
                if not fence or not (count or missed) or (
                    (size < 8 << 20 or not start or end - start < 1000) if count
                    else (size or start or end)
                ):
                    raise ValueError("invalid first-use allocation record")
                unique(self.scratch, fence, (count, missed, size, start, end))
            elif "dodge: map v" in line and (m := MAP.search(line)):
                fence, *marks = map(int, m[2].split())
                segments = int(m[3]) if m[3] is not None else None
                if ((m[1] == "2") != (segments is not None) or segments == 0 or
                        not 0 < fence < 1 << 27 or not marks[0] or
                        marks != sorted(marks) or marks[-1] - marks[0] < 1000):
                    raise ValueError("invalid mapping timestamps")
                unique(self.mapping, fence, (marks, segments))
            elif "dodge: wire v1 " in line and (m := WIRE.search(line)):
                fence, *marks = map(int, m[1].split())
                if not 0 < fence < 1 << 27 or not marks[0] or marks != sorted(marks):
                    raise ValueError("invalid wiring timestamps")
                unique(self.wiring, fence, marks)
            elif "dodge: paging v1 " in line and (m := PAGING.search(line)):
                fence, start, end, cpu, calls, waited, before, after, reserve, low, goal = map(int, m[1].split())
                if (not 0 < fence < 1 << 27 or not 0 < start <= end or
                        not 0 < low < goal <= 1 << 20 or max(before, after, reserve) > 1 << 20 or
                        not calls and waited or waited > end - start + 1):
                    raise ValueError("invalid paging observation")
                unique(self.paging, fence, (start, end, cpu, calls, waited, before, after, reserve, low, goal))
            elif "GPU recovery completed" in line or "dodge: GPU terminal" in line:
                raise ValueError("GPU recovery or loss in capture")

        self.jobs = []
        self.clock = None
        if not (queued or retired or anchors or samples or self.refs or self.sources or
                self.scratch or self.roles or self.mapping or self.wiring or self.paging):
            return
        offset, self.clock = clock_offset(anchors, samples)
        down, up = touches[0].down, touches[-1].up
        # Include work submitted before down and a sentinel after up.
        # Never fill holes with an assumed idle GPU or nearest submission.
        paired = queued.keys() & retired.keys()
        lo = max((i for i in paired if queued[i][1] <= down and retired[i][1] + offset <= down),
                 default=None)
        hi = min((i for i in paired if queued[i][1] > up and retired[i][0] + offset >= up),
                 default=None)
        if lo is None or hi is None or hi <= lo or hi - lo >= len(paired):
            raise ValueError("incomplete GPU coverage across contact edges")
        for fence in range(lo, hi + 1):
            if fence not in paired:
                raise ValueError(f"missing GPU submission or retirement {fence}")
            start, end = retired[fence]
            job = Job(fence, *queued[fence], start + offset, end + offset)
            roles = self.roles.get(fence)
            if roles and (job.client not in (POSTER, COMPOSITOR) or
                          (fence in self.refs and len(roles) > self.refs[fence][0]) or
                          (job.client == COMPOSITOR and any(r != SAMPLED for r in roles.values()))):
                raise ValueError("inconsistent surface role and submission")
            if not 0 < start <= end or job.queued > job.end:
                raise ValueError("inconsistent GPU timestamps")
            if fence in self.scratch and (job.client != COMPOSITOR or self.scratch[fence][-1] > job.queued):
                raise ValueError("inconsistent first-use allocation owner or time")
            if fence in self.mapping:
                marks, segments = self.mapping[fence]
                if fence not in self.scratch or self.scratch[fence][-2:] != (marks[0], marks[-1]):
                    raise ValueError("mapping timestamps do not match first-use allocation")
                if segments and segments * 4096 > self.scratch[fence][2]:
                    raise ValueError("too many physical segments in mapping")
            if fence in self.wiring:
                wire = self.wiring[fence]
                if (fence not in self.mapping or self.mapping[fence][1] is None or
                        wire[0] != self.mapping[fence][0][0] or wire[-1] > self.mapping[fence][0][1]):
                    raise ValueError("wiring timestamps outside the matching allocation")
            if fence in self.paging and (fence not in self.wiring or
                                         self.paging[fence][:2] != tuple(self.wiring[fence][-2:])):
                raise ValueError("paging observation outside the matching prepare")
            if self.jobs and (self.jobs[-1].end > job.start or self.jobs[-1].queued > job.queued):
                raise ValueError("overlapping or unordered GPU jobs")
            self.jobs.append(job)
        self.ends = [j.end for j in self.jobs]
        self.by_fence = {j.fence: j for j in self.jobs}
        self.compositor_fences = [j.fence for j in self.jobs if j.client == COMPOSITOR]

    def ending_submissions(self, row, count=3):
        """Queue history ending at the real source. Earlier entries are context, not dependencies."""
        if not self.jobs or not (source := self.sources.get((row["swap"], row["end_us"]))):
            return None
        fence = source[2]
        end = bisect_right(self.compositor_fences, fence)
        if not end or self.compositor_fences[end - 1] != fence:
            return None
        jobs = [self.by_fence[f] for f in self.compositor_fences[max(0, end - count - 1):end]]
        result = [{"fence": j.fence, "words": self.words[j.fence], "queued_us": j.queued,
                   "gpu_us": j.end - j.start, "since_previous_q_us": j.queued - jobs[i - 1].queued if i else None}
                  for i, j in enumerate(jobs)]
        return result[-count:]

    def intersect(self, start, end):
        for i in range(bisect_right(self.ends, start), len(self.jobs)):
            job = self.jobs[i]
            if job.start >= end:
                break
            us = min(end, job.end) - max(start, job.start)
            if us > 0:
                yield job, us

    def map_phases(self, fence):
        marks, _ = self.mapping[fence]
        return {key: b - a for key, a, b in zip(MAP_PHASES, marks[:-1], marks[1:], strict=True)}

    def wire_phases(self, fence):
        """Partition before_relock_us only; never add these times to their parent."""
        marks = [*self.wiring[fence], self.mapping[fence][0][1]]
        return {key: b - a for key, (a, b) in zip(WIRE_PHASES, pairwise(marks), strict=True)}

    def prepare_observation(self, fence):
        """Thread CPU and blocking vm_page_wait intervals can overlap; neither is additive."""
        start, end, cpu, calls, waited, before, after, reserve, low, goal = self.paging[fence]
        return {"prepare_us": end - start, "thread_us": cpu if cpu <= end - start + 1 else None,
                "page_wait_calls": calls, "page_wait_us": waited, "free_before": before, "free_after": after,
                "reserved_pages": reserve, "wake_pages": low, "target_pages": goal}

    def preparations(self, span):
        """Return whole calls inside the window, only for a validated first-use submission."""
        items = []
        for job in self.jobs:
            if job.fence not in self.wiring:
                continue
            start, end = self.wiring[job.fence][-2:]
            if span.down <= start <= end <= span.up:
                items.append({"fence": job.fence, "capacity_bytes": self.scratch[job.fence][2],
                              "begin_us": start, "end_us": end, "prepare_us": end - start,
                              "paging": self.prepare_observation(job.fence) if job.fence in self.paging else None})
        return sorted(items, key=lambda r: r["begin_us"])

    def history(self, job):
        """Last uses of the same surface objects, not a read/write dependency graph."""
        if job.fence not in self.refs:
            return None
        count, mask, outside = self.refs[job.fence]
        previous = []
        for bit in range(mask.bit_length()):
            if mask & (1 << bit):
                prior = self.by_fence.get(job.fence - bit - 1)
                if prior:
                    previous.append({"client": prior.client, "fence": prior.fence,
                                     "pending_us": max(0, prior.end - job.queued)})
                else:
                    outside += 1
        return {"surface_buffers": count, "previous": previous, "unresolved": outside}

    def next_single_surface(self, job):
        """Stop at the first hole in the kernel's 32-fence use history."""
        if job.fence not in self.refs or self.refs[job.fence][0] != 1:
            return "unknown", None
        for distance in range(1, 33):
            fence = job.fence + distance
            if fence not in self.refs or fence not in self.by_fence:
                break
            if self.refs[fence][1] & (1 << (distance - 1)):
                client = self.by_fence[fence].client
                who = "poster" if client == POSTER else "compositor" if client == COMPOSITOR else "other"
                return who, self.roles.get(fence)
        return "unknown", None

    def poster_references(self, start, end):
        """Next recorded user of an unambiguous single-surface poster job.

        A history bit refers to the previous use, irrespective of read or
        write. With two surfaces in that previous job its identity would
        be ambiguous. A missing record or the end of the 32-job horizon
        is unknown, never a dropped image. Charge full job durations only
        to this submission cohort, separately from clipped GPU busy time.
        """
        if not self.jobs or not self.refs:
            return None
        counts = Counter()
        for j in self.jobs:
            if j.queued >= end:
                break
            if j.queued < start or j.client != POSTER:
                continue
            if j.fence not in self.refs or self.refs[j.fence][0] != 1:
                counts["unclassified"] += 1
                continue
            counts["single"] += 1
            who, following = self.next_single_surface(j)
            counts["next_" + who] += 1
            counts["job_us_next_" + who] += j.end - j.start
            if not self.roles:
                continue
            # Both the kernel's prior-use bit and the software binding ID
            # must agree. Reuse of a numeric ID alone is not a dependency.
            roles = self.roles.get(j.fence)
            if not roles or len(roles) != 1:
                counts["source_unclassified"] += 1
                continue
            sid, role = next(iter(roles.items()))
            if not role & STORE:
                counts["source_unclassified"] += 1
                continue
            counts["source_store"] += 1
            bits = following.get(sid, 0) if following else 0
            if who == "compositor" and bits & SAMPLED:
                counts["store_to_compositor_sampler"] += 1
            elif who == "poster" and bits & STORE:
                counts["store_to_poster_store"] += 1
                if bits & CLEARED:
                    counts["poster_reclear"] += 1
                if bits & (SAMPLED | RESTORE):
                    counts["poster_input_or_restore"] += 1
            elif who == "poster" and bits & SAMPLED:
                counts["store_to_poster_sampler"] += 1
            else:
                counts["following_unclassified"] += 1
        return dict(counts)

    def contact_stats(self, touches):
        work = Counter()
        ahead = Counter()
        allocations = Counter()
        mapped = Counter()
        wired = Counter()
        paging = Counter()
        for touch in touches:
            for job, us in self.intersect(touch.down, touch.up):
                work[job.client] += us
        downs = [touch.down for touch in touches]
        for job in self.jobs:
            index = bisect_right(downs, job.queued) - 1
            if job.client != COMPOSITOR or index < 0 or job.queued > touches[index].up:
                continue
            ahead["submissions"] += 1
            if job.fence in self.scratch:
                count, missed, _, begin, end = self.scratch[job.fence]
                allocations["records"] += 1
                allocations["buffers"] += count
                allocations["overwritten"] += missed
                allocations["longest_us"] = max(allocations["longest_us"], end - begin)
                if job.fence in self.mapping:
                    mapped.update(self.map_phases(job.fence))
                    mapped["samples"] += 1
                    if job.fence in self.wiring:
                        wired.update(self.wire_phases(job.fence))
                        wired["samples"] += 1
                    if job.fence in self.paging:
                        obs = self.prepare_observation(job.fence)
                        paging["samples"] += 1
                        paging["below_wake_before"] += obs["free_before"] < obs["wake_pages"]
                        paging["with_page_wait"] += bool(obs["page_wait_calls"])
                        for key in ("prepare_us", "page_wait_calls", "page_wait_us"):
                            paging[key] += obs[key]
                        if obs["thread_us"] is not None:
                            paging["thread_samples"] += 1
                            paging["thread_us"] += obs["thread_us"]
                    segments = self.mapping[job.fence][1]
                    if segments:
                        mapped["segmented_samples"] += 1
                        mapped["physical_segments"] += segments
                        mapped["mapped_pages"] += self.scratch[job.fence][2] // 4096
            poster = [(j, us) for j, us in self.intersect(job.queued, job.start)
                      if j.client == POSTER and j.fence < job.fence]
            overlap = sum(us for _, us in poster)
            ahead["poster_us"] += overlap
            ahead["over_4ms"] += overlap > 4000
            ahead["over_one_beat"] += overlap * 120 > 1_000_000
            ahead["poster_not_started"] += any(j.start >= job.queued for j, _ in poster)
            if not poster:
                continue
            ahead["with_poster"] += 1
            ref = self.refs.get(job.fence)
            if ref is not None and any(job.fence - j.fence <= 32 and
                                       ref[1] & (1 << (job.fence - j.fence - 1)) for j, _ in poster):
                ahead["prior_surface_match"] += 1
            elif ref is None or ref[2] or job.fence - poster[0][0].fence > 32:
                ahead["prior_surface_unknown"] += 1
            else:
                ahead["no_direct_match"] += 1
        duration = sum(t.up - t.down for t in touches)
        frames = sum(len(t.frames) for t in touches)
        if mapped:
            # One longest first-use sample per submission. Concurrent
            # allocators can overlap, so these are not wall-clock stalls.
            allocations["longest_per_submit_phases"] = dict(mapped)
        if wired:
            allocations["inside_before_relock"] = dict(wired)
        if paging:
            allocations["inside_prepare"] = dict(paging)
        return {
            "clock": self.clock,
            "paired": sum(touches[0].down <= j.queued <= touches[-1].up for j in self.jobs),
            "contact_gpu_us": dict(work),
            "contact_busy_pct": round(sum(work.values()) * 100 / duration, 2),
            "gpu_us_per_transfer": round(sum(work.values()) / frames, 2) if frames else None,
            "compositor": dict(ahead),
            "first_use": dict(allocations) if allocations else None,
        }

    def describe(self, row, clipped):
        ready = row["end_us"] - row["transfer_us"] - row["launch_us"]
        start = ready - clipped["gpu_wait_us"]
        work = Counter()
        for job, us in self.intersect(start, ready):
            work[job.client] += us
        info = {"during_wait_us": dict(work), "unassigned_us": ready - start - sum(work.values()),
                "source": None}
        origin = self.sources.get((row["swap"], row["end_us"]))
        if origin:
            sid, seed, fence = origin
            job = self.by_fence.get(fence)
            if not job:
                return info
            if not sid or job.queued > ready or job.end > ready + self.clock.get("width_us", 0) + 1:
                raise ValueError("source fence inconsistent with frame readiness")
            info["source"] = {"sid": sid, "seed": seed, "fence": fence, "client": job.client,
                              "gpu_us": job.end - job.start, "eop_to_ready_us": ready - job.end,
                              "queue_to_start_us": job.start - job.queued,
                              "history": self.history(job)}
            # Only a direct source match establishes first use in this
            # submission. This is temporal overlap, not a causal latency sum.
            if fence in self.scratch:
                count, missed, size, begin, end = self.scratch[fence]
                prev = row["end_us"] - row["interval_us"]
                stop = prev + clipped["before_swap_us"]
                info["source"]["first_use"] = {
                    "buffers": count, "overwritten": missed,
                    "longest_us": end - begin if count else None,
                    "capacity_bytes": size if count else None,
                    "pre_swap_overlap_us": max(0, min(stop, end) - max(prev, begin)) if count else None,
                }
                if fence in self.mapping:
                    info["source"]["first_use"]["phases"] = self.map_phases(fence)
                    if fence in self.wiring:
                        info["source"]["first_use"]["inside_before_relock"] = self.wire_phases(fence)
                    if fence in self.paging:
                        info["source"]["first_use"]["inside_prepare"] = self.prepare_observation(fence)
                    segments = self.mapping[fence][1]
                    if segments:
                        info["source"]["first_use"]["physical_segments"] = segments
        return info


def opening_stats(touches, tail, trace):
    """Panel pulls alternate with dismissals. A first completion may already be in flight."""
    ends = {item["end_us"] for item in tail}
    queued = [j.queued for j in trace.jobs if j.client == COMPOSITOR]
    pulls = []
    for t in touches[::2]:
        second = t.frames[1] if len(t.frames) > 1 else None
        current = {"second_us": second - t.down if second is not None else None,
                   "first_gap_in_tail": second in ends}
        if trace.jobs and second is not None:
            i = bisect_left(queued, t.down)
            current["first_submit_us"] = (queued[i] - t.down
                                          if i < len(queued) and queued[i] <= second else None)
            current["busy_us"] = sum(us for _, us in trace.intersect(t.down, second))
        pulls.append(current)
    repeats = pulls[1:]
    stats = {"first": pulls[0], "repeats": len(repeats),
             "first_gap_in_tail": sum(p["first_gap_in_tail"] for p in pulls)}
    for key in ("second_us", "first_submit_us", "busy_us"):
        values = [p[key] for p in repeats if p.get(key) is not None]
        stats[key] = {"count": len(values), "median": median(values) if values else None}
        if key == "second_us":
            stats[key]["at_least_75ms"] = sum(v >= 75000 for v in values)
    return stats


def reversal_stats(touch, trace, cycles):
    """Attribute by scheduled phase, never by the presence of a slow frame.

    The original glide traverses 125 samples in each direction at 4 ms.
    Pair the interior turns with the Today-side turns. Exclude the initial
    down and final lift from the windows, not from the score or totals.
    """
    def phase(start):
        turn, offset = divmod(start - touch.down + 30_000, 500_000)
        if not 1 <= turn < cycles * 2 or offset >= 150_000:
            return "outside"
        return "interior" if turn % 2 else "today"

    names = ("today", "interior", "outside")
    gaps = {name: [] for name in names}
    for start, gap in zip(touch.frames, touch.gaps()):
        gaps[phase(start)].append(gap)
    jobs = {name: [] for name in names}
    for job in trace.jobs:
        if job.client == COMPOSITOR and touch.down <= job.start < touch.up:
            jobs[phase(job.start)].append(job.end - job.start)
    groups = {}
    for name in names:
        durations = sorted(jobs[name])
        groups[name] = {
            "intervals": len(gaps[name]),
            "between_16_17ms": sum(16_000 <= g < 17_000 for g in gaps[name]),
            "at_least_25ms": sum(g >= 25_000 for g in gaps[name]),
            "compositor": {
                "jobs": len(durations),
                "median_us": median(durations) if durations else None,
                "p90_us": durations[(9 * len(durations) - 1) // 10] if durations else None,
                "at_least_7ms": sum(d >= 7_000 for d in durations),
            } if trace.jobs else None,
        }
    return groups


def profile(lines, sequence, scene):
    touches = timing.capture(lines, sequence, scene)
    trace = Timeline(lines, touches)
    stages = list(timing.slow_frames(lines, touches, 0))
    by_end = {s["end_us"]: s for s in stages}
    downs = [t.down for t in touches]
    gaps = [gap for touch in touches for gap in touch.gaps()]
    tail = []
    for gap, end in timing.tail_pairs(touches):
        i = bisect_right(downs, end) - 1
        frame = {"contact": i + 1, "at_us": end - gap - downs[i], "end_us": end, "gap_us": gap,
                 "stages": None, "gpu": None}
        if row := by_end.get(end):
            clipped = timing.interval_stages(row)
            frame.update(swap=row["swap"], stages=clipped)
            if trace.jobs:
                frame["gpu"] = trace.describe(row, clipped)
        tail.append(frame)
    first = {r["contact"]: r for r in timing.first_stages(lines, touches)}
    edges = [{"contact": i, "frame_count": len(t.frames),
              "first_us": t.frames[0] - t.down if t.frames else None,
              "second_us": t.frames[1] - t.down if len(t.frames) > 1 else None,
              "last_us": t.up - t.frames[-1] if t.frames else None,
              "in_flight": first.get(i, {}).get("in_flight")}
             for i, t in enumerate(touches, 1)]
    return {"scene": scene, "sequence": sequence, "summary": timing.summary(touches),
            "intervals": len(gaps), "at_least_12ms": sum(v >= 12000 for v in gaps),
            "between_16_17ms": sum(16000 <= v < 17000 for v in gaps),
            "tail_stages": timing.tail_stages(touches, stages, clip=True),
             "tail": tail, "edges": edges, "air_access": access_stats(lines, touches),
            "reversals": reversal_stats(touches[0], trace, 600 if scene == "glide-600" else 40)
                         if scene in ("glide", "glide-600") else None,
            "opening": opening_stats(touches, tail, trace) if scene.startswith(("control-", "notices-")) else None,
            "gpu": trace.contact_stats(touches) if trace.jobs else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("scene", choices=timing.SCENES)
    parser.add_argument("sequence", type=int)
    parser.add_argument("--next", action="append", type=Path, default=[])
    args = parser.parse_args()
    lines = timing.join_snapshots(p.read_text("utf-8", errors="replace").splitlines()
                                  for p in [args.log, *args.next])
    print(json.dumps(profile(lines, args.sequence, args.scene), indent=2))
