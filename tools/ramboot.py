#!/usr/bin/env python3
"""Windows-native Phase 1 RAM-boot orchestrator for OnePlus 13 (dodge / SM8750).

Implements the exact xnuloader RAM-upload protocol 1 (`oem ramdisk begin TOTAL WINDOW`,
chunked `fastboot stage` blocks, `getvar ramdisk-state` verification), builds the XNUP
payload (`kernel` + `ramdisk=root26.apfs` + `--identity v57` + `--memsize` + `--cmdline`),
stages it, and runs `oem run`.

Safety:
  - By default `--dry-run` is NOT required for payload building, and `--boot-uefi` is NEVER
    executed unless explicitly passed.
  - Only communicates with `xnuloader` (checks `getvar product == xnuloader` and refuses
    held/faulted states before uploading).
  - Never flashes any partition; works with the zero-write `boot-dodge-zero-write.img`.

Usage:
  1. Check loader status and EFI memmap log:
       python tools/ramboot.py status

  2. Build XNUP payload only (no USB touch):
       python tools/ramboot.py build-payload \\
           --kernel local/artifacts/kernel/xnu12377-dodge.bin \\
           --root-apfs local/images/root26.apfs \\
           --out local/images/payload-dodge.bin

  3. Full RAM-boot once phone is already in xnuloader:
       python tools/ramboot.py run \\
           --system-apfs local/images/system26.apfs \\
           --root-apfs local/images/root26.apfs \\
           --kernel local/artifacts/kernel/xnu12377-dodge.bin \\
           --window 280000000
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path


DEFAULT_FASTBOOT_CANDIDATES = [
    r"C:\Users\Lee\opencode\config\android-sdk\platform-tools\fastboot.exe",
    "fastboot",
]

DEFAULT_CMDLINE = (
    "rootdev=md0 launchd_unsecure_cache=1 buttons=1 "
    "adreno8=23 adreno8_keep=1 adreno8_return=0 adreno8_speed=1 synaptics=1"
)

XNUP_MAGIC = 0x50554E58
PAYLOAD_CONTAINER_MAX = 0x03700000  # 57,671,680 bytes
MAX_DOWNLOAD = 0xFFFFFFFF
DEFAULT_BLOCK_MB = 256


def resolve_fastboot(explicit: str | None) -> str:
    if explicit:
        return explicit
    for cand in DEFAULT_FASTBOOT_CANDIDATES:
        if os.path.isfile(cand):
            return cand
        found = shutil.which(cand)
        if found:
            return found
    raise RuntimeError("fastboot.exe not found; pass --fastboot PATH")


def run_fastboot(
    fastboot_exe: str,
    args: list[str],
    serial: str | None = "xnuloader",
    timeout: int = 30,
    echo: bool = True,
) -> str:
    cmd = [fastboot_exe]
    if serial:
        cmd += ["-s", serial]
    cmd += args
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if echo and proc.stdout:
        print(proc.stdout, end="", flush=True)
    if proc.returncode != 0 or "FAILED" in proc.stdout:
        raise RuntimeError(f"fastboot failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stdout.strip()}")
    return proc.stdout


def getvar(fastboot_exe: str, name: str, serial: str = "xnuloader") -> str:
    out = run_fastboot(fastboot_exe, ["getvar", name], serial=serial, timeout=15, echo=False)
    m = re.search(r"(?:^|\n)(?:\(bootloader\)[ \t]*)?" + re.escape(name) + r":[ \t]*([^\r\n]*)", out)
    if not m:
        raise RuntimeError(f"xnuloader did not report {name}:\n{out}")
    return m.group(1).strip()


def require_xnuloader(fastboot_exe: str, serial: str = "xnuloader", allow_held: bool = False) -> str:
    devs = run_fastboot(fastboot_exe, ["devices"], serial=None, timeout=10, echo=False)
    if not any(line.split()[:1] == [serial] for line in devs.splitlines()):
        raise RuntimeError(f"xnuloader ({serial}) is not connected in fastboot devices:\n{devs.strip()}")
    prod = getvar(fastboot_exe, "product", serial=serial)
    if prod != "xnuloader":
        raise RuntimeError(f"unexpected fastboot product: {prod!r} (expected 'xnuloader')")
    state = getvar(fastboot_exe, "result", serial=serial)
    if not allow_held and any(
        w in state for w in ("running", "hung", "no-such-core", "-held", "firmware-fault")
    ):
        raise RuntimeError(f"loader state does not allow staging/booting: result={state!r}")
    return state


def check_ramdisk_state(
    fastboot_exe: str, expected_state: str, received: int, total: int, window: int, serial: str = "xnuloader"
) -> None:
    raw = getvar(fastboot_exe, "ramdisk-state", serial=serial)
    fields = raw.split()
    if (
        len(fields) != 4
        or fields[0] != expected_state
        or [int(v, 16) for v in fields[1:]] != [received, total, window]
    ):
        raise RuntimeError(
            f"unexpected ramdisk-state: got {raw!r}, "
            f"expected '{expected_state} {received:x} {total:x} {window:x}'"
        )


def build_xnup_payload(
    kernel_path: Path,
    root_apfs_path: Path,
    out_path: Path,
    cmdline: str,
    identity: str = "v57",
    memsize_hex: str = "280000000",
    checkpoint: str = "",
    usb: bool = True,
) -> tuple[Path, int, str]:
    """Assemble an XNUP payload compatible with xnuloader/mkpayload.py."""
    if "\0" in cmdline:
        raise ValueError("cmdline must not contain NUL bytes")

    body = bytearray()

    def add(name: str, data: bytes) -> None:
        if not (1 <= len(name) <= 15) or not name.isascii():
            raise ValueError(f"invalid entry name: {name!r}")
        body.extend(struct.pack("<16sII", name.encode("ascii"), len(data), 0))
        body.extend(data)
        pad = (-len(data)) % 16
        if pad:
            body.extend(b"\x00" * pad)

    add("kernel", kernel_path.read_bytes())
    add("ramdisk", root_apfs_path.read_bytes())
    if cmdline:
        add("cmdline", cmdline.encode("utf-8") + b"\x00")
    if memsize_hex:
        add("memsize", memsize_hex.lower().removeprefix("0x").encode("ascii") + b"\x00")
    if identity:
        add("identity", identity.encode("ascii") + b"\x00")
    if usb:
        add("usb", b"1\x00")
    if checkpoint:
        add("checkpoint", checkpoint.encode("ascii") + b"\x00")
    body.extend(b"\x00" * 24)

    payload = struct.pack("<II", XNUP_MAGIC, len(body)) + bytes(body)
    if len(payload) > PAYLOAD_CONTAINER_MAX:
        raise RuntimeError(
            f"XNUP payload size {len(payload)} exceeds loader limit {PAYLOAD_CONTAINER_MAX} bytes"
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    print(f"[payload] {out_path}: {len(payload)} bytes ({len(payload)/(1024*1024):.2f} MiB), sha256={digest}")
    return out_path, len(payload), digest


def upload_system_apfs(
    fastboot_exe: str,
    system_apfs: Path,
    window_hex: str,
    block_mb: int = DEFAULT_BLOCK_MB,
    serial: str = "xnuloader",
) -> None:
    if not system_apfs.is_file() or system_apfs.stat().st_size == 0:
        raise FileNotFoundError(f"missing or empty system image: {system_apfs}")
    total = system_apfs.stat().st_size
    window = int(window_hex.lower().removeprefix("0x"), 16)
    if window <= total:
        raise ValueError(f"window 0x{window:x} must exceed system image size 0x{total:x}")

    if total <= MAX_DOWNLOAD:
        print(f"[upload] single-shot ramdisk upload ({total / (1024*1024):.1f} MiB)...")
        run_fastboot(fastboot_exe, ["oem", "ramdisk"], serial=serial, timeout=20)
        run_fastboot(fastboot_exe, ["stage", str(system_apfs)], serial=serial, timeout=300)
        return

    proto = getvar(fastboot_exe, "ramdisk-protocol", serial=serial)
    if proto != "1":
        raise RuntimeError(f"loader lacks RAM upload protocol 1 (got {proto!r})")

    print(
        f"[upload] protocol 1 chunked upload: {total / (1024*1024):.1f} MiB "
        f"into window 0x{window:x} ({window / (1024**3):.1f} GiB), block={block_mb} MiB",
        flush=True,
    )
    run_fastboot(
        fastboot_exe,
        ["oem", "ramdisk", "begin", f"{total:x}", f"{window:x}"],
        serial=serial,
        timeout=30,
    )
    check_ramdisk_state(fastboot_exe, "receiving", 0, total, window, serial=serial)

    block_bytes = block_mb * 1024 * 1024
    t0 = time.monotonic()
    with system_apfs.open("rb") as src, tempfile.TemporaryDirectory(prefix="dodge-ramdisk-") as td:
        before = os.fstat(src.fileno())
        if before.st_size != total:
            raise RuntimeError("system image changed before upload")
        blk_path = Path(td) / "chunk.bin"
        received = 0
        chunk_idx = 0
        total_chunks = (total + block_bytes - 1) // block_bytes
        while received < total:
            chunk_idx += 1
            length = min(block_bytes, total - received)
            with blk_path.open("wb") as dst:
                left = length
                while left > 0:
                    buf = src.read(min(left, 4 * 1024 * 1024))
                    if not buf:
                        raise RuntimeError("unexpected EOF on system image")
                    dst.write(buf)
                    left -= len(buf)
            c0 = time.monotonic()
            run_fastboot(fastboot_exe, ["stage", str(blk_path)], serial=serial, timeout=300, echo=False)
            received += length
            expected_state = "ready" if received == total else "receiving"
            check_ramdisk_state(fastboot_exe, expected_state, received, total, window, serial=serial)
            dt = max(0.001, time.monotonic() - c0)
            elapsed = max(0.001, time.monotonic() - t0)
            print(
                f"[upload] chunk {chunk_idx}/{total_chunks}: "
                f"{received / (1024*1024):.1f}/{total / (1024*1024):.1f} MiB "
                f"({received * 100.0 / total:.1f}%, chunk={length / dt / (1024*1024):.1f} MiB/s, "
                f"avg={received / elapsed / (1024*1024):.1f} MiB/s)",
                flush=True,
            )
        after = os.fstat(src.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            run_fastboot(fastboot_exe, ["oem", "ramdisk", "none"], serial=serial, timeout=20)
            raise RuntimeError("system image modified during upload; cancelled resident image")


def fetch_loader_log(fastboot_exe: str, out_file: Path | None, serial: str = "xnuloader") -> str:
    run_fastboot(fastboot_exe, ["oem", "log"], serial=serial, timeout=20, echo=False)
    with tempfile.TemporaryDirectory(prefix="dodge-log-") as td:
        tmp = Path(td) / "loader.log"
        run_fastboot(fastboot_exe, ["get_staged", str(tmp)], serial=serial, timeout=30, echo=False)
        text = tmp.read_text(encoding="utf-8", errors="replace")
        if out_file is not None:
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(text, encoding="utf-8")
        return text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fastboot", default=None, help="Path to fastboot.exe")
    ap.add_argument("--serial", default="xnuloader", help="Fastboot serial (default: xnuloader)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Query xnuloader variables and print loader log")
    p_status.add_argument("--save-log", type=Path, default=None, help="Save loader log to file")

    p_pay = sub.add_parser("build-payload", help="Assemble XNUP payload locally without touching USB")
    p_pay.add_argument("--kernel", type=Path, required=True)
    p_pay.add_argument("--root-apfs", type=Path, required=True)
    p_pay.add_argument("--out", type=Path, required=True)
    p_pay.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    p_pay.add_argument("--window", default="340000000", help="Hex memory window (default 340000000 = 13 GiB; max 380000000 = 14 GiB)")
    p_pay.add_argument("--identity", default="v57", choices=["v57", "d22"])
    p_pay.add_argument("--checkpoint", default="")

    p_run = sub.add_parser("run", help="Upload system26.apfs + XNUP payload to xnuloader and oem run")
    p_run.add_argument("--system-apfs", type=Path, required=True)
    p_run.add_argument("--root-apfs", type=Path, required=True)
    p_run.add_argument("--kernel", type=Path, required=True)
    p_run.add_argument("--window", default="340000000", help="Hex memory window (default 340000000 = 13 GiB; max 380000000 = 14 GiB)")
    p_run.add_argument("--cmdline", default=DEFAULT_CMDLINE)
    p_run.add_argument("--identity", default="v57", choices=["v57", "d22"])
    p_run.add_argument("--block-mb", type=int, default=DEFAULT_BLOCK_MB)
    p_run.add_argument("--checkpoint", default="")
    p_run.add_argument("--skip-system-upload", action="store_true", help="Reuse system26.apfs already in RAM")
    p_run.add_argument("--no-run", action="store_true", help="Stage everything without sending oem run")
    p_run.add_argument("--payload-out", type=Path, default=None, help="Keep generated XNUP payload at this path")

    args = ap.parse_args()

    if args.cmd == "build-payload":
        build_xnup_payload(
            kernel_path=args.kernel,
            root_apfs_path=args.root_apfs,
            out_path=args.out,
            cmdline=args.cmdline,
            identity=args.identity,
            memsize_hex=args.window,
            checkpoint=args.checkpoint,
            usb=True,
        )
        return 0

    fb = resolve_fastboot(args.fastboot)

    if args.cmd == "status":
        state = require_xnuloader(fb, serial=args.serial, allow_held=True)
        for v in ("product", "result", "ramdisk-protocol", "ramdisk-state", "screen"):
            try:
                print(f"{v}: {getvar(fb, v, serial=args.serial)}")
            except Exception as e:
                print(f"{v}: <err: {e}>")
        log = fetch_loader_log(fb, args.save_log, serial=args.serial)
        print("--- xnuloader log ---")
        print(log)
        return 0

    if args.cmd == "run":
        require_xnuloader(fb, serial=args.serial, allow_held=False)
        if not args.skip_system_upload:
            upload_system_apfs(
                fb,
                args.system_apfs,
                window_hex=args.window,
                block_mb=args.block_mb,
                serial=args.serial,
            )
        else:
            print("[upload] skipping system26.apfs upload; current ramdisk-state:", getvar(fb, "ramdisk-state", serial=args.serial))

        with tempfile.TemporaryDirectory(prefix="dodge-payload-") as td:
            pay_path = args.payload_out or (Path(td) / "payload-dodge.bin")
            build_xnup_payload(
                kernel_path=args.kernel,
                root_apfs_path=args.root_apfs,
                out_path=pay_path,
                cmdline=args.cmdline,
                identity=args.identity,
                memsize_hex=args.window,
                checkpoint=args.checkpoint,
                usb=True,
            )
            print("[payload] staging XNUP payload into xnuloader...", flush=True)
            run_fastboot(fb, ["stage", str(pay_path)], serial=args.serial, timeout=120)

        if args.no_run:
            print("[run] --no-run specified; ready for `fastboot -s xnuloader oem run`.")
            return 0

        print("[run] starting XNU via `oem run`...", flush=True)
        run_cmd = ["oem", "run"] + ([args.checkpoint] if args.checkpoint else [])
        run_fastboot(fb, run_cmd, serial=args.serial, timeout=60)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
