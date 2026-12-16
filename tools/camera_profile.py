"""Check one PJZ110 mode-7 capture log without opening the camera or saving pixels."""
import argparse
import json
from pathlib import Path
import re

from gesture_timing import join_snapshots


FORMATS = {int.from_bytes(name.encode(), "big"): name for name in ("BGRA", "420f", "420v", "x420", "xf20", "x422")}
MEDIA = re.compile(r"say (\d+) (cameracaptured|mediaserverd): dodge: media mode7 v3 (\S+) (\d+) (\d+) (\d+)$")
TAIL = ("WM drain v1", "IFE vacant v2", "IFE detach v1", "CSID restore v1", "PHY5 parked v1",
        "CPAS stop v1", "CPAS stop v1", "CSI shutdown v2")
OPEN = ("main camera GPIO115/116", "camera standby verified", "camera receiver verified")
LIMITS = ("preview limits v2", "camera preview ready v1")
BEGIN = ("PHY5 inputs v1", "IFE domain v1", "IFE translation v1", "CSI baseline", "IFE layout v1")
SINGLE = ("CSI fabric v1", "RAW10 pixels v1", "IFE single v1", "PHY5 link v1")
RESET = "sensor reset v1"
VIDEO = "IFE video v1"
END = "IFE video end v1"
CHECK = "video check v1"
STOP = "preview stopped v1"
DONE = "IFE done v1"
BURST = "sensor burst v1"
NAMES = set((*OPEN, *LIMITS, *BEGIN, *TAIL, *SINGLE, RESET, VIDEO, END, CHECK, STOP, DONE, BURST))
LABELS = {
    OPEN[0]: {0: "id", 2: "status", 4: "step", 6: "pending", 8: "verified"},
    OPEN[1]: {1: "pending"}, OPEN[2]: {1: "pending"},
    BEGIN[1]: {0: "bank", 2: "slot", 4: "attr"},
    BEGIN[4]: {6: "WM0", 8: "header", 10: "status"},
}
FAULTS = ("WM stall", "WM fault", "WM reset failed", "CSI reset failed", "camera RX clocks still held")


def require(ok, what):
    if not ok:
        raise ValueError(f"incomplete or inconsistent {what}")


