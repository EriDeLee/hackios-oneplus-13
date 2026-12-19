#!/usr/bin/env python3
"""Build OnePlus 13 helper and system APFS images for iOS 26.6.2 (23G90) on Windows.

Reads os.dmg, systemos.dmg and appos.dmg directly, preserving compressed
streams and compressing large raw files without unpacking Apple files to NTFS.

Outputs:
  - `root26.apfs`   — helper volume with the OnePlus 13 runtime and GPU firmware.
  - `system26.apfs` — synthesized single-container iOS 26.6.2 root volume (`System`) with
                      signed `stage0` at `/sbin/launchd`, original `/sbin/launchd.ios`,
                      merged OS + App Cryptex trees, and HAL/Metal symlinks.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import os
import plistlib
import stat
import struct
import sys
import time
import unicodedata
import zlib
from pathlib import Path

from dissect.apfs import APFS
from dissect.apfs import stream as apfs_stream
from dissect.apfs.cursor import Cursor
from dissect.apfs.exception import Error as APFSError

if __package__:
    from . import compositor_air, ir3_cache
    from .air_variants import variant_seeds
    from .camera_module import main_phy5_program, main_standby_program
    from .cli_compat import renamed_option
else:
    import compositor_air
    import ir3_cache
    from air_variants import variant_seeds
    from camera_module import main_phy5_program, main_standby_program
    from cli_compat import renamed_option


# Runtime ABI from hackios-xnu-userland. stage0 mounts md1 here and the Metal
# plugin loads AIR by absolute path. These are not the target phone's name.
HELPER_VOLUME = "annibale"
HELPER_LIB_DIR = f"/{HELPER_VOLUME}/lib"
METAL_PLUGIN = "AnnibaleMetal"
METAL_BUNDLE = f"{METAL_PLUGIN}.bundle"
AUDIO_DRIVER = "AnnibaleAudio.driver"
AUDIO_JOB = "com.apple.audiomxd"
AUDIO_SERVICES = ("com.apple.coremedia.volumecontroller.xpc", "com.apple.audio.AudioSession",
                  "com.apple.audio.driver-registrar")
METAL_COMPAT_LIB = "libannibale-sbmetal-experiment.dylib"
CAMERA_BRIDGE_LIB = "libannibale-media.dylib"
SPRINGBOARD_LIB = "libannibale-sb26.dylib"
VIDEO_LIB = "libannibale-vt.dylib"
UPSTREAM_JOBS = ("com.annibale.input26.plist", "com.annibale.demo.plist")


# ---------------------------------------------------------------------------
# 1. Fix dissect.apfs 1.1 FileStream._read() bug (used when reading plists for root26.apfs)
# ---------------------------------------------------------------------------
def _patched_filestream_read(self, offset: int, length: int) -> bytes:
    """Bounded-memory, extent-offset-safe read for dissect.apfs FileStream."""
    result = []
    bs = self.align
    while length > 0:
        logical_address, physical_address, extent_length, crypto_id = self._lookup(offset)
        off_in_extent = offset - logical_address
        avail_in_extent = extent_length - off_in_extent
        if avail_in_extent <= 0:
            raise APFSError(f"Invalid extent for oid {self.oid} at offset {offset}")

        take = min(length, avail_in_extent)
        if physical_address == 0:
            result.append(b"\x00" * take)
        else:
            start_blk_off = off_in_extent // bs
            in_first_blk = off_in_extent % bs
            n_blocks = (in_first_blk + take + bs - 1) // bs
            raw = self.volume.container._read_block(physical_address + start_blk_off, n_blocks)
            if self.volume.is_encrypted:
                if not self.volume._cipher:
                    raise APFSError("Volume is encrypted, unlock it first")
                if self.volume.is_onekey:
                    raw = self.volume._cipher.decrypt(
                        raw, (crypto_id + start_blk_off) * self.volume.container.sectors_per_block
                    )
                else:
                    raise APFSError("Multi-key encryption is not supported yet")
            result.append(raw[in_first_blk : in_first_blk + take])

        offset += take
        length -= take
    return b"".join(result)


apfs_stream.FileStream._read = _patched_filestream_read


# ---------------------------------------------------------------------------
# 2. Data sources & Virtual FS Nodes (supporting passthrough decmpfs + raw extents)
# ---------------------------------------------------------------------------
class DataSource:
    size: int

    def iter_chunks(self, chunk_size: int = 65536):
        raise NotImplementedError

    def iter_pieces(self, piece: int):
        """decmpfs indexes logical 64 KiB pieces, not the input disk's extents."""
        pending = b""
        total = 0
        for chunk in self.iter_chunks(piece):
            total += len(chunk)
            if len(chunk) > piece or total > self.size:
                raise ValueError("oversized compression input")
            if pending:
                chunk = pending + chunk
            if len(chunk) >= piece:
                yield chunk[:piece]
                pending = chunk[piece:]
            else:
                pending = chunk
        if total != self.size:
            raise ValueError(f"short compression input: expected {self.size}, got {total}")
        if pending:
            yield pending

    def read_all(self) -> bytes:
        buf = bytearray()
        for c in self.iter_chunks(262144):
            buf.extend(c)
        return bytes(buf)


class BytesSource(DataSource):
    def __init__(self, data: bytes):
        self._data = data
        self.size = len(data)

    def iter_chunks(self, chunk_size: int = 65536):
        mv = memoryview(self._data)
        for i in range(0, len(mv), chunk_size):
            yield bytes(mv[i : i + chunk_size])

    def read_all(self) -> bytes:
        return self._data


class HostFileSource(DataSource):
    def __init__(self, path: Path):
        self.path = path
        self.size = path.stat().st_size

    def iter_chunks(self, chunk_size: int = 65536):
        with self.path.open("rb") as f:
            while True:
                b = f.read(chunk_size)
                if not b:
                    break
                yield b


class ContainerExtentsSource(DataSource):
    """Direct byte reader over physical block extents inside a raw APFS .dmg file."""

    __slots__ = ("dmg_path", "extents", "size", "bs", "_fh_map")

    def __init__(
        self,
        dmg_path: Path,
        extents: list[tuple[int, int, int]],  # (logical_off, phys_blk, byte_len)
        size: int,
        bs: int = 4096,
        fh_map: dict[Path, object] | None = None,
    ):
        self.dmg_path = dmg_path
        self.extents = extents
        self.size = size
        self.bs = bs
        self._fh_map = fh_map

    def _get_fh(self):
        if self._fh_map is not None:
            fh = self._fh_map.get(self.dmg_path)
            if fh is None:
                fh = self.dmg_path.open("rb")
                self._fh_map[self.dmg_path] = fh
            return fh
        return None

    def iter_chunks(self, chunk_size: int = 1 << 20):
        if self.size == 0:
            return
        fh = self._get_fh()
        own = fh is None
        if own:
            fh = self.dmg_path.open("rb")
        try:
            pos = 0
            for log_off, phys_blk, ext_len in self.extents:
                if pos >= self.size:
                    break
                if log_off > pos:
                    gap = min(log_off - pos, self.size - pos)
                    while gap > 0:
                        n = min(gap, chunk_size)
                        yield b"\x00" * n
                        gap -= n
                        pos += n
                take_total = min(ext_len, self.size - pos)
                if take_total <= 0:
                    continue
                if phys_blk == 0:
                    left = take_total
                    while left > 0:
                        n = min(left, chunk_size)
                        yield b"\x00" * n
                        left -= n
                        pos += n
                else:
                    fh.seek(phys_blk * self.bs)
                    left = take_total
                    while left > 0:
                        n = min(left, chunk_size)
                        buf = fh.read(n)
                        if len(buf) != n:
                            raise RuntimeError(
                                f"short read from {self.dmg_path} at blk {phys_blk}: wanted {n}, got {len(buf)}"
                            )
                        yield buf
                        left -= n
                        pos += n
            if pos < self.size:
                rem = self.size - pos
                while rem > 0:
                    n = min(rem, chunk_size)
                    yield b"\x00" * n
                    rem -= n
        finally:
            if own:
                fh.close()


class VNode:
    __slots__ = (
        "name",
        "mode",
        "uid",
        "gid",
        "source",
        "target",
        "children",
        "oid",
        "path",
        "size",
        "passthrough_decmpfs",
        "passthrough_rsrc",
    )

    def __init__(
        self,
        name: str,
        mode: int,
        uid: int = 0,
        gid: int = 0,
        source: DataSource | None = None,
        target: bytes | None = None,
        size_override: int | None = None,
        passthrough_decmpfs: bytes | None = None,
        passthrough_rsrc: DataSource | None = None,
    ):
        self.name = name
        self.mode = mode
        self.uid = uid
        self.gid = gid
        self.source = source
        self.target = target
        self.children: dict[str, VNode] = {}
        self.oid = 0
        self.path = ""
        if size_override is not None:
            self.size = size_override
        else:
            self.size = source.size if source is not None else 0
        self.passthrough_decmpfs = passthrough_decmpfs
        self.passthrough_rsrc = passthrough_rsrc

    def is_dir(self) -> bool:
        return stat.S_ISDIR(self.mode)

    def is_reg(self) -> bool:
        return stat.S_ISREG(self.mode)

    def is_lnk(self) -> bool:
        return stat.S_ISLNK(self.mode)


def v_lookup(root: VNode, posix_path: str) -> VNode | None:
    cur = root
    for part in posix_path.strip("/").split("/"):
        if not part:
            continue
        if not cur.is_dir() or part not in cur.children:
            return None
        cur = cur.children[part]
    return cur


def v_mkdir_p(root: VNode, posix_path: str, mode: int = 0o755, uid: int = 0, gid: int = 0) -> VNode:
    cur = root
    for part in posix_path.strip("/").split("/"):
        if not part:
            continue
        child = cur.children.get(part)
        if child is None:
            child = VNode(part, stat.S_IFDIR | mode, uid=uid, gid=gid)
            cur.children[part] = child
        elif not child.is_dir():
            raise RuntimeError(f"v_mkdir_p: non-directory at {part} in {posix_path}")
        cur = child
    return cur


def v_remove(root: VNode, posix_path: str) -> VNode | None:
    parts = [p for p in posix_path.strip("/").split("/") if p]
    if not parts:
        raise ValueError("cannot remove root")
    parent = v_lookup(root, "/".join(parts[:-1]))
    if parent is None or not parent.is_dir():
        return None
    return parent.children.pop(parts[-1], None)


def v_put(root: VNode, posix_path: str, node: VNode) -> VNode:
    parts = [p for p in posix_path.strip("/").split("/") if p]
    if not parts:
        raise ValueError("cannot replace root via v_put")
    parent = v_mkdir_p(root, "/".join(parts[:-1]))
    node.name = parts[-1]
    parent.children[parts[-1]] = node
    return node


def v_put_bytes(
    root: VNode, posix_path: str, data: bytes, mode: int = 0o644, uid: int = 0, gid: int = 0
) -> VNode:
    return v_put(root, posix_path, VNode("", stat.S_IFREG | mode, uid=uid, gid=gid, source=BytesSource(data)))


def v_put_host_file(
    root: VNode, posix_path: str, src: Path, mode: int = 0o644, uid: int = 0, gid: int = 0
) -> VNode:
    return v_put(root, posix_path, VNode("", stat.S_IFREG | mode, uid=uid, gid=gid, source=HostFileSource(src)))


def v_put_symlink(root: VNode, posix_path: str, target: str | bytes, uid: int = 0, gid: int = 0) -> VNode:
    t = target.encode("utf-8") if isinstance(target, str) else target
    return v_put(root, posix_path, VNode("", stat.S_IFLNK | 0o777, uid=uid, gid=gid, target=t))


# ---------------------------------------------------------------------------
# 3. Fast single-pass B-tree loader (preserves Apple decmpfs & extents verbatim!)
# ---------------------------------------------------------------------------
INO_EXT_TYPE_DSTREAM = 8
J_INODE = 3
J_XATTR = 4
J_FILE_EXTENT = 8
J_DIR_REC = 9
XATTR_DATA_STREAM = 1


def _parse_inode_dstream_size(val: bytes) -> int:
    """Extract logical dstream size from an APFS j_inode_val_t xfields tail."""
    if len(val) <= 92:
        return 0
    xf_num, _xf_used = struct.unpack_from("<HH", val, 92)
    off = 96 + xf_num * 4
    data_off = off
    for i in range(xf_num):
        xtype, _xflags, xsize = struct.unpack_from("<BBH", val, 96 + i * 4)
        if xtype == INO_EXT_TYPE_DSTREAM and xsize >= 8:
            return struct.unpack_from("<Q", val, data_off)[0]
        data_off += (xsize + 7) & ~7
    return 0


