"""Run the native producer and exercise the Windows reader with its exact records."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tools"))
from memprobe import device_frames
from memprobe_records import BODY, checked, decode, prefix, records_in, seed


def main():
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / ("producer.exe" if os.name == "nt" else "producer")
        subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                        str(HERE / "test_probe.c"), "-o", str(exe)], check=True)
        captured = subprocess.check_output([str(exe)])
    trial = "ab9e1c0d7f460285bc3172a846ee5d90"
    rows = records_in(b"unrelated\0" + captured, trial)
    expected = (0, 0xa02000000, 0x37e000000)
    assert len(rows) == 7 and decode(trial, rows)[15] == ("checked", expected)
    assert decode(trial, rows[:1] * 7)[15][1] is None
    assert not decode("b" * 32, rows)
    assert not decode(trial, [seed(trial, 15, 0)])
    damaged = []
    for lane, row in enumerate(rows):
        copy = bytearray(row)
        for bit in (lane, 10 + lane, 20 + lane):
            copy[BODY + 2 + bit] ^= 4
        damaged.append(bytes(copy))
    assert not any(checked(trial, 15, r[BODY:BODY+42]) for r in damaged)
    assert decode(trial, damaged)[15] == ("checked", expected)
    same_error = [r[:BODY + 2] + b"z" + r[BODY + 3:] for r in rows]
    assert decode(trial, same_error)[15][1] is None
    other = b"X0" + b"0" * 32
    other += f"{zlib.crc32(prefix(trial, 15) + other):08x}".encode()
    conflicting = rows[0][:BODY] + other + rows[0][-4:]
    assert decode(trial, rows + [conflicting])[15] == ("conflict", None)
    if os.name == "posix":
        class PipeOnly:
            def shell(self, command, *, root):
                assert command.startswith("cat fixture ") and root
                fixture = b"unrelated\0" + b"\0\n".join(damaged) + b"\n"
                return subprocess.run(["sh", "-c", command.replace("cat fixture ", "cat ", 1)],
                                      input=fixture, capture_output=True, check=True,
                                      timeout=15).stdout.decode("ascii").strip()
        assert device_frames(PipeOnly(), "fixture", trial) == damaged
    print("PASS: live screen snapshot without an Android log, reservation, XNUP opt-in, EFI alignment and bounds, no merging, "
          "guarded writes, CRC interop, corruption recovery, stale, duplicate and conflicting records")


if __name__ == "__main__":
    main()
