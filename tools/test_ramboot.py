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
        self.enterContext(patch.object(ramboot, "open_loader", side_effect=AssertionError("unexpected USB access")))

    def invoke(self, *args, legacy=False):
        argv = ["ramboot.py", *args,
                "--kernel", str(self.kernel), "--root-apfs" if legacy else "--helper-apfs", str(self.root)]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                patch.object(ramboot, "run_fastboot", side_effect=AssertionError("unexpected USB access")):
            return ramboot.main()

    def test_old_governor_kernel_rejected_before_usb(self):
        disk = self.folder / "system"
        disk.write_bytes(b"resident")
        with self.assertRaisesRegex(ValueError, "resident memory patch"):
            self.invoke("run", "--ram-gib", "14", "--profile", "adaptive-kmem",
                        "--system-apfs", str(disk))

    def build(self, profile, ram_gib, *options):
        out = self.folder / profile
        self.assertEqual(self.invoke("build-payload", "--out", str(out), "--profile", profile,
                                     "--ram-gib", str(ram_gib), *options), 0)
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
        for ram_gib, encoded in ((13, b"340000000\0"), (14, b"380000000\0")):
            with self.subTest(ram_gib=ram_gib):
                base = self.build("adaptive", ram_gib)
                self.assertNotIn(b"dodge_kmem", base[b"cmdline"])
                self.assertEqual(base[b"memsize"], encoded)
                rebalanced = self.build("adaptive-kmem", ram_gib)
                self.assertEqual(rebalanced[b"cmdline"].count(b" dodge_kmem=1 "), 1)
                rebalanced[b"cmdline"] = rebalanced[b"cmdline"].replace(b" dodge_kmem=1", b"")
                self.assertEqual(rebalanced, base)
        with self.assertRaisesRegex(ValueError, "13 or 14 GiB"):
            self.invoke("build-payload", "--profile", "adaptive-kmem", "--window", "360000000",
                        "--out", str(self.folder / "bad"))

    def test_recovery_and_full_panel_geometry(self):
        kernel = self.kernel.read_bytes() + b"dodge: zone VA 12 GiB for resident md0\0dodge: no memory for signature blob\0"
        self.kernel.write_bytes(kernel)
        with self.assertRaisesRegex(ValueError, "recovery path"):
            self.build("adaptive-recover", 14)
        self.kernel.write_bytes(kernel + b"GPU recovery completed; submissions resumed\0")
        control = self.build("adaptive-kmem", 14)
        default = self.build("adaptive-recover", 14)
        for name, width in (("native", 1440), ("native-4x", 1440), ("large", 1200), ("larger", 1080)):
            with self.subTest(display=name):
                result = self.build("adaptive-recover", 14, "--display", name)
                self.assertEqual({**result, b"cmdline": control[b"cmdline"]}, control)
                args = result[b"cmdline"][:-1].decode().split()
                settings = dict(a.split("=", 1) for a in args)
                self.assertEqual(len(settings), len(args))
                self.assertEqual(settings["gpu_coherent"], "0")
                self.assertEqual(settings["gpu_recover"], "1")
                self.assertEqual(settings["dodge_kmem"], "1")
                self.assertLessEqual(len(result[b"cmdline"]) + 36, 1024)
                if width == 1440:
                    self.assertFalse({"fbwidth", "fbheight", "fbpitch", "fbscale"}.intersection(settings))
                    if name == "native":
                        self.assertNotIn("dodge_ui_scale", settings)
                        self.assertEqual(result[b"cmdline"][:-1] + b" dodge_ui_scale=4\0", default[b"cmdline"])
                    else:
                        self.assertEqual(result, default)
                else:
                    height = int(settings["fbheight"])
                    self.assertNotIn("dodge_ui_scale", settings)
                    self.assertEqual(int(settings["fbwidth"]), width)
                    self.assertEqual(width * 3168, height * 1440)
                    self.assertEqual((width % 3, height % 3), (0, 0))

    def test_implicit_display_matches_four_x_and_custom_cmdline_stays_literal(self):
        out = self.folder / "payload"
        self.invoke("build-payload", "--out", str(out))
        self.assertIn(b" dodge_ui_scale=4\0", out.read_bytes())
        self.invoke("build-payload", "--out", str(out), "--cmdline", "test=1")
        self.assertNotIn(b"dodge_ui_scale", out.read_bytes())
        for profile in ("desktop", "adaptive"):
            self.assertEqual(self.build(profile, 14), self.build(profile, 14, "--display", "native-4x"))

    def test_display_buffering_needs_new_kernel_and_native_geometry(self):
        self.kernel.write_bytes(self.kernel.read_bytes() + b"dodge: zone VA 12 GiB for resident md0\0"
                                b"dodge: no memory for signature blob\0GPU recovery completed; submissions resumed\0")
        with self.assertRaisesRegex(ValueError, "display buffering"):
            self.build("adaptive-display", 14)
        self.kernel.write_bytes(self.kernel.read_bytes() + b"dodge: native double buffer active\0")
        for ram_gib, options in ((13, []), (14, ["--display", "large"]), (14, ["--display", "native"])):
            with self.subTest(ram_gib=ram_gib, options=options), self.assertRaisesRegex(ValueError, "requires native-4x"):
                self.build("adaptive-display", ram_gib, *options)
        control = self.build("adaptive-display", 14)
        args = control[b"cmdline"][:-1].decode().split()
        for arg in ("gpu_coherent=1", "gpu_recover=1", "dodge_kmem=1", "fb_dcs=0",
                    "fb_flip=2", "dodge_ui_scale=4"):
            self.assertEqual(args.count(arg), 1)
        for name, mode in (("single", 0), ("probe", 1), ("double", 2)):
            other = self.build("adaptive-display", 14, "--display-buffering", name)
            self.assertEqual(other, {**control, b"cmdline": control[b"cmdline"].replace(
                b"fb_flip=2", f"fb_flip={mode}".encode())})
        for extra in ("fb_dim=1", "fb_dpu_scale=1", "fb_dcs=4", "fb_idle_probe=3", "fb_flip=1"):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "buffering|fb_flip"):
                self.invoke("build-payload", "--out", str(self.folder / "bad"), "--cmdline",
                            "dodge_ui_scale=4 fb_dcs=0 fb_flip=2 " + extra)

    def test_native_scale_cannot_silently_downsample_or_use_a_legacy_loader(self):
        for extra in ("fbwidth=1200", "fbheight=2640", "fbscale=2", "fbpitch=460", "dodge_ui_scale=4"):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "native-4x"):
                self.invoke("build-payload", "--out", str(self.folder / "bad"), "--cmdline",
                            "dodge_ui_scale=4 " + extra)
        with self.assertRaisesRegex(ValueError, "requires v57"):
            self.build("desktop", 14, "--display", "native-4x", "--identity", "d22")
        disk = self.folder / "system"
        disk.write_bytes(b"resident")
        with patch.object(ramboot, "open_loader") as opened:
            loader = opened.return_value.__enter__.return_value
            loader.getvar.side_effect = {"result": "idle", "version-bootloader": "dodge-zw-14",
                                         "ramdisk-protocol": "1", "dodge-ui-scale": ""}.__getitem__
            with self.assertRaisesRegex(RuntimeError, "loader does not support"):
                self.invoke("run", "--system-apfs", str(disk), "--profile", "desktop")
            loader.command.assert_not_called()

    def test_extended_window_needs_matching_layout_and_isolates_memory_change(self):
        markers = (ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, b"dodge: no memory for signature blob",
                   b"GPU recovery completed; submissions resumed", ramboot.DOUBLE_BUFFER_MARKER)
        self.kernel.write_bytes(b"\0".join(markers))
        with self.assertRaisesRegex(ValueError, "16 GiB resident layout"):
            self.build("adaptive-display", 16)
        self.kernel.write_bytes(b"\0".join((*markers, ramboot.EXTENDED_MARKER)))
        for value in ("382000000", "3c0000000", "3fe000000", "400000001", "402000000", "480000000"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ramboot.window_bytes(value)
        for size in ((10 << 30) - 1, (11 << 30) + 1):
            with self.assertRaisesRegex(ValueError, "resident system disk"):
                ramboot.window_bytes("400000000", size)
        self.assertEqual(ramboot.window_bytes("400000000", 0x288ca0000), 16 << 30)
        control = self.build("adaptive-display", 14)
        trial = self.build("adaptive-display", 16)
        self.assertEqual(trial, {**control, b"memsize": b"400000000\0"})
        with self.assertRaisesRegex(ValueError, "requires adaptive-display"):
            ramboot.desktop_cmdline(16 << 30, True, rebalance=True, recover=True)

    def test_battery_transport_cannot_use_the_wrong_kernel_or_loader_power_path(self):
        markers = [ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, b"dodge: no memory for signature blob",
                   b"GPU recovery completed; submissions resumed", ramboot.DOUBLE_BUFFER_MARKER,
                   ramboot.EXTENDED_MARKER, b"dodge: RAM boot UTC"]
        self.kernel.write_bytes(b"\0".join(markers))
        with self.assertRaisesRegex(ValueError, "battery DSP"):
            self.build("adaptive-display", 16, "--battery-dsp")
        self.kernel.write_bytes(b"\0".join([*markers, ramboot.BATTERY_MARKER]))
        with self.assertRaisesRegex(ValueError, "RTC"):
            self.build("adaptive-display", 16, "--battery-dsp", "--boot-utc", "1546214400")
        payload = self.build("adaptive-display", 16, "--battery-dsp", "--boot-utc", "1797125713")
        cmd = payload[b"cmdline"][:-1].decode()
        self.assertIn("dodge_utc=1797125713", cmd)
        self.assertIn("batt_dsp=4", cmd)
        for conflict in ("battery=1", "adsp=1", "ufs=2"):
            with self.subTest(conflict=conflict), self.assertRaisesRegex(ValueError, "battery DSP"):
                ramboot.encode_xnup_payload(self.kernel, self.root, cmd + " " + conflict, memsize_hex="400000000")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0OnePlus LPASS read-only PCM\0OnePlus 13 stereo ready")
        with self.assertRaisesRegex(ValueError, "speaker profile missing"):
            self.build("adaptive-display", 16, "--battery-dsp", "--speakers")

    def test_haptics_require_the_power_bridge_and_exact_oneplus_profile(self):
        markers = [ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, b"dodge: no memory for signature blob",
                   b"GPU recovery completed; submissions resumed", ramboot.DOUBLE_BUFFER_MARKER,
                   ramboot.EXTENDED_MARKER, ramboot.BATTERY_MARKER]
        self.kernel.write_bytes(b"\0".join(markers))
        with self.assertRaisesRegex(ValueError, "haptic"):
            self.build("adaptive-display", 16, "--haptic", "pulse")
        args = ("adaptive-display", 16, "--battery-dsp")
        with self.assertRaisesRegex(ValueError, "haptic"):
            self.build(*args, "--haptic", "ios")
        self.kernel.write_bytes(b"\0".join([*markers, *ramboot.HAPTIC_MARKERS]))
        self.assertNotIn(b"dodge_haptic=", self.build(*args)[b"cmdline"])
        for n, key in enumerate(("identify", "pulse", "ios"), 1):
            cmd = self.build(*args, "--haptic", key)[b"cmdline"][:-1].decode()
            self.assertIn(f"dodge_haptic={n}", cmd.split())
        for bad in (cmd.replace("dodge_haptic=3", "dodge_haptic=4"), cmd.replace(ramboot.BATTERY_ARGS, ""),
                    cmd + " haptic_amp=1", cmd + " hv_haptic=4", cmd + " haptic_vmax_mv=6000"):
            with self.assertRaisesRegex(ValueError, "haptic"):
                ramboot.encode_xnup_payload(self.kernel, self.root, bad, memsize_hex="400000000")

    def test_camera_program_needs_a_matching_kernel_helper_and_ram_boot(self):
        self.kernel.write_bytes(b"\0".join((ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, ramboot.EXTENDED_MARKER,
                                          ramboot.DOUBLE_BUFFER_MARKER, b"dodge: no memory for signature blob",
                                          b"GPU recovery completed; submissions resumed", b"dodge: main camera GPIO115/116")))
        args = ("adaptive-display", 16)
        self.assertNotIn(b"dodge_camera_mode=", self.build(*args, "--camera-id")[b"cmdline"])
        with self.assertRaisesRegex(ValueError, "camera mode check"):
            self.build(*args, "--camera-mode-check")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: camera standby verified %u")
        with self.assertRaisesRegex(ValueError, "main-camera-module"):
            self.build(*args, "--camera-mode-check")
        self.root.write_bytes(b"dodgemain-402-mode7.bin")
        cmd = self.build(*args, "--camera-mode-check")[b"cmdline"].rstrip(b"\0").decode()
        self.assertIn("dodge_camera_id=1 dodge_camera_mode=7", cmd)
        for invalid in (cmd.replace("dodge_camera_id=1", ""), cmd.replace("mode=7", "mode=8"),
                        cmd + " cam=5", cmd + " root_apfs=1", cmd + " ufs=1"):
            with self.subTest(cmd=invalid), self.assertRaisesRegex(ValueError, "camera mode check"):
                ramboot.encode_xnup_payload(self.kernel, self.root, invalid, memsize_hex="400000000")
        with self.assertRaisesRegex(ValueError, "receiver kernel"):
            self.build(*args, "--camera-receiver-check")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: camera receiver verified %u")
        rx = self.build(*args, "--camera-receiver-check")[b"cmdline"].rstrip(b"\0").decode()
        self.assertIn("dodge_camera_id=1 dodge_camera_mode=7 dodge_camera_rx=1", rx)
        with self.assertRaisesRegex(ValueError, "receiver kernel"):
            ramboot.encode_xnup_payload(self.kernel, self.root, rx.replace("dodge_camera_mode=7", ""),
                                        memsize_hex="400000000")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0" + ramboot.BATTERY_MARKER)
        with self.assertRaisesRegex(ValueError, "camera burst"):
            self.build(*args, "--battery-dsp", "--camera-burst", "sensor")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: sensor burst v1 ")
        for n, mode in enumerate(("supplies", "sensor"), 1):
            cmd = self.build(*args, "--battery-dsp", "--camera-burst", mode)[b"cmdline"][:-1].decode()
            self.assertIn("dodge_camera_id=1 dodge_camera_mode=7 dodge_camera_rx=1 dodge_burst=" + str(n), cmd)
        for bad in (cmd.replace("dodge_burst=2", "dodge_burst=10"), cmd.replace("dodge_camera_rx=1", "")):
            with self.assertRaisesRegex(ValueError, "camera burst"):
                ramboot.encode_xnup_payload(self.kernel, self.root, bad, memsize_hex="400000000")
        with self.assertRaisesRegex(ValueError, "camera burst"):
            self.build(*args, "--battery-dsp", "--camera-burst", "sensor", "--haptic", "pulse")
        for mode in ("link", "packets"):
            with self.assertRaisesRegex(ValueError, "PHY5"):
                self.build(*args, "--battery-dsp", "--camera-burst", mode)
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: PHY5 link v1 \0dodge: CSI packets v1 ")
        with self.assertRaisesRegex(ValueError, "camera-phy-module"):
            self.build(*args, "--battery-dsp", "--camera-burst", "packets")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodgemain-402-phy5.bin")
        with self.assertRaisesRegex(ValueError, "camera fabric"):
            self.build(*args, "--battery-dsp", "--camera-burst", "fabric")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: CSI cold v3 \0dodge: CSI fabric v1 ")
        with self.assertRaisesRegex(ValueError, "camera fabric"):
            self.build(*args, "--battery-dsp", "--camera-burst", "fabric")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: CSI RT state v3 ")
        for mode, value in (("link", 3), ("packets", 4), ("fabric", 5)):
            full = self.build(*args, "--battery-dsp", "--camera-burst", mode)[b"cmdline"]
            self.assertIn(f"dodge_camera_rx=1 dodge_burst={value}".encode(), full)
        with self.assertRaisesRegex(ValueError, "IFE mapping"):
            self.build(*args, "--battery-dsp", "--camera-burst", "map")
        self.kernel.write_bytes(b"\0".join((self.kernel.read_bytes(), *ramboot.DIRECT_MARKERS,
                                           *ramboot.ADAPTIVE_REFRESH_MARKERS, ramboot.FRAME_SOURCE_MARKER,
                                           b"dodge: IFE translation v1 ", b"dodge: IFE detach v1 ")))
        direct = (*args, "--adaptive-refresh", "--direct-display", "--battery-dsp", "--camera-burst")
        with self.assertRaisesRegex(ValueError, "IFE mapping"):
            self.build(*direct, "map")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: IFE slots v2 ")
        with self.assertRaisesRegex(ValueError, "IFE mapping"):
            self.build(*direct, "map")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: IFE vacant v2 ")
        self.assertIn(b"dodge_burst=6", self.build(*direct, "map")[b"cmdline"])
        with self.assertRaisesRegex(ValueError, "single RAW10"):
            self.build(*direct, "frame")
        self.kernel.write_bytes(self.kernel.read_bytes() +
                                b"\0dodge: IFE single v1 \0dodge: RAW10 pixels v1 \0dodge: IFE done v1 ")
        with self.assertRaisesRegex(ValueError, "requires CPAS"):
            self.build(*direct, "frame")
        self.kernel.write_bytes(self.kernel.read_bytes() +
                                b"\0dodge: CPAS static v1 \0dodge: CPAS stop v1 \0dodge: RT1 QoS v1 "
                                b"\0dodge: WM stall v1 \0dodge: WM drain v1 ")
        with self.assertRaisesRegex(ValueError, "requires CPAS"):
            self.build(*direct, "frame")
        self.kernel.write_bytes(self.kernel.read_bytes() +
                                b"\0dodge: CSID restore v1 \0dodge: CSI shutdown v2 ")
        cmd = self.build(*direct, "frame")[b"cmdline"][:-1].decode()
        self.assertIn("dodge_burst=7", cmd.split())
        with self.assertRaises(ValueError):
            ramboot.encode_xnup_payload(self.kernel, self.root, cmd, usb=False, memsize_hex="400000000")
        with self.assertRaisesRegex(ValueError, "two-slot"):
            self.build(*direct, "video")
        self.kernel.write_bytes(self.kernel.read_bytes() +
                                b"\0dodge: video check v1 \0dodge: IFE video v1 \0dodge: IFE video end v1 ")
        with self.assertRaisesRegex(ValueError, "two-slot"):
            self.build(*direct, "video")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: PHY5 inputs v1 \0dodge: sensor reset v1 ")
        video = self.build(*direct, "video")[b"cmdline"][:-1].decode()
        self.assertNotIn("cam=5", video)
        with self.assertRaisesRegex(ValueError, "camera preview"):
            self.build(*direct, "preview")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: camera preview ready v1 ")
        with self.assertRaisesRegex(ValueError, "camera preview"):
            self.build(*direct, "preview")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodge-camera-media-v1")
        with self.assertRaisesRegex(ValueError, "camera preview"):
            self.build(*direct, "preview")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: preview limits v2 ")
        with self.assertRaisesRegex(ValueError, "camera preview"):
            self.build(*direct, "preview")
        self.root.write_bytes(self.root.read_bytes().replace(b"dodge-camera-media-v1", b"dodge-camera-media-v2"))
        with self.assertRaisesRegex(ValueError, "camera preview"):
            self.build(*direct, "preview")
        self.root.write_bytes(self.root.read_bytes().replace(b"dodge-camera-media-v2", b"dodge-camera-media-v3"))
        preview = self.build(*direct, "preview")[b"cmdline"][:-1].decode()
        self.assertEqual(preview, video.replace("dodge_burst=8", "dodge_burst=9 cam=5"))
        for bad in (preview.replace(" cam=5", ""), preview.replace("cam=5", "cam=1"), video + " cam=5",
                    preview + " cam_pattern=1", preview + " cam_hw=0"):
            with self.assertRaises(ValueError):
                ramboot.encode_xnup_payload(self.kernel, self.root, bad, memsize_hex="400000000")

    def test_frame_source_protection_and_gpu_ceiling_are_independent(self):
        markers = (ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, b"dodge: no memory for signature blob",
                   b"GPU recovery completed; submissions resumed", ramboot.DOUBLE_BUFFER_MARKER, ramboot.EXTENDED_MARKER)
        self.kernel.write_bytes(b"\0".join(markers))
        with self.assertRaisesRegex(ValueError, "protect-frame-source"):
            self.build("adaptive-display", 16, "--protect-frame-source")
        self.kernel.write_bytes(b"\0".join((*markers, ramboot.FRAME_SOURCE_MARKER)))
        for ram_gib in (14, 16):
            base = self.build("adaptive-display", ram_gib)
            held = self.build("adaptive-display", ram_gib, "--protect-frame-source")
            cmd = base[b"cmdline"].replace(b"fb_flip=2 ", b"fb_flip=2 dodge_surface_hold=1 ")
            self.assertIn(b"dodge_surface_hold=1", cmd)
            self.assertEqual(held, {**base, b"cmdline": cmd})
            fast = self.build("adaptive-display", ram_gib, "--protect-frame-source", "--gpu-max-mhz", "832")
            self.assertEqual(fast, {**held, b"cmdline": cmd.replace(b"adreno8_speed=7 ", b"adreno8_speed=10 ")})
            self.assertIn(b"adreno8_speed=10 ", fast[b"cmdline"])
        for mode in ("single", "probe"):
            with self.assertRaisesRegex(ValueError, "display-buffering double"):
                ramboot.desktop_cmdline(16 << 30, True, rebalance=True, recover=True,
                                        display_buffering=mode, protect_frame_source=True)

    def test_adaptive_refresh_uses_measured_rate_and_rejects_old_or_conflicting_profiles(self):
        markers = (ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, b"dodge: no memory for signature blob",
                   b"GPU recovery completed; submissions resumed", ramboot.DOUBLE_BUFFER_MARKER,
                   ramboot.EXTENDED_MARKER, ramboot.FRAME_SOURCE_MARKER)
        self.kernel.write_bytes(b"\0".join(markers))
        with self.assertRaisesRegex(ValueError, "AA569"):
            self.build("adaptive-display", 16, "--adaptive-refresh")
        # Run 24 measured refresh before other boot services could register.
        early = (b"dodge: AA569 120 Hz confirmed", b"dodge: LTPO demand transfers verified",
                 b"dodge: refresh handoff sync", b"dodge: frame source changed")
        self.kernel.write_bytes(b"\0".join((*markers, *early)))
        with self.assertRaisesRegex(ValueError, "platform services"):
            self.build("adaptive-display", 16, "--adaptive-refresh", "--gpu-max-mhz", "1100")
        self.kernel.write_bytes(b"\0".join((*markers, *ramboot.ADAPTIVE_REFRESH_MARKERS)))
        control = self.build("adaptive-display", 16, "--protect-frame-source", "--gpu-max-mhz", "832")
        adaptive = self.build("adaptive-display", 16, "--adaptive-refresh", "--gpu-max-mhz", "832")
        cmd = adaptive[b"cmdline"]
        self.assertEqual(cmd.count(b" dodge_adaptive_refresh=1 "), 1)
        self.assertNotIn(b"fb_hz=", cmd)
        self.assertNotIn(b"fb_ca_hz=", cmd)
        self.assertEqual({**adaptive, b"cmdline": cmd.replace(b" dodge_adaptive_refresh=1 dl_max=1", b"")}, control)
        opts = ("--adaptive-refresh", "--direct-display", "--gpu-max-mhz", "1100")
        with self.assertRaisesRegex(ValueError, "retirement"):
            self.build("adaptive-display", 16, *opts)
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0".join(ramboot.DIRECT_MARKERS))
        direct = self.build("adaptive-display", 16, *opts)
        self.assertIn(b"dodge_direct=1", direct[b"cmdline"])
        with self.assertRaisesRegex(ValueError, "Peach"):
            self.build("adaptive-display", 16, *opts, "--radio-mac", "02:11:22:33:44:55")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0".join(ramboot.RADIO_MARKERS))
        with self.assertRaisesRegex(ValueError, "unicast"):
            self.build("adaptive-display", 16, *opts, "--radio-mac", "03:11:22:33:44:55")
        self.assertIn(b"pcie=10 ", self.build("adaptive-display", 16, *opts,
                                               "--radio-mac", "02:11:22:33:44:55")[b"cmdline"])
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: Peach config %u segments result %d")
        with self.assertRaisesRegex(ValueError, "qdss_trace_config"):
            self.build("adaptive-display", 16, *opts, "--radio-mac", "02:11:22:33:44:55")
        self.kernel.write_bytes(adaptive[b"kernel"])
        peak = self.build("adaptive-display", 16, "--adaptive-refresh", "--gpu-max-mhz", "1100")
        self.assertEqual(peak, {**adaptive, b"cmdline": cmd.replace(b"adreno8_speed=10 ", b"adreno8_speed=14 ")})
        self.assertIn(b"adreno8_speed=14 ", peak[b"cmdline"])
        self.assertNotIn(b"adreno8_floor=", peak[b"cmdline"])
        for options in (("--ram-gib", "14"), ("--ram-gib", "16", "--display-buffering", "probe"),
                        ("--ram-gib", "16", "--display-buffering", "single")):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.invoke("run", "--system-apfs", "unused", "--profile", "adaptive-display",
                            "--adaptive-refresh", *options)
        for option in ("fb_hz=120", "fb_ca_hz=120", "fb_queue=2", "fb_filter=2"):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "timing overrides"):
                ramboot.build_xnup_payload(self.kernel, self.root, self.folder / "bad",
                                           cmd[:-1].decode() + " " + option, memsize_hex="400000000")

    def test_motion_profile_requires_a_compatible_ram_trial(self):
        markers = (ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, ramboot.EXTENDED_MARKER,
                   ramboot.DOUBLE_BUFFER_MARKER, ramboot.FRAME_SOURCE_MARKER, *ramboot.ADAPTIVE_REFRESH_MARKERS,
                   *ramboot.DIRECT_MARKERS, b"dodge: no memory for signature blob", b"GPU recovery completed; submissions resumed")
        self.kernel.write_bytes(b"\0".join(markers))
        args = ("adaptive-display", 16, "--adaptive-refresh", "--direct-display")
        with self.assertRaisesRegex(ValueError, "--gesture-test"):
            self.build(*args, "--motion-profile")
        with self.assertRaisesRegex(ValueError, "RAM-only helper"):
            self.build(*args, "--gesture-test", "--gesture-timing")
        self.root.write_bytes(b"org.hakios.dodge.gestures.plist")
        with self.assertRaisesRegex(ValueError, "confirmed transfer"):
            self.build(*args, "--gesture-test", "--motion-profile")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: shown \0dodge_timing")
        plain = self.build(*args, "--gesture-test")[b"cmdline"]
        timed = self.build(*args, "--gesture-test", "--gesture-timing")[b"cmdline"]
        profiled = self.build(*args, "--gesture-test", "--motion-profile")[b"cmdline"]
        self.assertNotIn(b"dodge_timing=", plain)
        self.assertNotIn(b"xfm_log=", timed)
        self.assertEqual(profiled.replace(b" xfm_log=1", b""), timed)
        self.assertNotIn(b"touch_lat=", profiled)

    def test_pair_replaces_input_and_rejects_timing_or_another_trial(self):
        self.kernel.write_bytes(b"\0".join((
            ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, ramboot.EXTENDED_MARKER,
            ramboot.DOUBLE_BUFFER_MARKER, ramboot.FRAME_SOURCE_MARKER, *ramboot.ADAPTIVE_REFRESH_MARKERS,
            *ramboot.DIRECT_MARKERS, b"dodge: no memory for signature blob", b"GPU recovery completed; submissions resumed",
            ramboot.BATTERY_MARKER, b"dodge: shown ", b"dodge_timing", *ramboot.PERF_MARKERS)))
        pair = b"org.hakios.dodge.a830-pair.plist\0dodge-offscreen"
        self.root.write_bytes(pair)
        opts = ("adaptive-display", 16, "--adaptive-refresh", "--direct-display", "--gpu-max-mhz", "1100")
        self.assertEqual(self.build(*opts, "--gesture-test", "--battery-dsp")[b"ramdisk"], pair)
        for extra in ((), ("--gesture-test",), ("--battery-dsp",),
                      ("--gesture-test", "--battery-dsp", "--gesture-timing"),
                      ("--gesture-test", "--battery-dsp", "--motion-profile", "--perf-trial", "foreground")):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "A830 comparison"):
                self.build(*opts, *extra)
        self.root.write_bytes(pair + b"\0org.hakios.dodge.gestures.plist")
        with self.assertRaisesRegex(ValueError, "A830 comparison"):
            self.build(*opts, "--gesture-test", "--battery-dsp")

    def test_isolated_performance_trials_and_battery_constraint(self):
        markers = (ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, ramboot.EXTENDED_MARKER,
                   ramboot.DOUBLE_BUFFER_MARKER, ramboot.FRAME_SOURCE_MARKER, *ramboot.ADAPTIVE_REFRESH_MARKERS,
                   *ramboot.DIRECT_MARKERS, b"dodge: no memory for signature blob", b"GPU recovery completed; submissions resumed",
                   ramboot.BATTERY_MARKER, b"dodge: shown ", b"dodge_timing")
        self.kernel.write_bytes(b"\0".join(markers))
        self.root.write_bytes(b"org.hakios.dodge.gestures.plist")
        args = ("adaptive-display", 16, "--adaptive-refresh", "--direct-display",
                "--gesture-test", "--gesture-timing", "--gpu-max-mhz", "1100")
        with self.assertRaisesRegex(ValueError, "battery-dsp"):
            self.build(*args, "--perf-trial", "seven")
        args += ("--battery-dsp",)
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "seven")
        self.kernel.write_bytes(b"\0".join((*markers, *ramboot.PERF_MARKERS)))
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "seven")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: seven-core PMIC reader v1")
        with self.assertRaisesRegex(ValueError, "Metal helper"):
            self.build(*args, "--perf-trial", "draw-slots")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodge-draw-slots-v1")
        base = self.build(*args)[b"cmdline"]
        self.assertNotIn(b"dodge_perf", base)
        self.assertIn(b" cpus=4 ", base)
        self.assertIn(b" cpufreq_mhz=2500 ", base)
        for i, key in enumerate(("foreground", "seven", "poster-room", "ab-probe", "ab-load",
                                 "ceiling", "placement", "cpu-observe", "draw-slots"), 1):
            with self.subTest(trial=key):
                cmd = self.build(*args, "--perf-trial", key)[b"cmdline"]
                expected = base.replace(b" cpus=4 ", b" cpus=7 ") if i == 2 else base
                if i in (1, 6):
                    expected = expected.replace(b"cpufreq_mhz=2500", b"cpufreq_mhz=3100")
                self.assertEqual(cmd.replace(f" dodge_perf={i} ".encode(), b" "), expected)
        diag = self.build(*args, "--motion-profile", "--perf-trial", "ab-probe")[b"cmdline"]
        self.assertIn(b"gpu_tl=1 gpu_log=1", diag)
        self.assertNotIn(b"gpu_tl=", cmd)
        original = base[:-1].decode()
        seven = original.replace(" cpus=4 ", " cpus=7 ")
        for bad in (seven, seven + " dodge_perf=3", original + " dodge_perf=2", original + " dodge_perf=10",
                    original + " dodge_perf=1", original + " dodge_perf=4 dodge_perf=5",
                    original + " dodge_perf=4 adreno8_preempt=1", original + " dodge_perf=3 adreno8_inflight=3",
                    original.replace("dodge_timing=1", "dodge_timing=0") + " dodge_perf=5"):
            with self.subTest(cmd=bad), self.assertRaises(ValueError):
                ramboot.encode_xnup_payload(self.kernel, self.root, bad, memsize_hex="400000000")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: partial v1 ")
        partial = self.build(*args, "--perf-trial", "ab-floor")[b"cmdline"]
        self.assertEqual(partial.replace(b" dodge_perf=10 ", b" "), base)
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "target-bands")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: target capacity v1 ")
        bands = self.build(*args, "--perf-trial", "target-bands")[b"cmdline"]
        self.assertEqual(bands.replace(b" dodge_perf=11 ", b" "), base)
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "return-window")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: return window v1 \0dodge: wire v1 ")
        pressure = self.build(*args, "--perf-trial", "return-window")[b"cmdline"]
        self.assertEqual(pressure.replace(b" dodge_perf=12 ", b" "), base)
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "idle-big")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: frequency inversion v1 ")
        hint = self.build(*args, "--perf-trial", "idle-big")[b"cmdline"]
        self.assertEqual(hint.replace(b" dodge_perf=13 ", b" "), base)
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "native-fit")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: native fit v1 ")
        fit = self.build(*args, "--perf-trial", "native-fit")[b"cmdline"]
        self.assertEqual(fit.replace(b" dodge_perf=14 ", b" "), base)
        with self.assertRaisesRegex(ValueError, "SpringBoard display helper"):
            self.build(*args, "--perf-trial", "switcher-cache")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodge-switcher-cache-v1")
        warm = self.build(*args, "--perf-trial", "switcher-cache")[b"cmdline"]
        self.assertEqual(warm.replace(b" dodge_perf=15 ", b" "), base)
        measured = self.build(*args, "--motion-profile", "--perf-trial", "switcher-cache")[b"cmdline"]
        self.assertEqual(measured.replace(b" dodge_perf=15 ", b" dodge_perf=4 "), diag)
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "page-lead")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: page lead v1 \0dodge: paging v1 ")
        lead = self.build(*args, "--perf-trial", "page-lead")[b"cmdline"]
        self.assertEqual(lead.replace(b" dodge_perf=16 ", b" "), base)
        with self.assertRaisesRegex(ValueError, "matching kernel"):
            self.build(*args, "--perf-trial", "page-burst")
        self.kernel.write_bytes(self.kernel.read_bytes() + b"\0dodge: page burst v1 ")
        burst = self.build(*args, "--perf-trial", "page-burst")[b"cmdline"]
        self.assertEqual(burst.replace(b" dodge_perf=21 ", b" "), base)
        with self.assertRaisesRegex(ValueError, "Cover Sheet display helper"):
            self.build(*args, "--perf-trial", "clock-pattern")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodge-clock-pattern-v1")
        clock = self.build(*args, "--perf-trial", "clock-pattern")[b"cmdline"]
        self.assertEqual(clock.replace(b" dodge_perf=17 ", b" "), base)
        diag_clock = self.build(*args, "--motion-profile", "--perf-trial", "clock-pattern")[b"cmdline"]
        self.assertEqual(diag_clock.replace(b" dodge_perf=17 ", b" dodge_perf=4 "), diag)
        with self.assertRaisesRegex(ValueError, "matching AIR"):
            self.build(*args, "--perf-trial", "poster-five")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodge-poster-five-v1")
        short = self.build(*args, "--perf-trial", "poster-five")[b"cmdline"]
        self.assertEqual(short.replace(b" dodge_perf=18 ", b" "), base)
        measured = self.build(*args, "--motion-profile", "--perf-trial", "poster-five")[b"cmdline"]
        self.assertEqual(measured.replace(b" dodge_perf=18 ", b" dodge_perf=4 "), diag)
        with self.assertRaisesRegex(ValueError, "matching AIR and Metal"):
            self.build(*args, "--perf-trial", "late-fp16")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodge-late-fp16-v1")
        late = self.build(*args, "--perf-trial", "late-fp16")[b"cmdline"]
        self.assertEqual(late.replace(b" dodge_perf=19 ", b" "), base)
        diag_late = self.build(*args, "--motion-profile", "--perf-trial", "late-fp16")[b"cmdline"]
        self.assertEqual(diag_late.replace(b" dodge_perf=19 ", b" dodge_perf=4 "), diag)
        with self.assertRaisesRegex(ValueError, "Metal index"):
            self.build(*args, "--perf-trial", "compositor-air")
        self.root.write_bytes(self.root.read_bytes() + b"\0dodge-front-index-v1")
        front = self.build(*args, "--perf-trial", "compositor-air")[b"cmdline"]
        self.assertEqual(front.replace(b" dodge_perf=20 ", b" "), base)
        diagnostic = self.build(*args, "--motion-profile", "--perf-trial", "compositor-air")[b"cmdline"]
        self.assertEqual(diagnostic.replace(b" dodge_perf=20 ", b" dodge_perf=4 "), diag)

    def test_default_compositor_replay_and_independent_ui_options(self):
        self.kernel.write_bytes(b"\0".join((
            ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, ramboot.EXTENDED_MARKER,
            ramboot.DOUBLE_BUFFER_MARKER, ramboot.FRAME_SOURCE_MARKER, *ramboot.ADAPTIVE_REFRESH_MARKERS,
            *ramboot.DIRECT_MARKERS, b"dodge: no memory for signature blob", b"GPU recovery completed; submissions resumed",
            ramboot.BATTERY_MARKER, b"dodge: shown ", b"dodge_timing", *ramboot.PERF_MARKERS,
            b"dodge: native fit v1 ", b"dodge: page lead v1 ", b"dodge: paging v1 ", b"dodge: wire v1 ",
            b"dodge: page burst v1 ")))
        args = ("adaptive-display", 16, "--adaptive-refresh", "--direct-display", "--gesture-test",
                "--gesture-timing", "--gpu-max-mhz", "1100", "--battery-dsp")
        markers = [b"org.hakios.dodge.gestures.plist", b"dodge-front-index-v1", b"dodge-compositor-air-v1",
                   b"dodge-front-auto-v1", b"dodge-sb-options-v1", b"dodge-switcher-cache-v1",
                   b"dodge-clock-pattern-v1", b"dodge-late-fp16-v1", b"dodge-poster-five-v1"]
        self.root.write_bytes(b"\0".join(markers))
        base = self.build(*args)
        self.assertNotIn(b"dodge_perf=", base[b"cmdline"])
        self.assertNotIn(b"dodge_air=", base[b"cmdline"])
        control = self.build(*args, "--no-compositor-air")
        self.assertEqual(control[b"ramdisk"], base[b"ramdisk"])
        self.assertEqual(control[b"cmdline"].replace(b" dodge_air=0 ", b" "), base[b"cmdline"])
        for trial in ("page-lead", "page-burst", "native-fit", "poster-five", "late-fp16"):
            for i, flags in enumerate(((), ("--switcher-cache",), ("--clock-pattern",),
                                       ("--clock-pattern", "--switcher-cache"))):
                opts = ("--motion-profile", "--perf-trial", trial)
                line = self.build(*args, *opts, *flags)[b"cmdline"]
                self.assertIn(b"gpu_tl=1 gpu_log=1", line)
                self.assertIn(f"dodge_perf={ramboot.PERF_TRIALS[trial]} ".encode(), line)
                self.assertEqual(b"dodge_sb=" in line, bool(i))
                if i:
                    self.assertIn(f"dodge_sb={i} ".encode(), line)
        for bad in ("dodge_sb=0", "dodge_sb=4", "dodge_sb=03", "dodge_air=1", "dodge_air=0 dodge_perf=20",
                    "dodge_perf=8", "dodge_burst=7", "dodge_haptic=3", "dodge_sb=3 dodge_perf=17",
                    "dodge_air=0 dodge_air=0", "dodge_sb=1 dodge_sb=2", "adreno8_preempt=1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ramboot.encode_xnup_payload(self.kernel, self.root, base[b"cmdline"][:-1].decode() + " " + bad,
                                            memsize_hex="400000000")
        with self.assertRaisesRegex(ValueError, "missing SpringBoard"):
            self.build(*args, "--control-header")
        self.root.write_bytes(b"\0".join(markers + [b"dodge-control-header-v1"]))
        for i, flags in enumerate(((), ("--switcher-cache",), ("--clock-pattern",),
                                  ("--clock-pattern", "--switcher-cache")), 4):
            opts = ("--perf-trial", "page-burst", "--control-header", *flags)
            line = self.build(*args, *opts)[b"cmdline"]
            self.assertIn(f"dodge_sb={i} ".encode(), line)
            self.assertIn(b"dodge_perf=21 ", line)
        for bad in ("dodge_sb=8", "dodge_sb=07", "dodge_sb=7 dodge_sb=4", "dodge_sb=5 dodge_perf=15"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ramboot.encode_xnup_payload(self.kernel, self.root, base[b"cmdline"][:-1].decode() + " " + bad,
                                            memsize_hex="400000000")
        for missing in markers[1:7]:
            self.root.write_bytes(b"\0".join(m for m in markers if m != missing))
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                self.build(*args, "--switcher-cache", "--clock-pattern", "--no-compositor-air")

    def test_legacy_cli_matches_new_payload_and_rejects_ambiguous_settings(self):
        self.kernel.write_bytes(b"\0".join((
            ramboot.ADAPTIVE_MARKER, ramboot.KMEM_MARKER, b"dodge: no memory for signature blob",
            b"GPU recovery completed; submissions resumed", ramboot.DOUBLE_BUFFER_MARKER,
            ramboot.EXTENDED_MARKER, ramboot.FRAME_SOURCE_MARKER,
        )))
        for ram_gib, window in ((14, "380000000"), (16, "400000000")):
            for mode in ("single", "probe", "double"):
                with self.subTest(ram_gib=ram_gib, mode=mode):
                    new = self.folder / "new"
                    old = self.folder / "old"
                    self.invoke("build-payload", "--profile", "adaptive-display", "--out", str(new),
                                "--ram-gib", str(ram_gib), "--display-buffering", mode, "--gpu-max-mhz", "607",
                                *(["--protect-frame-source"] if mode == "double" else []))
                    self.invoke("build-payload", "--profile", "adaptive-display", "--out", str(old),
                                "--window", window, "--scanout", mode, "--gpu-mhz", "607",
                                *(["--hold-surfaces"] if mode == "double" else []), legacy=True)
                    self.assertEqual(old.read_bytes(), new.read_bytes())
        for options in (("--display-buffering", "single", "--scanout", "double"),
                        ("--display-buffering", "probe", "--protect-frame-source"),
                        ("--ram-gib", "16", "--window", "380000000")):
            with self.subTest(options=options), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as error:
                self.invoke("run", "--system-apfs", "unused", "--profile", "adaptive-display", *options)
            self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
