"""Exercise the real stream/response handling with an in-memory xnuloader peer."""
import contextlib
import ctypes
import hashlib
import io
import json
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import dodge_usb
import ramboot
from build_images import pipeline_seeds


class LoaderPipe:
    packet_size = 1024

    def __init__(self):
        self.commands = []
        self.replies = []
        self.total = self.received = self.window = self.left = 0
        self.disk = hashlib.sha256()
        self.payload = hashlib.sha256()
        self.buffers = set()
        self.status = "idle"

    def read(self, size):
        reply = self.replies.pop(0)
        assert 0 < len(reply) <= size
        return reply

    def write(self, data):
        assert not self.replies, "command before reply consumed"
        if self.left:
            assert isinstance(data, memoryview) and len(data) == min(1 << 20, self.left)
            if self.received < self.total:
                self.buffers.add(id(data.obj))
                self.disk.update(data)
                self.received += len(data)
            else:
                self.payload.update(data)
            self.left -= len(data)
            if not self.left:
                self.replies.append(b"OKAY")
            return

        command = data.decode("ascii")
        self.commands.append(command)
        reply = ""
        if command.startswith("getvar:"):
            state = "idle" if not self.total else "ready" if self.total == self.received else "receiving"
            reply = {
                "product": "xnuloader", "version-bootloader": "dodge-zw-23", "result": self.status,
                "ramdisk-protocol": "1", "dodge-ui-scale": "4", "dodge-ram16": "1",
                "watchdog": "armed", "boot-menu": "off",
                "max-download-size": "0xffffffff" if state == "receiving" else "0x03700000",
                "ramdisk-state": f"{state} {self.received:x} {self.total:x} {self.window:x}",
            }[command[7:]]
        elif command.startswith("oem ramdisk begin "):
            assert not self.total
            self.total, self.window = (int(v, 16) for v in command.split()[3:])
        elif re.fullmatch("download:[0-9a-f]{8}", command):
            self.left = int(command[9:], 16)
            assert self.total and self.left > 0
            if self.received < self.total:
                assert self.left <= self.total - self.received
            self.replies.append(b"DATA" + data[9:])
            return
        elif command == "oem run":
            assert self.total == self.received and self.payload.digest() != hashlib.sha256().digest()
        else:
            raise AssertionError(command)
        self.replies.append(b"OKAY" + reply.encode("ascii"))


class NativeUploadTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(tmp)
        self.system = self.folder / "system.apfs"
        self.kernel = self.folder / "kernel"
        self.helper = self.folder / "helper.apfs"
        self.kernel.write_bytes(b"kernel")
        self.helper.write_bytes(b"\0" * (1 << 20))
        self.data = b"".join(bytes([i]) * (1 << 20) for i in range(5)) + b"short tail"
        self.system.write_bytes(self.data)
        self.pipe = LoaderPipe()
        self.loader = dodge_usb.RamLoader(self.pipe)
        self.inputs = dict(system_bytes=len(self.data), block_bytes=2 << 20, window_bytes=13 << 30,
                           system_sha256=hashlib.sha256(self.data).hexdigest(),
                           block_sha256=[hashlib.sha256(self.data[i:i+(2 << 20)]).hexdigest()
                                         for i in range(0, len(self.data), 2 << 20)])
        self.enterContext(patch.object(ramboot, "open_loader", return_value=contextlib.nullcontext(self.loader)))
        self.enterContext(patch.object(ramboot, "run_fastboot", side_effect=AssertionError("external fastboot")))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def run_upload(self, *extra):
        args = ["ramboot.py", "run", "--kernel", str(self.kernel), "--helper-apfs", str(self.helper),
                "--system-apfs", str(self.system), "--block-mib", "2", *extra]
        with patch.object(sys, "argv", args), \
                patch.object(tempfile, "TemporaryDirectory", side_effect=AssertionError("temp directory")), \
                patch.object(Path, "write_bytes", side_effect=AssertionError("host file write")):
            return ramboot.main()

    @staticmethod
    def cache(tag=0, shape=64):
        payload = struct.pack("<II", 0x48455243, shape + 64) + bytes([tag]) * 32 + bytes(20 + shape)
        checksum = 2166136261
        for x in payload:
            checksum = ((checksum ^ x) * 16777619) & 0xffffffff
        return b"ANNHARV1" + struct.pack("<II", shape, 0) + payload + struct.pack("<I", checksum)

    def test_pipeline_collection_preserves_return_log_before_replacing_staged_data(self):
        log = b"previous boot\n== END OF LOG ==\n"
        data = self.cache()

        def stage(command):
            self.assertEqual(command, "oem recording")
            self.assertEqual((self.folder / "final.log").read_bytes(), log)

        loader = Mock()
        loader.command.side_effect = stage
        loader.getvar.side_effect = ["xnuloader", "running 0", "xnuloader", "returned 1 0",
                                     "xnuloader", "returned 1 0"]
        loader.read_staged.side_effect = [b"not a return log", log, data]
        with self.assertRaisesRegex(RuntimeError, "returned"):
            ramboot.collect_pipelines(loader, self.folder)
        with self.assertRaisesRegex(ValueError, "complete return log"):
            ramboot.collect_pipelines(loader, self.folder)
        loader.command.assert_not_called()
        ramboot.collect_pipelines(loader, self.folder)
        self.assertEqual((self.folder / "backboardd.harvest").read_bytes(), data)

        other = self.folder / "incomplete"
        loader.getvar.side_effect = ["xnuloader", "returned 1 0"]
        loader.read_staged.side_effect = [log, data[:-1] + bytes([data[-1] ^ 1])]
        with self.assertRaisesRegex(ValueError, "checksum"):
            ramboot.collect_pipelines(loader, other)
        self.assertEqual((other / "final.log").read_bytes(), log)
        self.assertFalse((other / "backboardd.harvest").exists())

    def test_ui_outbox_keeps_clients_separate_and_rejects_one_bad_record(self):
        def bundle(*parts):
            return struct.pack("<8s4I", b"DODGEUI1", *map(len, parts)) + b"".join(parts)

        caches = [self.cache(tag) for tag in range(4)]
        data = bundle(*caches)
        loader = Mock()
        loader.getvar.side_effect = ["xnuloader", "returned 1 0"]
        loader.read_staged.side_effect = [b"== END OF LOG ==\n", data]
        ramboot.collect_pipelines(loader, self.folder)
        self.assertFalse((self.folder / "backboardd.harvest").exists())
        seeds = pipeline_seeds((self.folder / "dodge-ui.harvest").read_bytes())
        names = ("backboardd", "SpringBoard", "WidgetRenderer_Default", "MercuryPosterExtension")
        self.assertEqual(seeds, {name: (caches[i], 1) for i, name in enumerate(names)})
        damaged = bytearray(data)
        damaged[24 + len(caches[0]) + 30] ^= 1
        for bad in (data[:22], data[:-1], data + b"x", bytes(damaged),
                    bundle(caches[0], b"", *caches[2:]), bundle(*caches[:3], self.cache(3, 80))):
            with self.assertRaises(ValueError):
                pipeline_seeds(bad)

    def test_complete_stream_and_payload_in_memory(self):
        self.assertEqual(self.run_upload(), 0)
        self.assertEqual(self.pipe.disk.digest(), hashlib.sha256(self.data).digest())
        self.assertEqual(len(self.pipe.buffers), 1)
        self.assertEqual(self.pipe.commands[-1], "oem run")
        self.assertFalse(self.pipe.replies)

    def test_manifest_pipeline_and_no_run(self):
        path = self.folder / "components.json"
        payload = ramboot.encode_xnup_payload(self.kernel, self.helper, ramboot.DEFAULT_CMDLINE)
        self.inputs.update(cmdline=ramboot.DEFAULT_CMDLINE, payload_sha256=hashlib.sha256(payload).hexdigest())
        path.write_text(json.dumps({"transfer_inputs": self.inputs}))
        self.assertEqual(self.run_upload("--manifest", str(path), "--no-run"), 0)
        self.assertEqual(self.pipe.disk.hexdigest(), self.inputs["system_sha256"])
        self.assertEqual(self.pipe.payload.hexdigest(), self.inputs["payload_sha256"])
        self.assertEqual(len(self.pipe.buffers), 2)
        self.assertNotIn("oem run", self.pipe.commands)

    def test_reject_bad_block_before_its_download(self):
        self.inputs["block_sha256"][1] = "0" * 64
        self.pipe.total, self.pipe.window = len(self.data), 13 << 30
        with self.assertRaisesRegex(ValueError, "block 2"):
            ramboot.upload_system_apfs(self.loader, self.system, "340000000", 2, allocated=True, inputs=self.inputs)
        self.assertEqual(self.pipe.received, 2 << 20)
        self.assertEqual([s for s in self.pipe.commands if not s.startswith("getvar:")], ["download:00200000"])

    def test_final_hash_checked_before_last_block_and_payload(self):
        self.inputs["system_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "system image"):
            ramboot.upload_system_apfs(self.loader, self.system, "340000000", 2, inputs=self.inputs)
        self.assertEqual(self.pipe.received, 4 << 20)
        self.assertNotIn("oem run", self.pipe.commands)

    def test_reuse_checks_exact_sizes_even_for_small_images(self):
        self.pipe.total = self.pipe.received = len(self.data)
        self.pipe.window = 14 << 30
        with self.assertRaisesRegex(RuntimeError, "ramdisk-state"):
            self.run_upload("--skip-system-upload")
        self.assertTrue(all(s.startswith("getvar:") for s in self.pipe.commands))
        self.pipe.window = 13 << 30
        self.assertEqual(self.run_upload("--skip-system-upload", "--no-run"), 0)
        self.assertEqual(sum(s.startswith("download:") for s in self.pipe.commands), 1)

    def test_busy_or_returned_kernel_is_never_overwritten(self):
        for status in ("running 0 0", "returned 100 0", "panic 10 0", "firmware-fault"):
            self.pipe.status = status
            with self.assertRaisesRegex(RuntimeError, "idle"):
                self.run_upload()
        self.assertTrue(all(s.startswith("getvar:") for s in self.pipe.commands))

    def test_returned_log_is_already_staged(self):
        with patch.object(self.pipe, "write") as write, \
                patch.object(self.pipe, "read", side_effect=[b"OKAYreturned 4 0", b"DATA00000004", b"done", b"OKAY"]):
            self.assertEqual(ramboot.fetch_loader_log(self.loader, None), "done")
        self.assertEqual([v.args[0] for v in write.call_args_list], [b"getvar:result", b"upload"])

    def test_bad_responses_never_trigger_a_retry(self):
        for reply in (b"DATA00000002", b"FAILinvalid", b"OKAY", b"DATAxyz"):
            with patch.object(self.pipe, "read", return_value=reply), patch.object(self.pipe, "write") as write:
                with self.assertRaises(RuntimeError):
                    self.loader.download(bytearray(b"abc"))
                write.assert_called_once_with(b"download:00000003")
        with patch.object(self.pipe, "read", side_effect=[b"DATA00000003", b"FAILshort"]), \
                patch.object(self.pipe, "write") as write:
            with self.assertRaisesRegex(RuntimeError, "short"):
                self.loader.download(bytearray(b"abc"))
            self.assertEqual(write.call_count, 2)

    def test_winusb_uses_slice_address_and_rejects_short_writes(self):
        buf = bytearray(b"prefix\0DATA\0suffix")
        native = object.__new__(dodge_usb._WinUSB)
        native.handle = 1

        def write(handle, endpoint, address, length, sent, overlapped):
            self.assertEqual(endpoint, 1)
            self.assertEqual(ctypes.cast(address, ctypes.c_void_p).value, ctypes.addressof(ctypes.c_ubyte.from_buffer(buf, 6)))
            self.assertEqual(ctypes.string_at(address, length), b"\0DATA\0")
            ctypes.cast(sent, ctypes.POINTER(ctypes.c_uint32))[0] = length - 1
            return 1

        native._write = write
        with self.assertRaisesRegex(OSError, "Short USB write"):
            native.write(memoryview(buf)[6:12])


if __name__ == "__main__":
    unittest.main()
