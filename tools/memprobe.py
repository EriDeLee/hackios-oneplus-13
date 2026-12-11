#!/usr/bin/env python3
"""Prepare a diagnostic image, arm its console slots, or read them after reboot.

prepare is offline. arm only writes bounded messages to /dev/kmsg. collect
only reads. No command starts a boot, allocates the candidate RAM, or flashes.
"""
import argparse
import gzip
import json
import re
import shlex
import subprocess
import uuid
from pathlib import Path

from memprobe_image import EMPTY, parse_image, prepare, require, sha
from memprobe_records import COPIES, FRAME, STAGES, anchors, candidate_offsets, records_in, report, seed


class Phone:
    def __init__(self, adb, serial):
        self.cmd = [adb, "-s", serial, "shell", "-T"]

    def shell(self, command, *, root=False, data=None, timeout=30):
        if root:
            command = "su -c " + shlex.quote(command)
        return subprocess.run(self.cmd + [command], input=data, capture_output=True, check=True,
                              timeout=timeout).stdout.decode("ascii", errors="strict").strip()

    def android_a(self):
        fields = self.shell("getprop ro.product.model; getprop ro.boot.slot_suffix; getprop ro.bootmode; "
                            "getprop sys.boot_completed; getprop init.svc.zygote; "
                            "cat /proc/sys/kernel/random/boot_id").splitlines()
        require(len(fields) == 6 and fields[:2] == ["PJZ110", "_a"] and fields[2] in ("normal", "reboot")
                and fields[3:5] == ["1", "running"], "expected fully booted PJZ110 Android on slot A")
        return str(uuid.UUID(fields[5]))

    def geometry(self):
        names = "mem_address mem_size console_size pmsg_size record_size ftrace_size ecc"
        values = self.shell("cd /sys/module/ramoops/parameters || exit 1; "
                            f"for p in {names}; do cat \"$p\" || exit 1; done", root=True)
        require([int(v, 0) for v in values.split()] == [0x880000000, 0x240000, 0x40000, 0x200000, 0, 0, 0],
                "live RR console allocation differs; do not boot this diagnostic image")
        console = self.shell("grep '^ramoops' /proc/consoles; cat /proc/sys/kernel/printk", root=True)
        require(re.search(r"ramoops[^\n]*-W-\s+\(E", console) and int(console.splitlines()[-1].split()[0]) > 3,
                "RR persistent console would not receive the seed messages")


def image_ticket(path):
    blob = path.read_bytes()
    image = parse_image(blob)
    require(image.ticket != EMPTY, "unarmed CI template; use prepare to issue an individual image")
    return image.ticket.decode(), sha(blob)


def console_files(phone):
    files = phone.shell('for f in /sys/fs/pstore/console-ramoops* /data/system/dropbox/SYSTEM_LAST_KMSG@*.txt*; '
                        'do [ ! -f "$f" ] || echo "$f"; done', root=True).splitlines()
    return [path for path in files if re.fullmatch(r"/sys/fs/pstore/console-ramoops(?:-\d+)?|"
            r"/data/system/dropbox/SYSTEM_LAST_KMSG@\d+\.txt(?:\.gz)?", path)]


def arm(phone, serial, image, record):
    trial, digest = image_ticket(image)
    boot = phone.android_a()
    phone.geometry()
    seeds = [seed(trial, stage, lane) for lane in range(COPIES) for stage in STAGES]
    # One short printk record per write; pace groups below the common devkmsg rate limit.
    groups = [b" ".join(seeds[i:i + 9]) for i in range(0, len(seeds), 9)]
    files = console_files(phone)
    for path in files:
        if path.startswith("/sys/"):
            require(not device_frames(phone, path, trial), "this trial already appears in pstore; prepare a fresh image")
    state = {"trial": trial, "image_sha256": digest, "serial": serial, "boot": boot, "armed": False,
             "previous_archives": [path for path in files if path.startswith("/data/")]}
    with record.open("x", encoding="ascii") as out:
        json.dump(state, out)
    phone.shell('while IFS= read -r line; do printf "<3>%s\\n" "$line" > /dev/kmsg || exit 1; '
                'sleep 1; done', root=True, data=b"\n".join(groups) + b"\n", timeout=65)
    pattern = f"DGP1:{trial}:[0-9a-f]{{2}}:[0-6]:[.]{{42}}:E[0-9a-f]{{2}}"
    seen = phone.shell("dmesg | grep -aEo " + shlex.quote(pattern), root=True)
    require(set(seen.splitlines()) == {s.decode() for s in seeds}, "some console slots were not observed; do not boot")
    require(phone.android_a() == boot, "Android restarted during arming; do not boot")
    state["armed"] = True
    pending = record.with_name(record.name + ".pending")
    with pending.open("x", encoding="ascii") as out:
        json.dump(state, out, indent=2)
    pending.replace(record)
    print(f"Verified {len(seeds)} slots in this Android boot; image SHA256 {digest}. No reboot requested.")


