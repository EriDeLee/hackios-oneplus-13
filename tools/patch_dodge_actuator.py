"""Patch the pinned AudioServerPlugIn, shared by the display and graphics builds."""
from pathlib import Path
import sys


def patch(services: Path) -> None:
    def change(text, old, new):
        if text.count(old) != 1:
            raise ValueError(f"unexpected actuator anchor: {old[:60]}")
        return text.replace(old, new)

    source = services / "audio_plugin_actuator.inc"
    plugin = services / "audio_plugin.c"
    adapter = (Path(__file__).resolve().parents[1] / "userland/dodge_actuator.inc").read_text("utf8")
    code = source.read_text("utf8")
    code = change(code, "static UInt32 actuator_muted", "static _Atomic UInt32 actuator_muted")
    code = change(code, "static Float32 actuator_volume_db", "static _Atomic Float32 actuator_volume_db")
    code = change(code, "actuator_initialize(void)\n{", "actuator_initialize(void)\n{\n\tdodge_actuator_init();")
    code = change(code, "Float32 gain = actuator_volume_db < 0.0f ? powf(10.0f, actuator_volume_db / 20.0f)",
                  """Float32 db = actuator_volume_db;
\tbool muted = actuator_muted != 0;
\tFloat32 gain = db < 0.0f ? powf(10.0f, db / 20.0f)""")
    code = change(code, "if (haptic == -1) {",
                  "if (haptic == -1 || dodge_actuator_retry(haptic, muted, peak[channel])) {")
    code = change(code, "haptic = fd >= 0 ? fd : (errno == ENOENT ? -2 : -1);",
                  """haptic = fd >= 0 ? fd : (dodge_retry_ticks || errno == ENOENT ? -2 : -1);
\t\tif (haptic == -2 && dodge_retry_ticks)
\t\t\tdodge_probe_at = mach_absolute_time() + dodge_retry_ticks;""")
    code = change(code, "for (UInt32 done = 0; haptic >= 0 && !actuator_muted && done < frames;)",
                  """bool short_write = false;
\tfor (UInt32 done = 0; haptic >= 0 && !muted && done < frames;)""")
    code = change(code, "(void)write(haptic, actuator_mono, (size_t)n * 2);",
                  """ssize_t bytes = write(haptic, actuator_mono, (size_t)n * 2);
\t\tif (bytes != (ssize_t)n * 2) {
\t\t\tshort_write = true;
\t\t\tbreak;
\t\t}""")
    code = change(code, "if ((peak[0] > 0 || peak[1] > 0) && haptic_said < 12) {",
                  """if (dodge_retry_ticks) {
\t\tif (peak[channel]) {
\t\t\tunsigned *counter = muted ? &dodge_muted : haptic < 0 ? &dodge_missing :
\t\t\t    short_write ? &dodge_short : lrintf((Float32)peak[channel] * gain) <= 256 ?
\t\t\t    &dodge_quiet : &dodge_sent;
\t\t\t__atomic_fetch_add(counter, 1u, __ATOMIC_RELAXED);
\t\t}
\t} else if ((peak[0] > 0 || peak[1] > 0) && haptic_said < 12) {""")
    code = change(code, ': actuator_muted ? " (muted: not felt)"', ': muted ? " (muted: not felt)"')
    main = change(plugin.read_text("utf8"), "\t\t\tcodec_close();\n\t\t} else if (d->object == OBJECT_SPEAKER)",
                  """\t\t\tcodec_close();
\t\t} else if (d->object == OBJECT_ACTUATOR) {
\t\t\tdodge_actuator_report();
\t\t} else if (d->object == OBJECT_SPEAKER)""")
    source.write_text(adapter + "\n" + code, encoding="utf8", newline="\n")
    plugin.write_text(main, encoding="utf8", newline="\n")


if __name__ == "__main__":
    patch(Path(sys.argv[1]))
