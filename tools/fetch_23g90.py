#!/usr/bin/env python3
"""Fetch and decrypt the three iOS 26.6.2 (23G90) IPSW system containers on Windows.

Downloads only the three disk images needed by the native three-container layout
(via HTTP Range requests with resume for stored ZIP64 members), then decrypts
the two .dmg.aea files using blacktop/ipsw (`ipsw.exe fw aea`) into raw APFS
containers without unpacking anything onto NTFS.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import zlib
from pathlib import Path

IPSW_URL = (
    "https://updates.cdn-apple.com/2026SummerFCS/"
    "c2f9fa07-0acc-4038-99f4-d7a4b1ac9c06/iPhone18,3_26.6.2_23G90_Restore.ipsw"
)
IPSW_SIZE = 11_481_186_987

# (member_in_ipsw, local_download_name, decrypted_name, expected_decrypted_bytes)
MEMBERS = [
    ("094-96441-094.dmg", "appos.dmg", "appos.dmg", 14_680_064),
    ("094-95851-092.dmg.aea", "systemos.dmg.aea", "systemos.dmg", 5_261_754_368),
    ("094-96558-090.dmg.aea", "os.dmg.aea", "os.dmg", 9_758_048_256),
]

ATTEMPTS = 20
CHUNK = 4 << 20


def http_range(url: str, start: int, end: int):
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
    return urllib.request.urlopen(req, timeout=120)


def read_zip64_directory(url: str, total_size: int) -> dict[str, tuple[int, int, int, int]]:
    tail = http_range(url, total_size - 65536, total_size - 1).read()
    at = tail.rfind(b"PK\x06\x06")
    if at < 0:
        raise RuntimeError("ZIP64 EOCD not found in IPSW tail")
    cd_size, cd_offset = struct.unpack("<QQ", tail[at + 40 : at + 56])
    cd = http_range(url, cd_offset, cd_offset + cd_size - 1).read()
    entries: dict[str, tuple[int, int, int, int]] = {}
    p = 0
    while cd[p : p + 4] == b"PK\x01\x02":
        (method,) = struct.unpack("<H", cd[p + 10 : p + 12])
        csize, usize, nl, el, cl = struct.unpack("<IIHHH", cd[p + 20 : p + 34])
        (offset,) = struct.unpack("<I", cd[p + 42 : p + 46])
        name = cd[p + 46 : p + 46 + nl].decode()
        extra = cd[p + 46 + nl : p + 46 + nl + el]
        q = 0
        while q + 4 <= len(extra):
            tag, length = struct.unpack("<HH", extra[q : q + 4])
            if tag == 1:
                vals = list(struct.unpack("<" + "Q" * (length // 8), extra[q + 4 : q + 4 + (length // 8) * 8]))
                if usize == 0xFFFFFFFF:
                    usize = vals.pop(0)
                if csize == 0xFFFFFFFF:
                    csize = vals.pop(0)
                if offset == 0xFFFFFFFF:
                    offset = vals.pop(0)
            q += 4 + length
        entries[name] = (method, csize, usize, offset)
        p += 46 + nl + el + cl
    return entries


def format_mb(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MiB"


def download_member(url: str, entry: tuple[int, int, int, int], dst: Path, label: str) -> None:
    method, csize, usize, offset = entry
    if method not in (0, 8):
        raise RuntimeError(f"{label}: unsupported ZIP method {method}")
    header = http_range(url, offset, offset + 29).read()
    nl, el = struct.unpack("<HH", header[26:30])
    data_off = offset + 30 + nl + el

    for attempt in range(1, ATTEMPTS + 1):
        try:
            if method == 0:
                have = dst.stat().st_size if dst.exists() else 0
                if have > csize:
                    have = 0
                if have == csize:
                    print(f"[fetch] {label}: already complete ({format_mb(have)})", flush=True)
                    return
                t0 = time.monotonic()
                last_log = t0
                written = have
                with http_range(url, data_off + have, data_off + csize - 1) as stream, dst.open(
                    "ab" if have else "wb"
                ) as out:
                    while chunk := stream.read(CHUNK):
                        out.write(chunk)
                        written += len(chunk)
                        now = time.monotonic()
                        if now - last_log >= 10:
                            rate = (written - have) / max(0.001, now - t0) / (1024 * 1024)
                            pct = written * 100.0 / usize
                            print(
                                f"[fetch] {label}: {format_mb(written)} / {format_mb(usize)} "
                                f"({pct:.1f}%, {rate:.1f} MiB/s)",
                                flush=True,
                            )
                            last_log = now
                if dst.stat().st_size == usize:
                    elapsed = max(0.001, time.monotonic() - t0)
                    rate = (usize - have) / elapsed / (1024 * 1024)
                    print(
                        f"[fetch] {label}: done ({format_mb(usize)}, {rate:.1f} MiB/s)",
                        flush=True,
                    )
                    return
            else:
                inflater = zlib.decompressobj(-15)
                written = 0
                with http_range(url, data_off, data_off + csize - 1) as stream, dst.open("wb") as out:
                    while chunk := stream.read(CHUNK):
                        dec = inflater.decompress(chunk)
                        out.write(dec)
                        written += len(dec)
                    tail = inflater.flush()
                    out.write(tail)
                    written += len(tail)
                if written == usize:
                    print(f"[fetch] {label}: done ({format_mb(usize)})", flush=True)
                    return
        except (OSError, http.client.HTTPException, zlib.error) as exc:
            print(f"[fetch] {label}: attempt {attempt}/{ATTEMPTS} failed: {exc}", file=sys.stderr, flush=True)
        time.sleep(5)
    raise RuntimeError(f"{label}: failed after {ATTEMPTS} attempts")


def find_ipsw_exe(explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return p
        raise FileNotFoundError(f"ipsw executable not found: {p}")
    repo_local = Path(__file__).resolve().parents[1] / "local" / "tools" / "ipsw" / "ipsw.exe"
    if repo_local.is_file():
        return repo_local
    found = shutil.which("ipsw")
    if found:
        return Path(found)
    raise FileNotFoundError("ipsw.exe not found (pass --ipsw or place under local/tools/ipsw/ipsw.exe)")


def decrypt_aea(ipsw_exe: Path, src: Path, dst: Path, expected_size: int) -> None:
    if dst.exists() and dst.stat().st_size == expected_size:
        print(f"[aea] {dst.name}: already decrypted ({format_mb(expected_size)})", flush=True)
        return
    if dst.exists():
        dst.unlink()
    print(f"[aea] decrypting {src.name} -> {dst.name} ...", flush=True)
    t0 = time.monotonic()
    cmd = [str(ipsw_exe), "fw", "aea", str(src), "-o", str(dst.parent)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(res.stdout, file=sys.stderr)
        print(res.stderr, file=sys.stderr)
        raise RuntimeError(f"ipsw fw aea failed for {src.name} (exit {res.returncode})")
    if not dst.exists():
        raise RuntimeError(f"expected decrypted file not produced: {dst}")
    actual = dst.stat().st_size
    if actual != expected_size:
        raise RuntimeError(f"{dst.name}: size mismatch (got {actual}, expected {expected_size})")
    elapsed = time.monotonic() - t0
    print(f"[aea] {dst.name}: OK ({format_mb(actual)} in {elapsed:.1f}s)", flush=True)


def verify_apfs_container(path: Path) -> str:
    """Quickly validate APFS container magic (NXSB) and inspect via dissect.apfs if installed."""
    with path.open("rb") as f:
        head = f.read(64)
    magic = head[32:36]
    if magic != b"NXSB":
        raise RuntimeError(f"{path.name}: unexpected container magic {magic!r} (expected b'NXSB')")
    info = "NXSB OK"
    try:
        from dissect.apfs import APFS

        with path.open("rb") as f:
            c = APFS(f)
            vols = [v.name for v in c.volumes]
            info = f"NXSB OK, volumes={vols}"
    except ImportError:
        pass
    return info


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parents[1] / "local" / "ipsw" / "23G90"),
        help="Output directory for downloaded and decrypted containers",
    )
    ap.add_argument("--ipsw", default=None, help="Path to ipsw.exe (blacktop/ipsw)")
    ap.add_argument("--keep-aea", action="store_true", help="Keep .dmg.aea files after successful decryption")
    ap.add_argument("--only", choices=["appos", "systemos", "os"], default=None, help="Process only one container")
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ipsw_exe = find_ipsw_exe(args.ipsw)

    targets = [
        m for m in MEMBERS if args.only is None or m[2].removesuffix(".dmg") == args.only
    ]

    need_download = any(
        not (out_dir / dec_name).exists() or (out_dir / dec_name).stat().st_size != exp_size
        for _, _, dec_name, exp_size in targets
    )
    entries = read_zip64_directory(IPSW_URL, IPSW_SIZE) if need_download else {}

    for member, dl_name, dec_name, exp_size in targets:
        dec_path = out_dir / dec_name
        dl_path = out_dir / dl_name
        if dec_path.exists() and dec_path.stat().st_size == exp_size:
            print(f"[skip] {dec_name}: already present ({format_mb(exp_size)})", flush=True)
        else:
            if member not in entries:
                raise RuntimeError(f"member not found in IPSW: {member}")
            download_member(IPSW_URL, entries[member], dl_path, dl_name)
            if dl_name.endswith(".aea"):
                decrypt_aea(ipsw_exe, dl_path, dec_path, exp_size)
                if not args.keep_aea and dl_path.exists():
                    dl_path.unlink()
                    print(f"[clean] removed {dl_name} after verified decrypt", flush=True)
            else:
                if dec_path.stat().st_size != exp_size:
                    raise RuntimeError(f"{dec_name}: size mismatch ({dec_path.stat().st_size} != {exp_size})")
        info = verify_apfs_container(dec_path)
        print(f"[verify] {dec_name}: {info}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
