"""Build a OnePlus 13 RAM-boot image from verified screen firmware and a USB loader."""
from __future__ import annotations

import argparse
import gzip
import re
import struct
import zlib
from pathlib import Path

from memprobe_image import page, parse_image, require, sha, verify_screen_firmware


# Already-built loaders through Actions #23 identify themselves as dodge-zw-N.
# Keep this compatibility at the reader, not in the version emitted by CI.
RAM_LOADER_VERSION = re.compile(rb"XNULOADER-VERSION:dodge-(?:ram|zw)-[0-9]+\0")


def loader_payload(directory: Path, build_id: str) -> bytes:
    """Accept exactly one EFI application and the USB flag, with no disk entries."""
    require(re.fullmatch("[0-9a-f]{40}", build_id), "expected the full loader source commit")
    loader = (directory / "loader.efi").read_bytes()
    usb = (directory / "usb-payload.bin").read_bytes()
    hashes = (directory / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    for name, data in (("loader.efi", loader), ("usb-payload.bin", usb)):
        require([line.split() for line in hashes if line.split()[-1:] == [name]] == [[sha(data), name]],
                f"missing or mismatched {name} checksum")

    require(64 <= len(loader) <= 1 << 20 and loader[:2] == b"MZ", "bad EFI image")
    nt, = struct.unpack_from("<I", loader, 60)
    require(nt + 94 <= len(loader) and loader[nt:nt + 6] == b"PE\0\0\x64\xaa" and
            struct.unpack_from("<H", loader, nt + 24)[0] == 0x20b and
            struct.unpack_from("<H", loader, nt + 92)[0] == 10, "expected an ARM64 EFI application")
    require(RAM_LOADER_VERSION.search(loader) and
            build_id.encode("ascii") + b"\0" in loader and
            b"disabled in zero-write RAM-boot mode" in loader and b"DGP1:" not in loader,
            "unexpected loader build or mode")
    body = struct.pack("<16sII", b"loader.efi", len(loader), 0) + loader + bytes(-len(loader) % 16)
    body += struct.pack("<16sII16s", b"usb", 2, 0, b"1\0") + bytes(24)
    require(usb == struct.pack("<4sI", b"XNUP", len(body)) + body, "unexpected USB payload")
    return usb


def assemble(screen: bytes, screen_sha256: str, directory: Path, build_id: str) -> bytes:
    require(sha(screen) == screen_sha256, "screen image checksum mismatch")
    original = parse_image(screen)
    verify_screen_firmware(original.fd)
    usb = loader_payload(directory, build_id)
    raw = original.raw[:original.payload_offset] + usb
    require(len(raw) % 16 == 0, "unaligned BootShim image")
    kernel = gzip.compress(raw, compresslevel=6, mtime=0) + original.dtb
    header = bytearray(original.header)
    struct.pack_into("<I", header, 8, len(kernel))
    image = bytes(header) + kernel + bytes(page(len(kernel)) - len(kernel)) + original.tail
    decoder = zlib.decompressobj(31)
    require(decoder.decompress(image[4096:4096 + len(kernel)]) == raw and decoder.eof and
            decoder.unused_data == original.dtb and image[4096 + page(len(kernel)):] == original.tail,
            "assembled boot image failed readback")
    return image


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--screen-image", type=Path, required=True)
    ap.add_argument("--screen-sha256", required=True, help="SHA-256 of the verified screen boot.img")
    ap.add_argument("--loader-dir", type=Path, required=True)
    ap.add_argument("--build-id", required=True, help="full Git commit of the loader job")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    image = assemble(args.screen_image.read_bytes(), args.screen_sha256, args.loader_dir, args.build_id)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("xb") as f:
        f.write(image)
    require(args.out.read_bytes() == image, "boot image on disk differs")
    print(f"{sha(image)}  {args.out}")


if __name__ == "__main__":
    main()
