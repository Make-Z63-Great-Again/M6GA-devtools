"""Bounded standard PTP/MTP card inventory and resumable object download.

Uses only standard read operations declared by the selected transport:
GetStorageIDs(0x1004), GetStorageInfo(0x1005), GetObjectHandles(0x1007),
GetObjectInfo(0x1008), GetObject(0x1009) and GetPartialObject(0x101B).
No write/delete/format operation exists in this module.
"""
import hashlib
import os
from pathlib import Path
import struct

from ptp_client import PtpError

OP_GET_STORAGE_IDS = 0x1004
OP_GET_STORAGE_INFO = 0x1005
OP_GET_OBJECT_HANDLES = 0x1007
OP_GET_OBJECT_INFO = 0x1008
OP_GET_OBJECT = 0x1009
OP_GET_PARTIAL_OBJECT = 0x101B

STANDARD_READ_OPS = frozenset((
    OP_GET_STORAGE_IDS, OP_GET_STORAGE_INFO, OP_GET_OBJECT_HANDLES,
    OP_GET_OBJECT_INFO, OP_GET_OBJECT, OP_GET_PARTIAL_OBJECT,
))
MAX_HANDLES = 100000
MAX_STANDARD_OBJECT = 4 * 1024 * 1024 * 1024 - 1
DEFAULT_CHUNK = 1024 * 1024


class CardPtpError(RuntimeError):
    pass


def _u32(raw, offset):
    if offset < 0 or offset + 4 > len(raw):
        raise CardPtpError("truncated PTP uint32")
    return struct.unpack_from("<I", raw, offset)[0]


def parse_ptp_string(raw, offset):
    if offset < 0 or offset >= len(raw):
        raise CardPtpError("truncated PTP string length")
    units = raw[offset]
    offset += 1
    if units == 0:
        return "", offset
    size = units * 2
    if offset + size > len(raw):
        raise CardPtpError("truncated PTP string data")
    data = raw[offset:offset + size]
    if data[-2:] != b"\0\0":
        raise CardPtpError("PTP string missing terminator")
    try:
        value = data[:-2].decode("utf-16-le", errors="strict")
    except UnicodeDecodeError as exc:
        raise CardPtpError("invalid PTP UTF-16 string") from exc
    return value, offset + size


def parse_u32_array(raw):
    if len(raw) < 4:
        raise CardPtpError("short PTP uint32 array")
    count = _u32(raw, 0)
    if count > MAX_HANDLES or len(raw) != 4 + count * 4:
        raise CardPtpError("PTP uint32 array geometry differs")
    return list(struct.unpack_from(f"<{count}I", raw, 4)) if count else []


def parse_storage_info(raw):
    if len(raw) < 26:
        raise CardPtpError("short storage info")
    storage_type, fs_type, access = struct.unpack_from("<HHH", raw, 0)
    max_capacity, free_bytes = struct.unpack_from("<QQ", raw, 6)
    free_images = _u32(raw, 22)
    description, offset = parse_ptp_string(raw, 26)
    label, offset = parse_ptp_string(raw, offset)
    if offset != len(raw):
        raise CardPtpError("storage info trailing bytes")
    return {
        "storage_type": storage_type,
        "filesystem_type": fs_type,
        "access_capability": access,
        "max_capacity": max_capacity,
        "free_bytes": free_bytes,
        "free_images": free_images,
        "description": description,
        "volume_label": label,
    }


def parse_object_info(raw):
    if len(raw) < 52:
        raise CardPtpError("short object info")
    values = struct.unpack_from("<IHHIH7IHII", raw, 0)
    (storage_id, object_format, protection, size, thumb_format, thumb_size,
     thumb_w, thumb_h, image_w, image_h, image_depth, parent,
     association_type, association_desc, sequence_number) = values
    filename, offset = parse_ptp_string(raw, 52)
    created, offset = parse_ptp_string(raw, offset)
    modified, offset = parse_ptp_string(raw, offset)
    keywords, offset = parse_ptp_string(raw, offset)
    if offset != len(raw):
        raise CardPtpError("object info trailing bytes")
    is_folder = (object_format == 0x3001 or association_type in (1, 2) or
                 (size == 0 and object_format in (0x3002, 0x3003)))
    return {
        "storage_id": storage_id,
        "object_format": object_format,
        "protection_status": protection,
        "size": size,
        "thumb_format": thumb_format,
        "thumb_size": thumb_size,
        "thumb_width": thumb_w,
        "thumb_height": thumb_h,
        "image_width": image_w,
        "image_height": image_h,
        "image_depth": image_depth,
        "parent": parent,
        "association_type": association_type,
        "association_desc": association_desc,
        "sequence_number": sequence_number,
        "filename": filename,
        "capture_date": created,
        "modification_date": modified,
        "keywords": keywords,
        "is_folder": is_folder,
    }


