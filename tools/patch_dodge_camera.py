"""Use the PJZ110 read-only mode-7 interface in the pinned iOS 26 media bridge."""
from pathlib import Path
import sys


def change(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf8")
    if text.count(old) != 1:
        raise ValueError(f"unexpected camera anchor in {path.name}: {old[:55]}")
    path.write_text(text.replace(old, new), encoding="utf8", newline="\n")


def patch_isp(services: Path) -> None:
    """Return a result for each slice; never silently deliver a failed render."""
    source = services / "camera_isp.c"
    header = services / "camera_isp.h"
    for name in ("isp_render_bgra", "isp_render_nv12", "isp_render_still_nv12"):
        change(header, f"void {name}(", f"bool {name}(")
        text = source.read_text(encoding="utf8")
        start = text.index(f"void\n{name}(")
        end = text.index("\n}", start)
        old = text[start:end]
        new = old.replace("void\n", "bool\n", 1)
        if name != "isp_render_still_nv12":
            before = """\tif (width == 0 || width > 8192 || height == 0) {
\t\treturn;
\t}
\tstruct cell_lines lines = thread_cell_lines(isp, f, width, height);"""
            if new.count(before) != 1:
                raise ValueError("unexpected preview scratch layout")
            new = new.replace(before, """\tif (!width || width > 8192 || !height || height > 8192) return false;
\tstruct cell_lines lines = thread_cell_lines(isp, f, width, height);
\tif (lines.cw < width && lines.ch < height && !lines.horizontal) return false;""")
        else:
            # A partial seven-allocation resize used to leave NULL pointers
            # or a stale high-water mark. Keep the old block on failure.
            start = new.index("\tstatic __thread int *lines[3];")
            end = new.index("\tcrop(isp, f,")
            new = new[:start] + """\tstatic __thread void *scratch;
\tstatic __thread size_t capacity;
\tint32_t cached[2] = { -1, -1 };
\tif (!fw || fw > 8192 || !width || width > 8192 || !height || height > 8192) return false;
\tsize_t need = (3 * sizeof(int) + 6) * fw + 6 * width;
\tif (need > capacity) {
\t\tvoid *next = realloc(scratch, need);
\t\tif (!next) return false;
\t\tscratch = next;
\t\tcapacity = need;
\t}
\tint *line = scratch;
\tint *lines[3] = { line, line + fw, line + 2 * fw };
\tuint8_t *rgb = (uint8_t *)(line + 3 * fw);
\tuint8_t *rows[2] = { rgb, rgb + 3 * fw };
\tuint8_t *out[2] = { rgb + 6 * fw, rgb + 6 * fw + 3 * width };
""" + new[end:]
        if "return;" in new:
            raise ValueError(f"unchecked ISP early exit in {name}")
        change(source, old, new + "\n\treturn true;")


def patch_render(stream: Path) -> None:
    text = stream.read_text(encoding="utf8")
    jobs = (Path(__file__).resolve().parents[1] / "userland/dodge_camera_render.inc").read_text("utf8")
    change(stream, text[text.index("struct render_job {"):text.index("static CVPixelBufferRef\noutput_buffer(")],
           jobs + "\n")
    change(stream, "\tfor (unsigned i = 0; CVPixelBufferPoolCreatePixelBuffer(NULL, pool, &pb) != kCVReturnSuccess && i < HELD; i++) {",
           """\tfor (unsigned i = 0; ; ++i) {
\t\tpb = NULL;
\t\tif (CVPixelBufferPoolCreatePixelBuffer(NULL, pool, &pb) == kCVReturnSuccess && pb) break;
\t\tpb = NULL;
\t\tif (i == HELD) break;""")
    change(stream, """\tif (*width == 0 || *height == 0 ||
\t    (*pf != PF_420F && *pf != PF_420V && *pf != PF_X420 && *pf != PF_X422 && *pf != PF_XF20 && *pf != PF_BGRA)) {""",
           "\tif (!dodge_pixel_shape(pb, *pf, *width, *height)) {")
    change(stream, "static void\nrender_picture(", "static bool\nrender_picture(")
    change(stream, "\tstruct render_job job = { isp, f, raw, pb, pf, width, height, 24, still && pf != PF_BGRA };",
           """\tstruct render_job job = { .isp = isp, .f = f, .raw = raw, .format = pf,
\t    .width = width, .height = height, .pieces = 24, .still = still && pf != PF_BGRA };""")
    change(stream, "\tCVPixelBufferLockBaseAddress(pb, 0);", """\tif (CVPixelBufferLockBaseAddress(pb, 0) != kCVReturnSuccess) {
\t\tdodge_camera_note("lock-error", f->sequence, pf, still);
\t\treturn false;
\t}
\tif (!dodge_pixel_planes(pb, &job)) {
\t\t(void)CVPixelBufferUnlockBaseAddress(pb, 0);
\t\tdodge_camera_note("plane-error", f->sequence, pf, still);
\t\treturn false;
\t}""")
    change(stream, "\tapplied = mach_absolute_time();", """\tapplied = mach_absolute_time();
\tif (__atomic_load_n(&job.failed, __ATOMIC_RELAXED)) {
\t\t(void)CVPixelBufferUnlockBaseAddress(pb, 0);
\t\tdodge_camera_note("isp-error", f->sequence, pf, still);
\t\treturn false;
\t}""")
    change(stream, """\t\tconst uint8_t *yp = CVPixelBufferGetBaseAddressOfPlane(pb, 0), *cp = CVPixelBufferGetBaseAddressOfPlane(pb, 1);
\t\tsize_t ys = CVPixelBufferGetBytesPerRowOfPlane(pb, 0), cs = CVPixelBufferGetBytesPerRowOfPlane(pb, 1);""",
           """\t\tconst uint8_t *yp = job.base[0], *cp = job.base[1];
\t\tsize_t ys = job.stride[0], cs = job.stride[1];""")
    change(stream, text[text.index("\tif (pf == PF_X420 ||"):text.index("\texpanded = mach_absolute_time();")],
           "\tdodge_finish_planes(&job);\n")
    change(stream, "\tCVPixelBufferUnlockBaseAddress(pb, 0);", """\tif (CVPixelBufferUnlockBaseAddress(pb, 0) != kCVReturnSuccess) {
\t\tdodge_camera_note("unlock-error", f->sequence, pf, still);
\t\treturn false;
\t}
\treturn true;""")
    change(stream, "\trender_picture(out, pb, pf, width, height, isp, f, raw, is_still);",
           """\tif (!render_picture(out, pb, pf, width, height, isp, f, raw, is_still)) {
\t\tCVPixelBufferRelease(pb);
\t\tif (out == &s->out[0]) s->state = CAM_STREAM_FAULTED;
\t\treturn;
\t}""")
    change(stream, "\t\trender_picture(j->out, j->pb, j->pf, j->width, j->height, &j->isp, f, raw, true);",
           """\t\tif (!render_picture(j->out, j->pb, j->pf, j->width, j->height, &j->isp, f, raw, true)) {
\t\t\tstill_free(j);
\t\t\treturn;
\t\t}""")


def patch(services: Path) -> None:
    patch_isp(services)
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
    change(main, "\tvolatile int    state;", "\t_Atomic int     state;")
    change(main, "\tfloat           zoom;", "\t_Atomic float   zoom;")
    change(main, "\t\tzoom = zoom < 1", "\t\tif (!isfinite(zoom)) return ERR_PARAM;\n\t\tzoom = zoom < 1")
    change(main, "\tbool            enabled;", "\tbool            enabled;\n\tuint64_t        generation;")
    change(main, "\t\t\t\tlet_go(out);", "\t\t\t\tout->generation++;\n\t\t\t\tlet_go(out);")
    change(main, "\t\t\t\tout->enabled = on != 0;", """\t\t\t\tif (out->enabled != (on != 0)) out->generation++;
\t\t\t\tout->enabled = on != 0;""")
    change(main, "\t\t\t\tif (out->handler != NULL) {",
           "\t\t\t\tif (out->handler != h) out->generation++;\n\t\t\t\tif (out->handler != NULL) {")
    change(main, '0", 69.4, 1.008 },', '0", 73.0, 1.12 },')
    change(main, "if (fd >= 0) {\n\t\t\tclose(fd);",
           """if (fd >= 0) {
\t\t\tdodge_camera_note("profile", profile.mode, profile.width, profile.height);
\t\t\tclose(fd);""")
    worker = services / "camera_device_worker.inc"
    change(worker, "!(out->enabled || i == 0)", "!out->enabled")
    change(worker, "\tunsigned consecutive_failures = 0;\n", "")
    body = worker.read_text(encoding="utf8")
    change(worker, body[body.index("\t\t\tif (capture.state == ANNIBALE_CAM_CAPTURE_FAILED"):
                        body.index('\t\t\tsay("capture failed:')], "")
    change(worker, "\t\tconsecutive_failures = 0;\n", "")
    # Close before waiting for the independent still copies. A failed
    # capture cannot authorize more callbacks or a second sensor session.
    change(worker, "\tclose(device);\n\tpthread_mutex_lock(&s->lock);",
           """\tpthread_mutex_lock(&s->lock);
\tfor (unsigned i = 0; i < OUTPUTS; ++i) let_go(&s->out[i]);""")
    change(worker, "\t/*\n\t * The stills' queue drains", """\tclose(device);
\t/*
\t * The stills' queue drains""")
    change(worker, "\twhile (s->state == CAM_STREAM_ACTIVE) {",
           "\twhile (s->state == CAM_STREAM_ACTIVE && last_sequence < 1440) {")
    change(worker, "\tpthread_mutex_unlock(&s->lock);\n\tif (s->state == CAM_STREAM_ACTIVE) {\n\t\ts->state = CAM_STREAM_FAULTED;\n\t}",
           "\tif (s->state == CAM_STREAM_ACTIVE) s->state = CAM_STREAM_FAULTED;\n\tpthread_mutex_unlock(&s->lock);")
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
\t\t\tpthread_mutex_lock(&s->lock);
\t\t\tif (s->state == CAM_STREAM_ACTIVE) s->state = CAM_STREAM_FAULTED;
\t\t\tpthread_mutex_unlock(&s->lock);
\t\t\tdodge_camera_note("fault", capture.sequence, capture.state, capture.error);""")
    stream = services / "camera_device_stream.inc"
    patch_render(stream)
    change(stream, "\ts->zoom = 1;", "\ts->zoom = 1;\n\ts->out[0].enabled = true;")
    change(stream, "\tuint32_t        frame_bytes;", "\tuint32_t        frame_bytes;\n\tuint64_t        generation;")
    change(stream, "\tj->out = out;", "\tj->out = out;\n\tj->generation = out->generation;")
    anchor = "static void\nstill_release_slot("
    change(stream, anchor, """/* Caller holds s->lock. */
static bool
dodge_still_live(const struct still_job *j)
{
\treturn j->s->state == CAM_STREAM_ACTIVE && j->out->enabled &&
\t    j->generation == j->out->generation && j->out->handler && j->out->config;
}

""" + anchor)
    # Recheck the generation at dequeue, at handoff and on the serial
    # callback queue. A retained old handler is not a current graph.
    body = stream.read_text(encoding="utf8")
    check = "live = s->state == CAM_STREAM_ACTIVE;"
    if body.count(check) != 3:
        raise ValueError("unexpected still output admission sites")
    stream.write_text(body.replace(check, "live = dodge_still_live(j);"),
                      encoding="utf8", newline="\n")
    change(stream, "\t((pixel_buffer_handler)out->handler)(pb, pts);",
           """\t((pixel_buffer_handler)out->handler)(pb, pts);
\tif (!is_still && !strcmp(out->name, "PrimaryScaler") &&
\t    (out->delivered < 2 || (out->delivered + 1) % 24 == 0)) {
\t\tdodge_camera_note("delivered", f->sequence, width, height);
\t\tdodge_camera_note("output", f->sequence, pf, (uint32_t)(out->delivered + 1));
\t}""")
    if "camera-ov" in interface.read_text(encoding="utf8"):
        raise ValueError("unexpected reference sensor profile")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
