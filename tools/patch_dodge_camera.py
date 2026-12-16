"""Use the PJZ110 read-only mode-7 interface in the pinned iOS 26 media bridge."""
from pathlib import Path
import sys


def change(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf8")
    if text.count(old) != 1:
        raise ValueError(f"unexpected camera anchor in {path.name}: {old[:55]}")
    path.write_text(text.replace(old, new), encoding="utf8", newline="\n")


def patch(services: Path) -> None:
    interface = services / "camera_device_native.inc"
    original = interface.read_text(encoding="utf8")
    # Keep the iOS frame and ioctl ABI, including the complete read
    # checks, but remove installation of the other board's sensor tables.
    adapter = (Path(__file__).resolve().parents[1] / "userland/dodge_camera_media.inc").read_text(encoding="utf8")
    change(interface, original[original.index("#define CAMERA_FRONT_PROFILE"):original.index("/* Read cached rear")],
           "#include <sys/sysctl.h>\n" + adapter + "\n")
    change(interface, "    struct annibale_camera_capture *capture)\n{",
           "    struct annibale_camera_capture *capture, uint32_t previous, uint64_t stamp)\n{")
    change(interface, "if (!ANNIBALE_CAM_CAPTURE_HAS_FRAME(capture)) {",
           "if (!ANNIBALE_CAM_CAPTURE_HAS_FRAME(capture) || !dodge_capture_order(capture, previous, stamp)) {")
    change(interface, "bytes < main_total)", "bytes != main_total)")
    change(interface, "frame->black > 1023 ||", "!dodge_frame_layout(frame) ||")
    main = services / "camera_device.c"
    change(main, '0", 69.4, 1.008 },', '0", 73.0, 1.12 },')
    change(main, "if (fd >= 0) {\n\t\t\tclose(fd);",
           """if (fd >= 0) {
\t\t\tdodge_camera_note("profile", profile.mode, profile.width, profile.height);
\t\t\tclose(fd);""")
    worker = services / "camera_device_worker.inc"
    change(worker, "uint64_t got = 0, pace_from = 0,", "uint64_t last_sensor = 0, got = 0, pace_from = 0,")
    change(worker, "last_sequence = (uint32_t)f->sequence;",
           "last_sequence = (uint32_t)f->sequence;\n\t\tlast_sensor = f->time;")
    change(worker, 'NULL, "ovx8000", "ov20b40"', 'NULL, "dodgemain"')
    change(worker, "if (!eeprom_loaded && profile.sensor == 1u) {",
           "if (!eeprom_loaded && profile.sensor == 1u && profile.mode == 24) {")
    change(worker, "if (isp_ae(&isp, f, &st, &c)) {",
           """if (profile.mode == 7) {
\t\t\tdodge_isp_meter(&isp, &st, f->black);
\t\t} else if (isp_ae(&isp, f, &st, &c)) {""")
    change(worker, "if (camera_native_frame(device, &profile, buffer, bytes, &capture) < 0) {",
           """if (camera_native_frame(device, &profile, buffer, bytes, &capture, last_sequence, last_sensor) < 0) {
\t\t\tdodge_camera_note("fault", capture.sequence, capture.state, capture.error);""")
    stream = services / "camera_device_stream.inc"
    change(stream, "\t((pixel_buffer_handler)out->handler)(pb, pts);",
           """\t((pixel_buffer_handler)out->handler)(pb, pts);
\tif (!is_still && !strcmp(out->name, "PrimaryScaler") &&
\t    (out->delivered < 2 || (out->delivered + 1) % 24 == 0))
\t\tdodge_camera_note("delivered", f->sequence, width, height);""")
    if "camera-ov" in interface.read_text(encoding="utf8"):
        raise ValueError("unexpected reference sensor profile")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
