"""In-memory USB transport for the OnePlus 13 RAM loader (Windows, no extra packages)."""
from __future__ import annotations

import ctypes as ct
import re
import sys
from collections.abc import Iterable
from contextlib import contextmanager
from uuid import UUID


# xnuloader/loader_06_usb_entry.inc: one outstanding request per endpoint.
USB_CHUNK = 1 << 20
EP_OUT, EP_IN = 0x01, 0x81
MAX_DOWNLOAD = 0xFFFFFFFF
_ANDROID = "f72fe0d4-cbcb-407d-8814-9ed673d0dd6b"
_WINUSB = "dee824ef-729b-4a0e-9c14-b7117d33a817"
_PTR, _DWORD, _BYTE = ct.c_void_p, ct.c_uint32, ct.c_uint8


class _PipeInfo(ct.Structure):
    _fields_ = [("kind", ct.c_int), ("endpoint", _BYTE), ("packet", ct.c_uint16), ("interval", _BYTE)]


def _bind(lib, name, result, *args):
    func = getattr(lib, name)
    func.restype, func.argtypes = result, args
    return func


def _check(ok, operation):
    if not ok:
        err = ct.WinError(ct.get_last_error())
        raise OSError(f"{operation}: {err}") from err


def _interface_path(serial: str) -> str:
    """Match the instance, not another Android device with the same VID/PID."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", serial):
        raise ValueError("expected a USB device serial")
    cm = ct.WinDLL("cfgmgr32.dll", use_last_error=True)
    size = _bind(cm, "CM_Get_Device_Interface_List_SizeW", _DWORD, ct.POINTER(_DWORD), _PTR,
                 ct.c_wchar_p, _DWORD)
    paths = _bind(cm, "CM_Get_Device_Interface_ListW", _DWORD, _PTR, ct.c_wchar_p, _PTR, _DWORD, _DWORD)
    instance = rf"USB\VID_18D1&PID_D00D\{serial}"
    for interface in (_ANDROID, _WINUSB):
        guid = ct.create_string_buffer(UUID(interface).bytes_le)
        n = _DWORD()
        rc = size(ct.byref(n), guid, instance, 0)
        if rc or not 0 < n.value <= 65536:
            raise OSError(f"Cannot enumerate xnuloader USB interfaces: CONFIGRET {rc:#x}")
        buf = ct.create_unicode_buffer(n.value)
        rc = paths(guid, instance, buf, n, 0)
        if rc:
            raise OSError(f"Cannot list xnuloader USB interfaces: CONFIGRET {rc:#x}")
        expected = "\\\\?\\" + instance.replace("\\", "#") + "#{" + interface + "}"
        matches = [s for s in buf[:].split("\0") if s.casefold() == expected.casefold()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise RuntimeError("Ambiguous xnuloader USB interface")
    raise FileNotFoundError(f"No WinUSB interface for xnuloader ({serial})")


class _WinUSB:
    def __init__(self, api, handle):
        self.handle = handle
        query = _bind(api, "WinUsb_QueryInterfaceSettings", ct.c_int, _PTR, _BYTE, _PTR)
        pipe = _bind(api, "WinUsb_QueryPipe", ct.c_int, _PTR, _BYTE, _BYTE, ct.POINTER(_PipeInfo))
        policy = _bind(api, "WinUsb_SetPipePolicy", ct.c_int, _PTR, _BYTE, _DWORD, _DWORD, _PTR)
        args = (_PTR, _BYTE, _PTR, _DWORD, ct.POINTER(_DWORD), _PTR)
        self._read = _bind(api, "WinUsb_ReadPipe", ct.c_int, *args)
        self._write = _bind(api, "WinUsb_WritePipe", ct.c_int, *args)

        desc = (_BYTE * 9)()
        _check(query(handle, 0, desc), "query USB interface")
        if bytes(desc[:8]) != bytes((9, 4, 0, 0, 2, 0xFF, 0x42, 3)):
            raise RuntimeError("Expected the xnuloader fastboot interface (ff/42/03)")
        endpoints = {}
        for i in range(2):
            info = _PipeInfo()
            _check(pipe(handle, 0, i, ct.byref(info)), "query bulk pipe")
            if info.kind != 2 or info.packet not in (512, 1024):
                raise RuntimeError("Unexpected xnuloader bulk pipe")
            endpoints[info.endpoint] = info.packet
        if set(endpoints) != {EP_IN, EP_OUT} or endpoints[EP_IN] != endpoints[EP_OUT]:
            raise RuntimeError("Unexpected xnuloader endpoints")
        self.packet_size = endpoints[EP_IN]
        timeout_ms = _DWORD(15000)
        for ep in endpoints:
            _check(policy(handle, ep, 3, ct.sizeof(timeout_ms), ct.byref(timeout_ms)), "set USB timeout")
        # The loader knows the exact byte count. An extra zero-length packet
        # after a packet-aligned write could be consumed by the next request.
        _check(policy(handle, EP_OUT, 1, 1, ct.byref(_BYTE(0))), "disable short-packet termination")

    def write(self, data: bytes | memoryview) -> None:
        # The call is synchronous. Keep the exporter pinned until completion;
        # never turn a slice of the readinto buffer into another bytes object.
        address = ct.c_char_p(data) if isinstance(data, bytes) else ct.byref(_BYTE.from_buffer(data))
        sent = _DWORD()
        _check(self._write(self.handle, EP_OUT, address, len(data), ct.byref(sent), None), "USB write")
        if sent.value != len(data):
            raise OSError(f"Short USB write: {sent.value}/{len(data)} bytes")

    def read(self, size: int) -> bytes:
        buf = ct.create_string_buffer(size)
        n = _DWORD()
        _check(self._read(self.handle, EP_IN, buf, size, ct.byref(n), None), "USB read")
        if not 0 < n.value <= size:
            raise OSError(f"Invalid USB read: {n.value}/{size} bytes")
        return buf.raw[:n.value]


class RamLoader:
    """A fastboot conversation on one pair of USB bulk pipes. Never retry data."""
    def __init__(self, pipe):
        self.pipe = pipe

    def _reply(self, expected: bytes) -> str:
        for _ in range(32):
            msg = self.pipe.read(self.pipe.packet_size)
            if not 4 <= len(msg) <= 64:
                raise RuntimeError("Invalid fastboot reply length")
            code, text = msg[:4], msg[4:].decode("ascii")
            if code == b"INFO":
                continue
            if code == b"FAIL":
                raise RuntimeError(f"xnuloader: {text}")
            if code != expected:
                raise RuntimeError(f"Expected {expected!r}, got {code!r}")
            return text
        raise RuntimeError("Too many fastboot INFO replies")

    def command(self, command: str) -> str:
        if not re.fullmatch(r"[\x20-\x7e]{1,64}", command):
            raise ValueError("Invalid fastboot command")
        self.pipe.write(command.encode("ascii"))
        return self._reply(b"OKAY")

    def getvar(self, name: str) -> str:
        return self.command("getvar:" + name)

    def download(self, data: bytearray | memoryview) -> None:
        """The protocol length is independent of the loader's USB receive size."""
        view = memoryview(data)
        if view.readonly or not view.c_contiguous:
            raise ValueError("Invalid USB download buffer")
        self.download_stream(view.nbytes, (view.cast("B"),))

    def download_stream(self, length: int, buffers: Iterable[memoryview]) -> None:
        """Only an exact DATA response permits sending bytes. No command mid-stream."""
        if not 0 < length <= MAX_DOWNLOAD:
            raise ValueError("Invalid USB download length")
        size = f"{length:08x}"
        self.pipe.write(b"download:" + size.encode("ascii"))
        if self._reply(b"DATA").lower() != size:
            raise RuntimeError("xnuloader requested a different transfer size")
        left = length
        for data in buffers:
            if (data.readonly or not data.c_contiguous or data.ndim != 1 or data.itemsize != 1 or
                    not 0 < len(data) <= left or (len(data) < left and len(data) % USB_CHUNK)):
                raise ValueError("Invalid buffer in USB stream")
            for pos in range(0, len(data), USB_CHUNK):
                self.pipe.write(data[pos:pos + USB_CHUNK])
            left -= len(data)
        if left:
            raise OSError(f"Short USB stream: {left} bytes missing")
        self._reply(b"OKAY")

    def read_staged(self, limit: int) -> bytes:
        self.pipe.write(b"upload")
        field = self._reply(b"DATA")
        if not re.fullmatch(r"[a-fA-F0-9]{8}", field) or not 0 < int(field, 16) <= limit:
            raise RuntimeError("Invalid staged byte count")
        length = int(field, 16)
        data = bytearray()
        while len(data) < length:
            data.extend(self.pipe.read(min(length - len(data), USB_CHUNK)))
        self._reply(b"OKAY")
        return bytes(data)


