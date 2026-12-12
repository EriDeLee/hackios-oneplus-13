"""Offline checks for selecting a resident-memory kernel before USB transfer."""
import contextlib
import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ramboot


class ResidentKernelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.kernel = self.folder / "kernel"
        self.root = self.folder / "root"
        self.root.write_bytes(b"helper")
        self.kernel.write_bytes(b"cpufreq: dodge idle tick ready\0")

    def invoke(self, *args):
        argv = ["ramboot.py", "--fastboot", "offline", *args,
                "--kernel", str(self.kernel), "--root-apfs", str(self.root)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                patch.object(ramboot, "run_fastboot", side_effect=AssertionError("unexpected USB access")):
            return ramboot.main()

    def test_old_governor_kernel_rejected_before_usb(self):
        disk = self.folder / "system"
        disk.write_bytes(b"resident")
        with self.assertRaisesRegex(ValueError, "resident memory patch"):
            self.invoke("run", "--window", "380000000", "--profile", "adaptive-kmem",
                        "--system-apfs", str(disk))

    def build(self, profile, window):
        out = self.folder / profile
        self.assertEqual(self.invoke("build-payload", "--out", str(out), "--profile", profile,
                                     "--window", window), 0)
        data = out.read_bytes()
        self.assertEqual(struct.unpack_from("<4sI", data), (b"XNUP", len(data) - 8))
        entries = {}
        pos = 8
        while pos < len(data) - 24:
            name, n, reserved = struct.unpack_from("<16sII", data, pos)
            self.assertEqual(reserved, 0)
            pos += 24
            entries[name.rstrip(b"\0")] = data[pos:pos + n]
            pos += (n + 15) & ~15
        self.assertEqual(data[pos:], bytes(24))
        return entries

    def test_layout_comparison_changes_only_one_argument(self):
        self.kernel.write_bytes(self.kernel.read_bytes() + b"dodge: zone VA 12 GiB for resident md0\0"
                                b"dodge: no memory for signature blob\0")
        for window in ("340000000", "380000000"):
            with self.subTest(window=window):
                base = self.build("adaptive", window)
                self.assertNotIn(b"dodge_kmem", base[b"cmdline"])
                self.assertEqual(base[b"memsize"], window.encode() + b"\0")
                base[b"cmdline"] = base[b"cmdline"][:-1] + b" dodge_kmem=1\0"
                self.assertEqual(self.build("adaptive-kmem", window), base)
        with self.assertRaisesRegex(ValueError, "13 or 14 GiB"):
            self.build("adaptive-kmem", "360000000")


if __name__ == "__main__":
    unittest.main()
