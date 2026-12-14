"""Select previously measured SpringBoard specializations from a private UI seed."""
from __future__ import annotations

import hashlib
import re
import struct
from pathlib import Path

RECORD = re.compile(
    rb"say \d+ SpringBoard: dodge: AIR variant v2 (\d{1,16}) (\d{1,10}) ([125]) (\d{1,7}) "
    rb"([0-9a-f]{64}) ([0-9a-f]{64})\r?\n"
)
DOWN = re.compile(rb"say \d+ dodge-gestures: dodge-test: down-us ([1-9]\d{0,9})\r?\n")


def _modules(blob: bytes):
    """Yield only module payloads. Names, graph arrays and shape bytes aren't shaders."""
    if blob[:16] != struct.pack("<8sII", b"ANNHARV1", 1052, 0):
        raise ValueError("expected a 23G90 render pipeline seed")
    pos = 16
    while pos < len(blob):
        if len(blob) - pos < 64:
            raise ValueError("truncated pipeline header")
        magic, size = struct.unpack_from("<II", blob, pos)
        stop = pos + size - 4
        if magic != 0x48455243 or size < 64 + 1052 or stop + 4 > len(blob):
            raise ValueError("invalid pipeline record")
        vb, vn, fb, fn, linked = struct.unpack_from("<5I", blob, pos + 40)
        at = pos + 60

        def take(length):
            nonlocal at
            if length > stop - at:
                raise ValueError("invalid AIR module boundary")
            at += length
            return blob[at - length:at]

        for stage, name_len, data_len in ((1, vn, vb), (2, fn, fb)):
            take(name_len)
            yield stage, take(data_len)
        take(1052)
        for _ in range(linked):
            name_len, _, nodes = struct.unpack("<3I", take(12))
            if not 1 <= nodes <= 1024:
                raise ValueError("invalid AIR graph size")
            take(name_len)
            for _ in range(nodes):
                symbol, args, after, length = struct.unpack("<4I", take(16))
                if args > 256 or after > 256:
                    raise ValueError("invalid AIR graph input count")
                take(symbol + 4 * (args + after))
                yield 5, take(length)
        if at != stop:
            raise ValueError("trailing AIR data")
        pos = stop + 4


def variant_seeds(verified_springboard: bytes, logs: list[Path]) -> dict[str, bytes]:
    """Use complete, unambiguous native success records; never import a file from a log path."""
    if not 1 <= len(logs) <= 64:
        raise ValueError("choose 1 to 64 captures from the same training boot")
    modules = {}
    for stage, body in _modules(verified_springboard):
        if 0 < len(body) <= 1 << 20 and body.startswith((b"\xde\xc0\x17\x0b", b"BC\xc0\xde")):
            modules[stage, len(body), hashlib.sha256(body).hexdigest().encode()] = body
    matched = {}
    costs = {}
    first_down = None
    for path in logs:
        if path.stat().st_size > 2 << 20:
            raise ValueError("expected a bounded RAM boot log")
        with path.open("rb") as stream:
            for line in stream:
                down = DOWN.fullmatch(line)
                if down:
                    # The helper writes the down timestamp *after* release.
                    # Earlier snapshots may already contain the whole stall.
                    stamp = int(down[1])
                    first_down = stamp if first_down is None else min(first_down, stamp)
                    continue
                record = RECORD.fullmatch(line)
                if not record:
                    continue
                at, us, stage, size, key, digest = record.groups()
                identity = int(stage), int(size), digest
                if matched.setdefault(key, identity) != identity:
                    raise ValueError("ambiguous AIR specialization")
                costs[key, int(at)] = max(costs.get((key, int(at)), 0), int(us))
    # R94: startup occupied 32 out of 36 slots, missing 16 of 20
    # functions requested during gestures. Rank the two periods separately.
    priority = {}
    for (key, at), cost in costs.items():
        rank = (first_down is not None and at >= first_down, cost)
        priority[key] = max(priority.get(key, rank), rank)
    selected = {}
    total = 0
    for key in sorted(matched, key=lambda k: (not priority[k][0], -priority[k][1], k)):
        body = modules.get(matched[key])
        if not body or total + len(body) > 2 << 20:
            continue
        selected[key.decode("ascii")] = body
        total += len(body)
        if len(selected) == 36:
            break
    if not selected:
        raise ValueError("no native AIR specializations matched the SpringBoard seed")
    return selected