@contextmanager
def open_loader(serial: str = "xnuloader"):
    """Open only the attached dodge loader. All handles belong to this call."""
    if sys.platform != "win32":
        raise OSError("The OnePlus 13 RAM upload requires Windows WinUSB")
    path = _interface_path(serial)
    kernel = ct.WinDLL("kernel32.dll", use_last_error=True)
    usb = ct.WinDLL("winusb.dll", use_last_error=True)
    create = _bind(kernel, "CreateFileW", _PTR, ct.c_wchar_p, _DWORD, _DWORD, _PTR, _DWORD, _DWORD, _PTR)
    close = _bind(kernel, "CloseHandle", ct.c_int, _PTR)
    initialize = _bind(usb, "WinUsb_Initialize", ct.c_int, _PTR, ct.POINTER(_PTR))
    free = _bind(usb, "WinUsb_Free", ct.c_int, _PTR)
    # GENERIC_READ | GENERIC_WRITE, OPEN_EXISTING, FILE_FLAG_OVERLAPPED (required by WinUSB).
    device = create(path, 0xC0000000, 0, None, 3, 0x40000000, None)
    _check(device != _PTR(-1).value, "open xnuloader WinUSB interface")
    try:
        handle = _PTR()
        _check(initialize(device, ct.byref(handle)), "initialize xnuloader WinUSB")
        try:
            loader = RamLoader(_WinUSB(usb, handle))
            if loader.getvar("product") != "xnuloader":
                raise RuntimeError("Unexpected USB product: expected xnuloader")
            yield loader
        finally:
            free(handle)
    finally:
        close(device)
