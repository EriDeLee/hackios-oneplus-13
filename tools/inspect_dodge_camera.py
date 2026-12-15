"""Inspect OnePlus 13 (PJZ110) camera routes from stock OxygenOS 16.0.2.402 (EX01).

Output is a private offline bring-up record, never a runnable profile. In
particular a module in a ROM is not proof of the fitted lens or its revision.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path
from xml.etree import ElementTree

from camera_module import SensorModule, require, u32


LOCAL = Path(__file__).resolve().parents[1] / "local"
ROLES = ("main", "ultrawide", "telephoto", "front")
SENSORS = ({"dodgemain"}, {"dodgeultrawide"}, {"dodgetele", "dodgetele2"}, {"dodgefront"})
BUILD = "CPH2653_16.0.2.402(EX01)"
# Partition digests are from the full OTA partition manifest. The ODM
# fingerprint covers the eight sensor modules and camera_engmode.xml extracted
# from the stock ODM image, sorted by filename. Reject mixed firmware sets.
STOCK = {
    "vendor_boot.img": "31bf147729aedf575d3a2d95647b014dc691c6caf98de23f51186cb6bbdbf51d",
    "dtbo.img": "d44811602bb6f867398f1dffe1004b4ba90553a3daa23c065424b586401e4b86",
    "odm.img": "981e5cb40a0f63a3deb599b5dbf149c7b10d10a5593f3c5a4345f59f9fb51d0c",
    "vendor_dlkm.img": "aa1b91fe8c10f0870f86837b671d5ff8c396f4b78b695f79178ac5a152cc47b4",
}
ODM_FINGERPRINT = "2c8d687b8870f362d37272afd2472f5a38c1b6b5b3cace839b59a5e89263a4bc"
CAMERA_KO = "300c0a399f54f9d9ddd22547ea633f60d83f60fab6dee03b92b7323d9a81cd4a"


def cells(data: bytes) -> tuple[int, ...]:
    require(len(data) % 4 == 0, "bad device-tree cells")
    return struct.unpack(f">{len(data)//4}I", data)


def strings(data: bytes) -> list[str]:
    require(data.endswith(b"\0"), "unterminated device-tree string")
    return data[:-1].decode("ascii").split("\0")


def fdt_nodes(data: bytes) -> tuple[dict, str]:
    require(len(data) >= 40, "missing FDT header")
    magic, size, pos, names, _, version, _, _, names_size, struct_size = struct.unpack_from(">10I", data)
    require(magic == 0xd00dfeed and version == 17, "expected FDT v17")
    end = pos + struct_size
    require(len(data) == size and 40 <= pos < end <= names and names+names_size <= size, "invalid FDT ranges")
    tree, stack = {}, []
    while pos + 4 <= end:
        token, = struct.unpack_from(">I", data, pos)
        pos += 4
        if token == 1:
            stop = data.index(0, pos, end)
            name = data[pos:stop].decode("ascii")
            require("/" not in name and bool(name) == bool(stack), "invalid FDT node name")
            stack.append(name)
            key = "/".join(stack)
            require(key not in tree, "duplicate FDT node")
            tree[key] = {}
            pos = (stop + 4) & ~3
        elif token == 2:
            require(stack, "unmatched FDT end node")
            stack.pop()
        elif token == 3:
            require(stack and pos + 8 <= end, "missing FDT property header")
            length, offset = struct.unpack_from(">II", data, pos)
            pos += 8
            require(offset < names_size and pos + length <= end, "bad FDT property bounds")
            start = names + offset
            prop = data[start:data.index(0, start, names+names_size)].decode("ascii")
            node = tree["/".join(stack)]
            require(prop not in node, "duplicate FDT property")
            node[prop] = data[pos:pos+length]
            pos = (pos + length + 3) & ~3
        elif token == 9:
            require(not stack and pos == end, "incomplete FDT")
            return tree, hashlib.sha256(data).hexdigest()
        elif token != 4:
            raise ValueError(f"unknown FDT token {token}")
    raise ValueError("missing FDT end")


def stock_image(directory: Path, name: str) -> bytes:
    path = directory / name
    require(path.stat().st_size <= 128 << 20, "oversized boot image")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == STOCK[name], f"{name} does not match {BUILD}")
    return data


def stock_overlay(directory: Path) -> tuple[int, dict, str]:
    table = stock_image(directory, "dtbo.img")
    magic, size, header, stride, count, start, _, version = struct.unpack_from(">8I", table)
    require((magic, header, stride, version) == (0xd7b7ab1e, 32, 32, 0) and
            start + stride * count <= size <= len(table), "invalid Android overlay table")
    matches = []
    for i in range(count):
        length, at = struct.unpack_from(">II", table, start + stride * i)
        require(at + length <= size, "overlay bounds")
        nodes, digest = fdt_nodes(table[at:at+length])
        board = nodes[""]
        # The production 5D0D overlay is distinct from both T0 prototypes
        # and the production 5D55/5D56/5D57 global board.
        if (0x5d0d in cells(board["oplus,project-id"]) and
                strings(board["model"])[0].endswith(",dodge") and "qcom,sun" in strings(board["compatible"])):
            matches.append((i, nodes, digest))
    require(len(matches) == 1, "ambiguous production dodge overlay")
    return matches[0]


def stock_bases(directory: Path, overlay: dict):
    boot = stock_image(directory, "vendor_boot.img")
    require(boot[:8] == b"VNDRBOOT" and u32(boot, 8) == 4, "expected vendor boot v4")
    page = u32(boot, 12)
    require(page == 4096, "unexpected vendor boot page size")
    pos = sum((u32(boot, offset) + page - 1) // page * page for offset in (2096, 24))
    end = pos + u32(boot, 2100)
    require(end <= len(boot), "base tree extent")
    supported = set(struct.iter_unpack(">II", overlay[""]["qcom,msm-id"]))
    i = 0
    while pos < end:
        length, = struct.unpack_from(">I", boot, pos+4)
        require(40 <= length <= end-pos, "base tree length")
        nodes, digest = fdt_nodes(boot[pos:pos+length])
        if cells(nodes[""]["qcom,msm-id"]) in supported:
            yield i, nodes, digest
        pos += length
        i += 1


def resolve_overlay(base: dict, overlay: dict) -> dict:
    """Resolve stock phandle fragments for inspection only. No bootable DTB is generated."""
    dest = {name: props.copy() for name, props in base.items()}
    handles = {name: cells(p["phandle"])[0] for name, p in base.items() if "phandle" in p}
    targets = {}
    fixups = []
    for symbol, entries in overlay["/__fixups__"].items():
        target, = strings(base["/__symbols__"][symbol])
        target = target.rstrip("/")
        for entry in strings(entries):
            path, key, offset = entry.rsplit(":", 2)
            if key == "target":
                require(offset == "0" and path not in targets, "duplicate fragment target")
                targets[path] = target
            else:
                fixups.append((path, key, int(offset), handles[target]))

    # Retain the base phandle when an overlay redefines an existing node.
    # Allocate a unique handle for each new node before resolving forward references.
    paths, local = {}, {}
    next_handle = max(handles.values()) + 1
    for path, props in overlay.items():
        if not path.startswith("/fragment@"):
            continue
        fragment, sep, suffix = path.partition("/__overlay__")
        require(fragment in targets, "unresolved overlay target")
        if not sep:
            continue
        name = targets[fragment] + suffix
        paths[path] = name
        if "phandle" in props:
            old, = cells(props["phandle"])
            require(old not in local, "duplicate overlay phandle")
            if name not in handles:
                handles[name] = next_handle
                next_handle += 1
            local[old] = handles[name]

    resolved = {path: overlay[path].copy() for path in paths}
    for key, props in overlay.items():
        if key.startswith("/__local_fixups__/"):
            path = key.removeprefix("/__local_fixups__")
            for prop, offsets in props.items():
                for offset in cells(offsets):
                    old, = struct.unpack_from(">I", overlay[path][prop], offset)
                    fixups.append((path, prop, offset, local[old]))
    for path, key, at, new in fixups:
        value = resolved[path][key]
        require(0 <= at <= len(value)-4, "invalid overlay reference")
        resolved[path][key] = value[:at] + struct.pack(">I", new) + value[at+4:]
    for path, name in paths.items():
        props = resolved[path]
        if "phandle" in props:
            props["phandle"] = struct.pack(">I", handles[name])
        dest.setdefault(name, {}).update(props)
    return dest


def enabled(node: dict) -> bool:
    return node.get("status", b"okay\0") in (b"ok\0", b"okay\0")


def phandles(tree: dict) -> dict[int, str]:
    paths = {}
    for name, node in tree.items():
        if "phandle" in node:
            handle, = cells(node["phandle"])
            require(handle not in paths, "duplicate phandle")
            paths[handle] = name
    return paths


def main_control(tree: dict, paths: dict, route: dict) -> dict:
    """Resolve the .402 control path separately from the CSI data path."""
    bus = "/soc/qcom,cci0@ac7b000"
    sensor = bus + "/qcom,cam-sensor0"
    cci, node = tree[bus], tree[sensor]
    pmic = "/soc/qcom,spmi@c42d000/qcom,pm8550ve@8/pinctrl@8800"

    def link(props, name):
        handle, = cells(props[name])
        path = paths[handle]
        require(enabled(tree[path]), f"disabled {name} dependency")
        return path

    def one(props, name):
        value, = cells(props[name])
        return value

    def text(props, name):
        value, = strings(props[name])
        return value

    def pmic_output(path, pin):
        p = tree[path]
        require(path.rsplit("/", 1)[0] == pmic and text(p, "pins") == f"gpio{pin}" and
                text(p, "function") == "normal" and "output-low" in p and "output-high" not in p and
                "input-disable" in p and one(p, "power-source") == 1, "unexpected camera PMIC output")
        return dict(controller=pmic, pin=pin, initial="low", power_source=1, drive=one(p, "qcom,drive-strength"))

    require(route["slot"] == one(node, "cell-index") == one(cci, "cell-index") == 0 and
            enabled(cci) and enabled(node) and cells(cci["reg"]) == (0xac7b000, 0x1000) and
            route["bus"] == dict(kind="CCI", base=0xac7b000, master=1,
                                 pins={"cci_i2c_sda1": "gpio115", "cci_i2c_scl1": "gpio116"}) and
            one(node, "cci-master") == 1 and one(node, "csiphy-sd-index") == route["phy"] == 5 and
            route["phy_base"] == 0xadb3000, "unexpected main camera route")
    require(not route["probe_intent"] and not {"iic-freq-mode", "need-write-probe-register",
                                               "probe-reg-setting"}.intersection(node), "main probe override")
    standard = tree[bus + "/qcom,i2c_standard_mode"]
    timing = {k: one(standard, k) for k in standard if k.startswith("hw-") or k == "cci-clk-src"}
    require(enabled(standard) and timing["cci-clk-src"] == 37500000 and
            timing["hw-thigh"] + timing["hw-tlow"] == 375 and
            strings(cci["clock-names"]) == ["cci_0_clk_src", "cci_0_clk"] and
            cells(cci["clock-rates"]) == (37500000, 0) * len(strings(cci["clock-cntl-level"])),
            "main sensor needs the standard 100 kHz CCI timing")
    clocks = [(paths[h], index) for h, index in struct.iter_unpack(">II", cci["clocks"])]
    camcc = "/soc/clock-controller@ade0000"
    clk, index = cells(node["clocks"])
    require(clocks == [(camcc, 20), (camcc, 19)] and enabled(tree[camcc]) and
            paths[clk] == "/soc/clock-controller@1760000" and enabled(tree[paths[clk]]) and index == 2 and
            route["mclk_hz"] == 19200000 and strings(node["gpio-req-tbl-label"]) == ["CAMIF_MCLK1", "CAM_RESET1"],
            "unexpected camera clocks")
    active = strings(node["pinctrl-names"]).index("cam_default")
    mclk_pin, reset_pin = (paths[h] for h in cells(node[f"pinctrl-{active}"]))
    mux = tree[mclk_pin + "/mux"]
    pad = tree[mclk_pin + "/config"]
    mclk = tree[paths[clk]]
    require(strings(mclk["compatible"])[0] in ("qcom,sun-cambistmclkcc", "qcom,sun-cambistmclkcc-v2") and
            cells(mclk["reg"]) == (0x1760000, 0x6000) and
            strings(mclk["clock-names"]) == ["bi_tcxo", "sleep_clk", "iface"] and
            link(mclk, "vdd_mx-supply") == link(tree[camcc], "vdd_mx-supply"),
            "unexpected MCLK controller or shared MX supply")
    require(route["mclk"] == dict(controller=mclk_pin.rsplit("/", 1)[0], pin=90, flags=0) and
            text(mux, "pins") == "gpio90" and text(mux, "function") == "cam_mclk" and
            text(pad, "pins") == "gpio90" and one(pad, "drive-strength") == 4 and "bias-disable" in pad and
            route["reset"] == dict(controller=pmic, pin=5, flags=0), "main clock/reset pin mismatch")
    reset = pmic_output(reset_pin, 5)

    # The clock supply is a shared domain, not a seventh sensor voltage.
    domain = link(node, "cam_clk-supply")
    gdsc = tree[domain]
    require(domain == link(cci, "gdscr-supply") and cells(gdsc["reg"]) == (0xadf134c, 4) and
            text(gdsc, "regulator-name") == "cam_cc_titan_top_gdsc", "unexpected camera power domain")
    parent = link(gdsc, "parent-supply")
    votes = []
    for resource in ("mxc.lvl", "mmcx.lvl", "cx.lvl"):
        regulator = tree[parent]
        driver = tree[parent.rsplit("/", 1)[0]]
        require(text(driver, "compatible") == "qcom,rpmh-arc-regulator" and
                text(driver, "qcom,resource-name") == resource, "camera domain parent mismatch")
        name = text(regulator, "regulator-name")
        votes.append(dict(name=name, rpmh=resource, init_level=one(regulator, "qcom,init-voltage-level")))
        if resource != "cx.lvl":
            parent = link(regulator, name + "-parent-supply")

    loads = dict(zip(strings(node["regulator-names"]), cells(node["rgltr-load-current"]), strict=True))
    rails = {}
    for key, r in route["rails"].items():
        path = link(node, key + "-supply")
        reg = tree[path]
        require(r["min_uv"] == r["max_uv"] and text(reg, "regulator-name") == r["name"] and
                loads[key] > 0, f"ambiguous {key} request")
        others = sorted(p for p, props in tree.items() if p != sensor and enabled(props) and
                        any(k.endswith("-supply") and value == reg["phandle"] for k, value in props.items()))
        info = dict(name=r["name"], requested_uv=r["min_uv"], load_ua=loads[key], other_nodes=others)
        if key == "cam_vana":
            require(text(reg, "compatible") == "regulator-fixed" and r["active_high"] and
                    r["enable"] == dict(controller=pmic, pin=7, flags=0) and
                    one(reg, "regulator-enable-ramp-delay") == 135, "unexpected main analog supply")
            info.update(enable=pmic_output(link(reg, "pinctrl-0"), 7), active_high=True, ramp_us=135)
        else:
            driver = tree[path.rsplit("/", 1)[0]]
            require(text(driver, "compatible") == "qcom,rpmh-vrm-regulator", "expected voltage regulator")
            info.update(rpmh=text(driver, "qcom,resource-name"), init_uv=one(reg, "qcom,init-voltage"),
                        dt_mode=one(reg, "qcom,init-mode") if "qcom,init-mode" in reg else None)
        rails[key] = info
    require({k: v.get("rpmh") for k, v in rails.items()} ==
            dict(cam_vana=None, cam_v_custom2="ldob14", cam_v_custom1="ldom6",
                 cam_vdig="ldom2", cam_vio="ldom5", cam_vaf="ldom7"), "main supply routing")
    return dict(bus=route["bus"], standard_timing=timing, cci_clocks=clocks,
                mclk=dict(controller=paths[clk], index=index, frequency=route["mclk_hz"], gpio=90,
                          drive_ma=one(pad, "drive-strength"), supply=link(mclk, "vdd_mx-supply")),
                reset=reset, rails=rails, shared_domain=dict(path=domain, parents=votes),
                phy=route["phy"], phy_base=route["phy_base"])


def main_receiver(tree: dict, paths: dict, control: dict) -> dict:
    """Identify the 5D0D CSI/IFE route without assuming a live SMMU assignment."""
    domain = control["shared_domain"]["path"]
    camcc = "/soc/clock-controller@ade0000"
    blocks = {}
    # Unit names on the two lite nodes differ from the actual register base.
    for name, node, kind, reg, clocks in (
            ("phy", "csiphy5@adb3000", "csiphy-v2.3.0", (0xadb3000, 0x2000), (26, 50, 41, 40)),
            ("csid", "csid-lite0@ad6c000", "csid-lite980", (0xad6d000, 0xa00), (61, 66, 65, 64, 62, 11)),
            ("ife", "ife-lite0@ad6c000", "vfe-lite980", (0xad6d000, 0x2800), (61, 65, 64, 63, 62, 11))):
        props = tree["/soc/qcom," + node]
        domain_handle, = cells(props["gdscr-supply" if name == "phy" else "gdsc-supply"])
        require(enabled(props) and strings(props["compatible"])[0] == "qcom," + kind and
                cells(props["reg"]) == reg and paths[domain_handle] == domain, f"wrong {name} route")
        sources = [(paths[h], index) for h, index in struct.iter_unpack(">II", props["clocks"])]
        require(sources == [(camcc, i) for i in clocks], f"wrong {name} clock source")
        rates = cells(props["clock-rates"])
        levels = strings(props["clock-cntl-level"])
        names = strings(props["clock-names"])
        require(len(names) == len(clocks) and len(rates) == len(names) * len(levels), f"bad {name} rates")
        blocks[name] = dict(base=reg[0], size=reg[1], clocks=dict(zip(names, clocks, strict=True)),
                            rates_hz={level: rates[i*len(names):(i+1)*len(names)] for i, level in enumerate(levels)})
    require(control["phy"] == 5 and control["phy_base"] == blocks["phy"]["base"], "main PHY mismatch")
    phy = tree["/soc/qcom,csiphy5@adb3000"]
    rails = {}
    # PM8550VE does not use the PM8010 LDO numbering scheme. Resolve the
    # PPID through the same supply phandle as qti-ocp-notifier.c, not the
    # LDO number or the order in the regulator list.
    ocp = tree["/soc/regulator-ocp-notifier"]
    require(enabled(ocp) and strings(ocp["compatible"]) == ["qcom,regulator-ocp-notifier"],
            "missing PMIC supply map")
    for name, expected, ppid in (("csi-vdd-1p2", "ldog3", 0x6c3), ("csi-vdd-0p9", "ldof1", 0x5c1)):
        handle, = cells(phy[name + "-supply"])
        path = paths[handle]
        reg, driver = tree[path], tree[path.rsplit("/", 1)[0]]
        require(enabled(reg) and strings(driver["qcom,resource-name"]) == [expected] and
                strings(driver["compatible"]) == ["qcom,rpmh-vrm-regulator"], f"unexpected {name}")
        keys = [key for key, value in ocp.items() if key.startswith("periph-") and
                key.endswith("-supply") and value == phy[name + "-supply"]]
        require(keys == [f"periph-{ppid:03x}-supply"], f"unexpected {name} PPID")
        rails[name] = dict(rpmh=expected, ppid=ppid, init_uv=cells(reg["qcom,init-voltage"])[0],
                            init_mode=cells(reg["qcom,init-mode"])[0])
    ife = tree["/soc/qcom,cam_smmu/msm_cam_smmu_ife"]
    provider, sid, mask = cells(ife["iommus"])
    require(enabled(ife) and paths[provider] == "/soc/apps-smmu@15000000" and
            (sid, mask) == (0x1c00, 0), "unexpected IFE memory route")
    return dict(blocks=blocks, rails=rails, smmu=paths[provider], sid=sid, mask=mask)


def receiver_timing(image: bytes, main: dict, receiver: dict) -> dict:
    """Resolve the .402 PHY5 rate table as data; never execute camera.ko."""
    require(hashlib.sha256(image).hexdigest() == CAMERA_KO, f"camera.ko does not match {BUILD}")
    mode, = [v for v in main["offline_preview"]["candidates"] if v["mode"] == 7]
    stream, = mode["streams"]
    require(main["lane_assign"] == 0x210 and (mode["phy"], mode["lanes"], stream["bits"]) == ("C-PHY", 3, 10)
            and receiver["blocks"]["phy"]["base"] == 0xadb3000, "expected three trios on CSI PHY 5")
    # .402 is a relocatable ELF64 module. The 2.3.0 data-rate array has
    # 29 entries of 208 bytes. Each has eight PHY indices and three variants
    # per PHY. Read the actual relocation for PHY 5, default variant.
    sections = struct.unpack_from("<Q", image, 40)[0]

    def section(index):
        return struct.unpack_from("<IIQQQQIIQQ", image, sections + 64 * index)

    data, rela = section(23), section(24)
    require(data[1] == 1 and rela[1] == 4 and rela[7] == 23 and rela[9] == 24, "camera.ko data layout")
    symbols = section(rela[6])
    strings_offset = section(symbols[6])[4]
    require(symbols[1] == 2 and symbols[9] == 24, "camera.ko symbol layout")
    base = 0xa24b0  # data_rate_settings_2_3_0 in .data
    levels = [struct.unpack_from("<QI", image, data[4] + base + i * 208) for i in range(29)]
    require(all(a[0] < b[0] for a, b in zip(levels, levels[1:])), "unordered PHY bandwidths")
    rate = (mode["pixel_clock"] * stream["bits"] + mode["lanes"] - 1) // mode["lanes"]
    index = next((i for i, (limit, _) in enumerate(levels) if rate <= limit), None)
    require(index == 4 and levels[index] == (798000000, 36), "unexpected PHY5 rate bracket")
    location = base + index * 208 + 16 + 5 * 24
    records = memoryview(image)[rela[4]:rela[4]+rela[5]]
    info, = [info for addr, info, addend in struct.iter_unpack("<QQq", records)
             if addr == location and info & 0xffffffff == 257 and addend == 0]
    name, _, _, section_id, offset, size = struct.unpack_from("<IBBHQQ", image, symbols[4] + (info >> 32) * 24)
    require(section_id == 23 and size == levels[index][1] * 16 and offset + size <= data[5] and
            image.startswith(b"datarate_230_350Msps\0", strings_offset + name), "wrong .402 PHY5 rate table")
    payload = image[data[4]+offset:data[4]+offset+size]
    regs = list(struct.iter_unpack("<4I", payload))
    require(len({v[0] for v in regs}) == len(regs) and
            all(not addr % 4 and addr < 0x2000 and value < 256 and delay <= 10 and kind in (1, 4, 8, 2048)
                for addr, value, delay, kind in regs), "invalid PHY5 register group")
    # The stock driver substitutes the sensor's settle count at runtime.
    # Keep those tags intact instead of applying the table's default delay.
    for tag, start in ((4, 0x20c), (8, 0x208), (2048, 0x278)):
        require([r[0] for r in regs if r[3] == tag] == [start + i * 0x400 for i in range(3)],
                "unexpected PHY5 lane controls")
    return dict(mode=7, estimated_bps_per_trio=rate, previous_bps=levels[index-1][0],
                supported_bps=levels[index][0], rate_index=index, settle=mode["settle"],
                register_count=len(regs), table_sha256=hashlib.sha256(payload).hexdigest())


def board_routes(tree: dict, paths: dict | None = None) -> list[dict]:
    if paths is None:
        paths = phandles(tree)

    def gpio(spec):
        handle, pin, flags = spec
        path = paths[handle]
        ctrl = tree[path]
        require("gpio-controller" in ctrl and cells(ctrl["#gpio-cells"]) == (2,), "unknown GPIO controller")
        return dict(controller=path, pin=pin, flags=flags)

    def pins(ctrl, state):
        index = strings(ctrl["pinctrl-names"]).index(state)
        muxes = {}
        for handle in cells(ctrl[f"pinctrl-{index}"]):
            mux = tree[paths[handle]+"/mux"]
            function, = strings(mux["function"])
            pin, = strings(mux["pins"])
            muxes[function] = pin
        require(len(muxes) == 2, "expected two control bus pins")
        return muxes

    def supplies(node):
        rails = {}
        for key, lo, hi in zip(strings(node["regulator-names"]), cells(node["rgltr-min-voltage"]),
                               cells(node["rgltr-max-voltage"]), strict=True):
            if key in ("cam_clk", "gdscr"):
                continue
            regulator, = cells(node[key+"-supply"])
            supply = tree[paths[regulator]]
            rail, = strings(supply["regulator-name"])
            require(enabled(supply) and 0 < lo <= hi, "invalid camera supply")
            require(cells(supply["regulator-min-microvolt"])[0] <= lo and
                    cells(supply["regulator-max-microvolt"])[0] >= hi, f"{rail}: voltage outside regulator range")
            rails[key] = dict(name=rail, min_uv=lo, max_uv=hi)
            if "gpio" in supply:
                rails[key].update(enable=gpio(cells(supply["gpio"])), active_high="enable-active-high" in supply)
        return rails

    phys = {}
    port = {}
    for name, node in tree.items():
        if not enabled(node):
            continue
        compatible = node.get("compatible", b"").split(b"\0")
        if b"qcom,csiphy" in compatible:
            index, = cells(node["cell-index"])
            require(index not in phys, "ambiguous CSI PHY")
            phys[index] = node
        if b"qcom,cam-sensor" in compatible or b"qcom,cam-i2c-sensor" in compatible:
            index, = cells(node["cell-index"])
            require(index not in port, "ambiguous sensor slot")
            port[index] = name
    require(set(port) == set(range(4)), "expected four enabled dodge sensors")
    routes = []
    for slot, role in enumerate(ROLES):
        path = port[slot]
        node, bus = tree[path], tree[path.rsplit("/", 1)[0]]
        require(enabled(bus), "sensor bus disabled")
        cci = b"qcom,cci" in bus["compatible"].split(b"\0")
        require(cci or b"qcom,i2c-geni" in bus["compatible"].split(b"\0"), "unknown camera bus")
        master = cells(node["cci-master"])[0] if cci else None
        control = dict(kind="CCI" if cci else "QUP", base=cells(bus["reg"])[0], master=master,
                       pins=pins(bus, f"m{master}_active" if cci else "default"))
        phy, = cells(node["csiphy-sd-index"])
        freq, = cells(node["clock-rates"])
        gpios = list(struct.iter_unpack(">III", node["gpios"]))
        labels = strings(node["gpio-req-tbl-label"])
        clock, = [i for label, i in zip(labels, cells(node["gpio-req-tbl-num"]), strict=True)
                  if label.startswith("CAMIF_MCLK")]
        reset, = cells(node["gpio-reset"])
        rx = phys[phy]
        clocks = strings(rx["clock-names"])
        levels = strings(rx["clock-cntl-level"])
        rates = cells(rx["clock-rates"])
        require(f"csiphy{phy}_clk" in clocks and len(rates) == len(clocks) * len(levels), "bad receiver clock table")
        rx_clocks = {level: dict(zip(clocks, rates[i*len(clocks):(i+1)*len(clocks)], strict=True))
                     for i, level in enumerate(levels)}
        # FTM tuples are a factory-test program, not the detected sensor ID.
        routes.append(dict(slot=slot, role=role, bus=control, phy=phy, phy_base=cells(rx["reg"])[0],
                           phy_rails=supplies(rx), phy_clocks_hz=rx_clocks,
                           mclk=gpio(gpios[clock]), mclk_hz=freq, reset=gpio(gpios[reset]), rails=supplies(node),
                           probe_intent=cells(node.get("probe_intent", bytes(4)))[0],
                           dependencies=[n for n in ("eeprom", "actuator", "ois", "led-flash")
                                         if n+"-src" in node]))
    return routes


def check_main_module(modules: dict, control: dict) -> None:
    main, = [m for m in modules.values() if m["slot"] == 0]
    require(main["listed_by_engmode"] and not main["unresolved_power"] and not main["skipped_regulators"] and
            main["identity"] == dict(slave=0x34, bus_address_7bit=0x1a, address_bytes=2, data_bytes=2,
                                     id_register=0x16, expected_id=0x9186, id_mask=0xffff, frequency_mode=0),
            "unexpected main sensor probe")
    on = {k: 1 for k in control["rails"]}
    on.update(mclk=control["mclk"]["frequency"], reset=1)
    for name, expected in (("power_up", on), ("power_down", dict.fromkeys(on, 0))):
        steps = main[name]
        require(len(steps) == len(on) and {v["resource"]: v["value"] for v in steps} == expected,
                f"missing or repeated main {name} resource")
    require([s["resource"] for s in main["power_up"][-2:]] == ["mclk", "reset"] and
            [s["resource"] for s in main["power_down"][:2]] == ["reset", "mclk"], "main reset order")
    control.update(expected_identity=main["identity"], detected_sensor=None)


def match_module(m: SensorModule, route: dict, expected: str) -> dict:
    slot = route["slot"]
    require(m.slot == slot and m.name in SENSORS[slot], "module attached to the wrong port")
    resources = set(route["rails"]) | {"mclk", "reset"}
    missing = {v["resource"] for v in m.power_up + m.power_down} - resources
    # In stock camera.ko a missing regulator maps to INVALID_VREG (100).
    # Power up/down skip the regulator operation but retain the step delay.
    # Apply only the observed exception on production 5D0D telephoto hardware.
    skipped = missing & {"cam_v_custom1"} if slot == 2 else set()
    def steps(sequence):
        return [{**v, "skip_regulator": True} if v["resource"] in skipped else v for v in sequence]

    require([v["value"] for v in m.power_up if v["resource"] == "mclk"] == [route["mclk_hz"]],
            "module and device-tree clocks differ")
    require({v["resource"] for v in m.power_up} == {v["resource"] for v in m.power_down},
            "unbalanced power profile")
    modes = m.previews()
    report = dict(slot=slot, sensor=m.name, sha256=m.digest, identity=m.identity, lane_assign=m.lanes,
                  id_with_oplus_intent=m.identity["expected_id"] | route["probe_intent"],
                  listed_by_engmode=m.name == expected, unresolved_power=sorted(missing - skipped),
                  skipped_regulators=sorted(skipped), power_up=steps(m.power_up), power_down=steps(m.power_down),
                  mode_count=len(m.modes),
                  modes=[{k: v for k, v in mode.items() if k != "settings"} for mode in m.modes])
    # Never pick between multiple tele/ultrawide revisions on a filename alone.
    if modes and m.name == expected and not missing:
        report["offline_preview"] = dict(init=m.init, start=m.start, stop=m.stop, candidates=modes)
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stock", type=Path, required=True, help="Stock .402 vendor_boot, dtbo, camera.ko and ODM camera inputs")
    ap.add_argument("--out", type=Path, help="New private JSON under local/; omit for a summary only")
    args = ap.parse_args()
    if args.out and not args.out.resolve().is_relative_to(LOCAL):
        ap.error("private camera reports belong under local/")
    driver = args.stock / "camera.ko"
    require(driver.stat().st_size == 7565712, f"camera.ko does not match {BUILD}")
    overlay_id, overlay, overlay_sha = stock_overlay(args.stock)
    routes, control, receiver, bases = None, None, None, {}
    for index, base, digest in stock_bases(args.stock, overlay):
        tree = resolve_overlay(base, overlay)
        paths = phandles(tree)
        sample = board_routes(tree, paths)
        main = main_control(tree, paths, sample[0])
        rx = main_receiver(tree, paths, main)
        require(routes is None or routes == sample, "camera routes differ across supported SoC revisions")
        require(control is None or control == main, "main camera controls differ across supported SoC revisions")
        require(receiver is None or receiver == rx, "main receiver differs across supported SoC revisions")
        routes, control, receiver = sample, main, rx
        bases[index] = digest
    require(overlay_id == 5 and set(bases) == set(range(2, 10)), "incomplete production .402 board set")
    print(f"{BUILD}: production 5D0D overlay {overlay_id}, {len(bases)} matching SoC trees")
    files = [args.stock / "camera_engmode.xml", *sorted(args.stock.glob("com.qti.sensormodule.dodge*.bin"))]
    require(len(files) == 9 and all(p.stat().st_size <= 16 << 20 for p in files), "expected eight stock modules and XML")
    data = {p.name: p.read_bytes() for p in files}
    hashes = {name: hashlib.sha256(value).hexdigest() for name, value in data.items()}
    fingerprint = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
    require(fingerprint == ODM_FINGERPRINT, f"camera files do not match {BUILD}")
    expected = {}
    for entry in ElementTree.fromstring(data.pop("camera_engmode.xml")).findall("CameraEngmodeConfig"):
        if entry.findtext("isAvailable", "").strip().lower() != "true":
            continue
        slot = int(entry.findtext("CameraId"))
        sensor = entry.findtext("SensorName", "").strip()
        require(slot in range(4) and slot not in expected and sensor in SENSORS[slot], "unexpected engineering slot")
        expected[slot] = sensor
    require(len(expected) == 4, "missing engineering slot")
    modules = {}
    for name, contents in data.items():
        m = SensorModule(contents)
        require(m.slot in range(4), "invalid camera slot")
        modules[name] = match_module(m, routes[m.slot], expected[m.slot])
        print(f"{name}: slot {m.slot}, {len(m.modes)} modes, ID candidate {m.identity['expected_id']:#06x}")
        if missing := modules[name]["unresolved_power"]:
            print(f"  blocked: no device-tree supply for {', '.join(missing)}")
        if skipped := modules[name]["skipped_regulators"]:
            print(f"  stock driver skips {', '.join(skipped)} and preserves the delay")
    require({v["slot"] for v in modules.values() if v["listed_by_engmode"]} == set(expected),
            "a camera listed by engineering mode has no corresponding module")
    check_main_module(modules, control)
    timing = receiver_timing(driver.read_bytes(), modules["com.qti.sensormodule.dodgemain.bin"], receiver)
    receiver["mode7"] = timing
    print("Main ID candidate 0x9186: CCI0 M1 at 100 kHz, PM8550VE GPIO5 reset / GPIO7 analog enable")
    print(f"Main receiver: CSI PHY 5, CSID/IFE-lite0 {receiver['blocks']['ife']['base']:#x}, SID {receiver['sid']:#x}")
    print(f"Mode 7 estimate: {timing['estimated_bps_per_trio']} bit/s per trio, PHY5 rate index {timing['rate_index']}")
    for r in routes:
        print(f"{r['role']}: {r['bus']['kind']} {r['bus']['base']:#x}, CSI PHY {r['phy']}, "
              f"{r['mclk_hz']} Hz, {len(r['rails'])} supplies")
    for mod in modules.values():
        for mode in mod.get("offline_preview", {}).get("candidates", []):
            s = mode["streams"][0]
            print(f"{mod['sensor']} mode {mode['mode']}: {s['width']}x{s['height']} RAW10 "
                  f"{mode['fps']} fps, {mode['phy']}, {mode['dma_bytes']} bytes")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as fp:
            json.dump(dict(format="dodge-camera-offline-v1", hardware_verified=False, source=BUILD,
                           stock_partitions=STOCK, camera_ko=CAMERA_KO, odm_files=hashes,
                           base_trees=bases, overlay=overlay_id, main_receiver=receiver,
                           overlay_sha256=overlay_sha, routes=routes, modules=modules, main_control=control),
                      fp, indent=2, allow_nan=False)
            fp.write("\n")


if __name__ == "__main__":
    main()
