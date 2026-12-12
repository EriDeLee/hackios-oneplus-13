"""Verify and personalize the diskless OnePlus 13 diagnostic boot image."""
import gzip
import hashlib
import lzma
import os
import re
import secrets
import struct
import tempfile
import uuid
import zlib
from dataclasses import dataclass
from pathlib import Path


TEMPLATE = "boot-dodge-memprobe-template.img"
EMPTY = b"0" * 32
FILES = {TEMPLATE, "loader.efi", "SILICIUM_UEFI.fd", "usb-payload.bin"}


def require(test, message):
    if not test:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def page(n):
    return (n + 4095) & ~4095


@dataclass
class Image:
    header: bytes
    raw: bytes
    dtb: bytes
    tail: bytes
    fd: bytes
    payload_offset: int
    payload: bytes
    loader: bytes
    ticket: bytes


def parse_image(image):
    require(4096 <= len(image) <= 16 << 20 and image[:8] == b"ANDROID!", "invalid Android image")
    kernel, ramdisk, _, header = struct.unpack_from("<4I", image, 8)
    signature = struct.unpack_from("<I", image, 1580)[0]
    require(header == 1584 and struct.unpack_from("<I", image, 40)[0] == 4, "expected Android boot v4")
    tail_at = 4096 + page(kernel)
    require(kernel and len(image) == tail_at + page(ramdisk) + page(signature), "invalid image length")
    require(not any(image[4096 + kernel:tail_at]), "nonzero kernel padding")
    tail = image[tail_at:]
    require(not any(tail[ramdisk:]), "refusing nonzero padding or a signed boot image")
    gz = zlib.decompressobj(31)
    raw = gz.decompress(image[4096:4096 + kernel], 9 << 20)
    require(gz.eof and gz.unused_data.startswith(b"\xd0\x0d\xfe\xed"), "invalid gzip kernel or DTB")
    require(raw[56:60] == b"ARM\x64" and struct.unpack_from("<QQ", raw, 8) ==
            (0xa7100000, 0x300000), "unexpected dodge BootShim header")
    fd_at = raw.find(b"_FVH", 40, 2048) - 40
    require(fd_at >= 64 and fd_at % 16 == 0, "invalid firmware offset")
    pay_at = fd_at + 0x300000
    fd = raw[fd_at:pay_at]
    require(len(fd) == 0x300000 and struct.unpack_from("<Q", fd, 32)[0] == len(fd), "invalid firmware volume")
    payload = raw[pay_at:]
    require(payload[:4] == b"XNUP" and len(payload) >= 64, "missing XNUP")
    end = 8 + struct.unpack_from("<I", payload, 4)[0]
    require(len(payload) == ((end + 15) & ~15) and not any(payload[end:]), "invalid XNUP extent")
    pos = 8
    entries = {}
    for name in ("probe-id", "loader.efi", "usb", ""):
        require(pos + 24 <= end, "truncated XNUP entry")
        field, size, reserved = struct.unpack_from("<16sII", payload, pos)
        pos += 24
        require(field == name.encode().ljust(16, b"\0") and not reserved, "unexpected probe entry")
        padded = (size + 15) & ~15
        require(pos + padded <= end and not any(payload[pos + size:pos + padded]), "invalid entry extent")
        entries[name] = payload[pos:pos + size]
        pos += padded
    require(pos == end and not entries[""] and entries["usb"] == b"1\0", "invalid probe terminator or USB flag")
    ticket = entries["probe-id"]
    require(re.fullmatch(b"[0-9a-f]{32}", ticket), "invalid probe ID")
    loader = entries["loader.efi"]
    require(loader[:2] == b"MZ" and b"memory probe only" in loader and b"DGP1:" in loader,
            "not a diagnostic loader")
    return Image(image[:4096], raw, gz.unused_data, tail, fd, pay_at, payload[:end], loader, ticket)


def outer_file(fd, guid, file_type):
    """Read one file from dodge's fixed 3 MiB outer firmware volume."""
    require(len(fd) == 0x300000 and fd[40:44] == b"_FVH" and
            struct.unpack_from("<Q", fd, 32)[0] == len(fd), "invalid dodge firmware volume")
    pos = (struct.unpack_from("<H", fd, 48)[0] + 7) & ~7
    require(56 <= pos <= len(fd) - 24, "invalid outer firmware header length")
    name = uuid.UUID(guid).bytes_le
    while pos + 24 <= len(fd) and fd[pos:pos + 24] != b"\xff" * 24:
        size = int.from_bytes(fd[pos + 20:pos + 23], "little")
        require(24 <= size <= len(fd) - pos, "invalid outer firmware file length")
        if fd[pos:pos + 16] == name and fd[pos + 18] == file_type:
            return fd[pos + 24:pos + size]
        pos += (size + 7) & ~7
    raise ValueError(f"missing outer firmware file {guid}")


