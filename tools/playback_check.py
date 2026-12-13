"""Verify one OnePlus 13 playback command in one RAM-boot log."""
from __future__ import annotations

import argparse
import re
from pathlib import Path


MARK = re.compile(r"\bdodge-test: ([a-z-]+) (\d+)\s*$")
DRAIN = re.compile(r"\bPCM drained: sent (\d+) done (\d+) backlog (\d+) inflight (\d+) completion_error (\d+)")
MIXER = re.compile(r"annibale-audio: [\d.]+ s written at (\d+) frames a second, ([\d.]+) s of it sound, peak (\d+)%")
FAILURE = re.compile(r"PCM (?:completion|submission|warmup submission) failed|amplifier startup failed|"
                     r"BOTH AMPLIFIERS ARE POWERED DOWN AT ONCE|shutdown not confirmed|"
                     r"NOT ACKNOWLEDGED|NOT AS WRITTEN|NOT READ BACK")


def playback(lines: list[str], sequence: int) -> dict:
    """Require queue, media, mixer, transport and both chips in the same test."""
    events = [(i, m[1], int(m[2])) for i, line in enumerate(lines) if (m := MARK.search(line))]
    commands = [(i, name, value) for i, name, value in events if name in ("begin", "complete", "failed")]
    selected = [(i, name) for i, name, value in commands if value == sequence]
    if [name for _, name in selected] != ["begin", "complete"]:
        raise ValueError("missing, interrupted or repeated test command")
    start, done = selected[0][0], selected[1][0]
    end = next((i for i, name, _ in commands if i > start and name == "begin"), len(lines))
    if done >= end:
        raise ValueError("overlapping test commands")
    segment = lines[start:end]
    if any(FAILURE.search(line) for line in segment):
        raise ValueError("amplifier or PCM failure during playback")
    media = [(name, value) for i, name, value in events if start < i < done]
    if [name for name, _ in media] != ["audio-session", "audio-start", "level-before", "level-changed",
                                      "level-after", "audio-played", "audio-buffers"]:
        raise ValueError("incomplete media level or playback records")
    session, result, before, changed, after, played, buffers = (v for _, v in media)
    if (session, result, played, buffers) != (0, 0, 8, 8):
        raise ValueError("iOS did not complete all eight buffers")
    if not (0 <= changed <= 10000 and 0 <= before <= 10000 and after == before and
            (changed < before if before >= 625 else changed > before)):
        raise ValueError("media level did not move and return as expected")
    for slot in (0, 1):
        chip = f"0x{0x34 + slot:02x}, slot {slot}"
        status = [line for line in segment if chip in line]
        locked = next((i for i, s in enumerate(status) if "PLL IS LOCKED" in s), None)
        running = next((i for i, s in enumerate(status) if "RUNS, in ANDROID'S OWN PLAYING STATE" in s), None)
        stopped = next((i for i, s in enumerate(status) if "IS POWERED DOWN" in s), None)
        if locked is None or running is None or stopped is None or not locked < running < stopped:
            raise ValueError(f"incomplete startup or shutdown of amplifier {slot}")
    if not any((m := MIXER.search(s)) and 47500 <= int(m[1]) <= 48500 and
               float(m[2]) >= 1.9 and int(m[3]) > 0 and "ms lost" not in s for s in segment):
        raise ValueError("missing two-second non-silent mixer output or samples lost")
    drains = [tuple(map(int, m.groups())) for s in lines[done:end] if (m := DRAIN.search(s))]
    if not drains:
        raise ValueError("missing final PCM drain; capture after both chips return to standby")
    sent, received, backlog, inflight, errors = drains[-1]
    if not sent or sent != received or backlog or inflight or errors:
        raise ValueError("incomplete PCM drain")
    return dict(levels=(before, changed, after), periods=received,
                retried=any("muted status retry" in line for line in segment))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--gesture-sequence", type=int, required=True)
    args = parser.parse_args()
    try:
        result = playback(args.log.read_text(encoding="utf-8", errors="replace").splitlines(), args.gesture_sequence)
    except ValueError as err:
        parser.error(str(err))
    levels = " -> ".join(f"{v / 100:g}%" for v in result["levels"])
    print(f"iOS volume {levels}; 8 buffers; {result['periods']} PCM periods completed; both amplifiers back in standby")
    if result["retried"]:
        print("A muted status read needed a retry.")


if __name__ == "__main__":
    main()