def load_apfs_tree_fast(
    vol_key: str,
    dmg_path: Path,
    vol,
    preserve_owners: bool = True,
    fh_map: dict[Path, object] | None = None,
) -> VNode:
    """Linear B-tree scan: builds full VNode tree with verbatim Apple decmpfs & raw extents."""
    t0 = time.monotonic()
    bs = vol.container.block_size

    # Map oid -> (mode, uid, gid, priv_id, bsd_flags, uncompressed_size, dstream_size)
    inodes: dict[int, tuple[int, int, int, int, int, int, int]] = {}
    # parent_oid -> list[(name, child_oid, dt)]
    dentries: dict[int, list[tuple[str, int, int]]] = {}
    # oid -> symlink target bytes
    symlinks: dict[int, bytes] = {}
    # oid -> embedded decmpfs bytes OR (stream_oid, stream_size)
    decmpfs_inline: dict[int, bytes] = {}
    decmpfs_stream: dict[int, tuple[int, int]] = {}
    # oid -> (rsrc_stream_oid, rsrc_size)
    rsrc_stream: dict[int, tuple[int, int]] = {}
    # stream_oid -> list[(logical_off, phys_blk, byte_len)]
    extents: dict[int, list[tuple[int, int, int]]] = {}

    cur = vol.cursor()
    ok = cur.first()
    while ok:
        k = cur.key()
        val = cur.value()
        hdr = struct.unpack_from("<Q", k, 0)[0]
        jtype = hdr >> 60
        oid = hdr & ((1 << 60) - 1)

        if jtype == J_INODE:
            # j_inode_val_t (92 bytes):
            #   parent(0), priv_id(8), 4x times(16..48), internal_flags(48), nchild(56),
            #   prot_class(60), write_gen(64), bsd_flags(68), uid(72), gid(76), mode(80), pad1(82), uncomp(84)
            priv_id = struct.unpack_from("<Q", val, 8)[0]
            bsd_flags, uid, gid, mode = struct.unpack_from("<IIIH", val, 68)
            uncomp = struct.unpack_from("<Q", val, 84)[0]
            ds_size = _parse_inode_dstream_size(val)
            inodes[oid] = (mode, uid if preserve_owners else 0, gid if preserve_owners else 0, priv_id, bsd_flags, uncomp, ds_size)
        elif jtype == J_DIR_REC:
            cid = struct.unpack_from("<Q", val, 0)[0]
            flags = struct.unpack_from("<H", val, 16)[0]
            dt = flags & 0xF
            if len(k) >= 12:
                nl = struct.unpack_from("<I", k, 8)[0] & 0x3FF
                nm = k[12 : 12 + nl].rstrip(b"\x00").decode("utf-8", "surrogateescape")
            else:
                nl = struct.unpack_from("<H", k, 8)[0]
                nm = k[10 : 10 + nl].rstrip(b"\x00").decode("utf-8", "surrogateescape")
            dentries.setdefault(oid, []).append((nm, cid, dt))
        elif jtype == J_XATTR:
            nl = struct.unpack_from("<H", k, 8)[0]
            nm = k[10 : 10 + nl].rstrip(b"\x00")
            xflags, xlen = struct.unpack_from("<HH", val, 0)
            if nm == b"com.apple.fs.symlink":
                symlinks[oid] = val[4 : 4 + xlen].rstrip(b"\x00")
            elif nm == b"com.apple.decmpfs":
                if xflags & XATTR_DATA_STREAM:
                    xoid, xsz = struct.unpack_from("<QQ", val, 4)
                    decmpfs_stream[oid] = (xoid, xsz)
                else:
                    decmpfs_inline[oid] = val[4 : 4 + xlen]
            elif nm == b"com.apple.ResourceFork":
                if xflags & XATTR_DATA_STREAM:
                    xoid, xsz = struct.unpack_from("<QQ", val, 4)
                    rsrc_stream[oid] = (xoid, xsz)
        elif jtype == J_FILE_EXTENT:
            log_off = struct.unpack_from("<Q", k, 8)[0]
            len_flags, phys_blk = struct.unpack_from("<QQ", val, 0)
            ext_len = len_flags & ((1 << 56) - 1)
            extents.setdefault(oid, []).append((log_off, phys_blk, ext_len))

        ok = cur.next()

    # Sealed volumes (systemos.dmg, appos.dmg) store file/resource extents in vol.fext_tree
    if vol.is_sealed and vol.fext_tree is not None:
        fcur = Cursor(vol.fext_tree)
        ok = fcur.first()
        while ok:
            k = fcur.key()
            val = fcur.value()
            foid, log_off = struct.unpack_from("<QQ", k, 0)
            len_flags, phys_blk = struct.unpack_from("<QQ", val, 0)
            ext_len = len_flags & ((1 << 56) - 1)
            extents.setdefault(foid, []).append((log_off, phys_blk, ext_len))
            ok = fcur.next()

    # Ensure every extent list is sorted by logical offset
    for lst in extents.values():
        if len(lst) > 1:
            lst.sort(key=lambda x: x[0])

    # Materialize any rare stream-backed com.apple.decmpfs xattrs (e.g., 1,753 small MobileAsset files)
    decmpfs_stream_bytes: dict[int, bytes] = {}
    if decmpfs_stream:
        with dmg_path.open("rb") as fh:
            for ino_oid, (xoid, xsz) in decmpfs_stream.items():
                exts = extents.get(xoid, [])
                src = ContainerExtentsSource(dmg_path, exts, xsz, bs=bs, fh_map={dmg_path: fh})
                decmpfs_stream_bytes[ino_oid] = src.read_all()

    root_info = inodes[2]
    root = VNode("", stat.S_IFDIR | (root_info[0] & 0o7777), uid=root_info[1], gid=root_info[2])
    stats = {"dirs": 1, "files": 0, "symlinks": 0, "passthrough_inline": 0, "passthrough_rsrc": 0, "raw": 0, "skipped": 0}

    def build_dir(parent_oid: int, vdir: VNode) -> None:
        seen_nfd: dict[str, str] = {}
        for name, cid, _dt in dentries.get(parent_oid, ()):
            nfd = unicodedata.normalize("NFD", name)
            if nfd in seen_nfd and seen_nfd[nfd] != name:
                raise RuntimeError(f"NFD collision in {vol_key}: {seen_nfd[nfd]!r} vs {name!r}")
            seen_nfd[nfd] = name

            info = inodes.get(cid)
            if info is None:
                stats["skipped"] += 1
                continue
            mode, uid, gid, priv_id, bsd_flags, uncomp, ds_size = info

            if stat.S_ISDIR(mode):
                child = VNode(name, stat.S_IFDIR | (mode & 0o7777), uid=uid, gid=gid)
                vdir.children[name] = child
                stats["dirs"] += 1
                build_dir(cid, child)
            elif stat.S_ISLNK(mode):
                tgt = symlinks.get(cid, b"")
                vdir.children[name] = VNode(name, stat.S_IFLNK | (mode & 0o7777), uid=uid, gid=gid, target=tgt)
                stats["symlinks"] += 1
            elif stat.S_ISREG(mode):
                stats["files"] += 1
                dec_bytes = decmpfs_inline.get(cid) or decmpfs_stream_bytes.get(cid)
                if (bsd_flags & 0x20) and dec_bytes is not None:
                    # Apple-compressed file: preserve decmpfs + ResourceFork verbatim!
                    _, _algo, dec_uncomp = struct.unpack_from("<IIQ", dec_bytes, 0)
                    logical_size = uncomp or dec_uncomp
                    if cid in rsrc_stream:
                        rf_oid, rf_sz = rsrc_stream[cid]
                        rf_exts = extents.get(rf_oid, [])
                        rf_src = ContainerExtentsSource(dmg_path, rf_exts, rf_sz, bs=bs, fh_map=fh_map)
                        vdir.children[name] = VNode(
                            name,
                            stat.S_IFREG | (mode & 0o7777),
                            uid=uid,
                            gid=gid,
                            size_override=logical_size,
                            passthrough_decmpfs=dec_bytes,
                            passthrough_rsrc=rf_src,
                        )
                        stats["passthrough_rsrc"] += 1
                    else:
                        vdir.children[name] = VNode(
                            name,
                            stat.S_IFREG | (mode & 0o7777),
                            uid=uid,
                            gid=gid,
                            size_override=logical_size,
                            passthrough_decmpfs=dec_bytes,
                        )
                        stats["passthrough_inline"] += 1
                else:
                    file_exts = extents.get(priv_id, [])
                    src = ContainerExtentsSource(dmg_path, file_exts, ds_size, bs=bs, fh_map=fh_map)
                    vdir.children[name] = VNode(
                        name, stat.S_IFREG | (mode & 0o7777), uid=uid, gid=gid, source=src
                    )
                    stats["raw"] += 1
            else:
                stats["skipped"] += 1

    build_dir(2, root)
    print(
        f"[apfs] fast-loaded {vol_key} ({vol.name}) in {time.monotonic() - t0:.1f}s: "
        f"{stats['files']} files (inline={stats['passthrough_inline']}, rsrc={stats['passthrough_rsrc']}, raw={stats['raw']}), "
        f"{stats['dirs']} dirs, {stats['symlinks']} symlinks",
        flush=True,
    )
    return root


# ---------------------------------------------------------------------------
# 4. APFS writer using the upstream mkapfs.py layout and verbatim decmpfs passthrough
# ---------------------------------------------------------------------------
def load_mkapfs_module(xnu_userland: Path):
    apfs_dir = str(xnu_userland / "tools" / "apfs")
    if apfs_dir not in sys.path:
        sys.path.insert(0, apfs_dir)
    import mkapfs  # type: ignore

    return mkapfs


def _compress_piece_worker(args: tuple[bytes, int]) -> bytes:
    chunk, level = args
    z = zlib.compress(chunk, level)
    return z if len(z) < len(chunk) else b"\xff" + chunk