def firmware_modules(fd):
    """Read the LZMA-guided FV section declared by dodge.fdf."""
    section = outer_file(fd, "9e21fd93-9c72-4c15-8c4b-e77f1db2d792", 0x0b)
    size = int.from_bytes(section[:3], "little")
    require(24 <= size <= len(section) and section[3] == 2 and
            section[4:20] == uuid.UUID("ee4e5898-3914-4259-9d6e-dc7bd79403cf").bytes_le,
            "invalid LZMA-guided firmware section")
    offset = struct.unpack_from("<H", section, 20)[0]
    require(24 <= offset < size, "invalid LZMA firmware offset")
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    data = decoder.decompress(section[offset:size], max_length=16 << 20)
    require(decoder.eof, "truncated LZMA firmware volume")
    base = data.index(b"_FVH") - 40
    end = base + struct.unpack_from("<Q", data, base + 32)[0]
    require(0 <= base < end <= len(data), "invalid inner firmware volume")
    pos = base + struct.unpack_from("<H", data, base + 48)[0]
    modules = {}
    while pos + 24 <= end and data[pos:pos + 24] != b"\xff" * 24:
        length = int.from_bytes(data[pos + 20:pos + 23], "little")
        require(24 <= length <= end - pos, "invalid firmware file")
        if data[pos + 18] not in (1, 0xf0):
            name = str(uuid.UUID(bytes_le=data[pos:pos + 16]))
            pe = b""
            s = pos + 24
            while s + 4 <= pos + length:
                n = int.from_bytes(data[s:s + 3], "little")
                kind = data[s + 3]
                h = 4
                if n == 0xffffff:
                    n = struct.unpack_from("<I", data, s + 4)[0]
                    h = 8
                require(h <= n <= pos + length - s, "invalid firmware file section")
                if kind == 0x15:
                    name = data[s + h:s + n].decode("utf-16-le").rstrip("\0")
                elif kind == 0x10:
                    pe = data[s + h:s + n]
                s += (n + 3) & ~3
            require(name not in modules, f"duplicate firmware module: {name}")
            modules[name] = pe
        pos += (length + 7) & ~7
    return modules


def verify_probe_firmware(fd):
    modules = firmware_modules(fd)
    require(not {"UFSDxe", "SdccDxe"}.intersection(modules), "storage driver found in diagnostic firmware")
    require(b"RR_Ramoops" in fd and all(b"DGP1:" in modules.get(n, b"") for n in
            ("DxeCore", "RamManagerDxe", "BdsDxe")), "instrumented firmware or reservation missing")
    return modules


def verify_screen_firmware(fd):
    modules = verify_probe_firmware(fd)
    sec = outer_file(fd, "9affb503-e643-4141-8b90-17e8588b1d35", 3)
    require(b"Project Silicium for %a %a" in sec,
            "firmware lacks the early DEBUG screen banner")
    require(modules.get("SimpleFbDxe") and b"DODGE EFI BEFORE USB:" in modules["RamManagerDxe"],
            "firmware lacks the screen memory report")
    require("OplusProject" not in modules, "screen firmware contains the UFS-dependent OplusProject driver")


def verify_bundle(directory):
    manifest = {}
    for line in (directory / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        digest, name = line.split()
        require(re.fullmatch("[0-9a-f]{64}", digest) and name in FILES and name not in manifest,
                "invalid diagnostic SHA256SUMS")
        manifest[name] = digest
    require(set(manifest) == FILES, "incomplete diagnostic bundle")
    blobs = {name: (directory / name).read_bytes() for name in FILES}
    require(all(sha(data) == manifest[name] for name, data in blobs.items()), "bundle checksum mismatch")
    img = parse_image(blobs[TEMPLATE])
    require(img.ticket == EMPTY and img.payload == blobs["usb-payload.bin"] and img.loader == blobs["loader.efi"]
            and img.fd == blobs["SILICIUM_UEFI.fd"], "embedded probe components differ")
    verify_probe_firmware(img.fd)
    return img


def prepare(directory, output, screen_firmware=None, screen_sha256=None):
    original = verify_bundle(directory)
    fd = original.fd
    if screen_firmware is not None or screen_sha256 is not None:
        require(screen_firmware is not None and re.fullmatch("[0-9a-f]{64}", screen_sha256 or ""),
                "supply both the screen firmware file and its CI SHA-256")
        with screen_firmware.open("rb") as stream:
            fd = stream.read(len(original.fd) + 1)
        require(len(fd) == len(original.fd), "screen firmware must be a 3 MiB dodge FD")
        require(sha(fd) == screen_sha256, "screen firmware SHA-256 differs from CI")
        verify_screen_firmware(fd)
    token = secrets.token_hex(16).encode()
    require(token != EMPTY, "empty trial ID")
    offset = original.payload_offset + 32
    fd_at = original.payload_offset - len(original.fd)
    raw = (original.raw[:fd_at] + fd + original.raw[original.payload_offset:offset] +
           token + original.raw[offset + 32:])
    kernel = gzip.compress(raw, compresslevel=6, mtime=0) + original.dtb
    header = bytearray(original.header)
    struct.pack_into("<I", header, 8, len(kernel))
    image = bytes(header) + kernel + bytes(page(len(kernel)) - len(kernel)) + original.tail
    verified = parse_image(image)
    require(verified.ticket == token and verified.raw == raw and verified.dtb == original.dtb and
             verified.tail == original.tail and verified.fd == fd and verified.loader == original.loader,
            "personalized image verification failed")
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".memprobe-", delete=False) as stream:
            staged = Path(stream.name)
            stream.write(image)
            stream.flush()
            os.fsync(stream.fileno())
        require(sha(staged.read_bytes()) == sha(image), "disk readback differs")
        if os.name == "nt":
            os.rename(staged, output)  # Windows refuses an existing destination.
        else:
            os.link(staged, output)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    print(f"{output.resolve()}\nSHA256 {sha(image)}\ntrial {token.decode()}")
