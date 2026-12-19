"""Validate private A830 driver cache records and build Mesa's read-only Fossilize pair."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import struct
import uuid
import zlib


HEADER = struct.Struct("<8s36sI")
ENTRY = struct.Struct("<64sI")
MAX_BYTES = 12 << 20
GPU = "Adreno (TM) 830"
FOZ = b"\x81FOSSILIZEDB\0\0\0\x06"
HEX = re.compile(rb"[0-9a-f]{64}")
ENV = {"MESA_DISK_CACHE_COMBINE_RW_WITH_RO_FOZ": "true", "MESA_DISK_CACHE_READ_ONLY_FOZ_DBS": "dodge"}
CLIENTS = {"com.apple.SpringBoard", "com.apple.backboardd", "com.apple.iconservices.iconservicesagent",
           "com.apple.cameracaptured"}

# The checked clients have the same 72 required entry points as the
# R142 runtime. Their only extra lookup (rwa_dodge_private_v1) is optional.
# Pin the reviewed binaries, not a user-supplied build number or UUID.
WARM_AIR = "15a74951e837576a8f56caa365df8cd5ce2610cf5d8f4b2a9084d02ac4c7b940"
WARM_METAL = {
    ("f929743cd3735e159b8cfadc78999b377c3a4c61b63f399f2ed7dc565cdeb53f",
     "51611c7dc3de0b83cc9217cdbd93e40b28f078d22da4787c41cf9fdd55e98367"),
    ("19e000c099c596c3964eb7903aeb32e77dd7065ec8e9e1fade7e28b4459f1ffc",
     "eece1c4595663b010f07badf9c96f1b5e339bc2c10d5182ce25d4740e3fa9584"),
    ("e9eefd3773033ae30f77e1f2ecdb59e3f82146a3af81d965d4c4a6b21f0182a3",
     "b08883a338f3a3c0312b06d1384028d7b1ffa88785318470c88e8d38d7322f51"),
    ("8ec036d0dff06e989a02f62147bbdb323c7ec78e01e5c93a6f919736abdb8104",
     "28b9578a15176c6bb37e300bd0553345fe880e255ebda9ca387659e72000f3c0"),
}


def warm_runtime(directory: Path, clients: tuple[bytes, bytes]) -> bytes:
    """Select the original signed library. Never transplant an IR3 packet across UUIDs."""
    if tuple(hashlib.sha256(b).hexdigest() for b in clients) not in WARM_METAL:
        raise ValueError("unverified Metal pair for the warm A830 runtime")
    image = (directory / "libannibaleair.dylib").read_bytes()
    record = json.loads((directory / "air-build-record.json").read_bytes())
    if (hashlib.sha256(image).hexdigest() != WARM_AIR or not isinstance(record, dict) or
            record.get("library_sha256") != WARM_AIR or record.get("library_bytes") != len(image) or
            record.get("signed") != "adhoc"):
        raise ValueError("expected the original signed R142 AIR runtime and build record")
    return image


def air_uuid(image: bytes) -> str:
    """Use the same LC_UUID as ir3_disk_cache_init, never a host path or build number."""
    if len(image) < 32 or struct.unpack_from("<4I", image) != (0xfeedfacf, 0x100000c, 0x80000002, 6):
        raise ValueError("expected an arm64e AIR library")
    count, length = struct.unpack_from("<II", image, 16)
    at, end = 32, 32 + length
    found = None
    if end > len(image) or count > length // 8:
        raise ValueError("invalid AIR load commands")
    for _ in range(count):
        if at + 8 > end:
            raise ValueError("truncated AIR command")
        kind, size = struct.unpack_from("<II", image, at)
        if size < 8 or at + size > end:
            raise ValueError("invalid AIR command length")
        if kind == 0x1b:
            if size != 24 or found is not None:
                raise ValueError("invalid AIR UUID")
            found = uuid.UUID(bytes=image[at + 8:at + 24])
        at += size
    if at != end or not found or not found.int:
        raise ValueError("missing AIR library identity")
    return str(found)


def _crc(data: bytes) -> int:
    # Mesa util_hash_crc32 returns the complement of zlib's CRC.
    return zlib.crc32(data) ^ 0xffffffff


def _validate_entry(body: bytes) -> None:
    # Mesa 26.2.5: version, NUL-terminated driver and renderer, pointer
    # size, uint64 driver flags, aligned metadata kind and two uint32s.
    if (body[:1] != b"\x01" or not HEX.fullmatch(body[1:65]) or
            body[65:83] != b"\0" + GPU.encode() + b"\0\x08" or body[91] != 0):
        raise ValueError("wrong IR3 driver header")
    kind, checksum, size = struct.unpack_from("<III", body, 92)
    data = body[104:]
    if kind or not 0 < size <= 4 << 20 or _crc(data) != checksum:
        raise ValueError("invalid IR3 entry metadata or checksum")
    stream = zlib.decompressobj()
    try:
        plain = stream.decompress(data, size + 1)
    except zlib.error as exc:
        raise ValueError("bad IR3 compressed stream") from exc
    if len(plain) != size or not stream.eof or stream.unconsumed_tail or stream.unused_data:
        raise ValueError("IR3 payload length mismatch")


@dataclass(frozen=True)
class Archive:
    image: str
    driver: str
    count: int
    data: bytes
    index: bytes


def _packet(packet: bytes, expected_image: str | None):
    if not HEADER.size <= len(packet) <= MAX_BYTES:
        raise ValueError("invalid IR3 packet size")
    magic, ident, count = HEADER.unpack_from(packet)
    if magic != b"DODGIR31" or not 0 < count <= 4096:
        raise ValueError("invalid IR3 packet header")
    image = ident.decode("ascii")
    if str(uuid.UUID(image)) != image or (expected_image is not None and image != expected_image):
        raise ValueError("IR3 packet belongs to another AIR build")
    at = HEADER.size
    entries = {}
    driver_header = None
    for _ in range(count):
        if at + ENTRY.size > len(packet):
            raise ValueError("truncated IR3 entry")
        key, n = ENTRY.unpack_from(packet, at)
        at += ENTRY.size
        if not HEX.fullmatch(key) or not 104 < n <= 512 << 10 or n > len(packet) - at:
            raise ValueError("bad IR3 record boundary or key")
        body = packet[at:at + n]
        at += n
        _validate_entry(body)
        if driver_header is None:
            driver_header = body[:91]
        # Mesa indexes by 64 bits, then compares the full 160-bit FOZ key.
        if key[:16] in entries or body[:91] != driver_header:
            raise ValueError("ambiguous IR3 index or mixed driver identities")
        entries[key[:16]] = (key, body)
    if at != len(packet):
        raise ValueError("trailing IR3 packet bytes")
    return image, driver_header, entries


def archive(packet: bytes, expected_image: str | None = None, *, paired: bytes | None = None) -> Archive:
    """Build one deterministic read-only cache for both arms of a compiler trial."""
    image, driver_header, entries = _packet(packet, expected_image)
    if paired is not None:
        _, other_header, other = _packet(paired, image)
        if driver_header != other_header:
            raise ValueError("different IR3 driver identities in paired training")
        common = entries.keys() & other.keys()
        # Compare the entire 256-bit key and its original compressed record.
        # Neither a 64-bit index nor even the 160-bit FOZ key is enough.
        if any(entries[k] != other[k] for k in common):
            raise ValueError("conflicting IR3 keys or binaries in paired training")
        if not common or len(common) == min(len(entries), len(other)):
            raise ValueError("paired IR3 training needs shared entries and unique entries on both sides")
        entries.update(other)
        size = HEADER.size + sum(ENTRY.size + len(body) for _, body in entries.values())
        if len(entries) > 4096 or size > MAX_BYTES:
            raise ValueError("combined IR3 training exceeds packet limits")
    data, index = bytearray(FOZ), bytearray(FOZ)
    for full_key, body in sorted(entries.values()):
        key = full_key[:40]
        data.extend(key)
        index.extend(key)
        # The index points to the data record's payload header, not its key.
        index.extend(struct.pack("<4IQ", 8, 1, 0, 8, len(data)))
        data.extend(struct.pack("<4I", len(body), 1, _crc(body), len(body)))
        data.extend(body)
    return Archive(image, driver_header[1:65].decode("ascii"), len(entries), bytes(data), bytes(index))


def skeleton(seed: Archive) -> bytes:
    """Mint only the paths used by this driver and the two fixed file names."""
    root = "/private/var/db/annibale-ir3cache"
    lines = []
    for component in (seed.image, "mesa_shader_cache_sf", seed.driver, GPU):
        root += "/" + component
        lines.append(f"d\t777\t0\t0\t{root}\n")
    for name in ("dodge.foz", "dodge_idx.foz"):
        lines.append(f"f\t444\t0\t0\t{root}/{name}\t/share/{name}\n")
    return "".join(lines).encode("ascii")
