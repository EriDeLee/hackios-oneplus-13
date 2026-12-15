"""Offline decoder for the SM8750 dodge sensor-module format shipped in ODM.

The V5.6.1 layout differs from the K90 V5.2.1 layout in the driver, module
configuration and resolution records. Keep register groups and their original
operation codes intact. This is not the K90 RWCTAB03 wire format.
"""
from __future__ import annotations

import hashlib
import math
import struct
import zlib


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def u32(buf: bytes, at: int) -> int:
    return struct.unpack_from("<I", buf, at)[0]


class SensorModule:
    def __init__(self, data: bytes) -> None:
        require(216 <= len(data) <= 16 << 20 and data.startswith(b"QTI Chromatix Header\0"), "module header")
        require(data.startswith(b"Parameter Parser V5.6.1 (2501071548)\0", 40), "unsupported parser layout")
        require(u32(data, 28) == len(data) - 4 and zlib.crc32(data[:-4]) == u32(data, len(data)-4), "module length/CRC")
        require(struct.unpack_from("<HHI", data, 32) == (5, 0, 0) and u32(data, 164) == 4, "module version")
        self.digest = hashlib.sha256(data).hexdigest()
        sections = {}
        end = 216
        for kind, start, length in struct.iter_unpack("<3I", data[168:216]):
            require(start == end and length <= len(data) - 4 - start, "module section bounds")
            end += length
            sections[kind] = data[start:end]
        require(end == len(data) - 4 and set(sections) == {0, 1, 2, 3}, "module section order")
        self.pool = sections[1]
        require(len(sections[0]) % 60 == 0 and len(sections[3]) % 16 == 0, "bad symbol table stride")
        self.index = sections[3]
        self.named = {}
        for _, raw, _, _, _, ref, size, _ in struct.iter_unpack("<I32s6I", sections[0]):
            key = raw.partition(b"\0")[0].decode("ascii")
            require(key and key not in self.named and ref + size <= len(self.pool), "invalid named symbol")
            self.named[key] = self.pool[ref:ref+size]
        for i, (sid, ref, size, alias) in enumerate(struct.iter_unpack("<4I", self.index), 1):
            require(sid == i and ref + size <= len(self.pool), "invalid numeric symbol")
            require(1 <= alias <= len(self.index) // 16 and
                    struct.unpack_from("<2I", self.index, 16 * (alias-1) + 4) == (ref, size), "bad symbol alias")
        self.driver = self.named.get("sensorDriverData", b"")
        board = self.named.get("cameraModuleData", b"")
        require(len(self.driver) == 724 and len(board) == 20, "unknown sensor driver or board layout")
        self.board, = self.array(board, 12, 230)
        self.slot = int.from_bytes(self.board[:2], "little")
        name = self.array(self.driver, 12, 1, split=False)
        require(name == self.array(self.board, 10, 1, split=False) and name.endswith(b"\0"), "module/driver name mismatch")
        self.name = name[:-1].decode("ascii")
        self.identity = dict(zip(("slave", "address_bytes", "data_bytes", "id_register", "expected_id",
                                  "id_mask", "frequency_mode"), struct.unpack_from("<7I", self.driver, 52)))
        require(self.identity["slave"] in range(2, 256, 2) and
                (self.identity["address_bytes"], self.identity["data_bytes"]) == (2, 2), "unexpected probe format")
        self.identity["bus_address_7bit"] = self.identity["slave"] >> 1
        self.lanes = self.option(self.board, 110, 2)
        require(self.lanes is not None and self.option(self.board, 118, 1) == 0, "unrecognized combo PHY")
        self.power_up, self.power_down = (self.power(i) for i in (116, 124))
        info, = self.array(self.driver, 348, 16)
        init, = self.array(self.driver, 564, 20)
        require(self.option(info, 0, 4) in (None, 0) and u32(init, 0) == 0 and u32(init, 4) == 0,
                "unsupported sensor version")
        self.init = self.settings(init, 12)
        self.start = self.settings(self.driver, 500)
        self.stop = self.settings(self.driver, 508)
        self.modes = [self.mode(i, raw) for i, raw in enumerate(self.array(info, 8, 416))]
        require(self.init and self.start and self.stop and self.modes, "incomplete sensor tables")

    def value(self, sid: int, size: int) -> bytes:
        require(1 <= sid <= len(self.index) // 16, "invalid table reference")
        ref, length = struct.unpack_from("<II", self.index, 16 * (sid-1) + 4)
        require(length == size, f"symbol {sid}: expected {size} bytes, got {length}")
        return self.pool[ref:ref+size]

    def array(self, raw: bytes, offset: int, stride: int, *, split: bool = True):
        count, sid = struct.unpack_from("<II", raw, offset)
        buf = self.value(sid, count * stride)
        return [buf[i:i+stride] for i in range(0, len(buf), stride)] if split else buf

    def option(self, raw: bytes, offset: int, width: int) -> int | None:
        present, sid = struct.unpack_from("<II", raw, offset)
        require(present in (0, 1), "invalid presence flag")
        return int.from_bytes(self.value(sid, width), "little") if present else None

    def power(self, offset: int) -> list[dict]:
        # msm_camera_power_seq_type, OnePlusOSS cam_sensor_cmn_header.h.
        kinds = {0: "mclk", 1: "cam_vana", 2: "cam_vdig", 3: "cam_vio", 4: "cam_vaf",
                 6: "cam_v_custom1", 7: "cam_v_custom2", 8: "reset"}
        sequence = []
        for raw in self.array(self.driver, offset, 12):
            code, value, delay = struct.unpack("<III", raw)
            require(code in kinds and delay <= 1000, "unknown power step")
            sequence.append(dict(resource=kinds[code], value=value, delay_ms=delay))
        return sequence

    def settings(self, raw: bytes, offset: int) -> list[dict]:
        result = []
        for step in self.array(raw, offset, 56):
            addr, count, sid, addr_bytes, data_bytes, op = struct.unpack_from("<6I", step, 24)
            require(all(u32(step, pos) == 0 for pos in (0, 8, 16)), "unexpected register override")
            require(addr_bytes in (1, 2) and addr < 1 << (8 * addr_bytes) and data_bytes in (1, 2),
                    "bad register width")
            require((op == 0 and count == 1) or (op == 2 and 1 <= count <= 65536), "unknown register group")
            values = struct.unpack(f"<{count}I", self.value(sid, count * 4))
            require(max(values) < 1 << (8 * data_bytes), "register value exceeds data width")
            result.append(dict(address=addr, address_bytes=addr_bytes, data_bytes=data_bytes,
                               op=op, values=values, delay_us=self.option(step, 48, 4)))
        return result

    def mode(self, index: int, raw: bytes) -> dict:
        streams = []
        for stream in self.array(raw, 32, 84):
            vc = [u32(v, 0) for v in self.array(stream, 0, 4)]
            dt, x, y, w, h, bits, kind = struct.unpack_from("<7I", stream, 8)
            require(0 < w <= 32768 and 0 < h <= 32768 and 0 < bits <= 32, "bad stream dimensions")
            streams.append(dict(vc=vc, data_type=dt, x=x, y=y, width=w, height=h, bits=bits, kind=kind))
        fps, = struct.unpack_from("<d", raw, 84)
        lanes, phase = u32(raw, 100), u32(raw, 132)
        require(streams and math.isfinite(fps) and 0 < fps <= 1000 and (lanes, phase) in ((3, 1), (4, 0)),
                "unsupported CSI mode")
        return dict(mode=index, streams=streams, fps=fps, cfa=u32(raw, 28), line_length=u32(raw, 56),
                    frame_length=u32(raw, 60), pixel_clock=u32(raw, 72), lanes=lanes,
                    phy="C-PHY" if phase else "D-PHY", settle=u32(raw, 128), settings=self.settings(raw, 144))

    def previews(self) -> list[dict]:
        """Single-stream VC0 RAW10 candidates for the existing 8 MiB receive slots."""
        if self.name not in ("dodgemain", "dodgefront"):
            return []
        require(self.start[-1]["address"] == self.stop[-1]["address"] == 0x100 and
                self.start[-1]["values"] == (1,) and self.stop[-1]["values"] == (0,), "stream transitions")
        result = []
        for mode in self.modes:
            if len(mode["streams"]) != 1 or not 20 <= mode["fps"] <= 60:
                continue
            s = mode["streams"][0]
            w, h = s["width"], s["height"]
            if (s["vc"], s["data_type"], s["bits"], s["kind"]) != ([0], 0x2b, 10, 1) or w % 4:
                continue
            stride = (w * 5 // 4 + 15) & ~15
            dma = (stride * h + 255) & ~255
            if dma > 8 << 20:
                continue
            # Independently check the Sony output window against the actual
            # mode table, not just the HAL's description of the stream.
            regs = {v["address"]: v["values"][0] for v in mode["settings"]
                    if v["op"] == 0 and v["data_bytes"] == 1}
            def pair(reg):
                require(reg in regs and reg + 1 in regs, f"incomplete geometry at {reg:#x}")
                return (regs[reg] << 8) | regs[reg+1]
            require((pair(0x112), regs.get(0x114), pair(0x34c), pair(0x34e), pair(0x342), pair(0x340)) ==
                    (0x0a0a, mode["lanes"] - 1, w, h, mode["line_length"], mode["frame_length"]),
                    f"{self.name} mode {mode['mode']}: inconsistent RAW10 timing")
            result.append({**mode, "stride": stride, "dma_bytes": dma})
        return result


def main_standby_program(data: bytes) -> bytes:
    """Encode only .402 initialization and mode 7, never the stream/stop tables."""
    require(hashlib.sha256(data).hexdigest() == "cda7aa5979dc7ed06a22f32d0a2e1ef5cf5dcb53acd5ad7baabcc949fb95f507",
            "expected the .402 dodgemain module")
    sensor = SensorModule(data)
    require(sensor.slot == 0 and sensor.name == "dodgemain" and sensor.lanes == 0x210 and
            sensor.identity["expected_id"] == 0x9186 and sensor.identity["bus_address_7bit"] == 0x1a,
            "wrong main sensor")
    mode, = [m for m in sensor.previews() if m["mode"] == 7]
    stream, = mode["streams"]
    require((stream["width"], stream["height"], mode["phy"], mode["lanes"], mode["fps"],
              mode["line_length"], mode["frame_length"]) == (1984, 1488, "C-PHY", 3, 24, 14976, 2380),
            "unexpected .402 preview timing")
    transitions = [(s["address"], s["values"], s["op"], s["address_bytes"], s["data_bytes"], s["delay_us"])
                   for s in sensor.start + sensor.stop]
    require(len(sensor.start) == 1 and transitions == [
        (addr, (value,), 0, 2, 1, 0) for addr, value in ((0x100, 1), (0x3160, 0), (0x3161, 0), (0x100, 0))
    ], "unexpected .402 sensor stream transitions")
    # Preserve sequential bursts, including the 388-byte block. Every
    # transaction carries its own 16-bit big-endian start and byte count.
    out = bytearray()
    for group in sensor.init + mode["settings"]:
        reg, values = group["address"], group["values"]
        require((group["address_bytes"], group["data_bytes"], group["delay_us"]) == (2, 1, 0)
                and 0x100 < reg <= 65536 - len(values) and 1 <= len(values) <= 388,
                "unsupported main camera transaction")
        out += struct.pack(">HH", reg, len(values)) + bytes(values)
    require(len(out) == 1695 and hashlib.sha256(out).hexdigest() ==
            "33fa4db6ffc35951d322b061bbf9313c95667636853b024eac9825760dd32ab7", "mode 7 digest mismatch")
    return bytes(out)


def main_phy5_program(module: bytes) -> bytes:
    """Read the two immutable PHY v2.3.0 tables from the stock .402 ELF.

    Offsets are relative to .data, checked against the symbol table and
    the PHY 5 default rate relocation in inspect_dodge_camera.py. Keep
    the driver tags; the hardware path supplies the mode's settle value.
    """
    require(len(module) == 7565712 and hashlib.sha256(module).hexdigest() ==
            "300c0a399f54f9d9ddd22547ea633f60d83f60fab6dee03b92b7323d9a81cd4a", "expected .402 camera.ko")
    sections, = struct.unpack_from("<Q", module, 40)
    base, size = struct.unpack_from("<QQ", module, sections + 23 * 64 + 24)
    require(0x9e8d4 + 576 <= size <= len(module) - base, "PHY5 data bounds")
    program = module[base+0x9e8d4:base+0x9e8d4+576] + module[base+0x9db54:base+0x9db54+1152]
    require(hashlib.sha256(program).hexdigest() == "876db442bea1f8f65a39fbe5b29ccda0b88b62b59eae9de3ba9557f199066e5a",
            "unexpected .402 PHY5 rate and three-trio program")
    return program
