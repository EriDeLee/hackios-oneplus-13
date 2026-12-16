"""Exercise the Adreno handoff and the lookup used by Mesa 26.2.5."""
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import uuid
import zlib

import ir3_cache


IMAGE = "00000000-0000-0000-0000-000000000001"


def item(key, plain, driver=b"d" * 64, size=None):
    data = zlib.compress(plain)
    body = b"\x01" + driver + b"\0Adreno (TM) 830\0\x08" + bytes(9)
    body += struct.pack("<III", 0, ~zlib.crc32(data) & 0xffffffff, len(plain) if size is None else size) + data
    return key + struct.pack("<I", len(body)) + body


def packet(*items):
    return b"DODGIR31" + IMAGE.encode() + struct.pack("<I", len(items)) + b"".join(items)


class Ir3Tests(unittest.TestCase):
    def test_warm_runtime_checks_both_clients_and_full_image_even_with_the_same_uuid(self):
        image = struct.pack("<8I", 0xfeedfacf, 0x100000c, 0x80000002, 6, 1, 24, 0, 0)
        image += struct.pack("<II", 0x1b, 24) + uuid.UUID(IMAGE).bytes + b"original"
        clients = (b"library", b"bundle")
        digest = hashlib.sha256(image).hexdigest()
        allow = {tuple(hashlib.sha256(x).hexdigest() for x in clients)}
        with tempfile.TemporaryDirectory() as temp, patch.object(ir3_cache, "WARM_AIR", digest), \
                patch.object(ir3_cache, "WARM_METAL", allow):
            folder = Path(temp)
            library = folder / "libannibaleair.dylib"
            library.write_bytes(image)
            record = folder / "air-build-record.json"
            proof = {"signed": "adhoc", "library_bytes": len(image), "library_sha256": digest}
            record.write_text(json.dumps(proof))
            self.assertEqual(ir3_cache.warm_runtime(folder, clients), image)
            for bad in ((clients[0], b"wrong"), (b"wrong", clients[1]), clients[::-1]):
                with self.assertRaisesRegex(ValueError, "Metal pair"):
                    ir3_cache.warm_runtime(folder, bad)
            record.write_text(json.dumps(proof | {"library_bytes": len(image) + 1}))
            with self.assertRaisesRegex(ValueError, "build record"):
                ir3_cache.warm_runtime(folder, clients)
            record.write_text(json.dumps(proof))
            library.write_bytes(image[:-1] + b"s")
            self.assertEqual(ir3_cache.air_uuid(library.read_bytes()), IMAGE)
            with self.assertRaisesRegex(ValueError, "signed"):
                ir3_cache.warm_runtime(folder, clients)

    def test_matched_replay_preserves_both_variants_and_one_copy_of_each_shared_record(self):
        shared = item(b"c" * 64, b"same")
        baseline = item(b"a" * 64, b"six")
        candidate = item(b"b" * 64, b"five")
        left, right = packet(shared, baseline), packet(candidate, shared)
        both = ir3_cache.archive(packet(shared, candidate, baseline), IMAGE)
        self.assertEqual(ir3_cache.archive(left, IMAGE, paired=right), both)
        self.assertEqual(ir3_cache.archive(right, IMAGE, paired=left), both)
        self.assertEqual(both.count, 3)
        for bad in (right[:-1], right.replace(IMAGE.encode(), (IMAGE[:-1] + "2").encode()),
                    packet(item(b"c" * 64, b"different"), candidate),
                    packet(item(b"c" * 40 + b"e" * 24, b"same"), candidate),
                    packet(item(b"c" * 16 + b"e" * 48, b"same"), candidate),
                    packet(item(b"b" * 64, b"five", driver=b"e" * 64)),
                    packet(candidate), packet(shared), left):
            with self.assertRaises(ValueError):
                ir3_cache.archive(left, IMAGE, paired=bad)

    def test_pair_cannot_double_the_export_bounds(self):
        def group(first, end):
            return packet(*(item(f"{i:016x}".encode() + b"0" * 48, b"program") for i in range(first, end)))
        left, right = group(0, 2049), group(2048, 4097)
        with self.assertRaisesRegex(ValueError, "combined IR3"):
            ir3_cache.archive(left, IMAGE, paired=right)
        with patch.object(ir3_cache, "MAX_BYTES", len(group(0, 3)) - 1):
            with self.assertRaisesRegex(ValueError, "combined IR3"):
                ir3_cache.archive(group(0, 2), IMAGE, paired=group(1, 3))

    def test_mesa_lookup_uses_header_offset_and_complemented_crc(self):
        original = {b"f" * 64: b"vertex" * 4096, b"0" * 64: b"fragment" * 53}
        records = [item(k, v) for k, v in original.items()]
        cache = ir3_cache.archive(packet(*records), IMAGE)
        self.assertEqual(cache, ir3_cache.archive(packet(*reversed(records)), IMAGE))
        self.assertEqual(cache.index[:16], b"\x81FOSSILIZEDB\0\0\0\x06")
        self.assertEqual(cache.index[:16], cache.data[:16])
        self.assertEqual(len(cache.index), 16 + 64 * len(original))
        for key, plain in original.items():
            pos, = [i for i in range(16, len(cache.index), 64) if cache.index[i:i + 16] == key[:16]]
            self.assertEqual(cache.index[pos:pos + 40], key[:40])
            offset, = struct.unpack_from("<Q", cache.index, pos + 56)
            length, fmt, check, raw = struct.unpack_from("<4I", cache.data, offset)
            self.assertEqual((fmt, raw), (1, length))
            body = cache.data[offset + 16:offset + 16 + length]
            self.assertEqual(zlib.crc32(body) ^ check, 0xffffffff)
            self.assertEqual(zlib.decompress(body[104:]), plain)

    def test_reject_wrong_library_or_mixed_drivers(self):
        image = struct.pack("<8I", 0xfeedfacf, 0x100000c, 0x80000002, 6, 1, 24, 0, 0)
        image += struct.pack("<II", 0x1b, 24) + uuid.UUID(IMAGE).bytes
        self.assertEqual(ir3_cache.air_uuid(image), IMAGE)
        with self.assertRaises(ValueError):
            ir3_cache.air_uuid(image[:-1])
        entry = item(b"0" * 64, b"shader")
        with self.assertRaises(ValueError):
            ir3_cache.archive(packet(entry), IMAGE[:-1] + "2")
        with self.assertRaises(ValueError):
            ir3_cache.archive(packet(entry, item(b"1" * 64, b"other", b"a" * 64)))

    def test_fail_closed_on_partial_data_invalid_keys_and_index_collisions(self):
        first = item(b"0" * 64, b"first")
        p = packet(first)
        for bad in (p[:-1], p + b"extra", p[:-1] + bytes([p[-1] ^ 1]),
                    packet(first, item(b"0" * 16 + b"2" * 48, b"collision")),
                    packet(item(b"/" * 64, b"invalid")), packet(item(b"d" * 64, b"large", size=1)),
                    packet(item(b"d" * 64, b"tiny", size=2**32 - 1))):
            with self.subTest(length=len(bad)), self.assertRaises(ValueError):
                ir3_cache.archive(bad)
