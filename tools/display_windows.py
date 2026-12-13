"""Read one captured PJZ110 kernel log and compare consecutive display intervals."""
from __future__ import annotations

import argparse
import re
from pathlib import Path


DISPLAY = re.compile(r"dodge: refresh target (\d+) Hz demand (\d), (\d+) transfers, (\d+) new frames in (\d+) us")
INTERVAL = re.compile(r"from one frame to the next: (\d+) times under 10 ms, (\d+) under 18, (\d+) under 26, "
                      r"(\d+) under 35, (\d+) longer .*?95 in 100 under (\d+) ms; (\d+) pauses")
DRIVER = re.compile(r"MiniIOMobileFramebuffer: (\d+) frames in \d+ ms .*?, (\d+) us each in the driver, after "
                    r"(\d+) us waiting for the GPU .*?; (\d+) swaps waited for the frame before, (\d+) gave up")
PIPE = re.compile(r"dodge: native pipeline (\d+) frames, (\d+) overlapped, (\d+) fused, (\d+) unconfirmed")
DIRECT = re.compile(r"dodge: direct (\d+) confirmed (\d+) reused (\d+) mapped (\d+) repeats (\d+) copy (\d+) failed")
GESTURE = re.compile(r"\bdodge-test: (begin|complete|failed) (\d+)\s*$")


def windows(lines):
    current = {}
    for line in lines:
        if (match := DRIVER.search(line)):
            if "us" in current:
                yield current
            current = dict(zip(("submitted", "driver_us", "gpu_us", "queued", "lost"), map(int, match.groups())))
        elif (match := INTERVAL.search(line)):
            bins = list(map(int, match.groups()))
            current.update(under10=bins[0], intervals=sum(bins[:5]), p95_lt_ms=bins[5], pauses=bins[6])
        elif (match := DISPLAY.search(line)):
            if "us" in current:
                yield current
                current = {}
            hz, demand, transfers, frames, us = map(int, match.groups())
            if us:
                current.update(hz=hz, demand=demand, transfers=transfers, frames=frames, us=us)
        elif "us" in current and (match := PIPE.search(line)):
            current.update(zip(("copy_frames", "overlap", "fused", "missed"), map(int, match.groups())))
        elif "us" in current and (match := DIRECT.search(line)):
            current.update(zip(("direct", "reuse", "mapped", "repeat", "copy", "failed"), map(int, match.groups())))
    if "us" in current:
        yield current


def gesture_windows(lines, sequence: int):
    """A restarted helper can replay a gesture. Reject both fragments."""
    markers = []
    captured = []
    for line in lines:
        match = GESTURE.search(line)
        if match and int(match[2]) == sequence:
            markers.append(match[1])
        elif markers == ["begin"]:
            captured.append(line)
    if markers != ["begin", "complete"]:
        raise ValueError(f"gesture {sequence}: expected one uninterrupted run, found {markers}")
    # The first report includes time before the first swipe. All subsequent
    # reports up to the completion marker represent whole windows.
    reports = list(windows(captured))[1:]
    if not reports or any(not 4_900_000 <= report["us"] <= 5_600_000 for report in reports):
        raise ValueError(f"gesture {sequence}: missing or irregular presentation intervals")
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="One capture, not concatenated rolling snapshots")
    parser.add_argument("--first", type=int, default=1, help="First complete interval (1-based)")
    parser.add_argument("--last", type=int, help="Last interval, inclusive")
    parser.add_argument("--gesture-sequence", type=int, help="Select the interior intervals of one completed pages command")
    args = parser.parse_args()
    with args.log.open(encoding="utf-8", errors="replace") as f:
        try:
            rows = list(windows(f)) if args.gesture_sequence is None else gesture_windows(f, args.gesture_sequence)
        except ValueError as error:
            parser.error(str(error))
    last = len(rows) if args.last is None else args.last
    if not 1 <= args.first <= last <= len(rows):
        parser.error(f"choose consecutive windows within 1..{len(rows)}")
    section = rows[args.first - 1:last]
    print("no   seconds  target  transfers  presented   fps   <10ms   pauses  direct  overlap  GPU us")
    for i, row in enumerate(section, args.first):
        seconds = row["us"] / 1e6
        quick = f"{row['under10'] / row['intervals']:.1%}" if row.get("intervals") else "-"
        print(f"{i:2}  {seconds:8.3f}  {row['hz']:6}  {row['transfers']:9}  {row['frames']:9} "
              f"{row['frames']/seconds:6.2f} {quick:>7} {row.get('pauses', '-'):>8} {row.get('direct', '-'):>7} "
              f"{row.get('overlap', '-'):>8} {row.get('gpu_us', '-'):>7}")
    frames = sum(row["frames"] for row in section)
    seconds = sum(row["us"] for row in section) / 1e6
    print(f"{frames} presentations / {seconds:.3f} s = {frames / seconds:.2f} FPS (includes idle)")


if __name__ == "__main__":
    main()
