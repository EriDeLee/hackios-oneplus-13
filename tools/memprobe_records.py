"""Checked console records emitted by uefi/probe/DodgeProbe.h."""
from collections import defaultdict
from itertools import combinations
import re
import zlib


STAGES = {
    1: "DXE dispatcher entered",
    2: "RAM registration entered",
    3: "RAM registration returned",
    4: "EFI map after RAM registration",
    5: "DXE dispatcher returned",
    6: "BDS platform entry",
    7: "before console setup",
    8: "after console setup, before graphics setup",
    9: "stage 0 entered, before watchdog setup",
    10: "about to start loader.efi",
    11: "loader.efi entered",
    12: "EFI map before USB",
    13: "starting USB",
    14: "USB initialization returned success",
    15: "EFI map after USB initialization",
    16: "first fastboot reply sent",
    17: "EFI map after first fastboot reply",
    18: "USB initialization failed",
}
MAPS = {4, 12, 15, 17}
COPIES, FRAME, BODY = 7, 89, 43
ALIGN = 32 << 20
TARGET = 13 << 30


def prefix(trial, stage):
    return f"DGP1:{trial}:{stage:02x}:".encode("ascii")


def seed(trial, stage, lane):
    return prefix(trial, stage) + str(lane).encode() + b":" + b"." * 42 + f":E{255-lane:02x}".encode()


def anchors(trial):
    return [trial[i:i + 8].encode("ascii") for i in range(0, 32, 8)]


def candidate_offsets(trial, hits):
    parts = anchors(trial)
    candidates = defaultdict(set)
    for offset, found in hits:
        for i, part in enumerate(parts):
            if found == part:
                start = offset - 5 - 8 * i
                if start >= 0:
                    candidates[start].add(i)
    return sorted(start for start, matches in candidates.items() if len(matches) >= 2)


def records_in(data, trial):
    hits = ((m.start(), part) for part in set(anchors(trial)) for m in re.finditer(part, data))
    return [data[p:p + FRAME] for p in candidate_offsets(trial, hits) if p + FRAME <= len(data)]


def checked(trial, stage, body):
    if not re.fullmatch(b"X[012][0-9a-f]{40}", body):
        return None
    if zlib.crc32(prefix(trial, stage) + body[:34]) != int(body[34:], 16):
        return None
    status, base, size = int(body[1:2], 16), int(body[2:18], 16), int(body[18:34], 16)
    if stage in MAPS and status == 0:
        if (base | size) % ALIGN or base + size >= 1 << 64 or (size == 0 and base != 0):
            return None
    return status, base, size


def bit_majority(bodies):
    limit = len(bodies) // 2
    return bytes(sum(1 << bit for bit in range(8) if sum((b[i] >> bit) & 1 for b in bodies) > limit)
                 for i in range(42))


def decode(trial, frames):
    """Only distinct replica numbers vote. Unknown or contradictory data has no value."""
    groups = defaultdict(lambda: defaultdict(set))
    valid = defaultdict(set)
    for row in set(frames):
        if len(row) != FRAME or not 48 <= row[41] < 48 + COPIES:
            continue
        # Keep the trial binding even if a caller supplies pre-extracted frames.
        if sum(row[5 + 8*i:13 + 8*i] == part for i, part in enumerate(anchors(trial))) < 2:
            continue
        lane = row[41] - 48
        if row[-4:] != f":E{255-lane:02x}".encode():
            continue
        body = row[BODY:BODY + 42]
        if body.count(b".") > 10:
            continue
        # A bit flip in the printed stage must not relabel an intact checked body.
        stages = [s for s in STAGES if checked(trial, s, body) is not None]
        if len(stages) == 1:
            stage = stages[0]
            valid[stage].add(body)
        elif re.fullmatch(b"[0-9a-f]{2}", row[38:40]):
            stage = int(row[38:40], 16)
        else:
            continue
        if stage in STAGES:
            groups[stage][lane].add(body)

    results = {}
    for stage, lanes in sorted(groups.items()):
        votes = [next(iter(v)) for v in lanes.values() if len(v) == 1]
        proven = set(valid[stage])
        supported = {b for b in proven if votes.count(b) >= 2}
        for count in range(3, len(votes) + 1, 2):
            for subset in combinations(votes, count):
                if not any(b.startswith(b"X") for b in subset):
                    continue
                candidate = bit_majority(subset)
                if checked(trial, stage, candidate) is not None:
                    proven.add(candidate)
                    supported.add(candidate)
        if len(proven) != 1:
            results[stage] = ("conflict" if proven else "damaged", None)
            continue
        body = proven.pop()
        if stage in MAPS and body not in supported:
            results[stage] = ("only one checked replica", None)
        else:
            results[stage] = ("checked", checked(trial, stage, body))
    return results


def report(trial, frames):
    result = decode(trial, frames)
    if not result:
        print("No firmware record verified; the last stage and EFI memory are unknown.")
    for stage, (quality, value) in result.items():
        name = STAGES[stage]
        if value is None:
            print(f"{stage:02x} {name}: {quality}; no usable result")
            continue
        status, base, size = value
        if status:
            print(f"{stage:02x} {name}: error {status}, detail {base:#x}")
        elif stage in MAPS:
            fits = "fits" if size >= TARGET else "does not fit"
            print(f"{stage:02x} {name}: [{base:#x}, {base+size:#x}), {size >> 20} MiB; "
                  f"13 GiB {fits} in this snapshot (not allocated)")
        else:
            print(f"{stage:02x} {name}: reached")
    return any(value is not None for _, value in result.values())