def _build_zlib_rsrc_from_source(source: DataSource, bs: int, piece: int, xattr_max: int, level: int = 6):
    """Compress an uncompressed DataSource into either inline type-3, rsrc type-4 bytes, or raw."""
    size = source.size
    if size == 0:
        return ("empty", None)
    if size <= piece:
        data = source.read_all()
        z = zlib.compress(data, level)
        if 16 + len(z) <= xattr_max:
            return ("inline", z)
        enc = z if len(z) < len(data) else b"\xff" + data
        rsrc = _pack_rsrc_fork([enc])
        if ((len(rsrc) + bs - 1) // bs) < ((size + bs - 1) // bs):
            return ("rsrc_bytes", rsrc)
        return ("raw", None)

    pieces = []
    for chunk in source.iter_pieces(piece):
        z = zlib.compress(chunk, level)
        pieces.append(z if len(z) < len(chunk) else b"\xff" + chunk)
    rsrc = _pack_rsrc_fork(pieces)
    if ((len(rsrc) + bs - 1) // bs) < ((size + bs - 1) // bs):
        return ("rsrc_bytes", rsrc)
    return ("raw", None)


def _pack_rsrc_fork(pieces: list[bytes]) -> bytes:
    count = len(pieces)
    table_len = 4 + 8 * count
    data_payload = sum(len(p) for p in pieces)
    body_len = table_len + data_payload
    data_len = 4 + body_len
    data_off = 0x100
    rmap_off = data_off + data_len

    out = bytearray(rmap_off + 50)
    struct.pack_into(">IIII", out, 0, data_off, rmap_off, data_len, 50)
    struct.pack_into(">I", out, data_off, body_len)
    struct.pack_into("<I", out, data_off + 4, count)
    off = table_len
    tbl_pos = data_off + 8
    for p in pieces:
        struct.pack_into("<II", out, tbl_pos, off, len(p))
        tbl_pos += 8
        off += len(p)
    pos = data_off + 4 + table_len
    for p in pieces:
        end = pos + len(p)
        out[pos:end] = p
        pos = end
    struct.pack_into(">IIII", out, rmap_off, data_off, rmap_off, data_len, 50)
    struct.pack_into(">HH", out, rmap_off + 24, 28, 50)
    struct.pack_into(">H", out, rmap_off + 28, 0)
    out[rmap_off + 30 : rmap_off + 34] = b"cmpf"
    struct.pack_into(">HH", out, rmap_off + 34, 0, 10)
    struct.pack_into(">hHI", out, rmap_off + 38, 1, 0xFFFF, 0)
    return bytes(out)


def _compress_large_file_parallel(
    source: DataSource, bs: int, piece: int, level: int, pool: concurrent.futures.ThreadPoolExecutor
) -> bytes | None:
    """Compress a large raw file (>1 MiB) using multi-threaded zlib (zlib releases GIL)."""
    chunks = list(source.iter_pieces(piece))
    pieces = list(pool.map(_compress_piece_worker, ((c, level) for c in chunks)))
    rsrc = _pack_rsrc_fork(pieces)
    if ((len(rsrc) + bs - 1) // bs) < ((source.size + bs - 1) // bs):
        return rsrc
    return None


def write_apfs_from_vtree(
    mkapfs,
    out_path: Path,
    vol_name: str,
    root: VNode,
    compress: bool = True,
    plain_dirs: list[str] | None = None,
    compress_raw_min_bytes: int = 0,
    zlib_level: int = 6,
    timestamp_sec: int = 1683900000,
    slack: int = 256,
) -> None:
    """Write an APFS container using the upstream mkapfs.py layout with zero-recompression passthrough."""
    BS = mkapfs.BS
    PIECE = mkapfs.PIECE
    XATTR_MAX = mkapfs.XATTR_MAX_EMBEDDED
    plain = tuple(d.strip("/") + "/" for d in (plain_dirs or []))
    spool_path = out_path.with_suffix(out_path.suffix + ".spool")

    class FastVolume(mkapfs.Volume):
        def collect(self):
            self.items = []
            self.root.oid = mkapfs.ROOT_DIR_INO

            def walk(node: VNode, parent_oid: int, prefix: str):
                for name in sorted(node.children):
                    child = node.children[name]
                    child.oid = self.new_oid()
                    child.path = prefix + name
                    self.items.append((child, node.oid))
                    if child.is_dir():
                        walk(child, child.oid, child.path + "/")

            walk(self.root, mkapfs.ROOT_DIR_INO, "")
            self.data = {}
            self.decmpfs = {}
            self.inline = {}
            self.decmpfs_stream_xattr = {}  # Rare: decmpfs xattr > XATTR_MAX_EMBEDDED stored as stream

            files = [node for node, _ in self.items if node.is_reg()]
            n_pt_inline = 0
            n_pt_rsrc = 0
            n_pt_stream_dec = 0
            n_recomp_inline = 0
            n_recomp_rsrc = 0
            n_raw = 0
            recomp_in_bytes = 0
            recomp_out_bytes = 0

            raw_candidates = [
                n for n in files if n.passthrough_decmpfs is None and n.size > 0
            ]
            total_raw_to_compress = sum(
                n.size
                for n in raw_candidates
                if self.compress and not self.is_plain(n) and n.size >= compress_raw_min_bytes
            )
            print(
                f"[mkapfs:{self.name}] collecting {len(files)} files "
                f"(raw candidates to zlib: {total_raw_to_compress / (1024*1024):.1f} MiB, level={zlib_level})...",
                flush=True,
            )
            t0 = time.monotonic()
            last_log = t0
            workers = max(2, min(os.cpu_count() or 4, 16))
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                for node in files:
                    if node.passthrough_decmpfs is not None:
                        if node.passthrough_rsrc is not None:
                            sid = self.new_oid()
                            self.data[sid] = ("source", node.passthrough_rsrc, node.passthrough_rsrc.size)
                            self.decmpfs[node.oid] = (node.passthrough_decmpfs, sid)
                            n_pt_rsrc += 1
                        else:
                            if len(node.passthrough_decmpfs) <= XATTR_MAX:
                                self.inline[node.oid] = node.passthrough_decmpfs
                                n_pt_inline += 1
                            else:
                                sid = self.new_oid()
                                self.data[sid] = (
                                    "source",
                                    BytesSource(node.passthrough_decmpfs),
                                    len(node.passthrough_decmpfs),
                                )
                                self.decmpfs_stream_xattr[node.oid] = (sid, len(node.passthrough_decmpfs))
                                n_pt_stream_dec += 1
                        continue

                    if node.size == 0:
                        continue

                    if self.compress and not self.is_plain(node) and node.size >= compress_raw_min_bytes:
                        recomp_in_bytes += node.size
                        if node.size >= 1024 * 1024:
                            rsrc = _compress_large_file_parallel(node.source, BS, PIECE, zlib_level, pool)
                            if rsrc is not None:
                                sid = self.new_oid()
                                pos = self.spool.tell()
                                self.spool.write(rsrc)
                                self.data[sid] = ("spool", pos, len(rsrc))
                                self.decmpfs[node.oid] = (
                                    struct.pack(
                                        "<IIQ", mkapfs.DECMPFS_MAGIC, mkapfs.DECMPFS_ZLIB_RSRC, node.size
                                    ),
                                    sid,
                                )
                                n_recomp_rsrc += 1
                                recomp_out_bytes += len(rsrc)
                                now = time.monotonic()
                                if now - last_log >= 10:
                                    pct = (
                                        recomp_in_bytes * 100.0 / total_raw_to_compress
                                        if total_raw_to_compress
                                        else 100.0
                                    )
                                    print(
                                        f"[mkapfs:{self.name}] zlib progress: "
                                        f"{recomp_in_bytes/(1024*1024):.1f}/{total_raw_to_compress/(1024*1024):.1f} MiB "
                                        f"({pct:.1f}%) -> {recomp_out_bytes/(1024*1024):.1f} MiB",
                                        flush=True,
                                    )
                                    last_log = now
                                continue
                            recomp_out_bytes += node.size
                        else:
                            res = _build_zlib_rsrc_from_source(node.source, BS, PIECE, XATTR_MAX, level=zlib_level)
                            if res[0] == "inline":
                                self.inline[node.oid] = (
                                    struct.pack(
                                        "<IIQ", mkapfs.DECMPFS_MAGIC, mkapfs.DECMPFS_ZLIB_ATTR, node.size
                                    )
                                    + res[1]
                                )
                                n_recomp_inline += 1
                                recomp_out_bytes += len(res[1])
                                continue
                            if res[0] == "rsrc_bytes":
                                rsrc = res[1]
                                sid = self.new_oid()
                                pos = self.spool.tell()
                                self.spool.write(rsrc)
                                self.data[sid] = ("spool", pos, len(rsrc))
                                self.decmpfs[node.oid] = (
                                    struct.pack(
                                        "<IIQ", mkapfs.DECMPFS_MAGIC, mkapfs.DECMPFS_ZLIB_RSRC, node.size
                                    ),
                                    sid,
                                )
                                n_recomp_rsrc += 1
                                recomp_out_bytes += len(rsrc)
                                continue
                            recomp_out_bytes += node.size

                    self.data[node.oid] = ("source", node.source, node.size)
                    n_raw += 1

            print(
                f"[mkapfs:{self.name}] collect done in {time.monotonic() - t0:.1f}s: "
                f"passthrough(inline={n_pt_inline}, rsrc={n_pt_rsrc}, dec_stream={n_pt_stream_dec}), "
                f"zlib(inline={n_recomp_inline}, rsrc={n_recomp_rsrc}, "
                f"{recomp_in_bytes/(1024*1024):.1f}->{recomp_out_bytes/(1024*1024):.1f} MiB), raw={n_raw}",
                flush=True,
            )

        def fs_records(self):
            """Extend mkapfs.Volume.fs_records() to also emit stream-backed decmpfs xattrs."""
            if not self.decmpfs_stream_xattr:
                return super().fs_records()
            recs = super().fs_records()
            # Not expected for normal root/system images unless a >3804B embedded decmpfs occurs;
            # rebuild cleanly if present by overriding inode/xattr emission.
            raise RuntimeError(
                f"unexpected stream-backed decmpfs xattrs ({len(self.decmpfs_stream_xattr)})"
            )

    class FastContainer(mkapfs.Container):
        def write(self, path: str):
            """Generate APFS metadata as in upstream mkapfs.py, then stream extents."""
            bc = self.bc
            blocks = {}
            used = bytearray(mkapfs.div_up(bc, 8))

            def mark(start, n=1):
                b, end = start, start + n
                while b < end and b & 7:
                    used[b >> 3] |= 1 << (b & 7)
                    b += 1
                if end - b >= 8:
                    used[b >> 3 : (end >> 3)] = b"\xff" * ((end >> 3) - (b >> 3))
                    b = end & ~7
                while b < end:
                    used[b >> 3] |= 1 << (b & 7)
                    b += 1

            def put(bno, data):
                assert len(data) % BS == 0, (bno, len(data))
                blocks[bno] = data

            bpc = BS * 8
            used_chunks = mkapfs.div_up(self.used_end, bpc)
            chunk_bmap_base = self.ip_base
            cib_base = chunk_bmap_base + used_chunks
            cab_base = cib_base + self.cibs

            for v in self.vols:
                fs_blocks = v.fs_tree.build(v.fs_addrs, v.fs_oids)
                for b, d in fs_blocks.items():
                    put(b, d)
                omap_recs = [
                    (struct.pack("<QQ", o, mkapfs.XID), struct.pack("<IIQ", 0, BS, a))
                    for o, a in zip(v.fs_oids, v.fs_addrs)
                ]
                v.omap_tree.plan(omap_recs)
                for b, d in v.omap_tree.build(v.omap_addrs, v.omap_addrs).items():
                    put(b, d)
                omap = bytearray(BS)
                struct.pack_into(
                    "<IIIIQ",
                    omap,
                    32,
                    0,
                    0,
                    mkapfs.PHYSICAL | mkapfs.T_BTREE,
                    mkapfs.PHYSICAL | mkapfs.T_BTREE,
                    v.omap_addrs[0],
                )
                mkapfs.seal(omap, v.omap_bno, mkapfs.PHYSICAL | mkapfs.T_OMAP)
                put(v.omap_bno, bytes(omap))
                for b, d in v.er_tree.build(v.er_addrs, v.er_addrs).items():
                    put(b, d)
                snap = mkapfs.Tree(
                    mkapfs.T_SNAPMETA,
                    mkapfs.PHYSICAL,
                    tree_flags=mkapfs.BTREE_PHYSICAL | mkapfs.BTREE_KV_NONALIGNED,
                )
                snap.plan([])
                for b, d in snap.build([v.snap_bno], [v.snap_bno]).items():
                    put(b, d)
                alloc = 1 + len(v.omap_addrs) + len(v.fs_addrs) + len(v.er_addrs) + 1 + v.data_blocks
                sb = bytearray(BS)
                struct.pack_into("<4sI", sb, 32, b"APSB", v.index)
                struct.pack_into("<QQQ", sb, 40, 0x2, 0, 0x8)
                struct.pack_into("<Q", sb, 0x58, alloc)
                struct.pack_into("<HHIIIHH", sb, 0x60, 5, 0, 0, 6, 0, 1, 0)
                struct.pack_into(
                    "<III",
                    sb,
                    0x74,
                    mkapfs.VIRTUAL | mkapfs.T_BTREE,
                    mkapfs.PHYSICAL | mkapfs.T_BTREE,
                    mkapfs.PHYSICAL | mkapfs.T_BTREE,
                )
                struct.pack_into("<QQQQ", sb, 0x80, v.omap_bno, v.fs_oids[0], v.er_addrs[0], v.snap_bno)
                struct.pack_into("<Q", sb, 0xB0, v.next_oid)
                struct.pack_into(
                    "<QQQQQ", sb, 0xB8, v.counts["files"], v.counts["dirs"], v.counts["symlinks"], 0, 0
                )
                struct.pack_into("<QQ", sb, 0xE0, alloc, 0)
                sb[0xF0:0x100] = self.uuid("volume %d" % v.index)
                struct.pack_into("<QQ", sb, 0x100, v.when, 1)
                fmt = b"mkapfs.py (hackios)"
                sb[0x110 : 0x110 + len(fmt)] = fmt
                struct.pack_into("<QQ", sb, 0x130, v.when, mkapfs.XID)
                nm = v.name.encode()[:255]
                sb[0x2C0 : 0x2C0 + len(nm)] = nm
                struct.pack_into("<IH", sb, 0x3C0, 3, v.role)
                mkapfs.seal(sb, v.oid, mkapfs.VIRTUAL | mkapfs.T_FS)
                put(v.sb_bno, bytes(sb))
                for b in [v.sb_bno, v.omap_bno] + v.omap_addrs + v.fs_addrs + v.er_addrs + [v.snap_bno]:
                    mark(b)
                for start, n in v.extents.values():
                    mark(start, n)

            nx_omap = mkapfs.Tree(
                mkapfs.T_OMAP, mkapfs.PHYSICAL, fixed=(16, 16), tree_flags=mkapfs.BTREE_PHYSICAL
            )
            nx_omap.plan(
                [
                    (struct.pack("<QQ", v.oid, mkapfs.XID), struct.pack("<IIQ", 0, BS, v.sb_bno))
                    for v in self.vols
                ]
            )
            assert nx_omap.node_count() == 1
            for b, d in nx_omap.build([self.nx_omap_root], [self.nx_omap_root]).items():
                put(b, d)
            omap = bytearray(BS)
            struct.pack_into(
                "<IIIIQ",
                omap,
                32,
                1,
                0,
                mkapfs.PHYSICAL | mkapfs.T_BTREE,
                mkapfs.PHYSICAL | mkapfs.T_BTREE,
                self.nx_omap_root,
            )
            mkapfs.seal(omap, self.nx_omap_bno, mkapfs.PHYSICAL | mkapfs.T_OMAP)
            put(self.nx_omap_bno, bytes(omap))

            mark(0)
            mark(self.desc_base, self.desc_blocks)
            mark(self.data_base, self.data_blocks)
            mark(self.nx_omap_bno, 2)
            mark(self.ip_bm_base, self.ip_bmap_blocks)
            mark(self.ip_base, self.ip_blocks)

            free_total = 0
            chunk = 0
            for c in range(self.cibs):
                cib = bytearray(BS)
                n = min(self.chunks_per_cib, self.chunks - chunk)
                struct.pack_into("<II", cib, 32, c, n)
                for i in range(n):
                    start = chunk * bpc
                    count = min(bpc, bc - start)
                    bm = bytes(used[start // 8 : (start + count + 7) // 8])
                    in_use = sum(bin(x).count("1") for x in bm)
                    bmap_addr = 0
                    if chunk < used_chunks:
                        bmap_addr = chunk_bmap_base + chunk
                        put(bmap_addr, bm + b"\x00" * (BS - len(bm)))
                    struct.pack_into(
                        "<QQIIQ", cib, 40 + 32 * i, mkapfs.XID, start, count, count - in_use, bmap_addr
                    )
                    free_total += count - in_use
                    chunk += 1
                mkapfs.seal(cib, cib_base + c, mkapfs.PHYSICAL | mkapfs.T_CIB)
                put(cib_base + c, bytes(cib))
            for c in range(self.cabs):
                cab = bytearray(BS)
                n = min(self.cibs_per_cab, self.cibs - c * self.cibs_per_cab)
                struct.pack_into("<II", cab, 32, c, n)
                for i in range(n):
                    struct.pack_into("<Q", cab, 40 + 8 * i, cib_base + c * self.cibs_per_cab + i)
                mkapfs.seal(cab, cab_base + c, mkapfs.PHYSICAL | mkapfs.T_CAB)
                put(cab_base + c, bytes(cab))
            ip_bm = bytearray(self.ip_bm_size * BS)
            for b in (
                list(range(chunk_bmap_base, chunk_bmap_base + used_chunks))
                + list(range(cib_base, cib_base + self.cibs))
                + list(range(cab_base, cab_base + self.cabs))
            ):
                r = b - self.ip_base
                ip_bm[r >> 3] |= 1 << (r & 7)
            put(self.ip_bm_base, bytes(ip_bm))
            for i in range(self.ip_bm_size, self.ip_bmap_blocks):
                put(self.ip_bm_base + i, bytes(BS))

            sm = bytearray(self.sm_size)
            struct.pack_into("<IIII", sm, 32, BS, bpc, self.chunks_per_cib, self.cibs_per_cab)
            struct.pack_into(
                "<QQIIQIIQ", sm, 48, bc, self.chunks, self.cibs, self.cabs, free_total, self.cib_addr_off, 0, 0
            )
            struct.pack_into(
                "<IIQIIQQQQ",
                sm,
                144,
                0,
                mkapfs.IP_BM_TX_MULTIPLIER,
                self.ip_blocks,
                self.ip_bm_size,
                self.ip_bmap_blocks,
                self.ip_bm_base,
                self.ip_base,
                0,
                0,
            )
            struct.pack_into(
                "<QQQHHIQ", sm, 200, 0, self.ipfq_oid, 0, mkapfs.ip_fq_node_limit(self.chunks), 0, 0, 0
            )
            struct.pack_into(
                "<QQQHHIQ", sm, 240, 0, self.mainfq_oid, 0, mkapfs.main_fq_node_limit(bc), 0, 0, 0
            )
            struct.pack_into(
                "<HHIII",
                sm,
                320,
                self.ip_bm_size,
                self.ip_bmap_blocks - 1,
                mkapfs.SM_BITMAP_XID_OFF,
                self.bm_addr_off,
                self.bm_free_next_off,
            )
            for i in range(self.ip_bm_size):
                struct.pack_into("<Q", sm, mkapfs.SM_BITMAP_XID_OFF + 8 * i, mkapfs.XID)
                struct.pack_into("<H", sm, self.bm_addr_off + 2 * i, i)
            for i in range(self.ip_bmap_blocks):
                nxt = mkapfs.IP_BM_INDEX_INVALID if (i < self.ip_bm_size or i == self.ip_bmap_blocks - 1) else i + 1
                struct.pack_into("<H", sm, self.bm_free_next_off + 2 * i, nxt)
            if self.cabs:
                for i in range(self.cabs):
                    struct.pack_into("<Q", sm, self.cib_addr_off + 8 * i, cab_base + i)
            else:
                for i in range(self.cibs):
                    struct.pack_into("<Q", sm, self.cib_addr_off + 8 * i, cib_base + i)
            mkapfs.seal(sm, self.sm_oid, mkapfs.EPHEMERAL | mkapfs.T_SPACEMAN)
            put(self.sm_bno, bytes(sm))

            reaper = bytearray(BS)
            struct.pack_into("<Q", reaper, 32, 1)
            struct.pack_into("<I", reaper, 64, 1)
            struct.pack_into("<I", reaper, 108, BS - 112)
            mkapfs.seal(reaper, self.reaper_oid, mkapfs.EPHEMERAL | mkapfs.T_REAPER)
            put(self.reaper_bno, bytes(reaper))
            for bno, oid in ((self.ipfq_bno, self.ipfq_oid), (self.mainfq_bno, self.mainfq_oid)):
                fq = bytearray(BS)
                toc = ((BS - 56) // (16 + 8 + 4)) * 4
                struct.pack_into(
                    "<HHI", fq, 32, mkapfs.BTNODE_ROOT | mkapfs.BTNODE_LEAF | mkapfs.BTNODE_FIXED, 0, 0
                )
                struct.pack_into(
                    "<HHHHHHHH",
                    fq,
                    40,
                    0,
                    toc,
                    0,
                    BS - 56 - toc - 40,
                    mkapfs.BTOFF_INVALID,
                    0,
                    mkapfs.BTOFF_INVALID,
                    0,
                )
                struct.pack_into(
                    "<IIIIIIQQ",
                    fq,
                    BS - 40,
                    mkapfs.BTREE_EPHEMERAL | mkapfs.BTREE_ALLOW_GHOSTS,
                    BS,
                    16,
                    8,
                    16,
                    8,
                    0,
                    1,
                )
                mkapfs.seal(fq, oid, mkapfs.EPHEMERAL | mkapfs.T_BTREE, mkapfs.T_FREE_QUEUE)
                put(bno, bytes(fq))

            nx = bytearray(BS)
            struct.pack_into("<4sIQQQQ", nx, 32, b"NXSB", BS, bc, 0, 0, 0x2)
            nx[72:88] = self.uuid("container")
            struct.pack_into("<QQ", nx, 88, self.next_oid, mkapfs.XID + 1)
            struct.pack_into(
                "<IIQQIIIIII",
                nx,
                104,
                self.desc_blocks,
                self.data_blocks,
                self.desc_base,
                self.data_base,
                2,
                self.eph_blocks,
                0,
                2,
                0,
                self.eph_blocks,
            )
            struct.pack_into(
                "<QQQII",
                nx,
                152,
                self.sm_oid,
                self.nx_omap_bno,
                self.reaper_oid,
                0,
                min(100, mkapfs.div_up(bc * BS, 512 * 1024 * 1024)),
            )
            for i, v in enumerate(self.vols):
                struct.pack_into("<Q", nx, 184 + 8 * i, v.oid)
            min_blocks = mkapfs.main_fq_node_limit(bc) if bc * BS < 128 * 1024 * 1024 else 8
            struct.pack_into("<Q", nx, 1312, (min_blocks << 32) | (4 << 16) | 1)
            mkapfs.seal(nx, mkapfs.OID_NX, mkapfs.EPHEMERAL | mkapfs.T_NX)
            put(0, bytes(nx))
            cpm = bytearray(BS)
            maps = [
                (mkapfs.EPHEMERAL | mkapfs.T_REAPER, 0, BS, self.reaper_oid, self.reaper_bno),
                (mkapfs.EPHEMERAL | mkapfs.T_SPACEMAN, 0, self.sm_size, self.sm_oid, self.sm_bno),
                (mkapfs.EPHEMERAL | mkapfs.T_BTREE, mkapfs.T_FREE_QUEUE, BS, self.ipfq_oid, self.ipfq_bno),
                (mkapfs.EPHEMERAL | mkapfs.T_BTREE, mkapfs.T_FREE_QUEUE, BS, self.mainfq_oid, self.mainfq_bno),
            ]
            struct.pack_into("<II", cpm, 32, 1, len(maps))
            for i, (t, st, size, oid, paddr) in enumerate(maps):
                struct.pack_into("<IIIIQQQ", cpm, 40 + 40 * i, t, st, size, 0, 0, oid, paddr)
            mkapfs.seal(cpm, self.desc_base, mkapfs.PHYSICAL | mkapfs.T_CPMAP)
            put(self.desc_base, bytes(cpm))
            put(self.desc_base + 1, bytes(nx))

            print(
                f"[mkapfs:{vol_name}] writing {bc} blocks ({bc * BS / (1024*1024):.1f} MiB) -> {path}",
                flush=True,
            )
            t0 = time.monotonic()
            last_log = t0
            written_bytes = 0
            total_data_bytes = sum(v.data[sid][2] for v in self.vols for sid in v.extents)
            with open(path, "wb") as f:
                f.truncate(bc * BS)
                for bno in sorted(blocks):
                    f.seek(bno * BS)
                    f.write(blocks[bno])
                for v in self.vols:
                    for sid, (start, _n) in sorted(v.extents.items(), key=lambda e: e[1][0]):
                        kind, payload, size = v.data[sid]
                        f.seek(start * BS)
                        if kind == "source":
                            got = 0
                            for chunk in payload.iter_chunks(2 << 20):
                                f.write(chunk)
                                got += len(chunk)
                            if got != size:
                                raise RuntimeError(f"source stream length mismatch: {got} != {size}")
                        elif kind == "spool":
                            v.spool.seek(payload)
                            left = size
                            while left > 0:
                                buf = v.spool.read(min(left, 2 << 20))
                                if not buf:
                                    raise RuntimeError("spool EOF")
                                f.write(buf)
                                left -= len(buf)
                        else:
                            raise RuntimeError(f"unknown stream kind: {kind}")
                        written_bytes += size
                        now = time.monotonic()
                        if now - last_log >= 10:
                            pct = written_bytes * 100.0 / max(1, total_data_bytes)
                            rate = written_bytes / max(0.001, now - t0) / (1024 * 1024)
                            print(
                                f"[mkapfs:{vol_name}] write progress: "
                                f"{written_bytes/(1024*1024):.1f}/{total_data_bytes/(1024*1024):.1f} MiB "
                                f"({pct:.1f}%, {rate:.1f} MiB/s)",
                                flush=True,
                            )
                            last_log = now
            print(f"[mkapfs:{vol_name}] write done in {time.monotonic() - t0:.1f}s", flush=True)
            return free_total

    spool = spool_path.open("w+b") if compress else None
    try:
        v = FastVolume(0, vol_name, root, compress, timestamp_sec * 1_000_000_000, spool, plain)
        c = FastContainer([v], slack, out_path.name, None)
        c.layout()
        free = c.write(str(out_path))
        print(
            f"[mkapfs] {out_path.name}: {v.counts['files']} files, {v.counts['dirs']} dirs, "
            f"{v.counts['symlinks']} symlinks, {c.block_count} blocks "
            f"({c.block_count * BS / (1024*1024):.1f} MiB, {free} free blocks)",
            flush=True,
        )
    finally:
        if spool is not None:
            spool.close()
        if spool_path.exists():
            spool_path.unlink()


# ---------------------------------------------------------------------------
# 5. Synthesize system26.apfs virtual tree (upstream userland/build.sh:556-635)
# ---------------------------------------------------------------------------
def add_dodge_dsp(root: VNode, directory: Path) -> None:
    """Private .402 ADSP metadata and loadable segments, in place on md0."""
    files = {}
    for base, capacity in (("adsp", 0x5080000), ("adsp_dtb", 0x80000)):
        name = f"{base}.mdt"
        header = files[name] = (directory / name).read_bytes()
        if (not 52 <= len(header) <= 65536 or header[:6] != b"\x7fELF\x01\x01" or
                struct.unpack_from("<I", header, 28)[0] != 52):
            raise ValueError(f"unexpected SM8750 ADSP image: {name}")
        size, count = struct.unpack_from("<HH", header, 42)
        if size != 32 or not 3 <= count <= 64 or len(header) < 52 + count * size:
            raise ValueError(f"invalid MDT layout: {name}")
        segments = [struct.unpack_from("<8I", header, 52 + size * i) for i in range(count)]
        loads = [(i, seg) for i, seg in enumerate(segments)
                 if seg[0] == 1 and seg[5] and ((seg[6] >> 24) & 7) != 2]
        if not loads or max(s[3] + s[5] for _, s in loads) - min(s[3] for _, s in loads) > capacity:
            raise ValueError(f"ADSP image exceeds its .402 reserved region: {name}")
        for i, seg in loads:
            if not seg[4]:
                continue
            file = f"{base}.b{i:02d}"
            data = files[file] = (directory / file).read_bytes()
            if len(data) != seg[4] or len(data) > seg[5]:
                raise ValueError(f"incorrect ADSP segment length: {file}")
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    if digest.hexdigest() != "0ebf79aaf95335aaefa028611c71d2ff383fd8535272afbabd8aaf98e765e445":
        raise ValueError("expected the CPH2653 .402 modem image's ADSP firmware")
    for name, data in files.items():
        v_put_bytes(root, "fw/" + name, data, mode=0o600)
    print(f"[system] verified {len(files)} .402 ADSP files", flush=True)


def build_system_vtree(
    ipsw_dir: Path,
    volumes: dict[str, object],
    stage0_path: Path,
    fh_map: dict[Path, object],
    trim_update_fw: bool = True,
) -> VNode:
    sysroot = load_apfs_tree_fast("os", ipsw_dir / "os.dmg", volumes["os"], preserve_owners=True, fh_map=fh_map)

    for rel in (
        "System/Library/LaunchDaemons",
        "System/Library/NanoLaunchDaemons",
        "System/Library/LaunchAngels",
        "System/Library/xpc/launchd.plist",
    ):
        v_remove(sysroot, rel)

    v_mkdir_p(sysroot, "System/Library/LaunchDaemons")
    v_mkdir_p(sysroot, HELPER_VOLUME)
    v_mkdir_p(sysroot, "sbin")
    v_mkdir_p(sysroot, "System/Volumes/iOS")

    staged = v_lookup(sysroot, "private/var/staged_system_apps")
    if staged is not None and staged.is_dir():
        apps_dir = v_mkdir_p(sysroot, "Applications")
        for name, child in list(staged.children.items()):
            if name.startswith("."):
                continue
            apps_dir.children[name] = child
        v_remove(sysroot, "private/var")
    v_mkdir_p(sysroot, "private/var", mode=0o755, uid=0, gid=0)

    # Optional: trim unused Apple hardware update blobs (~600 MiB of iPhone baseband/ramdisk/firmware)
    # that are never executed on OnePlus 13, saving RAM window & USB transfer time.
    if trim_update_fw:
        removed_u = v_remove(sysroot, "usr/standalone/update")
        if removed_u is not None:
            v_mkdir_p(sysroot, "usr/standalone/update", mode=0o755, uid=0, gid=0)
            print("[system] trimmed unused Apple /usr/standalone/update firmware blobs", flush=True)

    orig_launchd = v_remove(sysroot, "sbin/launchd")
    if orig_launchd is None:
        raise RuntimeError("os.dmg is missing /sbin/launchd")
    v_put(sysroot, "sbin/launchd.ios", orig_launchd)
    v_put_host_file(sysroot, "sbin/launchd", stage0_path, mode=0o755, uid=0, gid=0)

    v_mkdir_p(sysroot, "System/Library/Audio/Plug-Ins/HAL")
    v_put_symlink(
        sysroot,
        f"System/Library/Audio/Plug-Ins/HAL/{AUDIO_DRIVER}",
        f"{HELPER_LIB_DIR}/{AUDIO_DRIVER}",
    )
    v_mkdir_p(sysroot, "System/Library/Extensions")
    v_put_symlink(
        sysroot,
        f"System/Library/Extensions/{METAL_BUNDLE}",
        f"{HELPER_LIB_DIR}/{METAL_BUNDLE}",
    )

    v_mkdir_p(sysroot, "System/Cryptexes")
    v_remove(sysroot, "System/Cryptexes/OS")
    v_remove(sysroot, "System/Cryptexes/App")
    os_cryptex = load_apfs_tree_fast(
        "systemos", ipsw_dir / "systemos.dmg", volumes["systemos"], preserve_owners=False, fh_map=fh_map
    )
    # Drop dyld_shared_cache_arm64e.symbols (1008 MiB), matching upstream userland/build.sh:625
    dyld_dir = v_lookup(os_cryptex, "System/Library/Caches/com.apple.dyld")
    if dyld_dir is not None:
        for nm in list(dyld_dir.children):
            if nm.endswith(".symbols"):
                del dyld_dir.children[nm]
                print(f"[system] omitted debug symbols: {nm}", flush=True)

    app_cryptex = load_apfs_tree_fast(
        "appos", ipsw_dir / "appos.dmg", volumes["appos"], preserve_owners=False, fh_map=fh_map
    )
    v_put(sysroot, "System/Cryptexes/OS", os_cryptex)
    v_put(sysroot, "System/Cryptexes/App", app_cryptex)

    bad_exts = (".i64", ".idb", ".id0", ".id1", ".id2", ".nam", ".til")

    def strip_noise(node: VNode):
        for name in list(node.children):
            c = node.children[name]
            if c.is_reg() and name.endswith(bad_exts):
                del node.children[name]
            elif c.is_dir():
                strip_noise(c)

    strip_noise(sysroot)
    return sysroot


# ---------------------------------------------------------------------------
# 6. Synthesize the helper volume (root26.apfs)
# ---------------------------------------------------------------------------
METAL_DISPLAY_JOBS = ("com.apple.backboardd", "com.apple.iconservices.iconservicesagent")
DISPLAY_COMPAT_LIB = "libdodge-display.dylib"
# Each app draws its own status bar. Only backboardd owns ProgressUI, and
# only SpringBoard needs the dynamic icon artwork adapters.
DISPLAY_PROCESSES = (
    "SpringBoard backboardd Preferences WebSheet MobileSafari MobileSMS MobilePhone MobileMail "
    "MobileCal MobileTimer MobileNotes Photos Camera Weather FaceTime Reminders AppStore "
    "AppleTV Passbook Music Files Maps Calculator Shortcuts Health Home Compass Stocks"
)

DEFAULT_IOS_JOBS = [
    "com.apple.notifyd",
    "com.apple.cfprefsd.xpc.daemon",
    "com.apple.cfprefsd.xpc.daemon.system",
    "com.apple.logd",
    "com.apple.syslogd",
    "com.apple.distnoted.xpc.daemon",
    "com.apple.diagnosticd",
    "com.apple.fseventsd",
    "com.apple.containermanagerd",
    "com.apple.containermanagerd.system",
    "com.apple.runningboardd",
    "com.apple.backboardd",
    "com.apple.mobile.usermanagerd",
    "com.apple.mobilegestalt.xpc",
    "com.apple.lsd",
    "com.apple.powerd",
    "com.apple.analyticsd",
    "com.apple.logd_helper",
    "com.apple.iconservices.iconservicesagent",
    "com.apple.pluginkit.pkd",
    "com.apple.SpringBoard",
    "com.apple.systemstatusd",
    "com.apple.fontservicesd",
]

MKJOBS_DENY = (
    "watchdog", "wifi", "WiFi", "bluetooth", "BTServer", "softwareupdate",
    "datamigrator", "backupd", "thermalmonitord", "keybagd", "nfcd", "biometrickitd", "pearld",
    "obliterat", "storage_mounter", "com.apple.fud", "sepd", "seputil", "ReportCrash",
    "lockdown", "audio", "jetsamproperties", "purplebuddy", "restore", "usb", "accessoryd",
    "mobileassetd", "bird", "homed", "routined", "duetexpertd", "com.apple.dmd",
    "syncdefaultsd", "photoanalysisd", "avconferenced", "nearbyd", "fairplayd.H2",
)

STARTUP_TRIGGERS = (
    "RunAtLoad", "KeepAlive", "StartInterval", "StartCalendarInterval",
    "WatchPaths", "QueueDirectories", "StartOnMount", "LaunchEvents",
)

ISP_FEATURES = (
    "SmartStyleRenderingSupported", "SemanticRenderingSupported",
    "softISPSupported", "ConfigureForSoftISPSupport",
    "SWFRSupported", "DigitalFlashSupported", "DigitalFlashRawNightModeSupported",
    "ConfigureForDigitalFlashSupport",
    "DeepFusionSupported", "DeferredPhotoProcessingSupported",
    "LearnedFusionSupported", "LearnedNRSupported", "LearnedHRNRSupported",
    "StillImageGGMSupported", "SISSupported", "SushiRawSupported",
    "VideoSTFSupported", "VideoSTFMetadataEnabled", "VideoSTFMetadataSupported",
    "ConfigureForDepthDataDelivery", "ZeroShutterLagWithDepthSupported",
    "PortraitAutoSuggestSupported", "PortraitAutoSuggestEnabled",
    "BackgroundBlurSupported", "BackgroundReplacementSupported", "ReactionEffectsSupported",
    "StudioLightingSupported",
    "StudioAndContourPreviewRenderingSupported", "StagePreviewRenderingSupported",
    "ZeroShutterLagSupported", "IrisSupported", "IrisVideoStabilizationSupported",
    "smartCameraSupported", "LensSmudgeDetectionSupported",
    "geometricDistortionCorrection", "geometricDistortionCorrectionForSmartCropEnabled",
    "IntelligentDistortionCorrectionSupported",
)
OMITTED_CAMERA_KEYS = (
    "stillImageDepthDataType", "SupportedDepthDataFormats",
    "DepthDataFormats", "DepthCompanionFormat", "DepthDataDeliveryConfigurations",
    "MonocularStreamingDepth", "PortraitAutoSuggest",
    "PortraitSceneMonitoringParameters", "PortraitSceneMonitoringParametersByZoomFactor",
    "PersonSemantics", "SWFRVersion",
    "ColorConstancyVersion", "ColourConstancyParameters",
    "SmartStyleRenderingVersion", "SemanticRenderingVersion",
    "SemanticDevelopmentVersion", "SubjectRelightingPreviewVersion",
    "SupportedSemanticSegmentationMatteURNs",
)


def _without_isp_features(val):
    if isinstance(val, dict):
        return {
            k: (False if k in ISP_FEATURES else _without_isp_features(v))
            for k, v in val.items()
            if k not in OMITTED_CAMERA_KEYS
        }
    if isinstance(val, list):
        return [_without_isp_features(v) for v in val]
    return val


_OMIT = object()


def _load_feature_flags_from_apfs(os_vol) -> dict[str, bool]:
    flags: dict[str, bool] = {}
    try:
        dom_dir = os_vol.get("/System/Library/FeatureFlags/Domain")
    except Exception:
        return flags
    for dentry in dom_dir.iterdir():
        if not dentry.name.endswith(".plist"):
            continue
        domain = dentry.name[:-6]
        data = plistlib.loads(dentry.inode.open().read())
        if not isinstance(data, dict):
            continue
        for feat, entry in data.items():
            enabled = False
            if isinstance(entry, dict):
                if "Enabled" in entry:
                    enabled = bool(entry["Enabled"])
                elif entry.get("DevelopmentPhase") == "FeatureComplete":
                    enabled = True
            elif isinstance(entry, bool):
                enabled = entry
            flags[f"{domain}/{feat}"] = enabled
    return flags


def _resolve_feature_flags(node, flags: dict[str, bool]):
    if isinstance(node, dict):
        if "#IfFeatureFlagEnabled" in node or "#IfFeatureFlagDisabled" in node:
            cond = (
                flags.get(node["#IfFeatureFlagEnabled"], False)
                if "#IfFeatureFlagEnabled" in node
                else not flags.get(node["#IfFeatureFlagDisabled"], False)
            )
            branch = "#Then" if cond else "#Else"
            if branch not in node:
                return _OMIT
            return _resolve_feature_flags(node[branch], flags)
        out = {}
        for k, v in node.items():
            rv = _resolve_feature_flags(v, flags)
            if rv is not _OMIT:
                out[k] = rv
        return out
    if isinstance(node, list):
        out = []
        for item in node:
            rv = _resolve_feature_flags(item, flags)
            if rv is not _OMIT:
                out.append(rv)
        return out
    return node


def _normalize_job(job: dict, flags: dict[str, bool]) -> dict:
    job = _resolve_feature_flags(job, flags)
    ms = job.get("MachServices")
    if isinstance(ms, dict):
        job["MachServices"] = {k: v for k, v in ms.items() if v is not False}
    return job


def _generate_var_skel(os_vol, userland_dir: Path, timezone: str = "Asia/Shanghai") -> bytes:
    directories: dict[str, tuple[int, int, int]] = {}
    links: list[tuple[str, str]] = []
    pvar = os_vol.get("/private/var")

    def walk(apfs_dir, prefix: str):
        for dentry in sorted(apfs_dir.iterdir(), key=lambda d: d.name):
            rel = f"{prefix}/{dentry.name}" if prefix else dentry.name
            full = f"private/var/{rel}"
            if full.startswith(("private/var/staged_system_apps", "private/var/MobileAsset/")):
                continue
            ino = dentry.inode
            if stat.S_ISDIR(ino.mode):
                directories["/" + full] = (ino.mode & 0o7777, ino.uid, ino.gid)
                walk(ino, rel)
            elif stat.S_ISLNK(ino.mode):
                tgt = ino.readlink()
                if isinstance(tgt, bytes):
                    tgt = tgt.decode("utf-8", "surrogateescape")
                links.append((tgt, "/" + full))

    walk(pvar, "")

    extra_dirs = [
        ("/private/var/db/uuidtext", 0o755, 272, 272),
        ("/private/var/db/diagnostics/timesync", 0o755, 272, 272),
        ("/private/var/db/dhcpclient", 0o700, 0, 0),
        ("/private/var/preferences/SystemConfiguration", 0o755, 0, 0),
        *[("/private/var/containers" + s, 0o755, 0, 0) for s in ("", "/Data", "/Shared", "/Bundle")],
        *[("/private/var/mobile/Containers" + s, 0o755, 501, 501) for s in ("", "/Data", "/Shared")],
        *[
            (f"/private/var/{u}/Library/{n}", m, uid, uid)
            for u, m, uid in (("mobile", 0o755, 501), ("root", 0o700, 0))
            for n in ("Caches", "Preferences", "Logs")
        ],
    ]
    for path, mode, uid, gid in extra_dirs:
        directories.setdefault(path, (mode, uid, gid))

    lines: list[str] = []
    for path, (mode, uid, gid) in sorted(directories.items()):
        lines.append(f"d\t{mode:o}\t{uid}\t{gid}\t{path}")
    for target, path in links:
        if path == "/private/var/db/timezone/localtime":
            target = f"/var/db/timezone/zoneinfo/{timezone}"
        lines.append(f"l\t{target}\t{path}")
    lines.append("l\t/usr/share/zoneinfo.default\t/private/var/db/timezone/zoneinfo")

    var_seed = userland_dir / "var"
    for p in sorted(var_seed.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(var_seed).as_posix()
        owner = 501 if rel.startswith("mobile/") else 0
        lines.append(f"f\t644\t{owner}\t{owner}\t/private/var/{rel}\t/var/{rel}")

    lines.append("d\t700\t501\t501\t/private/var/mobile/tmp")

    for raw in (userland_dir / "var.skel.extra").read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#") or "AppleBasebandManager" in s:
            continue
        lines.append(s)

    lines.extend([
        "d\t700\t0\t0\t/private/var/keybags",
        "f\t600\t0\t0\t/private/var/keybags/persona.kb\t/var/keybags/persona.kb",
        "f\t644\t501\t501\t/private/var/mobile/Library/Preferences/com.apple.coreanimation.plist\t/var/mobile/Library/Preferences/com.apple.coreanimation.plist",
        "d\t755\t0\t0\t/private/var/db/fontconfig",
    ])

    payload = ("\n".join(lines) + "\n").encode("utf-8")
    if len(payload) > 16383:
        raise RuntimeError(f"var.skel exceeds init 16383-byte buffer ({len(payload)} bytes)")
    print(f"[helper] var.skel generated: {len(lines)} lines, {len(payload)} bytes", flush=True)
    return payload


def _stage_display_audio(root: VNode, directory: Path) -> None:
    """Install the paired 23G90 plug-ins at the paths used by the existing system image."""
    bundle = directory / AUDIO_DRIVER
    info = plistlib.loads((bundle / "Info.plist").read_bytes())
    factory = "7C3E5B0A-52D4-4F6B-9E0D-6B1A2D7F0C51"
    if (info.get("CFBundleExecutable") != "AnnibaleAudio" or info.get("CFBundlePackageType") != "BNDL" or
            info.get("CFPlugInFactories", {}).get(factory) != "AnnibaleAudio_Create" or
            info.get("CFPlugInTypes", {}).get("443ABAB8-E7B3-491A-B985-BEB9187030DB") != [factory]):
        raise ValueError("unexpected audio HAL factory or executable")
    for name, kind, markers in (
        (DISPLAY_COMPAT_LIB, 6, (b"system single hole 76x160", b"app single hole 76x160", b"aperture suppressed after workspace")),
        (f"{AUDIO_DRIVER}/AnnibaleAudio", 8, (b"AnnibaleAudio_Create", b"/dev/annibale-audio")),
    ):
        data = (directory / name).read_bytes()
        if (data[:16] != struct.pack("<4I", 0xfeedfacf, 0x0100000c, 0x80000002, kind) or
                not all(marker in data for marker in markers)):
            raise ValueError(f"expected the OnePlus 13 arm64e display/audio build: {name}")
        v_put_bytes(root, f"lib/{name}", data, mode=0o755)
    for name in ("Info.plist", "_CodeSignature/CodeResources"):
        v_put_host_file(root, f"lib/{AUDIO_DRIVER}/{name}", bundle / name, mode=0o644)


RADIO_JOBS = {
    "com.apple.wifid": "/usr/sbin/wifid",
    "com.apple.bluetoothd": "/usr/sbin/bluetoothd",
    "com.apple.bluetoothaudiod": "/usr/sbin/bluetoothaudiod",
    "com.apple.bluetoothuserd": "/usr/libexec/bluetoothuserd",
    "com.apple.bluetoothuiservice": "/System/Library/CoreServices/BluetoothUIService.app/BluetoothUIService",
    "com.apple.BlueTool": "/usr/sbin/BlueTool",
}


def stage_radio(root: VNode, directory: Path, userland: Path) -> None:
    """Only the GLO .402 Peach v2 + Ganges set. Board and regulatory data come from ODM."""
    wanted = {"amss20.bin", "tmel_peach_20.elf", "bdwlan.elf", "regdb.bin", "phy_ucode20.elf",
              "aux_ucode20.elf", "gngbtfw20.mbn", "gngbtfw20.ver", "gngbtnv20.bin"}
    wanted.update(f"gngbtnv20.b{n:02x}" for n in (0x11, *range(0x24, 0x28), *range(0x29, 0x34),
                                                 *range(0x3a, 0x41), 0x42, 0x43))
    check = hashlib.sha256()
    for name in sorted(wanted):
        data = (directory / name).read_bytes()
        check.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        v_put_bytes(root, f"fw/{name}", data, mode=0o600)
    if check.hexdigest() != "5b15bd95c656c27a69a5b13f18b6f428f35be738c18252bdb2c57b38427b1641":
        raise ValueError("wrong Peach/Ganges firmware or board data for OxygenOS .402")
    # Older radio kits predate the final CNSS configuration request.
    config = directory / "qdss_trace_config_v2.cfg"
    if config.is_file():
        data = config.read_bytes()
        if hashlib.sha256(data).hexdigest() != "17a855ff76656f3f8ea2571e2523a52a20d0ce036f42bd5728dcae49425ad889":
            raise ValueError("wrong Peach v2 configuration for OxygenOS .402")
        v_put_bytes(root, f"fw/{config.name}", data, mode=0o600)
        wanted.add(config.name)
    blue = (userland / "dodge-blue").read_bytes()
    if b"OnePlus 13 Ganges 2.0" not in blue or b"kern.annibale.bt_ready" not in blue:
        raise ValueError("the radio needs the OnePlus 13 BlueTool adapter")
    v_put_bytes(root, "bin/dodge-blue", blue, mode=0o755)
    print(f"[helper] verified {len(wanted)} private Peach v2/Ganges files", flush=True)


def pipeline_count(data: bytes) -> int:
    """Validate native ANNHARV1 record boundaries and checksums before seeding a RAM boot."""
    if not 80 <= len(data) <= 16 << 20 or not data.startswith(b"ANNHARV1"):
        raise ValueError("invalid Metal pipeline cache")
    shape, reserved = struct.unpack_from("<II", data, 8)
    if not 0 < shape <= 65536 or reserved:
        raise ValueError("invalid Metal pipeline shape")
    pos, count = 16, 0
    while pos < len(data):
        if len(data) - pos < 64 or count >= 512:
            raise ValueError("truncated or oversized Metal pipeline list")
        magic, n = struct.unpack_from("<II", data, pos)
        lengths = struct.unpack_from("<4I", data, pos + 40)
        if magic != 0x48455243 or not shape + 64 + sum(lengths) <= n <= len(data) - pos:
            raise ValueError("bad Metal pipeline record")
        h = 2166136261
        for byte in memoryview(data)[pos:pos + n - 4]:
            h = ((h ^ byte) * 16777619) & 0xffffffff
        if h != struct.unpack_from("<I", data, pos + n - 4)[0]:
            raise ValueError("Metal pipeline checksum mismatch")
        pos += n
        count += 1
    return count


UI_PIPELINE_CLIENTS = ("backboardd", "SpringBoard", "WidgetRenderer_Default", "MercuryPosterExtension")


def pipeline_seeds(data: bytes) -> dict[str, tuple[bytes, int]]:
    """Read a single native cache or the fixed-order PJZ110 UI outbox."""
    if not data.startswith(b"DODGEUI1"):
        return {UI_PIPELINE_CLIENTS[0]: (data, pipeline_count(data))}
    if not 24 <= len(data) <= 16 << 20:
        raise ValueError("invalid UI pipeline packet size")
    lengths = struct.unpack_from("<4I", data, 8)
    if min(lengths) < 80 or 24 + sum(lengths) != len(data):
        raise ValueError("invalid UI pipeline packet boundaries")
    seeds = {}
    pos = 24
    for name, length in zip(UI_PIPELINE_CLIENTS, lengths, strict=True):
        blob = data[pos:pos + length]
        seeds[name] = (blob, pipeline_count(blob))
        pos += length
    if len({blob[8:12] for blob, _ in seeds.values()}) != 1:
        raise ValueError("inconsistent UI pipeline shapes")
    return seeds


def build_helper_vtree(
    volumes: dict[str, object],
    userland_dist: Path,
    xnu_userland: Path,
    gpu_firmware: Path | None,
    include_on_demand_jobs: bool = True,
    camera_bridge: bool = False,
    display_audio_dir: Path | None = None,
    radio_firmware: Path | None = None,
    pipeline_cache: Path | None = None,
    gesture_test: bool = False,
    speaker_profile: Path | None = None,
    main_camera_module: Path | None = None,
    profile_gpu_passes: bool = False,
    collect_ui_pipelines: bool = False,
    record_air_variants: bool = False,
    air_variant_logs: list[Path] | None = None,
    collect_ir3: bool = False,
    ir3_seed: Path | None = None,
    offscreen_reference: Path | None = None,
    icon_expiry: str | None = None,
    offscreen_pair: bool = False,
    camera_phy_module: Path | None = None,
    ir3_paired_seed: Path | None = None,
    compositor_air_logs: list[Path] | None = None,
    warm_air_dir: Path | None = None,
) -> VNode:
    os_vol = volumes["os"]
    sys_vol = volumes["systemos"]
    app_vol = volumes["appos"]
    userland_dir = xnu_userland / "userland"

    root = VNode("", stat.S_IFDIR | 0o755)
    for d in ("sbin", "bin", "etc", "lib", "fw", "share", "LaunchDaemons", "empty", "xpc", "hal", "dev", "private/var"):
        v_mkdir_p(root, d)

    for dst_rel, src_name in (
        ("sbin/init", "init"),
        ("bin/child", "child"),
        ("bin/hello_dyn", "hello_dyn"),
        ("bin/input26-service", "input26-service"),
    ):
        src = userland_dist / src_name
        if not src.is_file():
            raise FileNotFoundError(f"missing CI userland binary: {src}")
        v_put_host_file(root, dst_rel, src, mode=0o755)

    for dylib in sorted(userland_dist.glob("*.dylib")):
        v_put_host_file(root, f"lib/{dylib.name}", dylib, mode=0o755)

    metal_bundle = userland_dist / METAL_BUNDLE
    if not (metal_bundle / METAL_PLUGIN).is_file():
        raise FileNotFoundError(f"missing upstream Metal plugin {METAL_BUNDLE} in {userland_dist}")
    plugin = (metal_bundle / METAL_PLUGIN).read_bytes()
    metal_file = userland_dist / "libannibalemetal.dylib"
    metal = metal_file.read_bytes() if metal_file.is_file() else b""
    clients = (metal, plugin)
    # All capability and UUID checks refer to these same bytes, including
    # when only the AIR library comes from an earlier validated build.
    if warm_air_dir is not None:
        if not gesture_test or not ir3_seed or ir3_paired_seed or offscreen_reference:
            raise ValueError("warm AIR requires a dedicated gesture test and one matching IR3 seed")
        air = ir3_cache.warm_runtime(warm_air_dir, clients)
        print(f"[helper] original warm AIR library {ir3_cache.air_uuid(air)}", flush=True)
    else:
        library = userland_dist / "libannibaleair.dylib"
        air = library.read_bytes() if library.is_file() else b""
    if air:
        v_put_bytes(root, "lib/libannibaleair.dylib", air, mode=0o755)
    if metal:
        v_put_bytes(root, "lib/libannibalemetal.dylib", metal, mode=0o755)

    if display_audio_dir is not None and not include_on_demand_jobs:
        raise ValueError("display/audio requires on-demand jobs")
    if profile_gpu_passes and not gesture_test:
        raise ValueError("GPU pass timestamps require a finite --gesture-test helper")
    if offscreen_pair and (not offscreen_reference or not gesture_test or profile_gpu_passes or
                           icon_expiry or ir3_seed or collect_ir3 or collect_ui_pipelines or record_air_variants):
        raise ValueError("the A830 pair needs a separate gesture helper and offscreen reference outside profiling")
    if icon_expiry is not None:
        if not gesture_test or icon_expiry not in ("observe", "idle") or (icon_expiry == "observe" and not profile_gpu_passes):
            raise ValueError("icon expiry requires a gesture helper; observe also requires GPU pass diagnostics")
        if not all(b"rwa_dodge_icon_expire" in data for data in (*clients, air)):
            raise ValueError("icon expiry requires matching AIR and Metal libraries")
    if offscreen_reference is not None:
        if not gesture_test or not include_on_demand_jobs or collect_ir3 or collect_ui_pipelines or record_air_variants:
            raise ValueError("use the offscreen reference in a dedicated gesture test, outside cache collection")
        if not 32 <= offscreen_reference.stat().st_size <= 2 << 20:
            raise ValueError("unexpected offscreen reference size")
        executable = offscreen_reference.read_bytes()
        markers = (b"AnnibaleMetalDevice", b"Adreno (TM) 830", b"rwa_device_name",
                   b"a830: E0 restored ", b"a830: E1 sampling, blend, masks and mesh passed")
        if (executable[:16] != struct.pack("<4I", 0xfeedfacf, 0x0100000c, 0x80000002, 2) or
                any(tag not in executable for tag in markers)):
            raise ValueError("expected the arm64e A830 E0/E1 reference executable")
        if offscreen_pair:
            if (not all(tag in executable for tag in (b"--wait-pair", b"a830-pair v1 case ", b"rwa_dodge_pair_v1")) or
                    b"rwa_dodge_pair_v1" not in air or
                    b"dodge-offscreen\0" not in (userland_dist / METAL_COMPAT_LIB).read_bytes()):
                raise ValueError("A830 pair requires matching comparison, AIR and Metal registration artifacts")
        # Staging alone never enables the one-shot mailbox.
        v_put_bytes(root, "bin/dodge-offscreen", executable, mode=0o755)
    if collect_ui_pipelines and not gesture_test:
        raise ValueError("UI pipeline collection requires a finite --gesture-test helper")
    if ir3_paired_seed and not ir3_seed:
        raise ValueError("paired IR3 training requires a first --ir3-seed")
    if compositor_air_logs:
        if not gesture_test or not ir3_seed or offscreen_reference or camera_phy_module:
            raise ValueError("compositor replay requires a dedicated gesture helper and a warm IR3 seed")
        for client in clients:
            if not all(tag in client for tag in (b"dodge_perf=20\0", b"dodge: front key v1 ",
                                                  b"dodge: compositor AIR ready ", b"dodge: compositor AIR hits ")):
                raise ValueError("compositor replay requires both matching Metal libraries")
    if collect_ir3 or ir3_seed:
        if not include_on_demand_jobs or not pipeline_cache or collect_ui_pipelines or record_air_variants:
            raise ValueError("IR3 requires an existing UI seed and a separate collection boot")
        if collect_ir3 and (not gesture_test or ir3_seed):
            raise ValueError("IR3 collection requires a separate finite gesture test")
        if any(name.encode() not in air for name in (*ir3_cache.ENV, "foz_cache", "annibale-ir3cache")):
            raise ValueError("this AIR library lacks the Mesa read-only shader cache")
        image_uuid = ir3_cache.air_uuid(air)
    if record_air_variants or air_variant_logs:
        if not pipeline_cache or not include_on_demand_jobs:
            raise ValueError("AIR variants require a UI pipeline cache and on-demand jobs")
        if record_air_variants and (not gesture_test or air_variant_logs):
            raise ValueError("record AIR variants in a separate gesture-test boot")
        if b"DODGE_AIR_INDEX" not in metal:
            raise ValueError("AIR variants require a matching Metal build")
    audio = display_audio_dir or userland_dist
    with_audio = include_on_demand_jobs and (display_audio_dir is not None or (audio / AUDIO_DRIVER).exists())
    if with_audio:
        _stage_display_audio(root, audio)
    if speaker_profile is not None:
        profile = speaker_profile.read_bytes()
        if not with_audio or hashlib.sha256(profile).hexdigest() != "941f23e9e315820a01170a97dbb0c88382c46a548993e5d2ca98c7619b1b1847":
            raise ValueError("speaker playback needs the audio HAL and stock .402 ODM aw882xx_acf.bin")
        v_put_bytes(root, "fw/aw882xx_acf.bin", profile, mode=0o600)
    if main_camera_module is not None:
        if main_camera_module.stat().st_size != 1016874:
            raise ValueError("expected the .402 dodgemain module")
        program = main_standby_program(main_camera_module.read_bytes())
        v_put_bytes(root, "fw/dodgemain-402-mode7.bin", program, mode=0o600)
    if camera_phy_module is not None:
        if main_camera_module is None or camera_phy_module.stat().st_size != 7565712:
            raise ValueError("PHY5 needs the .402 main module and matching camera.ko")
        phy = main_phy5_program(camera_phy_module.read_bytes())
        v_put_bytes(root, "fw/dodgemain-402-phy5.bin", phy, mode=0o600)
    if radio_firmware:
        if not with_audio:
            raise ValueError("Bluetooth audio requires the on-demand audio service and HAL")
        stage_radio(root, radio_firmware, userland_dist)

    for lib in (METAL_COMPAT_LIB, DISPLAY_COMPAT_LIB):
        if v_lookup(root, f"lib/{lib}") is None:
            raise FileNotFoundError(f"missing 23G90 display library: {lib}; rebuild userland-graphics")
    if b"WidgetRenderer_Default\0" not in (userland_dist / METAL_COMPAT_LIB).read_bytes():
        raise ValueError("userland-graphics lacks the 23G90 widget renderer target")
    v_put_bytes(root, f"lib/{METAL_BUNDLE}/{METAL_PLUGIN}", plugin, mode=0o755)
    v_put_host_file(root, f"lib/{METAL_BUNDLE}/Info.plist", metal_bundle / "Info.plist", mode=0o644)
    # The executable data can be compressed in APFS. Publish the capability
    # as a directory entry only when both Metal entry points implement it.
    if gesture_test and all(b"dodge: per-commit draw slots enabled" in data for data in clients):
        v_put_bytes(root, "share/dodge-draw-slots-v1", b"1\n", mode=0o444)
    if gesture_test and with_audio:
        display = v_lookup(root, f"lib/{DISPLAY_COMPAT_LIB}").source.read_all()
        if all(s in display for s in (b"dodge_perf=15\0", b"Switcher Home cache requested", b"dodge: backdrop v1 ")):
            v_put_bytes(root, "share/dodge-switcher-cache-v1", b"1\n", mode=0o444)
        if all(s in display for s in (b"dodge_perf=17\0", b"Cover date pattern reused", b"dodge: date v1 ")):
            v_put_bytes(root, "share/dodge-clock-pattern-v1", b"1\n", mode=0o444)
        if all(s in display for s in (b"dodge_sb=1\0", b"dodge_sb=2\0", b"dodge_sb=3\0")):
            v_put_bytes(root, "share/dodge-sb-options-v1", b"1\n", mode=0o444)
            if (all(f"dodge_sb={i}\0".encode() in display for i in range(4, 8)) and
                    b"Control initial header prepared\0" in display and b"Control initial header consumed\0" in display):
                v_put_bytes(root, "share/dodge-control-header-v1", b"1\n", mode=0o444)
    if gesture_test:
        if b"dodge: AIR poster five v1" in air:
            v_put_bytes(root, "share/dodge-poster-five-v1", b"1\n", mode=0o444)
        if (all(s in air for s in (b"dodge: AIR late FP16 v1", b"dodge_perf=19\0",
                                   b"rwa_dodge_private_v1\0", b"dodge: AIR fp16 v1 ")) and
                all(b"rwa_dodge_private_v1\0" in data for data in clients)):
            v_put_bytes(root, "share/dodge-late-fp16-v1", b"1\n", mode=0o444)

    # Match K90 6a349d3 tools/k90auto/package.py: choose linear surfaces before
    # QuartzCore caches its format. The driver cannot import compressed '&BGA'.
    inject_lines = [
        f"{HELPER_LIB_DIR}/{DISPLAY_COMPAT_LIB} {DISPLAY_PROCESSES}",
        f"{HELPER_LIB_DIR}/{METAL_COMPAT_LIB} SpringBoard backboardd iconservicesagent MercuryPosterExtension WidgetRenderer_Default",
        f"{HELPER_LIB_DIR}/{SPRINGBOARD_LIB} SpringBoard PosterBoard MercuryPosterExtension WidgetRenderer_Default SharingUIService Preferences lsd wifid",
        f"{HELPER_LIB_DIR}/{VIDEO_LIB} videocodecd mediaserverd com.apple.WebKit.GPU video_decode_test video_player_test",
    ]
    if camera_bridge:
        # The 23G90 capture service is on demand. This selects the upstream
        # media compatibility path only, not a K90 sensor or simulated frame.
        media = userland_dist / CAMERA_BRIDGE_LIB
        if not media.is_file() or b"/dev/annibale-camera\0" not in media.read_bytes():
            raise ValueError("camera bridge requires the 23G90 media library")
        if camera_phy_module:
            bridge = v_lookup(root, f"lib/{CAMERA_BRIDGE_LIB}").source.read_all()
            for version in ("v3", "v2", "v1"):
                if f"dodge: media mode7 {version} ".encode() in bridge:
                    v_put_bytes(root, f"share/dodge-camera-media-{version}", b"1\n", mode=0o444)
                    break
        inject_lines.insert(-1, f"{HELPER_LIB_DIR}/{CAMERA_BRIDGE_LIB} cameracaptured mediaserverd deferredmediad")
    config = ("\n".join(inject_lines) + "\n").encode("utf-8")
    if len(config) >= 4096:
        raise ValueError("media/display rules exceed the init configuration buffer")
    v_put_bytes(root, "etc/inject.conf", config, mode=0o644)
    v_put_host_file(root, "etc/weights.list", userland_dir / "weights.list", mode=0o644)
    v_put_bytes(root, "etc/rc", (userland_dir / "rc.launchd").read_bytes().replace(b"\r\n", b"\n"), mode=0o644)
    rc_jobs = userland_dir / "jobs" / "rc.jobs"
    if rc_jobs.is_file():
        v_put_bytes(root, "etc/rc.jobs", rc_jobs.read_bytes().replace(b"\r\n", b"\n"), mode=0o644)
    v_put_bytes(root, "etc/motd", b"Darwin on OnePlus 13 (dodge) Phase 1 RAM-boot\n", mode=0o644)
    skeleton = _generate_var_skel(os_vol, userland_dir)
    seeds = {}
    if pipeline_cache:
        if pipeline_cache.stat().st_size > 16 << 20:
            raise ValueError("pipeline cache exceeds the loader outbox")
        seeds = pipeline_seeds(pipeline_cache.read_bytes())
        if b"\t/private/var/db/annibale-pipeharvest\n" not in skeleton:
            raise ValueError("missing prewarm directory in var.skel")
        for client, (data, count) in seeds.items():
            name = f"db/annibale-pipeharvest/{client}.harvest"
            skeleton += f"f\t600\t501\t501\t/private/var/{name}\t/var/{name}\n".encode()
            v_put_bytes(root, f"var/{name}", data, mode=0o600)
            print(f"[helper] seed {count} {client} pipelines", flush=True)
        if (record_air_variants or air_variant_logs or collect_ir3 or ir3_seed) and "SpringBoard" not in seeds:
            raise ValueError("AIR variants require the four-client UI packet")
        if air_variant_logs:
            if b"\t/private/var/db/annibale-aircache\n" not in skeleton:
                raise ValueError("missing AIR cache directory in var.skel")
            variants = variant_seeds(seeds["SpringBoard"][0], air_variant_logs)
            for i, (key, data) in enumerate(variants.items()):
                name = f"db/annibale-aircache/{key}.air"
                # When both caches are present, shorten only the helper
                # source field. The native cache key and UID stay intact.
                source = f"share/air/{i}.air" if ir3_seed else f"var/{name}"
                skeleton += f"f\t600\t501\t501\t/private/var/{name}\t/{source}\n".encode()
                v_put_bytes(root, source, data, mode=0o600)
            print(f"[helper] seed {len(variants)} native SpringBoard AIR functions", flush=True)
        if compositor_air_logs:
            index = compositor_air.build_index(seeds["backboardd"][0], compositor_air_logs)
            v_put_bytes(root, "share/dodge-compositor-air-v1", index, mode=0o444)
            v_put_bytes(root, "share/dodge-front-index-v1", b"1\n", mode=0o444)
            if all(b"/annibale/share/dodge-front-auto-v1\0" in client and b"dodge_air=0\0" in client
                   for client in clients):
                v_put_bytes(root, "share/dodge-front-auto-v1", b"1\n", mode=0o444)
                print("[helper] verified compositor replay on by default", flush=True)
            print(f"[helper] matched {struct.unpack_from('<I', index, 12)[0]} compositor functions", flush=True)
        if ir3_seed:
            if (ir3_seed.stat().st_size > ir3_cache.MAX_BYTES or
                    (ir3_paired_seed and ir3_paired_seed.stat().st_size > ir3_cache.MAX_BYTES) or
                    b"\t/private/var/db/annibale-ir3cache\n" not in skeleton):
                raise ValueError("invalid IR3 seed or missing Mesa cache directory")
            archive = ir3_cache.archive(ir3_seed.read_bytes(), image_uuid,
                                        paired=ir3_paired_seed.read_bytes() if ir3_paired_seed else None)
            skeleton += ir3_cache.skeleton(archive)
            v_put_bytes(root, "share/dodge.foz", archive.data, mode=0o600)
            v_put_bytes(root, "share/dodge_idx.foz", archive.index, mode=0o600)
            print(f"[helper] seed {archive.count} private IR3 entries", flush=True)
        if len(skeleton) > 16383:
            raise ValueError("var.skel cannot hold a Metal pipeline seed")
    v_put_bytes(root, "etc/var.skel", skeleton, mode=0o644)

    sysver = plistlib.loads(os_vol.get("/System/Library/CoreServices/SystemVersion.plist").open().read())
    build_ver = sysver["ProductBuildVersion"]
    if build_ver != "23G90":
        raise ValueError(f"the display compatibility library requires 23G90, got {build_ver}")
    var_seed = userland_dir / "var"
    for p in sorted(var_seed.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(var_seed).as_posix()
        data = p.read_bytes()
        if rel == "mobile/Library/Preferences/com.apple.migration.plist":
            rec = plistlib.loads(data)
            rec["LastSystemVersion"] = build_ver
            rec["DMLastMigrationResults"]["buildVersion"] = build_ver
            data = plistlib.dumps(rec, fmt=plistlib.FMT_BINARY)
        v_put_bytes(root, f"var/{rel}", data, mode=0o644)

    v_put_bytes(
        root,
        "var/keybags/persona.kb",
        plistlib.dumps(
            {"UsePersonaManifestVersion": 1, "UsePersonaGenerationID": 1, "UserPersonaDictionary": {}},
            fmt=plistlib.FMT_BINARY,
        ),
        mode=0o600,
    )
    v_put_bytes(
        root,
        "var/mobile/Library/Preferences/com.apple.coreanimation.plist",
        plistlib.dumps({"CAEnableMedina": False}, fmt=plistlib.FMT_BINARY),
        mode=0o644,
    )
    v_mkdir_p(root, "var/db/fontconfig", mode=0o755)

    if gpu_firmware and gpu_firmware.is_dir():
        copied_fw = []
        for p in sorted(gpu_firmware.iterdir()):
            if p.is_file():
                v_put_host_file(root, f"fw/{p.name}", p, mode=0o644)
                copied_fw.append(p.name)
        print(f"[helper] staged {len(copied_fw)} GPU firmware files into /fw: {copied_fw}", flush=True)
    gen8_dir = xnu_userland / "firmware-gen8"
    if gen8_dir.is_dir():
        for name in ("gen80000_aqe.fw", "gen80000_gmu.bin", "gen80000_sqe.fw"):
            if v_lookup(root, f"fw/{name}") is None and (gen8_dir / name).is_file():
                v_put_host_file(root, f"fw/{name}", gen8_dir / name, mode=0o644)

    v57_dir = os_vol.get("/System/Library/PrivateFrameworks/CMCapture.framework/V57")
    v57_count = 0
    for dentry in sorted(v57_dir.iterdir(), key=lambda d: d.name):
        if not dentry.inode.is_file():
            continue
        data = dentry.inode.open().read()
        if dentry.name.endswith(".plist"):
            val = plistlib.loads(data)
            wanted = _without_isp_features(val)
            if wanted != val:
                data = plistlib.dumps(wanted, fmt=plistlib.FMT_BINARY)
        v_put_bytes(root, f"lib/CMCaptureResources/V57/{dentry.name}", data, mode=0o644)
        v57_count += 1
    print(f"[helper] staged {v57_count} CMCaptureResources/V57 files", flush=True)

    job_dicts: dict[str, dict] = {}
    for plist_name in UPSTREAM_JOBS:
        p = userland_dir / plist_name
        if p.is_file():
            data = p.read_bytes()
            v_put_bytes(root, f"LaunchDaemons/{plist_name}", data, mode=0o644)
            job_dicts[plist_name] = plistlib.loads(data)

    flags = _load_feature_flags_from_apfs(os_vol)
    ld_dir = os_vol.get("/System/Library/LaunchDaemons")
    la_dir = os_vol.get("/System/Library/LaunchAngels")
    ld_map = {d.name: d.inode for d in ld_dir.iterdir() if d.name.endswith(".plist")}
    la_map = {d.name: d.inode for d in la_dir.iterdir() if d.name.endswith(".plist")}

    def program_present(prog: str) -> bool:
        if not prog:
            return False
        if prog.startswith("/System/Cryptexes/OS/"):
            rel = "/" + prog[len("/System/Cryptexes/OS/") :]
            try:
                return sys_vol.get(rel).is_file()
            except Exception:
                return False
        if prog.startswith("/System/Cryptexes/App/"):
            rel = "/" + prog[len("/System/Cryptexes/App/") :]
            try:
                return app_vol.get(rel).is_file()
            except Exception:
                return False
        try:
            return os_vol.get(prog).is_file()
        except Exception:
            return False

    explicit_set = set(DEFAULT_IOS_JOBS)
    for label in DEFAULT_IOS_JOBS:
        fname = f"{label}.plist"
        is_angel = fname not in ld_map
        ino = la_map.get(fname) if is_angel else ld_map.get(fname)
        if ino is None:
            raise RuntimeError(f"required job plist not found in os.dmg: {fname}")
        job = _normalize_job(plistlib.loads(ino.open().read()), flags)
        if is_angel:
            for k in STARTUP_TRIGGERS:
                job.pop(k, None)
        job["StandardErrorPath"] = "/dev/console"
        job["StandardOutPath"] = "/dev/console"
        job.setdefault("EnvironmentVariables", {})["RWA_PACKED16"] = "1"
        # Set these on the shared job before writing both the plist and launchd cache.
        # Poster and widget renderers are extensions; the library handles them internally.
        if label in METAL_DISPLAY_JOBS:
            job["EnvironmentVariables"]["ANNIBALE_SB_METAL"] = "1"
        if label == "com.apple.iconservices.iconservicesagent" and icon_expiry:
            trace = profile_gpu_passes and icon_expiry == "idle"
            job["EnvironmentVariables"]["DODGE_ICON_EXPIRY"] = "trace" if trace else icon_expiry
        if label == "com.apple.SpringBoard" and record_air_variants:
            job["EnvironmentVariables"]["DODGE_AIR_INDEX"] = "1"
        if collect_ir3 and label in ("com.apple.SpringBoard", "com.apple.backboardd"):
            job["EnvironmentVariables"]["DODGE_VIEW_STATS"] = "1"
        if ir3_seed and label in ir3_cache.CLIENTS:
            job["EnvironmentVariables"].update(ir3_cache.ENV)
        if "fontservices" in label or "WebContent" in label:
            job.setdefault("EnvironmentVariables", {})["FONT_SERVICES_UNBLOCKED"] = "1"
        job.pop("_LimitLoadToDeviceTree", None)
        if label == "com.apple.backboardd":
            # R42: mirroring activity to the console produced over 1,000
            # messages during a single drag. Keep the native logging policy.
            job["EnvironmentVariables"]["DODGE_PRESENT_SYNC"] = "deferred"
            if profile_gpu_passes:
                # This records actual RB_DONE timestamps. Sampling itself can
                # perturb frame timing; never turn it on for a scored run.
                job["EnvironmentVariables"].update(
                    ANNIBALE_PASS_TIMES="1",
                    ANNIBALE_DAMAGE_PROBE="1",
                    FD_GPU_TRACEPOINT="-all,+render_pass,+compute,+blit,+nondraw,+tile_loads,+tile_stores",
                )
        if label == "com.apple.timed":
            job["RunAtLoad"] = True
            job["KeepAlive"] = {"SuccessfulExit": False}
        raw = plistlib.dumps(job, fmt=plistlib.FMT_BINARY)
        v_put_bytes(root, f"LaunchDaemons/{fname}", raw, mode=0o644)
        job_dicts[fname] = job

    on_demand_count = 0
    if include_on_demand_jobs:
        all_sources = [(n, ld_map[n]) for n in sorted(ld_map)] + [(n, la_map[n]) for n in sorted(la_map)]
        for fname, ino in all_sources:
            label = fname[:-6]
            # Only the stock service which owns the volume-controller endpoint.
            # Keep Bluetooth, USB audio and analytics out of this exception.
            audio_job = with_audio and label == AUDIO_JOB
            radio_job = radio_firmware is not None and label in RADIO_JOBS
            if label in explicit_set or (not (audio_job or radio_job) and any(w in label for w in MKJOBS_DENY)):
                continue
            job = _normalize_job(plistlib.loads(ino.open().read()), flags)
            prog = job.get("Program") or (job.get("ProgramArguments") or [""])[0]
            if job.get("Disabled") is True or not job.get("MachServices") or not program_present(prog):
                continue
            if radio_job:
                if prog != RADIO_JOBS[label]:
                    raise ValueError(f"unexpected radio executable: {label}")
                job.pop("_LimitLoadToDeviceTree", None)
                if label == "com.apple.bluetoothd":
                    # On 23G90 the environment-address path clears the parsed
                    # bytes. Let FindLocalMacAddress use the device tree.
                    env = job.setdefault("EnvironmentVariables", {})
                    env.pop("BT_DEVICE_ADDRESS", None)
                    env.update(BT_HCI_TRANSPORT="H4:POSIX", BT_CHIP="ACI BT")
                if label == "com.apple.BlueTool":
                    if "com.apple.BlueTool" not in job["MachServices"]:
                        raise ValueError("missing BlueTool endpoint")
                    job = {"Label": label, "ProgramArguments": ["/annibale/bin/dodge-blue"],
                            "MachServices": {"com.apple.BlueTool": True}}
            if audio_job and (job.get("Label") != AUDIO_JOB or prog != "/usr/libexec/audiomxd" or
                              not all(job["MachServices"].get(k) for k in AUDIO_SERVICES)):
                raise ValueError("unexpected 23G90 audio service configuration")
            events = job.get("LaunchEvents") or {}
            retained = {}
            if events.get("com.apple.xpc.activity"):
                retained["com.apple.xpc.activity"] = events["com.apple.xpc.activity"]
            if label == "com.apple.weatherd" and events.get("com.apple.nsurlsessiond-events"):
                retained["com.apple.nsurlsessiond-events"] = events["com.apple.nsurlsessiond-events"]
            if label == "com.apple.chronod":
                # The RAM-backed extension registry starts empty. Keep Apple's
                # registration/change notifications, in addition to XPC lookup.
                retained.update(events)
            if label in ("com.apple.cloudphotod", "com.apple.mediaanalysisd"):
                fp = {
                    k: v
                    for k, v in events.get("com.apple.bg.system.task", {}).items()
                    if "FastPassTask" in v.get("NonRepeatingTask", {})
                }
                if fp:
                    retained["com.apple.bg.system.task"] = fp
            for k in STARTUP_TRIGGERS:
                job.pop(k, None)
            if retained:
                job["LaunchEvents"] = retained
            if label == "com.apple.timed":
                job["RunAtLoad"] = True
                job["KeepAlive"] = {"SuccessfulExit": False}
            if radio_job and label in ("com.apple.wifid", "com.apple.bluetoothd"):
                job["RunAtLoad"] = True
            job["StandardErrorPath"] = "/dev/console"
            job["StandardOutPath"] = "/dev/console"
            job.setdefault("EnvironmentVariables", {})["RWA_PACKED16"] = "1"
            if ir3_seed and label in ir3_cache.CLIENTS:
                job["EnvironmentVariables"].update(ir3_cache.ENV)
            if label == "com.apple.chronod":
                # Match k90auto/package.py's late wake after PlugInKit registration.
                # StartInterval is a fallback; earlier Mach requests can still start it.
                job.update(RunAtLoad=False, KeepAlive=False, StartInterval=120)
                job["EnvironmentVariables"]["OS_ACTIVITY_DT_MODE"] = "YES"
            if "fontservices" in label or "WebContent" in label:
                job.setdefault("EnvironmentVariables", {})["FONT_SERVICES_UNBLOCKED"] = "1"
            raw = plistlib.dumps(job, fmt=plistlib.FMT_BINARY)
            v_put_bytes(root, f"LaunchDaemons/{fname}", raw, mode=0o644)
            job_dicts[fname] = job
            on_demand_count += 1

    if radio_firmware:
        needed = set(RADIO_JOBS) | {"com.apple.configd", "com.apple.mDNSResponder", "com.apple.captiveagent",
                                    "com.apple.securityd", "com.apple.trustd", "com.apple.certui.relay"}
        missing = sorted(label for label in needed if label + ".plist" not in job_dicts)
        if missing:
            raise ValueError(f"missing radio jobs: {missing}")
        config = job_dicts["com.apple.configd.plist"].get("MachServices", {})
        if not all(config.get(s) for s in ("com.apple.network.EAPOLController", "com.apple.network.IPConfiguration",
                                           "com.apple.networking.captivenetworksupport")):
            raise ValueError("missing configd Wi-Fi authentication endpoints")
        for path in ("/System/Library/SystemConfiguration/EAPOLController.bundle/EAPOLController",
                     "/System/Library/SystemConfiguration/EAPOLController.bundle/eapolclient",
                     "/System/Library/SystemConfiguration/IPConfiguration.bundle/IPConfiguration",
                     "/System/Library/SystemConfiguration/CaptiveNetworkSupport.bundle/Info.plist",
                     "/usr/libexec/captiveagent", "/Applications/WebSheet.app/WebSheet"):
            if not program_present(path):
                raise ValueError(f"missing iOS Wi-Fi service: {path}")
    cache_tool = userland_dist / "dodge-cache"
    if offscreen_pair:
        label = "org.hakios.dodge.a830-pair"
        job = {"Label": label, "ProgramArguments": ["/annibale/bin/dodge-offscreen", "--wait-pair"],
               "RunAtLoad": True, "UserName": "mobile", "ProcessType": "Interactive",
               "EnvironmentVariables": {"RWA_PACKED16": "1", "ANNIBALE_SB_METAL": "1", "DODGE_OFFSCREEN": "pair-v1"},
               "StandardErrorPath": "/dev/console", "StandardOutPath": "/dev/console"}
        job_dicts[label + ".plist"] = job
        v_put_bytes(root, f"LaunchDaemons/{label}.plist", plistlib.dumps(job, fmt=plistlib.FMT_BINARY))
    elif gesture_test:
        tool = audio / "dodge-gestures"
        data = tool.read_bytes()
        if (data[:16] != struct.pack("<4I", 0xfeedfacf, 0x0100000c, 0x80000002, 2) or
                b"dodge-test:" not in data or b"dodge_gestures=1" not in data):
            raise ValueError("missing arm64e gesture test")
        v_put_bytes(root, "bin/dodge-gestures", data, mode=0o755)
        label = "org.hakios.dodge.gestures"
        job = {"Label": label, "ProgramArguments": ["/annibale/bin/dodge-gestures"], "RunAtLoad": True,
               "UserName": "mobile", "StandardErrorPath": "/dev/console"}
        if b"touch-worst-us" in data:
            job["ProcessType"] = "Interactive"
        # R31/R32: launchd treats LONGIDLE_EXIT as an idle reclamation
        # even with conditional KeepAlive. Run the finite job once.
        job_dicts[label + ".plist"] = job
        v_put_bytes(root, f"LaunchDaemons/{label}.plist", plistlib.dumps(job, fmt=plistlib.FMT_BINARY))
    if collect_ui_pipelines and (not cache_tool.is_file() or b"dodge: staged UI pipelines" not in cache_tool.read_bytes()):
        raise ValueError("UI pipeline export needs an updated dodge-cache helper")
    if collect_ir3 and (not cache_tool.is_file() or b"dodge: staged IR3 shaders" not in cache_tool.read_bytes()):
        raise ValueError("IR3 export needs a matching dodge-cache helper")
    # A replay boot has the complete UI packet already. Do not relaunch
    # the background exporter every minute unless explicitly training.
    if not offscreen_pair and cache_tool.is_file() and (len(seeds) <= 1 or collect_ui_pipelines or collect_ir3):
        v_put_host_file(root, "bin/dodge-cache", cache_tool, mode=0o755)
        label = "org.hakios.dodge.pipeline-cache"
        job = {"Label": label, "ProgramArguments": ["/annibale/bin/dodge-cache"], "StartInterval": 60,
               "ProcessType": "Background", "StandardErrorPath": "/dev/console"}
        if collect_ui_pipelines:
            job["ProgramArguments"].append("--ui")
        elif collect_ir3:
            job["ProgramArguments"].extend(["--ir3", image_uuid])
        job_dicts[label + ".plist"] = job
        v_put_bytes(root, f"LaunchDaemons/{label}.plist", plistlib.dumps(job, fmt=plistlib.FMT_BINARY))
    if camera_bridge and "com.apple.cameracaptured.plist" not in job_dicts:
        raise ValueError("camera bridge requires the on-demand camera capture service")
    if with_audio and f"{AUDIO_JOB}.plist" not in job_dicts:
        raise ValueError("the audio HAL requires the 23G90 audiomxd service")
    print(
        f"[helper] staged {len(job_dicts)} LaunchDaemons ({len(DEFAULT_IOS_JOBS)} explicit + {on_demand_count} on-demand + project)",
        flush=True,
    )

    for xpc_file in ("foreground_user_endpoints.plist", "extensions.plist", "extensions.plist.sig"):
        try:
            ino = os_vol.get(f"/System/Library/xpc/{xpc_file}")
            v_put_bytes(root, f"xpc/{xpc_file}", ino.open().read(), mode=0o644)
        except Exception:
            if xpc_file == "foreground_user_endpoints.plist":
                raise
    apple_cache = plistlib.loads(os_vol.get("/System/Library/xpc/launchd.plist").open().read())
    apple_cache["LaunchDaemons"] = {
        f"/System/Library/LaunchDaemons/{fname}": job_dicts[fname] for fname in sorted(job_dicts)
    }
    v_put_bytes(root, "xpc/launchd.plist", plistlib.dumps(apple_cache, fmt=plistlib.FMT_BINARY), mode=0o644)

    return root


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ipsw-dir", type=Path, required=True, help="Directory with os.dmg, systemos.dmg, appos.dmg")
    ap.add_argument("--userland-dist", type=Path, required=True, help="Extracted dodge-userland-graphics artifact directory")
    renamed_option(ap, "--xnu-userland", "--k90-userland", type=Path, required=True,
                   help="Path to the upstream hackios-xnu-userland checkout")
    renamed_option(ap, "--gpu-firmware", "--fw-gpu", type=Path,
                   help="Directory with OnePlus 13 gen80000_* GPU firmware")
    ap.add_argument("--out-dir", type=Path, required=True, help="Output directory for root26.apfs / system26.apfs")
    ap.add_argument("--target", choices=["helper", "system", "both"], default="both",
                    type=lambda value: "helper" if value == "root" else value,
                    help="Build the helper (root26.apfs), system (system26.apfs) or both")
    renamed_option(ap, "--core-jobs-only", "--no-rest-jobs", action="store_true",
                   help="Omit on-demand services from the helper image")
    ap.add_argument("--camera-bridge", action="store_true", help="Test the 23G90 capture service bridge in the helper")
    ap.add_argument("--main-camera-module", type=Path, help="Original .402 com.qti.sensormodule.dodgemain.bin for the standby check")
    ap.add_argument("--camera-phy-module", type=Path, help="Use only the .402 camera.ko PHY5 mode-7 data tables")
    ap.add_argument("--radio-firmware", type=Path, help="Private OxygenOS .402 Peach v2 and Ganges 2.0 files")
    ap.add_argument("--dsp-firmware", type=Path, help="Private OxygenOS .402 ADSP files for the resident system disk")
    ap.add_argument("--speaker-profile", type=Path, help="Stock .402 ODM firmware/aw882xx_acf.bin for the helper")
    ap.add_argument("--pipeline-cache", type=Path, help="Verified backboardd.harvest or dodge-ui.harvest from a preceding RAM boot")
    variants = ap.add_mutually_exclusive_group()
    variants.add_argument("--record-air-variants", action="store_true",
                          help="Record native SpringBoard specialization digests in a gesture-test log")
    variants.add_argument("--air-variant-log", type=Path, action="append", dest="air_variant_logs",
                          help="Match specialized AIR in the UI seed to a private training log (repeat for rolling logs)")
    ap.add_argument("--compositor-air-log", type=Path, action="append", dest="compositor_air_logs",
                    help="Index backboardd functions observed in a single motion-profile boot (repeat for rolling logs)")
    ap.add_argument("--collect-ui-pipelines", action="store_true",
                    help="Export four UI pipeline caches together in a diagnostic gesture boot")
    ir3 = ap.add_mutually_exclusive_group()
    ir3.add_argument("--collect-ir3", action="store_true",
                     help="Use the cache outbox for completed Adreno shaders in a diagnostic gesture boot")
    ir3.add_argument("--ir3-seed", type=Path, help="Private dodge.ir3 from a previous boot with this AIR library")
    ap.add_argument("--ir3-paired-seed", type=Path,
                    help="Merge a second same-build training run into --ir3-seed for matched A/B replay")
    ap.add_argument("--warm-air-dir", type=Path,
                    help="Use the checked #134 AIR runtime with #138/#140 Metal and the original R142 cache")
    ap.add_argument("--gesture-test", action="store_true", help="Include a finite page and volume test for a RAM boot")
    ap.add_argument("--offscreen-reference", type=Path,
                    help="Stage the standalone dodge-offscreen E0/E1 executable in a diagnostic gesture helper")
    ap.add_argument("--offscreen-pair", action="store_true",
                    help="Replace gesture input with one host-requested A830 offscreen comparison")
    ap.add_argument("--profile-gpu-passes", action="store_true",
                    help="Measure compositor GPU pass durations in a diagnostic gesture test")
    ap.add_argument("--icon-expiry", choices=("observe", "idle"),
                    help="Time normal icon cache expiry or also retire expired private images between commits")
    ap.add_argument("--display-audio-dir", type=Path,
                    help="Use a display-audio-only artifact with an existing userland-graphics directory")
    renamed_option(ap, "--keep-update-firmware", "--keep-update-fw", action="store_true",
                   help="Keep unused Apple /usr/standalone/update blobs")
    ap.add_argument("--zlib-level", type=int, default=6, help="zlib level for compressing uncompressed raw files (default 6)")
    args = ap.parse_args()
    if args.dsp_firmware and args.target == "helper":
        ap.error("--dsp-firmware belongs to the resident system disk")
    if args.main_camera_module and args.target == "system":
        ap.error("--main-camera-module belongs to the helper")
    if args.camera_phy_module and (not args.main_camera_module or args.target == "system"):
        ap.error("--camera-phy-module needs --main-camera-module in the helper")
    if args.profile_gpu_passes and not args.gesture_test:
        ap.error("--profile-gpu-passes requires --gesture-test")
    if args.offscreen_pair and (not args.offscreen_reference or args.target == "system" or args.ir3_seed or
                                args.icon_expiry or args.profile_gpu_passes):
        ap.error("--offscreen-pair needs its own --offscreen-reference helper outside profiling")
    if args.icon_expiry and (not args.gesture_test or args.target == "system" or
                             (args.icon_expiry == "observe" and not args.profile_gpu_passes)):
        ap.error("--icon-expiry requires a gesture helper; observe requires --profile-gpu-passes")
    if args.offscreen_reference and (not args.gesture_test or args.collect_ir3 or
                                     args.collect_ui_pipelines or args.record_air_variants):
        ap.error("--offscreen-reference requires --gesture-test outside cache collection")
    if args.collect_ui_pipelines and not args.gesture_test:
        ap.error("--collect-ui-pipelines requires --gesture-test")
    if (args.collect_ir3 or args.ir3_seed) and (not args.pipeline_cache or args.target == "system"):
        ap.error("IR3 cache options require a helper and a four-client --pipeline-cache")
    if args.ir3_paired_seed and not args.ir3_seed:
        ap.error("--ir3-paired-seed requires --ir3-seed")
    if args.warm_air_dir and (not args.ir3_seed or not args.gesture_test or
                             args.ir3_paired_seed or args.offscreen_reference):
        ap.error("--warm-air-dir needs --gesture-test and one matching --ir3-seed")
    if args.compositor_air_logs and (not args.ir3_seed or not args.gesture_test or
                                     args.offscreen_reference or args.camera_phy_module):
        ap.error("--compositor-air-log needs --ir3-seed and a dedicated --gesture-test helper")
    if (args.record_air_variants or args.air_variant_logs) and not args.pipeline_cache:
        ap.error("AIR variants require --pipeline-cache with a four-client UI packet")
    if args.record_air_variants and not args.gesture_test:
        ap.error("--record-air-variants requires --gesture-test")
    if (args.radio_firmware or args.pipeline_cache or args.gesture_test or args.speaker_profile) and (
            args.core_jobs_only or args.target == "system"):
        ap.error("radio and pipeline options require a helper build with on-demand jobs")
    if args.camera_bridge and (args.core_jobs_only or args.target == "system"):
        ap.error("--camera-bridge requires a helper build with on-demand jobs")
    if args.display_audio_dir is not None and (args.core_jobs_only or args.target == "system"):
        ap.error("--display-audio-dir requires a helper build with on-demand jobs")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    mkapfs = load_mkapfs_module(args.xnu_userland)

    handles = {}
    volumes = {}
    fh_map: dict[Path, object] = {}
    try:
        for key, fname in (("os", "os.dmg"), ("systemos", "systemos.dmg"), ("appos", "appos.dmg")):
            p = args.ipsw_dir / fname
            if not p.is_file():
                raise FileNotFoundError(f"missing container: {p}")
            f = p.open("rb")
            handles[key] = f
            c = APFS(f)
            volumes[key] = c.volumes[0]

        if args.target in ("helper", "both"):
            helper_tree = build_helper_vtree(
                volumes,
                args.userland_dist,
                args.xnu_userland,
                args.gpu_firmware,
                include_on_demand_jobs=not args.core_jobs_only,
                camera_bridge=args.camera_bridge,
                display_audio_dir=args.display_audio_dir,
                radio_firmware=args.radio_firmware, pipeline_cache=args.pipeline_cache,
                gesture_test=args.gesture_test, speaker_profile=args.speaker_profile,
                main_camera_module=args.main_camera_module, profile_gpu_passes=args.profile_gpu_passes,
                camera_phy_module=args.camera_phy_module,
                collect_ui_pipelines=args.collect_ui_pipelines,
                record_air_variants=args.record_air_variants, air_variant_logs=args.air_variant_logs,
                compositor_air_logs=args.compositor_air_logs,
                warm_air_dir=args.warm_air_dir,
                collect_ir3=args.collect_ir3, ir3_seed=args.ir3_seed, ir3_paired_seed=args.ir3_paired_seed,
                offscreen_reference=args.offscreen_reference, icon_expiry=args.icon_expiry, offscreen_pair=args.offscreen_pair,
            )
            write_apfs_from_vtree(
                mkapfs,
                args.out_dir / "root26.apfs",
                HELPER_VOLUME,
                helper_tree,
                compress=True,
                plain_dirs=["fw"],
                compress_raw_min_bytes=0,
                zlib_level=9,
            )

        if args.target in ("system", "both"):
            stage0 = args.userland_dist / "stage0"
            if not stage0.is_file():
                raise FileNotFoundError(f"missing signed stage0 binary: {stage0}")
            sys_tree = build_system_vtree(
                args.ipsw_dir,
                volumes,
                stage0,
                fh_map=fh_map,
                trim_update_fw=not args.keep_update_firmware,
            )
            if args.dsp_firmware:
                add_dodge_dsp(sys_tree, args.dsp_firmware)
            # All Apple-compressed files pass through verbatim; compress uncompressed raw files >= 16 KiB
            # (primarily dyld_shared_cache_arm64e.* + large raw assets) with multi-threaded zlib level 6.
            write_apfs_from_vtree(
                mkapfs,
                args.out_dir / "system26.apfs",
                "System",
                sys_tree,
                compress=True,
                plain_dirs=["fw"] if args.dsp_firmware else [],
                compress_raw_min_bytes=16384,
                zlib_level=args.zlib_level,
            )
    finally:
        for f in fh_map.values():
            f.close()
        for f in handles.values():
            f.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