def device_frames(phone, path, trial):
    # Files stay on the phone. First find only 8-hex fragments of our nonce,
    # then return fixed-size frames with two fragments at the right spacing.
    source = ("gzip -dc " if path.endswith(".gz") else "cat ") + shlex.quote(path)
    source += " | head -c 1048576"
    parts = [part.decode() for part in anchors(trial)]
    arguments = " ".join("-e " + p for p in set(parts))
    found = phone.shell(f"{source} | tr '\\000' '\\n' | grep -aboF {arguments}; "
                        'r=$?; [ "$r" -eq 0 ] || [ "$r" -eq 1 ]', root=True)
    hits = []
    for line in found.splitlines():
        offset, _, part = line.partition(":")
        require(offset.isdigit() and part in parts, "invalid console search output")
        hits.append((int(offset), part.encode()))
    offsets = candidate_offsets(trial, hits)
    if not offsets:
        return []
    require(len(offsets) <= 4 * COPIES * len(STAGES) and
            all(b - a >= FRAME for a, b in zip(offsets, offsets[1:])), "ambiguous console record offsets")
    awk = r'''
BEGIN { total=split(starts, offsets, " "); index_now=1; pos=0 }
{
    for (j=1; j<=NF; j++) {
        rel=pos-offsets[index_now]
        pos++
        if (rel<0) continue
        if (rel==0) { hex=""; id="" }
        hex=hex sprintf("%02x",$j)
        if (rel>=5 && rel<37) id=id sprintf("%c",$j)
        if (rel==width-1) {
            matches=0
            for (k=1; k<=32; k+=8) if (substr(id,k,8)==substr(trial,k,8)) matches++
            if (matches>=2) print hex
            if (++index_now>total) exit
        }
    }
}'''
    starts = shlex.quote(" ".join(map(str, offsets)))
    output = phone.shell(f"{source} | od -An -v -tu1 | awk -v starts={starts} -v width={FRAME} "
                         f"-v trial={trial} " + shlex.quote(awk), root=True)
    return [bytes.fromhex(line) for line in output.splitlines()]


def collect(phone, serial, image, record):
    trial, digest = image_ticket(image)
    state = json.loads(record.read_text(encoding="ascii"))
    require(state["armed"] is True and (state["trial"], state["image_sha256"], state["serial"]) ==
            (trial, digest, serial), "trial record does not match the image and phone")
    require(phone.android_a() != state["boot"], "still in the original Android boot")
    frames = []
    for path in console_files(phone):
        if path not in state["previous_archives"]:
            batch = device_frames(phone, path, trial)
            if batch:
                print(f"{path}: {len(batch)} matching slots")
                frames.extend(batch)
    return report(trial, frames)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("prepare", help="verify the CI bundle and create a fresh image offline")
    make.add_argument("bundle", type=Path)
    make.add_argument("output", type=Path)
    make.add_argument("--screen-firmware", type=Path, help="use a screen-firmware-only FD with the original loader")
    make.add_argument("--screen-sha256", help="SHA-256 of that FD from its Actions build")
    for action in ("inspect", "arm", "collect"):
        sub = commands.add_parser(action)
        sub.add_argument("--adb", default="adb")
        sub.add_argument("--serial", required=True)
        if action != "inspect":
            sub.add_argument("image", type=Path)
    local = commands.add_parser("decode", help="check a saved console or a gzip kernel-log archive offline")
    local.add_argument("image", type=Path)
    local.add_argument("log", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.bundle, args.output, args.screen_firmware, args.screen_sha256)
    elif args.command == "decode":
        trial, _ = image_ticket(args.image)
        opener = gzip.open if args.log.suffix == ".gz" else open
        with opener(args.log, "rb") as stream:
            return not report(trial, records_in(stream.read(1 << 20), trial))
    else:
        phone = Phone(args.adb, args.serial)
        if args.command == "inspect":
            boot = phone.android_a()
            phone.geometry()
            print("RR console geometry matches; Android A boot:", boot)
        else:
            record = args.image.with_suffix(".trial.json")
            if args.command == "arm":
                arm(phone, args.serial, args.image, record)
            else:
                return not collect(phone, args.serial, args.image, record)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
