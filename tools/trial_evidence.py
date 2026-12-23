"""Offline checks for guarded 23G90 native-4x measurements. No USB access."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import struct
import zlib

import ir3_cache


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked(folder, name, digest):
    path = folder / name
    require(path.name == name and path.resolve().parent == folder.resolve(), "file outside run directory")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == digest, f"hash mismatch: {name}")
    return raw


def frame_rgb(folder, event):
    """Decode only the loader capture format: RGB8, three chunks, no row filters."""
    name = event["file"]
    require(re.fullmatch(r"screen-\d+\.png", name), "unsafe frame name")
    path = folder / name
    require(path.resolve().parent == folder.resolve() and path.stat().st_size == event["bytes"]
            and 57 < event["bytes"] < 16 << 20, "unexpected frame size or path")
    png = path.read_bytes()
    require(png[:8] == b"\x89PNG\r\n\x1a\n", "invalid PNG")
    pos = 8
    chunks = {}
    for tag in (b"IHDR", b"IDAT", b"IEND"):
        require(pos + 12 <= len(png) and png[pos+4:pos+8] == tag, "bad PNG chunk")
        end = pos + 8 + int.from_bytes(png[pos:pos+4], "big")
        require(end + 4 <= len(png) and
                zlib.crc32(png[pos+4:end]) == int.from_bytes(png[end:end+4], "big"), "bad PNG CRC")
        chunks[tag] = png[pos+8:end]
        pos = end + 4
    require(pos == len(png) and not chunks[b"IEND"] and
            chunks[b"IHDR"] == struct.pack(">IIBBBBB", 1440, 3168, 8, 2, 0, 0, 0), "not native RGB")
    decoder = zlib.decompressobj()
    rows = decoder.decompress(chunks[b"IDAT"], 4321 * 3168 + 1)
    require(len(rows) == 4321 * 3168 and decoder.eof and not decoder.unused_data
            and not any(rows[::4321]), "incomplete or filtered frame")
    rgb = b"".join(rows[i+1:i+4321] for i in range(0, len(rows), 4321))
    require(hashlib.sha256(rgb).hexdigest() == event["rgb_hash"], "frame differs from receipt")
    return rgb


def one(rows, key):
    items = [r for r in rows if r["event"] == key]
    require(len(items) == 1, f"expected one {key}")
    return items[0]


def verify_launch(rows, config):
    """Validate the actual handoff, including every intermediate byte count."""
    keys = ("leaving-android", "single-fastboot-boot", "stock-fastboot-reply", "guard-handoff",
            "connected-loader", "request-allocation-once", "verified-window-and-stopped",
            "r2-system-start", "r2-system-ready", "stage-once", "stage-ok", "run-once", "run-ack")
    events = {key: one(rows, key) for key in keys}
    inputs = config["transfer_inputs"]
    size, block = inputs["system_bytes"], inputs["block_bytes"]
    require(0 < size < 16 << 30 and block == 256 << 20 and inputs["window_bytes"] == 16 << 30,
            "unexpected system geometry")
    n = (size + block - 1) // block
    require(len(inputs["block_sha256"]) == n and all(re.fullmatch("[0-9a-f]{64}", value) for value in
            [*inputs["block_sha256"], *(inputs[k + "_sha256"] for k in ("root", "kernel", "payload", "system"))]),
            "invalid upload manifest")
    order = [r["event"] for r in rows if r["event"] in keys or r["event"] == "confirmed"]
    require(order == [*keys[:8], *(["confirmed"] * n), *keys[8:]] and rows[0] == events[keys[0]],
            "missing or reordered launch")
    require([(r["block"], r["received"]) for r in rows if r["event"] == "confirmed"] ==
            [(i, min(i * block, size)) for i in range(1, n + 1)], "incomplete system transfer")
    boot, handoff, loader = events[keys[1]], events[keys[3]], events[keys[4]]
    reply = events["stock-fastboot-reply"]["output"]
    require("Booting" in reply and reply.count("OKAY") >= 2 and "FAILED" not in reply and
            config["transport"] == events["r2-system-start"]["transport"] == events["stage-once"]["transport"]
            == "WinUSB", "unconfirmed boot or transfer transport")
    require(rows[0]["trial"] == config["trial"] == events["r2-system-start"]["trial"]
            and rows[0]["old_boot"] == config["rr_boot"] and rows[0]["slot"] == "_a" and boot["slot"] == "a"
            and rows[0]["image_sha256"] == config["boot_sha256"] == boot["sha256"], "wrong boot identity")
    require(handoff["guard"] == "helper-off-v1" and loader["build"] == handoff["commit"]
            and loader["version"] == handoff["version"] and loader["watchdog"] == "armed"
            and loader["boot-menu"] == "off" and loader["screen"] == "1440 3168 5760 bgra"
            and loader["ui_scale"] == 4 and loader["ram16"] == 1
            and loader["ramdisk-state"] == "idle 0 0 0", "unexpected loader")
    allocation, window = events[keys[5]], events[keys[6]]
    require(allocation["total"] == size and allocation["window"] == window["size"] == 16 << 30
            and int(window["end"], 16) - int(window["start"], 16) == 16 << 30
            and window["state"] == f"receiving 0 {size:x} 400000000", "unverified RAM window")
    start, end = int(window["start"], 16), int(window["end"], 16)
    require(one(rows, "efi-claims")["claims"] == [[start, window["size"], 0]] and
            one(rows, "eligible-free-descriptors")["ranges"] == [[hex(start), hex(end + window["remaining_in_descriptor"])]]
            and (start, end) == (0x8c0000000, 0xcc0000000) and window["received"] == 0
            and window["remaining_in_descriptor"] == 5 << 30,
            "unverified EFI reservation")
    maps = [e for e in rows if e["event"] == "efi-map"]
    require([m["phase"] for m in maps] == ["pre-usb", "pre-allocation", "post-allocation"] and
            rows[rows.index(loader)+1:rows.index(window)] ==
            [*maps[:2], one(rows, "eligible-free-descriptors"), allocation, maps[2], one(rows, "efi-claims")],
            "wrong reservation order")
    for m in maps:
        ranges = [(int(a, 16), int(b, 16), kind, mib) for a, b, kind, mib in m["ranges"]]
        require(all(a < b and (b-a) >> 20 == mib for a, b, _, mib in ranges)
                and [r for r in ranges if r[0] < 0xff300000 and r[1] > 0xfc800000] ==
                [(0xfc800000, 0xff300000, 0, 43)], "invalid EFI map or display reservation")
        span = [r for r in ranges if r[0] < end and r[1] > start]
        expected = (start, end, 2, 16384) if m["phase"] == "post-allocation" else (start, 0xe00000000, 7, 21504)
        require(span == [expected], "wrong physical RAM ownership")
    args = inputs["cmdline"].split()
    require(len({a.partition("=")[0] for a in args}) == len(args) and
            {"rootdev=md0", "dodge_ui_scale=4", "dodge_direct=1", "dodge_adaptive_refresh=1",
             "dodge_surface_hold=1", "gpu_recover=1", "fb_flip=2", "batt_dsp=4", "dodge_timing=1"} <= set(args)
            and not any(a.partition("=")[0] in ("ufs", "root_apfs", "loader_return_after") for a in args)
            and config["display"] == "native-4x" and config["requested_scale"] == 4
            and config["adaptive_refresh"] and config["direct_display"], "unexpected RAM profile")
    ready = events["r2-system-ready"]
    require(events["r2-system-start"]["sha256"] == ready["sha256"] == inputs["system_sha256"]
            and ready["state"] == f"ready {size:x} {size:x} 400000000" and
            events["stage-once"]["sha256"] == inputs["payload_sha256"] == events["run-once"]["sha256"]
            and events["stage-once"]["cmdline"] == inputs["cmdline"] and events["stage-ok"]["bytes"] > 0,
            "wrong payload")


FAULTS = ("panic(cpu", "Panicked task", "THE KERNEL HUNG", "EARLY KERNEL EXCEPTION",
          "dodge: GPU terminal", "GPU recovery completed", "GPU fault", "THE GPU DID NOT FINISH",
          "dodge: direct stopped", "dodge: frame source changed", "submissions closed", "adsp: FAIL",
          "failed to specialize", "shader failed", "render pipeline failed", "dodge-test: failed",
          "crashed: SpringBoard", "crashed: backboardd", "crashed: Preferences",
          "dodge: display exit SpringBoard", "dodge: display exit backboardd", "SMMU fault 0x",
          "dodge: native overlap stopped", "dodge: LTPO transfer timeout")
GAUGE = re.compile(r"^op13-battery: live sample (\d+) SOC=(\d+)/10000 voltage=(\d+) uV .*?"
                   r"temperature=(\d+)/100C external=(\d+)\b")


def gauges(lines):
    samples = {}
    for line in lines:
        if m := GAUGE.match(line):
            n, *values = map(int, m.groups())
            require(n and samples.setdefault(n, values) == values, "conflicting battery observations")
    return samples


def check_power(samples):
    require(samples, "missing battery telemetry")
    for soc, voltage, temp, external in samples.values():
        require(4200 <= soc <= 10000 and 3400000 <= voltage <= 4600000 and
                0 < temp < 4000 and external == 1, "battery/temperature stop")


@dataclass
class Evidence:
    config: dict
    events: list
    snapshots: list
    schedule: dict
    frames: dict
    info: dict


def inspect(folder: Path, digest=None):
    """A verified return and a valid benchmark are independent properties."""
    receipt = (folder / "run.jsonl").read_bytes()
    actual = hashlib.sha256(receipt).hexdigest()
    require(digest is None or actual == digest, "unexpected trial receipt")
    rows = list(map(json.loads, receipt.splitlines()))
    config = json.loads(checked(folder, "configuration.json", (folder / "config.sha256").read_text("ascii").strip()))
    require(re.fullmatch(r"ramboot-23G90-r\d+-winusb-4x-[0-9a-f]{32}", folder.name) and
            folder.name.endswith("-" + config["trial"]), "trial folder mismatch")
    verify_launch(rows, config)
    stop, reboot, end = (one(rows, key) for key in ("stop-request", "normal-reboot-request", "rr-boot-complete"))
    require(rows[-2:] == [reboot, end] and end["slot"] == "_a" and end["boot_id"] != config["rr_boot"]
            and stop["state"].startswith("running ") and
            re.fullmatch(r"returned(?:-held)? \d+ 0", reboot["result"]), "unconfirmed normal return")
    start = rows.index(one(rows, "run-ack")) + 1
    boundary = rows.index(stop)
    live = rows[start:boundary]
    require(live and all(e["status"].startswith("running ") for e in live if e["event"] == "result")
            and all(start <= i < boundary for i, e in enumerate(rows)
                    if e["event"] in ("gesture", "frame", "ir3-saved", "ui-pipelines-saved")),
            "measurement outside live run")
    cache = [e for e in live if e["event"] == "ir3-saved"]
    if cache:
        event = one(cache, "ir3-saved")
        data = checked(folder, "dodge.ir3", event["sha256"])
        require(event["source"] == "live-ir3-outbox" and event["bytes"] == len(data)
                and ir3_cache.archive(data).count == event["count"], "invalid training export")
    if any(e["event"] == "ui-pipelines-saved" for e in live):
        from pipeline_seed import pipeline_seeds
        event = one(live, "ui-pipelines-saved")
        data = checked(folder, "dodge-ui.harvest", event["sha256"])
        require(not cache and event["source"] == "live-ui-outbox" and event["bytes"] == len(data)
                and [n for _, n in pipeline_seeds(data).values()] == event["counts"]
                and len(event["counts"]) == 4, "invalid UI training export")
    tail = rows[boundary+1:-2]
    require(one(tail, "result")["status"] == reboot["result"], "return status mismatch")
    final_saved = reboot["final"] != "manual-return"
    if final_saved:
        final = one(tail, "log")
        require((final["file"], final["saved_sha256"]) == (reboot["final"], reboot["saved_sha256"]),
                "wrong return log")
    else:
        require(not any(e["event"] == "log" for e in tail), "unexpected manual return log")
    snapshots, schedule, frames, files, warnings = [], {}, {}, set(), set()
    sequence = logs = 0
    for pos, event in enumerate(rows):
        key = event["event"]
        if key == "gesture":
            sequence += 1
            require(event["sequence"] == sequence and "done" not in schedule.values(), "invalid gesture sequence")
            schedule[sequence] = event["name_sent"]
        if key not in ("frame", "log"):
            continue
        name = event["file"]
        require(name not in files, "duplicate capture")
        files.add(name)
        if key == "frame":
            frame_rgb(folder, event)
            frames.setdefault(sequence, []).append(event)
            continue
        logs += 1
        require(re.fullmatch(r"boot-\d+\.log", name), "unsafe log name")
        raw = checked(folder, name, event["saved_sha256"])
        lines = raw.decode("utf-8").splitlines()
        warnings.update(k for k in FAULTS if any(k in line for line in lines))
        if start <= pos < boundary:
            snapshots.append((sequence, lines))
        elif final_saved and event == final:
            require(b"--- kernel message buffer ---" in raw and raw.rstrip().endswith(b"== END OF LOG =="),
                    "truncated return log")
        else:
            raise ValueError("unaccounted log")
    text = set(line for _, lines in snapshots for line in lines)
    for i, cmd in schedule.items():
        if cmd != "done":
            require(any(l.endswith(f"dodge-test: complete {i}") for seq, ls in snapshots if seq == i for l in ls),
                    "missing gesture completion before next command")
    samples = gauges(text)
    if samples:
        check_power(samples)
    if warnings:
        raise ValueError("device warnings: " + ", ".join(sorted(warnings)))
    info = {"receipt_sha256": actual, "pinned": digest is not None, "logs": logs,
            "frames": sum(map(len, frames.values())), "returned_a": True, "return_log": final_saved,
            "telemetry_samples": len(samples), "max_battery_c": max((v[2]/100 for v in samples.values()), default=None),
            "closed": any(l.endswith("dodge-test: closed 0") for l in text),
            "ready": any(l.endswith("dodge-test: ready 1") for l in text),
            "ltpo": any("dodge: LTPO demand transfers verified" in l for l in text),
            "hz120": any("dodge: AA569 120 Hz confirmed" in l for l in text)}
    return Evidence(config, rows, snapshots, schedule, frames, info)