def safe_relative_path(filename, *, is_folder=False):
    if not isinstance(filename, str):
        raise CardPtpError("object filename is not text")
    text = filename.replace("\\", "/").strip()
    if not text or text.startswith("/") or "\0" in text or ":" in text.split("/")[0]:
        raise CardPtpError(f"unsafe PTP object path: {filename!r}")
    parts = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == ".." or any(ord(ch) < 0x20 for ch in part):
            raise CardPtpError(f"unsafe PTP path component: {filename!r}")
        parts.append(part)
    if not parts:
        raise CardPtpError(f"empty PTP object path: {filename!r}")
    if not is_folder and parts[-1].startswith("."):
        raise CardPtpError(f"hidden PTP object path: {filename!r}")
    return "/".join(parts)


class StandardCardReader:
    """Read-only standard PTP view over a transport implementing standard()."""

    def __init__(self, transport, *, chunk_size=DEFAULT_CHUNK):
        if not hasattr(transport, "standard"):
            raise TypeError("transport must implement standard(opcode, params, payload, maximum)")
        if chunk_size < 4096:
            raise ValueError("chunk_size must be >= 4096")
        self.transport = transport
        self.chunk_size = chunk_size
        self._partial_supported = None

    def _standard(self, opcode, params=(), payload=None, maximum=64 * 1024 * 1024):
        if opcode not in STANDARD_READ_OPS:
            raise ValueError(f"opcode 0x{opcode:04x} is not a standard PTP read")
        raw = self.transport.standard(opcode, tuple(params), payload, maximum)
        if not isinstance(raw, (bytes, bytearray)):
            raise TypeError("standard PTP transport returned non-bytes")
        raw = bytes(raw)
        if len(raw) > maximum:
            raise CardPtpError("standard PTP reply exceeded requested bound")
        return raw

    def storage_ids(self):
        return parse_u32_array(self._standard(OP_GET_STORAGE_IDS, maximum=4 + MAX_HANDLES * 4))

    def storage_info(self, storage_id):
        return parse_storage_info(self._standard(OP_GET_STORAGE_INFO, (storage_id,), maximum=4096))

    def object_handles(self, storage_id, parent=0):
        return parse_u32_array(self._standard(
            OP_GET_OBJECT_HANDLES, (storage_id, parent, 0),
            maximum=4 + MAX_HANDLES * 4))

    def object_info(self, handle):
        return parse_object_info(self._standard(OP_GET_OBJECT_INFO, (handle,), maximum=4096))

    def inventory(self, *, include_folders=True):
        storages = []
        events = []
        infos = {}
        for storage_id in self.storage_ids():
            # A zero logical storage number denotes a slot with no medium.
            if storage_id and (storage_id & 0xffff) == 0:
                storages.append({"id": storage_id, "available": False})
                continue
            try:
                info = self.storage_info(storage_id)
            except Exception as exc:
                info = {"error": str(exc)}
            storages.append({"id": storage_id, **info})
            try:
                handles = self.object_handles(storage_id)
            except Exception as exc:
                events.append({"storage_id": storage_id, "error": f"GetObjectHandles: {exc}"})
                continue
            for handle in handles:
                try:
                    infos[handle] = self.object_info(handle)
                except Exception as exc:
                    events.append({"handle": handle, "error": f"GetObjectInfo: {exc}"})

        paths = {}

        def resolve(handle, depth=0):
            if handle in paths:
                return paths[handle]
            if depth > 16:
                raise CardPtpError("object parent cycle")
            info = infos.get(handle)
            if not info:
                return None
            raw_name = info["filename"]
            folder = bool(info["is_folder"] or raw_name.endswith("/"))
            if "/" in raw_name.replace("\\", "/") or "\\" in raw_name:
                rel = safe_relative_path(raw_name, is_folder=folder)
            else:
                parent = info["parent"]
                if parent and parent != handle and parent in infos:
                    parent_path = resolve(parent, depth + 1)
                    rel = safe_relative_path(
                        f"{parent_path}/{raw_name}" if parent_path else raw_name,
                        is_folder=folder)
                else:
                    rel = safe_relative_path(raw_name, is_folder=folder)
            paths[handle] = rel
            return rel

        entries = []
        for handle in sorted(infos):
            info = infos[handle]
            try:
                path = resolve(handle)
            except Exception as exc:
                events.append({"handle": handle, "error": str(exc)})
                continue
            entry = {
                "source": "standard_ptp",
                "handle": handle,
                "storage_id": info["storage_id"],
                "path": path,
                "name": path.rsplit("/", 1)[-1],
                "size": info["size"],
                "format": f"0x{info['object_format']:04x}",
                "object_format": info["object_format"],
                "is_folder": bool(info["is_folder"]),
                "parent": info["parent"],
                "capture_date": info["capture_date"],
                "modification_date": info["modification_date"],
            }
            if include_folders or not entry["is_folder"]:
                entries.append(entry)
        return {"storages": storages, "entries": entries, "errors": events}

    def _partial(self, handle, offset, count):
        if not 0 <= offset <= 0xFFFFFFFF or not 1 <= count <= 0xFFFFFFFF:
            raise ValueError("GetPartialObject requires uint32 offset/count")
        return self._standard(OP_GET_PARTIAL_OBJECT, (handle, offset, count),
                              maximum=count)

    def _whole(self, handle):
        return self._standard(OP_GET_OBJECT, (handle,), maximum=MAX_STANDARD_OBJECT)

    def download(self, handle, destination, *, expected_size=None,
                 expected_sha256=None, force=False):
        dest = Path(destination)
        if dest.is_symlink():
            raise CardPtpError(f"refusing symlink destination: {dest}")
        part = dest.with_name(dest.name + ".part")
        if part.is_symlink():
            raise CardPtpError(f"refusing symlink partial file: {part}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and not force:
            if expected_size is not None and dest.stat().st_size != expected_size:
                pass
            else:
                digest = _sha256_file(dest)
                if expected_sha256 is None or digest == str(expected_sha256).lower():
                    return {
                        "path": str(dest.resolve()),
                        "bytes": dest.stat().st_size,
                        "sha256": digest,
                        "resumed": False,
                        "skipped": True,
                        "mode": "existing",
                    }
        offset = part.stat().st_size if part.exists() else 0
        if expected_size is not None and offset > expected_size:
            offset = 0
        resumed = offset > 0
        mode = "partial"
        if self._partial_supported is False:
            offset = 0
            resumed = False
            mode = "whole"
        if mode == "partial" and offset > 0xFFFFFFFF:
            if not force and expected_size is None:
                raise CardPtpError("partial object offset exceeds PTP uint32 limit")
            offset = 0
            resumed = False
            mode = "whole"

        if offset == 0 and part.exists():
            part.unlink()
        digest = hashlib.sha256()
        if offset:
            with part.open("rb") as stream:
                while True:
                    block = stream.read(1024 * 1024)
                    if not block:
                        break
                    digest.update(block)
        stream = part.open("ab" if resumed else "wb")
        try:
            if mode == "partial":
                while expected_size is None or offset < expected_size:
                    want = self.chunk_size
                    if expected_size is not None:
                        want = min(want, expected_size - offset)
                    if want <= 0:
                        break
                    if offset > 0xFFFFFFFF:
                        if expected_size is not None and expected_size <= 0xFFFFFFFF:
                            raise CardPtpError("offset beyond PTP uint32 without whole fallback")
                        mode = "whole"
                        offset = 0
                        resumed = False
                        stream.close()
                        if part.exists():
                            part.unlink()
                        stream = part.open("wb")
                        digest = hashlib.sha256()
                        break
                    try:
                        chunk = self._partial(handle, offset, want)
                    except PtpError as exc:
                        if exc.code in (0x2005, 0x2015):
                            self._partial_supported = False
                            mode = "whole"
                            offset = 0
                            resumed = False
                            stream.close()
                            if part.exists():
                                part.unlink()
                            stream = part.open("wb")
                            digest = hashlib.sha256()
                            break
                        # A completed error container keeps the stream synchronized;
                        # retrying once with a smaller chunk is safe for invalid parameters.
                        if exc.code == 0x201D and want > 65536:
                            self.chunk_size = max(65536, want // 2)
                            continue
                        raise CardPtpError(
                            f"GetPartialObject failed at offset {offset}: {exc}") from exc
                    if not chunk:
                        break
                    if len(chunk) > want:
                        raise CardPtpError("GetPartialObject returned more than requested")
                    stream.write(chunk)
                    digest.update(chunk)
                    offset += len(chunk)
            if mode == "whole":
                self._partial_supported = False
                raw = self._whole(handle)
                stream.write(raw)
                digest.update(raw)
                offset = len(raw)
        finally:
            stream.close()
        final_size = part.stat().st_size
        if expected_size is not None and final_size != expected_size:
            raise CardPtpError(
                f"download size differs: got {final_size}, expected {expected_size}")
        final_sha = digest.hexdigest()
        if expected_sha256 is not None and final_sha != str(expected_sha256).lower():
            if part.exists():
                part.unlink()
            raise CardPtpError(
                f"download sha256 differs: got {final_sha}, expected {expected_sha256}")
        os.replace(part, dest)
        return {
            "path": str(dest.resolve()),
            "bytes": final_size,
            "sha256": final_sha,
            "resumed": resumed,
            "skipped": False,
            "mode": mode,
            "handle": handle,
        }


def _sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def safe_output_path(root, relative):
    root = Path(root).resolve()
    rel = safe_relative_path(relative)
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        raise CardPtpError(f"output escapes destination root: {relative!r}")
    probe = root
    for part in Path(rel).parts:
        probe = probe / part
        if probe.is_symlink():
            raise CardPtpError(f"refusing symlink in output path: {probe}")
    return target
