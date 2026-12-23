"""Match synchronous compositor calls to existing, independently keyed render inputs."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import struct


GAP = re.compile(r"annibalemetal\[backboardd (\d+)\]: dodge: compositor gap v1 ((?:\d+ ){8}\d+)\s*$")
RECORD = re.compile(r"annibalemetal\[backboardd (\d+)\]: dodge: record v1 ((?:\d+ ){21}\d+)\s*$")
TIME = re.compile(r"annibalemetal\[backboardd (\d+)\]: dodge: front time v1 ((?:\d+ ){7}\d+)\s*$")
KEY = re.compile(r"say (\d+) backboardd: dodge: front key v1 ((?:\d+ ){5}\d+) ([0-9a-f]{64}) ([0-9a-f]{64})\s*$")
DOWN = re.compile(r"say \d+ dodge-gestures: dodge-test: down-us ([1-9]\d{0,9})\s*$")
MAX_ENTRIES, MAX_BYTES = 128, 1 << 20


def _unique(table, key, value):
    if table.setdefault(key, value) != value:
        raise ValueError("conflicting compositor AIR records")


@dataclass(frozen=True)
class Costs:
    calls: int
    ticks: int
    candidates: int
    candidate_ticks: int
    hits: int
    samples: tuple

    def summary(self):
        return dict(native_calls=self.calls, native_us=round(self.ticks / 24, 3),
                    keyed_calls=self.candidates, keyed_us=round(self.candidate_ticks / 24, 3),
                    indexed_hits=self.hits, captured=len(self.samples),
                    captured_us=round(sum(end - start for start, end, *_ in self.samples) / 24, 3),
                    intervals_ticks=[(start, end) for start, end, *_ in self.samples])


def observations(lines):
    """The same PID, TLS serial, command number and recording edges must agree.

    A log may end before the record is published. Orphaned digests are
    never attributed by proximity. Return no shader bytes or names.
    """
    totals, keys, records, gaps, owners, results = {}, {}, {}, {}, {}, {}
    pids, epochs = set(), set()
    for line in lines:
        if "dodge: front " in line and (m := TIME.search(line)):
            commit, epoch, serial, calls, ticks, count, cost, hits = map(int, m[2].split())
            epochs.add(epoch)
            if (not commit or not serial or not (calls or hits) or count > calls or cost > ticks or
                    (not count and cost) or (not calls and ticks) or (calls == count and cost != ticks)):
                raise ValueError("invalid compositor AIR timing")
            _unique(totals, commit, (serial, calls, ticks, count, cost, hits))
            _unique(owners, serial, commit)
        elif "dodge: front " in line and (m := KEY.fullmatch(line)):
            epoch, serial, start, end, stage, length = map(int, m[2].split())
            epochs.add(epoch)
            if (not serial or start < epoch or end - start < 24000 or stage not in (1, 2) or
                    not 4 <= length <= MAX_BYTES):
                raise ValueError("invalid compositor AIR sample")
            _unique(keys.setdefault(serial, {}), start,
                    (end, bytes.fromhex(m[3]), (stage, length, bytes.fromhex(m[4]))))
        elif "dodge: record v1 " in line and (m := RECORD.search(line)):
            commit, start, end, _, *pairs = map(int, m[2].split())
            _unique(records, commit, (start, end, tuple(pairs)))
        elif "dodge: compositor gap v1 " in line and (m := GAP.search(line)):
            commit, deferred, prior, *times = map(int, m[2].split())
            _unique(gaps, commit, (deferred, prior, tuple(times)))
        else:
            continue
        pids.add(int(m[1]))
    if not (totals or keys):
        return results
    if len(pids) != 1 or 0 in pids or len(epochs) != 1 or 0 in epochs:
        raise ValueError("restarted compositor AIR capture")
    pid, = pids
    epoch, = epochs
    for commit, (serial, calls, ticks, count, cost, hits) in totals.items():
        if commit not in gaps or commit not in records:
            continue
        start, end, pairs = records[commit]
        deferred, prior, marks = gaps[commit]
        if (deferred or not epoch <= start < end or marks[1:3] != (start, end) or not 0 < prior <= marks[3] or
                tuple(sorted(marks)) != marks or sum(pairs[1::2]) + ticks > end - start or
                any(not n and t for n, t in zip(pairs[::2], pairs[1::2]))):
            raise ValueError("compositor AIR outside recording")
        samples = tuple((a, *v) for a, v in sorted(keys.get(serial, {}).items()))
        if len(samples) > count or sum(b - a for a, b, *_ in samples) > cost:
            raise ValueError("compositor AIR samples exceed native calls")
        cursor = start
        for a, b, *_ in samples:
            if not cursor <= a < b <= end:
                raise ValueError("overlapping or misplaced compositor AIR sample")
            cursor = b
        results[pid, commit] = Costs(calls, ticks, count, cost, hits, samples)
    return results


def pipeline_modules(seed):
    """Recompute rw_pipe_key_bytes for unlinked compositor records.

    The UI packet's record checksums are verified by pipeline_seeds.
    Do not match an embedded bitcode signature in an unrelated field.
    """
    if seed[:16] != struct.pack("<8sII", b"ANNHARV1", 1052, 0) or len(seed) > 16 << 20:
        raise ValueError("expected the 23G90 compositor pipeline seed")
    modules, names = {}, {}
    pos = 16
    while pos < len(seed):
        if len(seed) - pos < 64:
            raise ValueError("short compositor pipeline")
        magic, size, pipeline, vb, vn, fb, fn, linked = struct.unpack_from("<II32s5I", seed, pos)
        stop = pos + size
        if magic != 0x48455243 or size < 64 + 1052 + vb + vn + fb + fn or stop > len(seed):
            raise ValueError("invalid compositor pipeline boundary")
        if not linked:
            a = pos + 60
            b = a + vn + vb
            c = b + fn + fb
            if c + 1052 + 4 != stop:
                raise ValueError("invalid compositor pipeline shape")
            stages = ((1, seed[a:a + vn], seed[a + vn:b]), (2, seed[b:b + fn], seed[b + fn:c]))
            digest = hashlib.sha256()
            for body in (stages[0][2], stages[0][1], stages[1][2], stages[1][1], seed[c:c + 1052], bytes(4)):
                digest.update(struct.pack("<Q", len(body)))
                digest.update(body)
            if digest.digest() != pipeline:
                raise ValueError("compositor pipeline key mismatch")
            for stage, name, body in stages:
                if (not name or b"\0" in name or len(body) > MAX_BYTES or
                        not body.startswith((b"\xde\xc0\x17\x0b", b"BC\xc0\xde"))):
                    continue
                identity = stage, len(body), hashlib.sha256(body).digest()
                names.setdefault(identity, set()).add(name)
                modules.setdefault(identity, pipeline)
        pos = stop
    return {k: v for k, v in modules.items() if len(names[k]) == 1}


def _training(logs, modules):
    """Validate one native boot in isolation; never join serials or timestamps across boots."""
    if not 1 <= len(logs) <= 64:
        raise ValueError("use 1 to 64 logs from one compositor training run")
    lines, downs = [], []
    for path in logs:
        if path.stat().st_size > 2 << 20:
            raise ValueError("expected a bounded compositor training log")
        with path.open("rb") as f:
            for raw in f:
                if not raw.endswith(b"\n") or len(raw) > 512:
                    continue
                line = raw.decode("ascii", "replace").rstrip("\r\n")
                if "dodge: compositor AIR hits " in line or "dodge: compositor AIR ready " in line:
                    raise ValueError("compositor training contains indexed replay")
                if m := DOWN.fullmatch(line):
                    downs.append(int(m[1]))
                elif "backboardd" in line and "dodge:" in line and any(
                        rx.fullmatch(line) for rx in (KEY, TIME, RECORD, GAP)):
                    if (m := TIME.fullmatch(line)) and int(m[2].split()[-1]):
                        raise ValueError("compositor training contains indexed replay")
                    lines.append(line)
    if not downs:
        raise ValueError("compositor training requires a confirmed gesture timestamp")
    first = min(downs) * 24
    matched, elapsed = {}, {}
    for costs in observations(lines).values():
        if costs.hits:
            raise ValueError("compositor training contains indexed replay")
        for start, end, key, identity in costs.samples:
            _unique(matched, key, identity)
            if start >= first and identity in modules:
                elapsed[key] = elapsed.get(key, 0) + end - start
    selected, left = {}, MAX_BYTES
    for key in sorted(elapsed, key=lambda k: (-elapsed[k], k)):
        stage, size, digest = matched[key]
        if size <= left:
            selected[key] = struct.pack("<32s32s32sII", key, modules[matched[key]], digest, stage, size)
            left -= size
        if len(selected) == MAX_ENTRIES:
            break
    if not selected:
        raise ValueError("no complete, matching compositor AIR requests")
    epoch, = {int(m[2].split()[1]) for line in lines if (m := TIME.fullmatch(line))}
    return epoch, matched, selected


def build_index(seed: bytes, logs: list[Path], *, paired_logs: list[Path] | None = None) -> bytes:
    """Use native successes only. Both boots must resolve against the same verified pipeline bytes."""
    modules = pipeline_modules(seed)
    epoch, matched, selected = _training(logs, modules)
    if paired_logs is not None:
        other_epoch, other_matched, extra = _training(paired_logs, modules)
        if epoch == other_epoch or not selected.keys() & extra.keys():
            raise ValueError("expected separate compositor boots with shared native mappings")
        for key, identity in other_matched.items():
            _unique(matched, key, identity)
        for key, row in extra.items():
            _unique(selected, key, row)
        # Never evict a primary entry to accommodate additional observations.
        if len(selected) > MAX_ENTRIES or sum(matched[k][1] for k in selected) > MAX_BYTES:
            raise ValueError("combined compositor index exceeds the native budget")
    rows = b"".join(selected[k] for k in sorted(selected))
    return struct.pack("<8sII32s32s", b"DGFRONT1", len(seed), len(selected),
                       hashlib.sha256(seed).digest(), hashlib.sha256(rows).digest()) + rows
