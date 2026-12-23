"""Metal pipeline recording validation shared by offline tools and the image builder."""
import struct


def pipeline_count(data: bytes) -> int:
    """Validate native ANNHARV1 record boundaries and checksums before seeding a RAM boot."""
    if not 80 <= len(data) <= 16 << 20 or not data.startswith(b"ANNHARV1"):
        raise ValueError("invalid Metal pipeline cache")
    shape, reserved = struct.unpack_from("<II", data, 8)
    if not 0 < shape <= 65536 or reserved:
        raise ValueError("invalid Metal pipeline shape")
    pos, count = 16, 0
    while pos < len(data):
        if len(data) - pos < 64 or count >= 512:
            raise ValueError("truncated or oversized Metal pipeline list")
        magic, n = struct.unpack_from("<II", data, pos)
        lengths = struct.unpack_from("<4I", data, pos + 40)
        if magic != 0x48455243 or not shape + 64 + sum(lengths) <= n <= len(data) - pos:
            raise ValueError("bad Metal pipeline record")
        h = 2166136261
        for byte in memoryview(data)[pos:pos + n - 4]:
            h = ((h ^ byte) * 16777619) & 0xffffffff
        if h != struct.unpack_from("<I", data, pos + n - 4)[0]:
            raise ValueError("Metal pipeline checksum mismatch")
        pos += n
        count += 1
    return count


UI_PIPELINE_CLIENTS = ("backboardd", "SpringBoard", "WidgetRenderer_Default", "MercuryPosterExtension")


def pipeline_seeds(data: bytes) -> dict[str, tuple[bytes, int]]:
    """Read a single native cache or the fixed-order PJZ110 UI outbox."""
    if not data.startswith(b"DODGEUI1"):
        return {UI_PIPELINE_CLIENTS[0]: (data, pipeline_count(data))}
    if not 24 <= len(data) <= 16 << 20:
        raise ValueError("invalid UI pipeline packet size")
    lengths = struct.unpack_from("<4I", data, 8)
    if min(lengths) < 80 or 24 + sum(lengths) != len(data):
        raise ValueError("invalid UI pipeline packet boundaries")
    seeds = {}
    pos = 24
    for name, length in zip(UI_PIPELINE_CLIENTS, lengths, strict=True):
        blob = data[pos:pos + length]
        seeds[name] = (blob, pipeline_count(blob))
        pos += length
    if len({blob[8:12] for blob, _ in seeds.values()}) != 1:
        raise ValueError("inconsistent UI pipeline shapes")
    return seeds
