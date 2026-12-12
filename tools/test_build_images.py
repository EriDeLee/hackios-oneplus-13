"""Regression checks for fragmented input files in the Windows APFS builder."""
import io
import struct
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from build_images import (
    ContainerExtentsSource,
    _build_zlib_rsrc_from_source,
    _compress_large_file_parallel,
)


class CompressionTests(unittest.TestCase):
    def check_fork(self, fork, original):
        # Read each piece independently, as a page-in at that file offset would.
        base = struct.unpack_from(">I", fork)[0] + 4
        count = struct.unpack_from("<I", fork, base)[0]
        self.assertEqual(count, (len(original) + 65535) // 65536)
        for i in range(count):
            offset, size = struct.unpack_from("<II", fork, base + 4 + 8 * i)
            data = fork[base + offset : base + offset + size]
            plain = data[1:] if data[0] == 0xFF else zlib.decompress(data)
            self.assertEqual(plain, original[i * 65536 : (i + 1) * 65536])

    def test_short_extents_holes_and_partial_final_block(self):
        path = Path("memory.dmg")
        disk = io.BytesIO(bytes(4096) + b"A" * 40960 + b"B" * 65536)
        runs = [(0, 11, 65536), (69632, 0, 4096), (73728, 1, 40960)]
        original = b"B" * 65536 + bytes(8192) + b"A" * 40321
        src = ContainerExtentsSource(path, runs, len(original), fh_map={path: disk})
        kind, fork = _build_zlib_rsrc_from_source(src, 4096, 65536, 3804)
        self.assertEqual(kind, "rsrc_bytes")
        self.check_fork(fork, original)

    def test_parallel_equal_count_with_wrong_interior_boundary(self):
        # Splitting at 4 KiB still gives 17 pieces, but a short *first* piece
        # would shift every subsequent read. A count check alone misses this.
        path = Path("memory.dmg")
        original = b"X" * 4096 + b"Y" * (1 << 20)
        disk = io.BytesIO(bytes(4096) + original[4096:] + original[:4096])
        runs = [(0, 257, 4096), (4096, 1, 1 << 20)]
        src = ContainerExtentsSource(path, runs, len(original), fh_map={path: disk})
        with ThreadPoolExecutor(2) as pool:
            fork = _compress_large_file_parallel(src, 4096, 65536, 6, pool)
        self.assertIsNotNone(fork)
        self.check_fork(fork, original)


if __name__ == "__main__":
    unittest.main()
