"""Loader compatibility checks without device firmware or an attached phone."""
import struct
import tempfile
import unittest
from pathlib import Path

from assemble_ramboot import deadline_payload, loader_payload, sha


class LoaderIdentityTests(unittest.TestCase):
    commit = "1234567890abcdef" * 2 + "12345678"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def bundle(self, version, *, extra=b"", protection=b"disabled in zero-write RAM-boot mode"):
        # Just enough of a PE header to distinguish a 64-bit Arm EFI application.
        header = bytearray(256)
        header[:2] = b"MZ"
        struct.pack_into("<I", header, 60, 64)
        struct.pack_into("<4sH", header, 64, b"PE\0\0", 0xaa64)
        struct.pack_into("<H", header, 88, 0x20b)
        struct.pack_into("<H", header, 156, 10)
        loader = bytes(header) + b"\0".join((b"XNULOADER-VERSION:" + version,
                                            self.commit.encode(), protection, extra))
        body = struct.pack("<16sII", b"loader.efi", len(loader), 0) + loader + bytes(-len(loader) % 16)
        body += struct.pack("<16sII16s", b"usb", 2, 0, b"1\0") + bytes(24)
        usb = struct.pack("<4sI", b"XNUP", len(body)) + body
        files = {"loader.efi": loader, "usb-payload.bin": usb}
        for name, data in files.items():
            (self.folder / name).write_bytes(data)
        (self.folder / "SHA256SUMS").write_text(
            "".join(f"{sha(data)}  {name}\n" for name, data in files.items()), encoding="ascii")
        return usb

    def test_release_names_preserve_provenance_and_write_protection_checks(self):
        for version in (b"dodge-zw-23", b"dodge-ram-24"):
            with self.subTest(version=version):
                usb = self.bundle(version)
                self.assertEqual(loader_payload(self.folder, self.commit), usb)
                with self.assertRaisesRegex(ValueError, "build or mode"):
                    loader_payload(self.folder, "a" * 40)
                (self.folder / "usb-payload.bin").write_bytes(usb + b"\0")
                with self.assertRaisesRegex(ValueError, "checksum"):
                    loader_payload(self.folder, self.commit)
                for change in ({"extra": b"DGP1:"}, {"protection": b""}):
                    self.bundle(version, **change)
                    with self.assertRaisesRegex(ValueError, "build or mode"):
                        loader_payload(self.folder, self.commit)

    def test_deadline_needs_matching_loader_and_no_change_to_loader_bytes(self):
        with self.assertRaisesRegex(ValueError, "handoff"):
            deadline_payload(self.bundle(b"dodge-zw-23"))
        usb = self.bundle(b"dodge-ram-121", extra=b"dodge-dxe-guard\0helper-off-v1\0")
        guarded = deadline_payload(usb)
        self.assertEqual(len(guarded) % 16, 0)
        size, = struct.unpack_from("<I", guarded, 4)
        self.assertEqual(guarded[8:32], b"dodge-dxe-v1".ljust(24, b"\0"))
        self.assertEqual(guarded[32:8 + size], usb[8:])
        self.assertEqual(guarded[8 + size:], bytes(8))
        for invalid in (guarded, usb[1:], usb + bytes(16)):
            with self.assertRaises(ValueError):
                deadline_payload(invalid)

    def test_probe_or_unknown_version_is_not_a_ram_loader(self):
        for version in (b"dodge-mp-15", b"dodge-probe-24", b"dodge-ram-", b"dodge-ram-24-debug"):
            self.bundle(version)
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "build or mode"):
                loader_payload(self.folder, self.commit)


if __name__ == "__main__":
    unittest.main()