def parse(lines):
    kernel, outputs, profiles = [], [], []
    ready = draining = False
    last_sample = 0
    for line in lines:
        line = line.rstrip()
        if "dodge: media mode7 " in line:
            m = MEDIA.fullmatch(line)
            require(m and m[3] in ("profile", "delivered", "output"), "media v3 delivery")
            require(ready and int(m[1]) > 0, "preview publication")
            event = ((m[1], m[2]), m[3], *map(int, m.groups()[3:]))
            if m[3] != "profile":
                seq = event[2]
                # There must already be a checked writer sample for this
                # sequence or its current 24-frame group. The final callback
                # at the frame cap may follow the kernel's automatic close.
                group = seq if seq <= 8 else max(8, 1 + 24 * ((seq - 1) // 24))
                require(profiles and last_sample and last_sample == group, "preview callback outside writer sequence")
                require(not draining or seq == 1440, "preview callback after shutdown")
            (profiles if m[3] == "profile" else outputs).append(event)
        if not line.startswith("dodge: "):
            continue
        text = line[7:]
        require(not text.startswith(FAULTS), "camera writer or receiver")
        for name in NAMES:
            if not text.startswith(name + " "):
                continue
            values = text[len(name):].split()
            labels = LABELS.get(name, {})
            require(all(i < len(values) and values[i] == word for i, word in labels.items()), name)
            try:
                fields = tuple(int(x, 0) for i, x in enumerate(values) if i not in labels)
            except ValueError:
                raise ValueError(f"malformed {name}") from None
            require(fields and all(0 <= x < 1 << (64 if name == VIDEO and i == 3 else 32)
                                   for i, x in enumerate(fields)), name)
            if name == LIMITS[1]:
                ready = True
            if name == VIDEO:
                last_sample = fields[0]
            if name == TAIL[0]:
                draining = True
            kernel.append((name, fields))
            break
    return kernel, profiles, outputs


def pixels(values):
    require(len(values) == 7, "RAW10 sample")
    rows, unchanged, tail, low, high, mean, ok = values
    require((rows, unchanged, tail, ok) == (1488, 0, 0, 1) and
            low <= mean <= high <= 1023 and low < high, "RAW10 rows or end guard")
    return {"minimum": low, "maximum": high, "mean": mean, "mean_minus_black": mean - 64}


def delivery(profiles, outputs, frames):
    require(profiles and all(r[2:] == (7, 1984, 1488) for r in profiles), "mode-7 discovery")
    require(len(outputs) >= 4 and len(outputs) % 2 == 0, "paired preview callbacks")
    owner = outputs[0][0]
    result = []
    previous = last = 0
    for i in range(0, len(outputs), 2):
        who, event, seq, w, h = outputs[i]
        client, label, number, pf, count = outputs[i + 1]
        expected = last + 1 if last < 2 else 24 if last == 2 else last + 24
        require(who == client == owner and event == "delivered" and label == "output" and
                0 < w <= 8192 and 0 < h <= 8192 and pf in FORMATS and
                seq == number <= frames and count == expected and seq - previous >= count - last,
                "preview sequence, shape or owner")
        result.append(dict(frame=seq, delivered=count, width=w, height=h, format=FORMATS[pf]))
        previous, last = seq, count
    return {"last_confirmed_count": last, "reports": result}


def profile(lines, mode, *, historical=False):
    """Only trust complete event chains. No pooling or deduplication across boots."""
    if mode not in ("frame", "video", "preview") or historical and mode != "frame":
        raise ValueError("historical comparison is limited to single frames")
    kernel, profiles, outputs = parse(lines)
    for label, v in kernel:
        if label == END and len(v) == 11 and (v[9] or v[10] != 1):
            raise ValueError(f"camera shutdown failed after {v[0]} frames: link step {v[1]}, "
                             f"DMA step {v[2]}, writer step {v[3]}, pending {v[9]:#x}")
        if label == STOP and len(v) == 4 and v[1:] != (1, 0, 0):
            raise ValueError(f"preview stopped after {v[0]} frames: released {v[1]}, failed {v[2]}, held {v[3]}")
    events = iter(kernel)

    def take(name, count=None, expected=None):
        label, values = next(events, (None, None))
        require(label == name and (count is None or len(values) == count) and
                (expected is None or values == expected), name)
        return values

    def reset():
        ack, tries, value = take(RESET, 3)
        require(ack == 1 and 1 <= tries <= 4 and not value, "sensor reset readback")
        return tries

    def identified():
        take(OPEN[0], expected=(0x9186, 9, 11, 0, 1))
        for name in OPEN[1:]:
            take(name, expected=(1, 0))

    report = {"mode": mode, "historical": historical}
    if mode == "preview":
        report["standby_reset_reads"] = reset()
        identified()
        take(LIMITS[0], expected=(1440, 60000000, 2000000))
        take(LIMITS[1], expected=(1984, 1488, 2480, 24))
    else:
        require(not profiles and not outputs, "isolated sensor test")
    if not historical:
        take(BEGIN[0], expected=(1, 1, 1))
    bank, slot, attr = take(BEGIN[1], 3)
    require(6 <= bank < 82 and slot < 132 and attr in (0x1f000, 0x1f300), "IFE domain")
    pages = 901 if mode == "frame" else 1802
    take(BEGIN[2], expected=(9, 1, pages, 1))
    take(BEGIN[3], expected=(0, 0, 0, 0, 0))
    layout = take(BEGIN[4], 9)
    require(layout[:6] == (0x802b2240, 0x05d0009b, 2480, 14415, 0, 0) and
            layout[6] in (0, 0x50) and layout[7:] == (0, 0), "RAW10 writer layout")
    report.update(bank=bank, slot=slot, pages=pages)
    if mode == "frame":
        ok, wait, buf, addr, path, rx, overflow, packets, header, ecc, crc, footer, valid = take(DONE, 13)
        require(ok == valid == 1 and wait < 200000 and wait % 500 == 0 and buf == 2 and addr == 0x400000 and
                not (path & 0x20186001 or rx & 0x019fb800 or overflow or ecc or crc) and
                1488 <= packets < 65536 and header & 0x7ffffff == 0x2b09b0 and
                footer >> 16 == footer & 0xffff, "single RAW10 completion")
        report.update(frames=1, wait_us=wait, packets=packets)
    else:
        frames = next((v[0] for k, v in kernel if k == END), 0)
        require(frames == 8 if mode == "video" else 2 <= frames <= 1440, "video frame count")
        samples = []
        # The kernel logs every frame through eight, then 25, 49, ...
        for seq in range(1, frames + 1):
            if seq > 8 and (seq - 1) % 24:
                continue
            i, which, addr, stamp, *values = take(VIDEO, 11)
            require(i == seq and which == (seq - 1) % 2 and addr == 0x400000 + which * 0x8000 and
                    0 < stamp and (not samples or stamp > samples[-1]["ticks"]), "alternating writer or time")
            samples.append({"frame": i, "slot": which, "ticks": stamp, **pixels(values)})
        delta = samples[-1]["ticks"] - samples[0]["ticks"]
        require(delta < 60000000 * 24, "capture duration")
        report.update(frames=frames, raw_samples=samples, sampled_span_us=round(delta / 24, 3))
    drain = take(TAIL[0], 8)
    require(drain[0] == 1 and drain[1] in (0, 0x50) and drain[2:] == (0, 0, 0, 0, 0, 1), "writer drain")
    take(TAIL[1], expected=(slot, 0x20300))
    detach = take(TAIL[2], 6)
    require(detach[:4] == (0, 0, 0, 0) and detach[4] <= 0xffffffff and not detach[4] & 0xc00001fe and
            detach[5] == 1, "translated detach")
    take(TAIL[3], expected=(1, 0x32103, 1, 0, 0, 1, 1))
    take(TAIL[4], expected=(0, 1))
    for i in (1, 0):
        take("CPAS stop v1", expected=(i, 0, 0, 1))
    take(TAIL[7], expected=(1, 0, 0, 0, 0, 0, 0))
    if mode == "frame":
        take(SINGLE[0], expected=(12, 1, 0, 0, 0, 0))
        report["pixels"] = pixels(take(SINGLE[1]))
        take(SINGLE[2], expected=(6, 1, 1, 1, 0, 1))
        take(SINGLE[3], expected=(7, 17, 1, 1, 0, 0, 0, 0, 0, 1))
    if not historical:
        report["reset_reads"] = reset()
    if mode == "frame":
        identified()
        take(BURST, expected=(7, 1, 1, 1, 0, 0, 255, 0, 0, 255, 1, 0, 0))
    else:
        end = take(END, 11)
        require(end[:7] == (frames, 17, 9, 6, 1, 1, 2) and not end[7] & 0x20186001 and
                end[8:] == (0, 0, 1), "video shutdown")
        if mode == "video":
            take(CHECK, expected=(8, delta, 1, 1, 0))
        else:
            take(STOP, expected=(frames, 1, 0, 0))
            report["preview"] = delivery(profiles, outputs, frames)
    require(next(events, None) is None, "end of one capture")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("mode", choices=("frame", "video", "preview"))
    parser.add_argument("--next", type=Path, action="append", default=[])
    parser.add_argument("--historical", action="store_true", help="Read old single shots without PHY5 input/reset stamps")
    args = parser.parse_args()
    data = [p.read_text("utf8", errors="replace").splitlines() for p in [args.log, *args.next]]
    print(json.dumps(profile(join_snapshots(data) if args.next else data[0], args.mode,
                             historical=args.historical), indent=2))
