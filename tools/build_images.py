#!/usr/bin/env python3
"""Windows-native, zero-NTFS-extraction builder for iOS 26.6.2 (23G90) APFS images.

Reads the three decrypted Apple APFS containers (`os.dmg`, `systemos.dmg`, `appos.dmg`)
directly in memory via `dissect.apfs` (with a bounded-memory chunked `FileStream._read`
fix for dissect.apfs 1.1), builds virtual directory trees without ever unpacking Apple
files or creating symlinks on NTFS, and writes:
  1. `root26.apfs`   — auxiliary volume (`annibale`) with CI-built binaries, launchd jobs,
                       launchd xpc cache, CMCaptureResources/V57, var.skel, and GPU firmware.
  2. `system26.apfs` — synthesized single-container iOS 26.6.2 root volume (`System`) with
                       `stage0` at `/sbin/launchd`, original `/sbin/launchd.ios`, merged
                       OS + App Cryptex trees, and zlib APFS compression (`-z`), streamed
                       in two passes with bounded RAM and zero temporary extracted trees.

Usage:
  python tools/build_images.py --ipsw-dir local/ipsw/23G90 \
      --userland-dist local/artifacts/userland-graphics \
      --k90-userland local/ref/k90-userland \
      --fw-gpu local/ref/dodge/fw-gpu \
      --out-dir local/images \
      --target root    # or: system, both
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import io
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
from dissect.apfs.exception import Error as APFSError


# ---------------------------------------------------------------------------
# 1. Fix dissect.apfs 1.1 FileStream._read() bug (reads entire extent & mis-advances)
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
            # Sparse hole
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
# 2. Virtual filesystem node & data source abstractions (never touch NTFS)
# ---------------------------------------------------------------------------
class DataSource:
    """Re-openable bounded-memory byte source for a regular file."""

    size: int

    def iter_chunks(self, chunk_size: int = 65536):
        raise NotImplementedError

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


class APFSInodeSource(DataSource):
    """Reference to an inode inside one of the three opened APFS containers."""

    def __init__(self, vol_key: str, inode_oid: int, size: int, volumes: dict[str, object]):
        self.vol_key = vol_key
        self.inode_oid = inode_oid
        self.size = size
        self._volumes = volumes

    def iter_chunks(self, chunk_size: int = 65536):
        if self.size == 0:
            return
        vol = self._volumes[self.vol_key]
        inode = vol.get(self.inode_oid)
        stream = inode.open()
        left = self.size
        while left > 0:
            want = min(left, chunk_size)
            chunk = stream.read(want)
            if not chunk:
                raise RuntimeError(
                    f"short read from APFS {self.vol_key} oid={self.inode_oid}: "
                    f"expected {self.size}, missing {left}"
                )
            yield chunk
            left -= len(chunk)


class VNode:
    __slots__ = ("name", "mode", "uid", "gid", "source", "target", "children", "oid", "path", "size")

    def __init__(
        self,
        name: str,
        mode: int,
        uid: int = 0,
        gid: int = 0,
        source: DataSource | None = None,
        target: bytes | None = None,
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
        self.size = source.size if source is not None else 0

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


def v_exists_resolving_symlinks(root: VNode, posix_path: str, max_hops: int = 16) -> bool:
    """Resolve symlinks inside the virtual tree to check if a target regular file exists."""
    cur_path = posix_path
    for _ in range(max_hops):
        parts = [p for p in cur_path.split("/") if p and p != "."]
        cur = root
        resolved_prefix: list[str] = []
        restarted = False
        for i, part in enumerate(parts):
            if part == "..":
                if resolved_prefix:
                    resolved_prefix.pop()
                cur = v_lookup(root, "/".join(resolved_prefix)) or root
                continue
            if not cur.is_dir() or part not in cur.children:
                return False
            child = cur.children[part]
            if child.is_lnk():
                tgt = child.target.decode("utf-8", "surrogateescape")
                rest = parts[i + 1 :]
                if tgt.startswith("/"):
                    cur_path = tgt + ("/" + "/".join(rest) if rest else "")
                else:
                    cur_path = "/" + "/".join(resolved_prefix + [tgt] + rest)
                restarted = True
                break
            resolved_prefix.append(part)
            cur = child
        if not restarted:
            return cur.is_reg()
    return False


# ---------------------------------------------------------------------------
# 3. Walk a dissect.apfs volume into a VNode tree (metadata only, zero file reads)
# ---------------------------------------------------------------------------
def load_apfs_tree(vol_key: str, volumes: dict[str, object], preserve_owners: bool = True) -> VNode:
    vol = volumes[vol_key]
    root_inode = vol.root
    root = VNode(
        "",
        stat.S_IFDIR | (root_inode.mode & 0o7777),
        uid=root_inode.uid if preserve_owners else 0,
        gid=root_inode.gid if preserve_owners else 0,
    )
    stats = {"dirs": 1, "files": 0, "symlinks": 0, "skipped": 0}

    def walk(apfs_dir, vdir: VNode) -> None:
        seen_nfd: dict[str, str] = {}
        for dentry in apfs_dir.iterdir():
            name = dentry.name
            nfd = unicodedata.normalize("NFD", name)
            if nfd in seen_nfd and seen_nfd[nfd] != name:
                raise RuntimeError(f"NFD collision in {vol_key}: {seen_nfd[nfd]!r} vs {name!r}")
            seen_nfd[nfd] = name

            ino = dentry.inode
            mode = ino.mode
            uid = ino.uid if preserve_owners else 0
            gid = ino.gid if preserve_owners else 0
            if stat.S_ISDIR(mode):
                child = VNode(name, stat.S_IFDIR | (mode & 0o7777), uid=uid, gid=gid)
                vdir.children[name] = child
                stats["dirs"] += 1
                walk(ino, child)
            elif stat.S_ISREG(mode):
                src = APFSInodeSource(vol_key, ino.oid, ino.size, volumes)
                vdir.children[name] = VNode(name, stat.S_IFREG | (mode & 0o7777), uid=uid, gid=gid, source=src)
                stats["files"] += 1
            elif stat.S_ISLNK(mode):
                tgt = ino.readlink()
                tgt_bytes = tgt.encode("utf-8", "surrogateescape") if isinstance(tgt, str) else bytes(tgt)
                vdir.children[name] = VNode(
                    name, stat.S_IFLNK | (mode & 0o7777), uid=uid, gid=gid, target=tgt_bytes
                )
                stats["symlinks"] += 1
            else:
                stats["skipped"] += 1

    t0 = time.monotonic()
    walk(root_inode, root)
    print(
        f"[apfs] loaded {vol_key} ({vol.name}): "
        f"{stats['files']} files, {stats['dirs']} dirs, {stats['symlinks']} symlinks "
        f"(skipped {stats['skipped']} special) in {time.monotonic() - t0:.1f}s",
        flush=True,
    )
    return root


# ---------------------------------------------------------------------------
# 4. Two-pass bounded-memory APFS writer reusing K90 mkapfs.py container layout
# ---------------------------------------------------------------------------
def load_mkapfs_module(k90_userland: Path):
    apfs_dir = str(k90_userland / "tools" / "apfs")
    if apfs_dir not in sys.path:
        sys.path.insert(0, apfs_dir)
    import mkapfs  # type: ignore

    return mkapfs


def _analyze_compress_stream(source: DataSource, bs: int, piece: int, xattr_max: int):
    """Pass 1: determine whether a file should be inline (type 3), rsrc (type 4), or raw.

    Returns:
      ('inline', zbytes)
      ('rsrc', total_rsrc_size, piece_lengths)
      ('raw', None)
    """
    size = source.size
    if size == 0:
        return ("empty", None)
    if size <= piece:
        data = source.read_all()
        z = zlib.compress(data, 9)
        if 16 + len(z) <= xattr_max:
            return ("inline", z)
        # Try type 4 single piece
        p_len = len(z) if len(z) < len(data) else 1 + len(data)
        body_len = 4 + 8 + p_len
        rsrc_len = 0x100 + 4 + body_len + 50
        if ((rsrc_len + bs - 1) // bs) < ((size + bs - 1) // bs):
            return ("rsrc", rsrc_len, [p_len])
        return ("raw", None)

    piece_lens: list[int] = []
    data_payload = 0
    for chunk in source.iter_chunks(piece):
        z = zlib.compress(chunk, 9)
        plen = len(z) if len(z) < len(chunk) else 1 + len(chunk)
        piece_lens.append(plen)
        data_payload += plen
    body_len = 4 + 8 * len(piece_lens) + data_payload
    rsrc_len = 0x100 + 4 + body_len + 50
    if ((rsrc_len + bs - 1) // bs) < ((size + bs - 1) // bs):
        return ("rsrc", rsrc_len, piece_lens)
    return ("raw", None)


def _write_zlib_rsrc_stream(out_f, source: DataSource, expected_rsrc_len: int, piece_lens: list[int], piece: int):
    """Pass 2: stream a type-4 HFS resource fork directly into out_f with bounded RAM."""
    count = len(piece_lens)
    table_len = 4 + 8 * count
    data_payload = sum(piece_lens)
    body_len = table_len + data_payload
    data_len = 4 + body_len
    data_off = 0x100
    rmap_off = data_off + data_len
    assert rmap_off + 50 == expected_rsrc_len

    # Resource header (0x100 bytes)
    head = struct.pack(">IIII", data_off, rmap_off, data_len, 50)
    out_f.write(head + b"\x00" * (data_off - len(head)))
    # Resource data length + piece count + offset/length table
    out_f.write(struct.pack(">I", body_len))
    out_f.write(struct.pack("<I", count))
    off = table_len
    tbl = bytearray(8 * count)
    for idx, plen in enumerate(piece_lens):
        struct.pack_into("<II", tbl, 8 * idx, off, plen)
        off += plen
    out_f.write(tbl)

    # Stream compressed pieces and verify exact length match against Pass 1
    idx = 0
    for chunk in source.iter_chunks(piece):
        z = zlib.compress(chunk, 9)
        enc = z if len(z) < len(chunk) else b"\xff" + chunk
        if len(enc) != piece_lens[idx]:
            raise RuntimeError(
                f"Pass 2 compression length mismatch at piece {idx}: {len(enc)} != {piece_lens[idx]}"
            )
        out_f.write(enc)
        idx += 1
    if idx != count:
        raise RuntimeError(f"Pass 2 piece count mismatch: {idx} != {count}")

    # Resource map (50 bytes)
    rmap = bytearray(50)
    struct.pack_into(">IIII", rmap, 0, data_off, rmap_off, data_len, 50)
    struct.pack_into(">HH", rmap, 24, 28, 50)
    struct.pack_into(">H", rmap, 28, 0)
    rmap[30:34] = b"cmpf"
    struct.pack_into(">HH", rmap, 34, 0, 10)
    struct.pack_into(">hHI", rmap, 38, 1, 0xFFFF, 0)
    out_f.write(rmap)


def write_apfs_from_vtree(
    mkapfs,
    out_path: Path,
    vol_name: str,
    root: VNode,
    compress: bool = True,
    plain_dirs: list[str] | None = None,
    timestamp_sec: int = 1683900000,
    slack: int = 256,
) -> None:
    """Two-pass streaming APFS container writer compatible with K90 mkapfs.py."""
    BS = mkapfs.BS
    PIECE = mkapfs.PIECE
    XATTR_MAX = mkapfs.XATTR_MAX_EMBEDDED
    plain = tuple(d.strip("/") + "/" for d in (plain_dirs or []))

    class StreamingVolume(mkapfs.Volume):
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
            files = [node for node, _ in self.items if node.is_reg()]
            total_files = len(files)
            total_logical = sum(n.size for n in files)
            print(
                f"[mkapfs:{self.name}] pass 1/2 analyzing {total_files} files "
                f"({total_logical / (1024*1024):.1f} MiB logical)...",
                flush=True,
            )
            t0 = time.monotonic()
            done_bytes = 0
            last_log = t0

            for idx, node in enumerate(files, 1):
                if node.size == 0:
                    continue
                if self.compress and not self.is_plain(node):
                    res = _analyze_compress_stream(node.source, BS, PIECE, XATTR_MAX)
                    if res[0] == "inline":
                        self.inline[node.oid] = (
                            struct.pack("<IIQ", mkapfs.DECMPFS_MAGIC, mkapfs.DECMPFS_ZLIB_ATTR, node.size)
                            + res[1]
                        )
                        done_bytes += node.size
                        continue
                    if res[0] == "rsrc":
                        _, rsrc_len, piece_lens = res
                        sid = self.new_oid()
                        self.data[sid] = ("rsrc_stream", (node.source, piece_lens), rsrc_len)
                        self.decmpfs[node.oid] = (
                            struct.pack("<IIQ", mkapfs.DECMPFS_MAGIC, mkapfs.DECMPFS_ZLIB_RSRC, node.size),
                            sid,
                        )
                        done_bytes += node.size
                        continue
                self.data[node.oid] = ("raw_stream", node.source, node.size)
                done_bytes += node.size

                now = time.monotonic()
                if now - last_log >= 15:
                    pct = (done_bytes * 100.0 / total_logical) if total_logical else 100.0
                    rate = done_bytes / max(0.001, now - t0) / (1024 * 1024)
                    print(
                        f"[mkapfs:{self.name}] pass 1: {idx}/{total_files} files, "
                        f"{done_bytes / (1024*1024):.1f}/{total_logical / (1024*1024):.1f} MiB "
                        f"({pct:.1f}%, {rate:.1f} MiB/s)",
                        flush=True,
                    )
                    last_log = now
            print(
                f"[mkapfs:{self.name}] pass 1 done in {time.monotonic() - t0:.1f}s "
                f"(inline={len(self.inline)}, rsrc={len(self.decmpfs)}, raw={len(self.data) - len(self.decmpfs)})",
                flush=True,
            )

    class StreamingContainer(mkapfs.Container):
        def write(self, path: str):
            """Generate APFS metadata identically to K90 mkapfs.py, then stream extents."""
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

            # Per volume: trees, object map, superblock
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

            # Container object map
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

            # Space manager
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

            # Reaper + empty free queues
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

            # Container superblock + checkpoint map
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
                f"[mkapfs:{vol_name}] pass 2/2 writing {bc} blocks ({bc * BS / (1024*1024):.1f} MiB) -> {path}",
                flush=True,
            )
            t0 = time.monotonic()
            last_log = t0
            written_extents = 0
            total_extents = sum(len(v.extents) for v in self.vols)
            with open(path, "wb") as f:
                f.truncate(bc * BS)
                for bno in sorted(blocks):
                    f.seek(bno * BS)
                    f.write(blocks[bno])
                for v in self.vols:
                    for sid, (start, _n) in sorted(v.extents.items(), key=lambda e: e[1][0]):
                        kind, payload, size = v.data[sid]
                        f.seek(start * BS)
                        if kind == "raw_stream":
                            written = 0
                            for chunk in payload.iter_chunks(1 << 20):
                                f.write(chunk)
                                written += len(chunk)
                            if written != size:
                                raise RuntimeError(f"raw stream length mismatch: {written} != {size}")
                        elif kind == "rsrc_stream":
                            src, piece_lens = payload
                            _write_zlib_rsrc_stream(f, src, size, piece_lens, PIECE)
                        else:
                            raise RuntimeError(f"unknown stream kind: {kind}")
                        written_extents += 1
                        now = time.monotonic()
                        if now - last_log >= 15:
                            pct = written_extents * 100.0 / max(1, total_extents)
                            print(
                                f"[mkapfs:{vol_name}] pass 2: {written_extents}/{total_extents} extents ({pct:.1f}%)",
                                flush=True,
                            )
                            last_log = now
            print(f"[mkapfs:{vol_name}] pass 2 done in {time.monotonic() - t0:.1f}s", flush=True)
            return free_total

    v = StreamingVolume(0, vol_name, root, compress, timestamp_sec * 1_000_000_000, None, plain)
    c = StreamingContainer([v], slack, out_path.name, None)
    c.layout()
    free = c.write(str(out_path))
    print(
        f"[mkapfs] {out_path.name}: {v.counts['files']} files, {v.counts['dirs']} dirs, "
        f"{v.counts['symlinks']} symlinks, {c.block_count} blocks "
        f"({c.block_count * BS / (1024*1024):.1f} MiB, {free} free blocks)",
        flush=True,
    )


# ---------------------------------------------------------------------------
# 5. Synthesize system26.apfs virtual tree (matches K90 build.sh:556-635)
# ---------------------------------------------------------------------------
def build_system_vtree(volumes: dict[str, object], stage0_path: Path) -> tuple[VNode, VNode]:
    """Return (synthesized_sysroot, raw_os_tree_for_root_apfs_inputs)."""
    os_root = load_apfs_tree("os", volumes, preserve_owners=True)
    # Keep a shallow-reference copy? We'll read needed plists from volumes['os'] directly for root.apfs,
    # so we can mutate os_root in place for system26.apfs.
    sysroot = os_root

    # Remove LaunchDaemons, NanoLaunchDaemons, LaunchAngels, xpc/launchd.plist
    for rel in (
        "System/Library/LaunchDaemons",
        "System/Library/NanoLaunchDaemons",
        "System/Library/LaunchAngels",
        "System/Library/xpc/launchd.plist",
    ):
        v_remove(sysroot, rel)

    v_mkdir_p(sysroot, "System/Library/LaunchDaemons")
    v_mkdir_p(sysroot, "annibale")
    v_mkdir_p(sysroot, "sbin")
    v_mkdir_p(sysroot, "System/Volumes/iOS")

    # Move /private/var/staged_system_apps/* -> /Applications/, then remove /private/var tree and recreate mountpoint
    staged = v_lookup(sysroot, "private/var/staged_system_apps")
    if staged is not None and staged.is_dir():
        apps_dir = v_mkdir_p(sysroot, "Applications")
        for name, child in list(staged.children.items()):
            if name.startswith("."):
                continue
            apps_dir.children[name] = child
        v_remove(sysroot, "private/var")
    # Ensure /private/var mountpoint directory exists for ramfs
    v_mkdir_p(sysroot, "private/var", mode=0o755, uid=0, gid=0)

    # Rename /sbin/launchd -> /sbin/launchd.ios and place signed stage0 at /sbin/launchd
    orig_launchd = v_remove(sysroot, "sbin/launchd")
    if orig_launchd is None:
        raise RuntimeError("os.dmg is missing /sbin/launchd")
    v_put(sysroot, "sbin/launchd.ios", orig_launchd)
    v_put_host_file(sysroot, "sbin/launchd", stage0_path, mode=0o755, uid=0, gid=0)

    # Symlinks for HAL / Metal plugin bundles
    v_mkdir_p(sysroot, "System/Library/Audio/Plug-Ins/HAL")
    v_put_symlink(
        sysroot,
        "System/Library/Audio/Plug-Ins/HAL/AnnibaleAudio.driver",
        "/annibale/lib/AnnibaleAudio.driver",
    )
    v_mkdir_p(sysroot, "System/Library/Extensions")
    v_put_symlink(
        sysroot,
        "System/Library/Extensions/AnnibaleMetal.bundle",
        "/annibale/lib/AnnibaleMetal.bundle",
    )

    # Merge OS Cryptex and App Cryptex trees (with root:wheel ownership like K90 build.sh)
    v_mkdir_p(sysroot, "System/Cryptexes")
    v_remove(sysroot, "System/Cryptexes/OS")
    v_remove(sysroot, "System/Cryptexes/App")
    os_cryptex = load_apfs_tree("systemos", volumes, preserve_owners=False)
    app_cryptex = load_apfs_tree("appos", volumes, preserve_owners=False)
    v_put(sysroot, "System/Cryptexes/OS", os_cryptex)
    v_put(sysroot, "System/Cryptexes/App", app_cryptex)

    # Strip IDA noise files if any
    bad_exts = (".i64", ".idb", ".id0", ".id1", ".id2", ".nam", ".til")

    def strip_noise(node: VNode):
        for name in list(node.children):
            c = node.children[name]
            if c.is_reg() and name.endswith(bad_exts):
                del node.children[name]
            elif c.is_dir():
                strip_noise(c)

    strip_noise(sysroot)
    return sysroot, os_cryptex


# ---------------------------------------------------------------------------
# 6. Synthesize root26.apfs virtual tree (auxiliary /annibale volume)
# ---------------------------------------------------------------------------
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


def _generate_var_skel(os_vol, k90_userland_dir: Path, timezone: str = "Asia/Shanghai") -> bytes:
    """Build /annibale/etc/var.skel directly from os.dmg /private/var + K90 userland seeds."""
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

    # Seed files from k90-userland/userland/var/
    var_seed = k90_userland_dir / "var"
    for p in sorted(var_seed.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(var_seed).as_posix()
        owner = 501 if rel.startswith("mobile/") else 0
        lines.append(f"f\t644\t{owner}\t{owner}\t/private/var/{rel}\t/var/{rel}")

    lines.append("d\t700\t501\t501\t/private/var/mobile/tmp")

    # Append var.skel.extra (skip comments, blank lines, and baseband prefs line for Phase 1)
    for raw in (k90_userland_dir / "var.skel.extra").read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if "AppleBasebandManager" in s:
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
    print(f"[root] var.skel generated: {len(lines)} lines, {len(payload)} bytes", flush=True)
    return payload


def build_root_vtree(
    volumes: dict[str, object],
    userland_dist: Path,
    k90_userland: Path,
    fw_gpu_dir: Path | None,
    include_rest_jobs: bool = True,
) -> VNode:
    """Assemble the auxiliary /annibale (`root26.apfs`) virtual tree in memory."""
    os_vol = volumes["os"]
    sys_vol = volumes["systemos"]
    app_vol = volumes["appos"]
    ul = k90_userland / "userland"

    root = VNode("", stat.S_IFDIR | 0o755)
    for d in ("sbin", "bin", "etc", "lib", "fw", "share", "LaunchDaemons", "empty", "xpc", "hal", "dev", "private/var"):
        v_mkdir_p(root, d)

    # 1. Core executables from CI userland-graphics artifact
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

    # 2. arm64e dylibs and AnnibaleMetal.bundle
    for dylib in sorted(userland_dist.glob("*.dylib")):
        v_put_host_file(root, f"lib/{dylib.name}", dylib, mode=0o755)

    metal_bundle = userland_dist / "AnnibaleMetal.bundle"
    if not (metal_bundle / "AnnibaleMetal").is_file():
        raise FileNotFoundError(f"missing AnnibaleMetal.bundle in {userland_dist}")
    v_put_host_file(root, "lib/AnnibaleMetal.bundle/AnnibaleMetal", metal_bundle / "AnnibaleMetal", mode=0o755)
    v_put_host_file(root, "lib/AnnibaleMetal.bundle/Info.plist", metal_bundle / "Info.plist", mode=0o644)

    # 3. /etc config files (inject.conf, weights.list, rc, rc.jobs, var.skel, motd)
    inject_lines = [
        "/annibale/lib/libannibale-sb26.dylib SpringBoard PosterBoard MercuryPosterExtension WidgetRenderer_Default SharingUIService Preferences lsd wifid",
        "/annibale/lib/libannibale-vt.dylib videocodecd mediaserverd com.apple.WebKit.GPU video_decode_test video_player_test",
    ]
    v_put_bytes(root, "etc/inject.conf", ("\n".join(inject_lines) + "\n").encode("utf-8"), mode=0o644)
    v_put_host_file(root, "etc/weights.list", ul / "weights.list", mode=0o644)
    v_put_bytes(root, "etc/rc", (ul / "rc.launchd").read_bytes().replace(b"\r\n", b"\n"), mode=0o644)
    rc_jobs = ul / "jobs" / "rc.jobs"
    if rc_jobs.is_file():
        v_put_bytes(root, "etc/rc.jobs", rc_jobs.read_bytes().replace(b"\r\n", b"\n"), mode=0o644)
    v_put_bytes(root, "etc/motd", b"Darwin on OnePlus 13 (dodge) Phase 1 RAM-boot\n", mode=0o644)
    v_put_bytes(root, "etc/var.skel", _generate_var_skel(os_vol, ul), mode=0o644)

    # 4. /var seeds (with ProductBuildVersion from os.dmg SystemVersion.plist)
    sysver = plistlib.loads(os_vol.get("/System/Library/CoreServices/SystemVersion.plist").open().read())
    build_ver = sysver["ProductBuildVersion"]
    var_seed = ul / "var"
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

    # 5. GPU firmware (/fw, stored --plain so kernel reads contiguous bytes in md1)
    if fw_gpu_dir and fw_gpu_dir.is_dir():
        copied_fw = []
        for p in sorted(fw_gpu_dir.iterdir()):
            if p.is_file():
                v_put_host_file(root, f"fw/{p.name}", p, mode=0o644)
                copied_fw.append(p.name)
        print(f"[root] staged {len(copied_fw)} GPU firmware files into /fw: {copied_fw}", flush=True)
    # Also ensure gen80000_aqe.fw / gmu.bin / sqe.fw from k90-userland/firmware-gen8 if not in fw_gpu_dir
    gen8_dir = k90_userland / "firmware-gen8"
    if gen8_dir.is_dir():
        for name in ("gen80000_aqe.fw", "gen80000_gmu.bin", "gen80000_sqe.fw"):
            if v_lookup(root, f"fw/{name}") is None and (gen8_dir / name).is_file():
                v_put_host_file(root, f"fw/{name}", gen8_dir / name, mode=0o644)

    # 6. CMCaptureResources/V57 (mandatory: init.c:1014-1024 halts if mount fails)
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
    print(f"[root] staged {v57_count} CMCaptureResources/V57 files", flush=True)

    # 7. LaunchDaemons (project daemons + Apple jobs via mkjobs rules)
    job_dicts: dict[str, dict] = {}
    for plist_name in ("com.annibale.input26.plist", "com.annibale.demo.plist"):
        p = ul / plist_name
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
        if "fontservices" in label or "WebContent" in label:
            job.setdefault("EnvironmentVariables", {})["FONT_SERVICES_UNBLOCKED"] = "1"
        job.pop("_LimitLoadToDeviceTree", None)
        if label == "com.apple.backboardd":
            job.setdefault("EnvironmentVariables", {})["OS_ACTIVITY_DT_MODE"] = "YES"
        if label == "com.apple.timed":
            job["RunAtLoad"] = True
            job["KeepAlive"] = {"SuccessfulExit": False}
        raw = plistlib.dumps(job, fmt=plistlib.FMT_BINARY)
        v_put_bytes(root, f"LaunchDaemons/{fname}", raw, mode=0o644)
        job_dicts[fname] = job

    rest_count = 0
    if include_rest_jobs:
        all_sources = [(n, ld_map[n]) for n in sorted(ld_map)] + [(n, la_map[n]) for n in sorted(la_map)]
        for fname, ino in all_sources:
            label = fname[:-6]
            if label in explicit_set or any(w in label for w in MKJOBS_DENY):
                continue
            job = _normalize_job(plistlib.loads(ino.open().read()), flags)
            prog = job.get("Program") or (job.get("ProgramArguments") or [""])[0]
            if job.get("Disabled") is True or not job.get("MachServices") or not program_present(prog):
                continue
            events = job.get("LaunchEvents") or {}
            retained = {}
            if events.get("com.apple.xpc.activity"):
                retained["com.apple.xpc.activity"] = events["com.apple.xpc.activity"]
            if label == "com.apple.weatherd" and events.get("com.apple.nsurlsessiond-events"):
                retained["com.apple.nsurlsessiond-events"] = events["com.apple.nsurlsessiond-events"]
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
            job["StandardErrorPath"] = "/dev/console"
            job["StandardOutPath"] = "/dev/console"
            job.setdefault("EnvironmentVariables", {})["RWA_PACKED16"] = "1"
            if "fontservices" in label or "WebContent" in label:
                job.setdefault("EnvironmentVariables", {})["FONT_SERVICES_UNBLOCKED"] = "1"
            raw = plistlib.dumps(job, fmt=plistlib.FMT_BINARY)
            v_put_bytes(root, f"LaunchDaemons/{fname}", raw, mode=0o644)
            job_dicts[fname] = job
            rest_count += 1

    print(
        f"[root] staged {len(job_dicts)} LaunchDaemons ({len(DEFAULT_IOS_JOBS)} explicit + {rest_count} on-demand + project)",
        flush=True,
    )

    # 8. /xpc: foreground_user_endpoints.plist, optional extensions.plist(.sig), and rebuilt launchd.plist cache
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
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ipsw-dir", type=Path, required=True, help="Directory with os.dmg, systemos.dmg, appos.dmg")
    ap.add_argument("--userland-dist", type=Path, required=True, help="Extracted ios26-userland-graphics artifact dir")
    ap.add_argument("--k90-userland", type=Path, required=True, help="Path to hackios-xnu-userland checkout")
    ap.add_argument("--fw-gpu", type=Path, default=None, help="Directory with OnePlus 13 gen80000_* GPU firmware")
    ap.add_argument("--out-dir", type=Path, required=True, help="Output directory for root26.apfs / system26.apfs")
    ap.add_argument("--target", choices=["root", "system", "both"], default="both")
    ap.add_argument("--no-rest-jobs", action="store_true", help="Only include explicit 23 core LaunchDaemons")
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    mkapfs = load_mkapfs_module(args.k90_userland)

    handles = {}
    volumes = {}
    try:
        for key, fname in (("os", "os.dmg"), ("systemos", "systemos.dmg"), ("appos", "appos.dmg")):
            p = args.ipsw_dir / fname
            if not p.is_file():
                raise FileNotFoundError(f"missing container: {p}")
            f = p.open("rb")
            handles[key] = f
            c = APFS(f)
            volumes[key] = c.volumes[0]

        if args.target in ("root", "both"):
            root_tree = build_root_vtree(
                volumes,
                args.userland_dist,
                args.k90_userland,
                args.fw_gpu,
                include_rest_jobs=not args.no_rest_jobs,
            )
            write_apfs_from_vtree(
                mkapfs,
                args.out_dir / "root26.apfs",
                "annibale",
                root_tree,
                compress=True,
                plain_dirs=["fw"],
            )

        if args.target in ("system", "both"):
            stage0 = args.userland_dist / "stage0"
            if not stage0.is_file():
                raise FileNotFoundError(f"missing signed stage0 binary: {stage0}")
            sys_tree, _ = build_system_vtree(volumes, stage0)
            write_apfs_from_vtree(
                mkapfs,
                args.out_dir / "system26.apfs",
                "System",
                sys_tree,
                compress=True,
                plain_dirs=[],
            )
    finally:
        for f in handles.values():
            f.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
