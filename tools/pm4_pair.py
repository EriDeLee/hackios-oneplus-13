"""Read one complete, unmerged A830 offscreen trial. No USB access or FPS scoring."""
import argparse
import json
from pathlib import Path
import re
from statistics import median


MARK = re.compile(r"\bsay (\d+) dodge-offscreen: a830-pair v1 (.+)$")
CASE = re.compile(r"case 1 ((?:\d+ ){7}\d+)")
FAIL = ("GPU recovery completed", "dodge: GPU terminal", "dodge: direct stopped",
        "dodge: frame source changed", "panic(cpu", "crashed: dodge-offscreen")


def summarize(rows):
    def timing(i):
        old = [r[i] for r in rows]
        new = [r[i + 2] for r in rows]
        delta = [b - a for a, b in zip(old, new, strict=True)]
        return {"mesa_median_us": round(median(old) / 24, 3),
                "native_median_us": round(median(new) / 24, 3),
                "median_paired_delta_us": round(median(delta) / 24, 3),
                "native_faster": sum(v < 0 for v in delta)}
    return {"pairs": len(rows), "through_commit": timing(0), "through_completion": timing(1)}


def report(lines):
    samples = [[] for _ in range(6)]
    owner = None
    started = ended = False
    position = 0
    for line in lines:
        if any(tag in line for tag in FAIL):
            raise ValueError("GPU, display or process failure during comparison boot")
        if not (m := MARK.search(line.rstrip())):
            continue
        pid, body = int(m[1]), m[2]
        if not pid or ended or (owner is not None and pid != owner):
            raise ValueError("mixed or repeated offscreen run")
        if body == "ready" and owner is None:
            owner = pid
        elif body == "begin 1" and owner and not started:
            started = True
        elif started and (case := CASE.fullmatch(body)):
            shape, iteration, width, reverse, a, b, c, d = map(int, case[1].split())
            if (position >= 30 or (shape, iteration) != divmod(position, 5) or width != shape % 3 * 2 or
                    reverse != (iteration in (2, 3)) or not 0 < a <= b <= 120 * 24000000 or
                    not 0 < c <= d <= 120 * 24000000):
                raise ValueError("missing, invalid or out-of-order A830 pair")
            if iteration:
                samples[shape].append((a, b, c, d))
            position += 1
        elif started and body == "end 1 0" and position == 30:
            ended = True
        else:
            raise ValueError("failed or malformed A830 comparison")
    if not ended:
        raise ValueError("incomplete comparison: need ready, begin, 30 matched cases and a successful end")
    return {"scope": "offscreen wall time; four matched pairs per shape, warm-up and readback excluded",
            "shapes": [{"size": "64x64" if i < 3 else "1440x3168", "index_bytes": i % 3 * 2,
                        **summarize(group)} for i, group in enumerate(samples)]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.log.read_text("utf-8", errors="replace").splitlines()), indent=2))
