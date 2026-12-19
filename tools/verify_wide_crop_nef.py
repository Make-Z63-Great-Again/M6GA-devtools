#!/usr/bin/env python3
"""Offline, read-only acceptance check for Z6III wide-crop NEF metadata."""
from __future__ import annotations

import argparse
import math
import os
import struct
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

FULL_WIDTH = 6048
FULL_HEIGHT = 4032
FULL_SIZE = (FULL_WIDTH, FULL_HEIGHT)
FULL_RECT = (0, 0, FULL_WIDTH, FULL_HEIGHT)
XMP_NS = "http://ns.adobe.com/camera-raw-settings/1.0/"
XMP_SCALE = 1_000_000_000
XMP_TOLERANCE = 1e-6
XMP_AUTO_TOLERANCE = 1e-4

TAG_NEW_SUBFILE_TYPE = 0x00FE
TAG_IMAGE_WIDTH = 0x0100
TAG_IMAGE_LENGTH = 0x0101
TAG_COMPRESSION = 0x0103
TAG_PHOTOMETRIC = 0x0106
TAG_SUB_IFDS = 0x014A
TAG_XMP = 0x02BC
TAG_EXIF_IFD = 0x8769
TAG_MAKER_NOTE = 0x927C
TAG_CFA_REPEAT_PATTERN_DIM = 0x828D
TAG_CFA_PATTERN = 0x828E
TAG_CROP_AREA = 0x0045
TAG_NEF_INFO = 0xC7D5
TAG_NEF_INFO_0B = 0x000B

COMPRESSION_NEF = 34713
COMPRESSION_JPEG = (6, 7)
PHOTOMETRIC_CFA = 32803

TYPE_SIZES = {
    1: 1,   # BYTE
    2: 1,   # ASCII
    3: 2,   # SHORT
    4: 4,   # LONG
    5: 8,   # RATIONAL
    6: 1,   # SBYTE
    7: 1,   # UNDEFINED
    8: 2,   # SSHORT
    9: 4,   # SLONG
    10: 8,  # SRATIONAL
    11: 4,  # FLOAT
    12: 8,  # DOUBLE
    13: 4,  # IFD
    16: 8,  # LONG8
    17: 8,  # SLONG8
    18: 8,  # IFD8
}

ASPECT_ALIASES = {
    "fx": "FX",
    "full": "FX",
    "3:2": "FX",
    "32": "FX",
    "4:3": "4:3",
    "43": "4:3",
    "2.39:1": "2.39:1",
    "2.39": "2.39:1",
    "239:100": "2.39:1",
    "239": "2.39:1",
    "65:24": "65:24",
    "xpan": "65:24",
    "6524": "65:24",
}

ASPECT_RATIOS = {
    "4:3": (4, 3),
    "2.39:1": (239, 100),
    "65:24": (65, 24),
}

CROP_FIELDS = {
    "HasCrop": "has_crop",
    "CropLeft": "left",
    "CropTop": "top",
    "CropRight": "right",
    "CropBottom": "bottom",
}


class VerifyError(Exception):
    pass


class FileSource:
    def __init__(self, path: Path):
        self.path = path
        self._file = path.open("rb")
        self.size = os.fstat(self._file.fileno()).st_size

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> "FileSource":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def check(self, offset: int, length: int) -> None:
        if offset < 0 or length < 0 or offset + length > self.size:
            raise VerifyError(
                f"truncated file: need bytes {offset}..{offset + length}, "
                f"file size is {self.size}"
            )

    def read_at(self, offset: int, length: int) -> bytes:
        self.check(offset, length)
        self._file.seek(offset)
        data = self._file.read(length)
        if len(data) != length:
            raise VerifyError(
                f"short read at {offset}: wanted {length}, got {len(data)}"
            )
        return data


@dataclass(frozen=True)
class TiffContext:
    base: int
    endian: str


@dataclass(frozen=True)
class TiffEntry:
    tag: int
    type_id: int
    count: int
    field_offset: int
    context: TiffContext

    def byte_size(self) -> int:
        unit = TYPE_SIZES.get(self.type_id)
        if unit is None:
            raise VerifyError(
                f"tag 0x{self.tag:04X} has unknown TIFF type {self.type_id}"
            )
        return unit * self.count

    def span(
        self, source: FileSource, max_bytes: Optional[int] = None
    ) -> tuple[int, int]:
        size = self.byte_size()
        if max_bytes is not None and size > max_bytes:
            raise VerifyError(
                f"tag 0x{self.tag:04X} is too large: {size} > {max_bytes} bytes"
            )
        if size <= 4:
            source.check(self.field_offset, size)
            return self.field_offset, size
        rel = struct.unpack(
            self.context.endian + "I",
            source.read_at(self.field_offset, 4),
        )[0]
        absolute = self.context.base + rel
        source.check(absolute, size)
        return absolute, size

    def read(
        self, source: FileSource, max_bytes: Optional[int] = None
    ) -> bytes:
        offset, size = self.span(source, max_bytes)
        return source.read_at(offset, size)

    def uints(
        self, source: FileSource, max_count: int = 64
    ) -> list[int]:
        if self.count > max_count:
            raise VerifyError(
                f"tag 0x{self.tag:04X} has too many values: "
                f"{self.count} > {max_count}"
            )
        if self.count == 0:
            return []
        raw = self.read(source)
        if self.type_id in (1, 7):
            values = list(raw)
        elif self.type_id in (3, 8):
            values = list(struct.unpack(self.context.endian + "H" * self.count, raw))
        elif self.type_id in (4, 9, 13):
            values = list(struct.unpack(self.context.endian + "I" * self.count, raw))
        elif self.type_id in (16, 17, 18):
            values = list(struct.unpack(self.context.endian + "Q" * self.count, raw))
        else:
            raise VerifyError(
                f"tag 0x{self.tag:04X} is not an integer tag: type {self.type_id}"
            )
        return values


@dataclass
class Ifd:
    offset: int
    context: TiffContext
    entries: dict[int, list[TiffEntry]]
    next_offset: int
    role: str


def read_ifd(
    source: FileSource, context: TiffContext, offset: int, role: str
) -> Ifd:
    absolute = context.base + offset
    count = struct.unpack(
        context.endian + "H", source.read_at(absolute, 2)
    )[0]
    if count > 4096:
        raise VerifyError(f"implausible IFD entry count {count} at 0x{absolute:X}")
    body = source.read_at(absolute + 2, 12 * count + 4)
    entries: dict[int, list[TiffEntry]] = {}
    for index in range(count):
        start = 12 * index
        tag, type_id, value_count = struct.unpack_from(
            context.endian + "HHI", body, start
        )
        entry = TiffEntry(
            tag=tag,
            type_id=type_id,
            count=value_count,
            field_offset=absolute + 2 + start + 8,
            context=context,
        )
        entries.setdefault(tag, []).append(entry)
    next_offset = struct.unpack_from(
        context.endian + "I", body, 12 * count
    )[0]
    return Ifd(absolute, context, entries, next_offset, role)


def _pointer_values(source: FileSource, entry: TiffEntry, limit: int) -> list[int]:
    return [value for value in entry.uints(source, limit) if value]


def collect_ifds(source: FileSource, root: TiffContext) -> list[Ifd]:
    root_offset = struct.unpack(
        root.endian + "I", source.read_at(4, 4)
    )[0]
    if not root_offset:
        raise VerifyError("TIFF header has no IFD0")
    queue: list[tuple[TiffContext, int, str]] = [
        (root, root_offset, "ifd0")
    ]
    seen: set[tuple[int, str, int]] = set()
    ifds: list[Ifd] = []
    while queue and len(ifds) < 64:
        context, offset, role = queue.pop(0)
        key = (context.base, context.endian, offset)
        if offset == 0 or key in seen:
            continue
        seen.add(key)
        ifd = read_ifd(source, context, offset, role)
        ifds.append(ifd)
        if ifd.next_offset:
            queue.append((context, ifd.next_offset, role + ".next"))
        for entry in ifd.entries.get(TAG_SUB_IFDS, ()):
            for index, child in enumerate(
                _pointer_values(source, entry, 64)
            ):
                queue.append(
                    (context, child, f"{role}.subifd{index}")
                )
        for entry in ifd.entries.get(TAG_EXIF_IFD, ()):
            for child in _pointer_values(source, entry, 1):
                queue.append((context, child, role + ".exif"))
    if not ifds:
        raise VerifyError("no readable TIFF IFD found")
    return ifds


def _first_uint(
    source: FileSource, ifd: Ifd, tag: int
) -> Optional[int]:
    for entry in ifd.entries.get(tag, ()):
        values = entry.uints(source, 1)
        if values:
            return values[0]
    return None


@dataclass(frozen=True)
class RawImage:
    ifd_offset: int
    role: str
    width: int
    height: int
    compression: Optional[int]
    photometric: Optional[int]
    new_subfile_type: Optional[int]
    has_cfa: bool


def select_raw_image(source: FileSource, ifds: list[Ifd]) -> RawImage:
    candidates: list[RawImage] = []
    for ifd in ifds:
        width = _first_uint(source, ifd, TAG_IMAGE_WIDTH)
        height = _first_uint(source, ifd, TAG_IMAGE_LENGTH)
        if not width or not height:
            continue
        candidates.append(
            RawImage(
                ifd_offset=ifd.offset,
                role=ifd.role,
                width=width,
                height=height,
                compression=_first_uint(source, ifd, TAG_COMPRESSION),
                photometric=_first_uint(source, ifd, TAG_PHOTOMETRIC),
                new_subfile_type=_first_uint(
                    source, ifd, TAG_NEW_SUBFILE_TYPE
                ),
                has_cfa=(
                    TAG_CFA_PATTERN in ifd.entries
                    or TAG_CFA_REPEAT_PATTERN_DIM in ifd.entries
                ),
            )
        )
    if not candidates:
        raise VerifyError("no TIFF IFD declares ImageWidth/ImageLength")

    def score(candidate: RawImage) -> tuple[int, ...]:
        raw_evidence = (
            candidate.compression == COMPRESSION_NEF
            or candidate.photometric == PHOTOMETRIC_CFA
            or candidate.has_cfa
        )
        non_reduced = (
            candidate.new_subfile_type is None
            or (candidate.new_subfile_type & 1) == 0
        )
        is_jpeg = candidate.compression in COMPRESSION_JPEG
        tier = 2 if raw_evidence else (1 if non_reduced and not is_jpeg else 0)
        return (
            tier,
            int(candidate.compression == COMPRESSION_NEF),
            int(candidate.photometric == PHOTOMETRIC_CFA),
            int(candidate.has_cfa),
            int(non_reduced),
            int(not is_jpeg),
            candidate.width * candidate.height,
            -candidate.ifd_offset,
        )

    return max(candidates, key=score)


def _parse_nikon_block(
    source: FileSource, start: int, size: int, label: str
) -> Ifd:
    if size < 18:
        raise VerifyError(f"{label} block is too small ({size} bytes)")
    header = source.read_at(start, 18)
    if header[:6] != b"Nikon\x00":
        raise VerifyError(f"{label} block lacks the Nikon signature")
    byte_order = header[10:12]
    if byte_order == b"II":
        endian = "<"
    elif byte_order == b"MM":
        endian = ">"
    else:
        raise VerifyError(
            f"{label} embedded TIFF header has unknown byte order at +10"
        )
    if struct.unpack_from(endian + "H", header, 12)[0] != 42:
        raise VerifyError(
            f"{label} embedded TIFF header has a bad magic at +12"
        )
    ifd_offset = struct.unpack_from(endian + "I", header, 14)[0]
    if ifd_offset < 8 or 10 + ifd_offset + 6 > size:
        raise VerifyError(
            f"{label} embedded IFD offset {ifd_offset} is outside the block"
        )
    context = TiffContext(base=start + 10, endian=endian)
    return read_ifd(source, context, ifd_offset, label)


def _decode_crop_entry(source: FileSource, entry: TiffEntry) -> tuple[int, ...]:
    raw = entry.read(source, 64)
    if entry.type_id == 3 and entry.count >= 4:
        return struct.unpack_from(entry.context.endian + "4H", raw)
    if entry.type_id in (1, 7) and len(raw) >= 8:
        return struct.unpack_from(entry.context.endian + "4H", raw)
    raise VerifyError(
        "MakerNote tag 0x0045 must be SHORT[4] or an 8-byte byte block"
    )


def _find_tagged_rects(
    source: FileSource,
    ifds: list[Ifd],
    outer_tag: int,
    inner_tag: int,
    label: str,
) -> tuple[int, int, int, int]:
    found: list[tuple[int, int, int, int]] = []
    failures: list[str] = []
    for ifd in ifds:
        for entry in ifd.entries.get(outer_tag, ()):
            try:
                start, size = entry.span(source)
                block = _parse_nikon_block(source, start, size, label)
                inner_entries = block.entries.get(inner_tag, ())
                if not inner_entries:
                    failures.append(
                        f"{label} has no tag 0x{inner_tag:04X}"
                    )
                for inner in inner_entries:
                    rect = tuple(_decode_crop_entry(source, inner))
                    if rect not in found:
                        found.append(rect)
            except VerifyError as exc:
                failures.append(str(exc))
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise VerifyError(
            f"conflicting {label} tag 0x{inner_tag:04X} values: {found}"
        )
    detail = failures[-1] if failures else f"{label} not found"
    raise VerifyError(
        f"{label} tag 0x{inner_tag:04X} not found: {detail}"
    )


def find_crop_area(source: FileSource, ifds: list[Ifd]) -> tuple[int, int, int, int]:
    return _find_tagged_rects(
        source, ifds, TAG_MAKER_NOTE, TAG_CROP_AREA, "MakerNote"
    )


@dataclass(frozen=True)
class Info0B:
    version: bytes
    rect: tuple[int, int, int, int]
    stored_crc: int
    computed_crc: int

    @property
    def crc_ok(self) -> bool:
        return self.stored_crc == self.computed_crc


def crc16_ccitt_false(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (
                ((crc << 1) ^ 0x1021) & 0xFFFF
                if crc & 0x8000
                else (crc << 1) & 0xFFFF
            )
    return crc


def find_nef_info_0b(source: FileSource, ifds: list[Ifd]) -> Info0B:
    found: list[Info0B] = []
    failures: list[str] = []
    for ifd in ifds:
        for entry in ifd.entries.get(TAG_NEF_INFO, ()):
            try:
                start, size = entry.span(source)
                block = _parse_nikon_block(source, start, size, "NEFInfo")
                inner_entries = block.entries.get(TAG_NEF_INFO_0B, ())
                if not inner_entries:
                    failures.append("NEFInfo has no tag 0x000B")
                for inner in inner_entries:
                    raw = inner.read(source, 64)
                    if len(raw) < 14:
                        raise VerifyError(
                            f"NEFInfo 0x000B is too small ({len(raw)} bytes)"
                        )
                    rect = struct.unpack_from(
                        inner.context.endian + "4H", raw, 4
                    )
                    stored = struct.unpack_from(
                        inner.context.endian + "H", raw, 12
                    )[0]
                    computed = crc16_ccitt_false(raw[:12])
                    record = Info0B(
                        version=raw[:4],
                        rect=rect,
                        stored_crc=stored,
                        computed_crc=computed,
                    )
                    if record not in found:
                        found.append(record)
            except VerifyError as exc:
                failures.append(str(exc))
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise VerifyError(
            f"conflicting NEFInfo 0x000B records found ({len(found)})"
        )
    detail = failures[-1] if failures else "NEFInfo not found"
    raise VerifyError(f"NEFInfo 0x000B not found: {detail}")


@dataclass
class XmpCrop:
    has_crop: Optional[bool] = None
    left: Optional[float] = None
    top: Optional[float] = None
    right: Optional[float] = None
    bottom: Optional[float] = None

    @property
    def has_coords(self) -> bool:
        return any(
            value is not None
            for value in (self.left, self.top, self.right, self.bottom)
        )

    @property
    def has_any(self) -> bool:
        return self.has_crop is not None or self.has_coords

    def coords(self) -> tuple[Optional[float], ...]:
        return (self.left, self.top, self.right, self.bottom)


def _parse_bool(text: str) -> bool:
    value = text.strip().lower()
    if value in ("true", "1", "yes"):
        return True
    if value in ("false", "0", "no"):
        return False
    raise VerifyError(f"invalid XMP boolean value {text!r}")


def _parse_fraction(text: str) -> float:
    value = float(text.strip())
    if not math.isfinite(value) or value < 0.0 or value > 1.0:
        raise VerifyError(f"XMP crop coordinate out of range: {text!r}")
    return value


def _merge_xmp_value(xmp: XmpCrop, name: str, raw: str) -> None:
    attribute = CROP_FIELDS.get(name)
    if attribute is None:
        return
    value: bool | float
    if name == "HasCrop":
        value = _parse_bool(raw)
        current = xmp.has_crop
        if current is not None and current != value:
            raise VerifyError("conflicting XMP crs:HasCrop values")
        xmp.has_crop = value
        return
    value = _parse_fraction(raw)
    current = getattr(xmp, attribute)
    if current is not None and abs(current - value) > 1e-9:
        raise VerifyError(f"conflicting XMP crs:{name} values")
    setattr(xmp, attribute, value)


def _xmp_root_bytes(raw: bytes) -> bytes:
    for opening, closing in (
        (b"<x:xmpmeta", b"</x:xmpmeta>"),
        (b"<xmpmeta", b"</xmpmeta>"),
        (b"<rdf:RDF", b"</rdf:RDF>"),
    ):
        start = raw.find(opening)
        end = raw.rfind(closing)
        if start >= 0 and end > start:
            return raw[start:end + len(closing)]
    stripped = raw.strip(b" \t\r\n\x00")
    if not stripped:
        return b""
    if b"<" not in stripped:
        raise VerifyError("XMP tag does not contain XML")
    return stripped


def parse_xmp_packet(raw: bytes) -> XmpCrop:
    root_bytes = _xmp_root_bytes(raw)
    if not root_bytes:
        return XmpCrop()
    try:
        root = ET.fromstring(root_bytes)
    except ET.ParseError as exc:
        raise VerifyError(f"invalid embedded XMP XML: {exc}") from exc
    xmp = XmpCrop()
    namespace = "{" + XMP_NS + "}"
    for element in root.iter():
        for key, value in element.attrib.items():
            if key.startswith(namespace):
                _merge_xmp_value(xmp, key[len(namespace):], value)
        if element.tag.startswith(namespace):
            name = element.tag[len(namespace):]
            if name in CROP_FIELDS and element.text:
                _merge_xmp_value(xmp, name, element.text)
    return xmp


def _merge_xmp_packets(target: XmpCrop, other: XmpCrop) -> None:
    if other.has_crop is not None:
        if target.has_crop is not None and target.has_crop != other.has_crop:
            raise VerifyError("conflicting XMP crs:HasCrop values")
        target.has_crop = other.has_crop
    for name, attribute in CROP_FIELDS.items():
        if name == "HasCrop":
            continue
        value = getattr(other, attribute)
        if value is None:
            continue
        current = getattr(target, attribute)
        if current is not None and abs(current - value) > 1e-9:
            raise VerifyError(f"conflicting XMP crs:{name} values")
        setattr(target, attribute, value)


def find_xmp_crop(source: FileSource, ifds: list[Ifd]) -> XmpCrop:
    merged = XmpCrop()
    for ifd in ifds:
        for entry in ifd.entries.get(TAG_XMP, ()):
            raw = entry.read(source, 16 * 1024 * 1024)
            _merge_xmp_packets(merged, parse_xmp_packet(raw))
    return merged


def normalize_aspect(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    key = value.strip().lower().replace(" ", "")
    if key in ("", "auto"):
        return None
    if key not in ASPECT_ALIASES:
        supported = "auto, FX, 4:3, 2.39:1, 65:24"
        raise ValueError(f"unsupported aspect {value!r}; choose {supported}")
    return ASPECT_ALIASES[key]


def _round_edge(numerator: int, denominator: int) -> int:
    return (2 * numerator * XMP_SCALE + denominator) // (2 * denominator)


def expected_xmp_crop(aspect: str) -> tuple[float, float, float, float]:
    if aspect == "FX":
        return 0.0, 0.0, 1.0, 1.0
    numerator, denominator = ASPECT_RATIOS[aspect]
    source_width = FULL_WIDTH * denominator
    target_width = FULL_HEIGHT * numerator
    if source_width > target_width:
        left = _round_edge(
            source_width - target_width, source_width * 2
        )
        return (
            left / XMP_SCALE,
            0.0,
            (XMP_SCALE - left) / XMP_SCALE,
            1.0,
        )
    if source_width < target_width:
        top = _round_edge(
            target_width - source_width, target_width * 2
        )
        return (
            0.0,
            top / XMP_SCALE,
            1.0,
            (XMP_SCALE - top) / XMP_SCALE,
        )
    return 0.0, 0.0, 1.0, 1.0


def _infer_aspect(xmp: XmpCrop) -> str:
    if not xmp.has_coords:
        if xmp.has_crop is True:
            raise VerifyError(
                "cannot infer aspect: XMP has crs:HasCrop=True but no crs:Crop*"
            )
        return "FX"
    coords = xmp.coords()
    if any(value is None for value in coords):
        raise VerifyError(
            "cannot infer aspect: incomplete XMP crs:Crop* fields"
        )
    best_aspect = "FX"
    best_error = max(
        abs(value - expected)
        for value, expected in zip(coords, expected_xmp_crop("FX"))
    )
    for aspect in ASPECT_RATIOS:
        error = max(
            abs(value - expected)
            for value, expected in zip(coords, expected_xmp_crop(aspect))
        )
        if error < best_error:
            best_aspect, best_error = aspect, error
    if best_error > XMP_AUTO_TOLERANCE:
        raise VerifyError(
            "cannot infer aspect: XMP crop matches no supported format"
        )
    return best_aspect


def _validate_xmp(
    xmp: Optional[XmpCrop], aspect: str
) -> list[str]:
    errors: list[str] = []
    if xmp is None:
        xmp = XmpCrop()
    expected = expected_xmp_crop(aspect)
    coords = xmp.coords()
    if aspect == "FX":
        if xmp.has_crop is True:
            errors.append("XMP crs:HasCrop is True for FX")
        if xmp.has_coords:
            if any(value is None for value in coords):
                errors.append("XMP crs:Crop* fields are incomplete for FX")
            else:
                for name, value, target in zip(
                    ("CropLeft", "CropTop", "CropRight", "CropBottom"),
                    coords,
                    expected,
                ):
                    if abs(value - target) > XMP_TOLERANCE:
                        errors.append(
                            f"XMP crs:{name}={value:.9f}, expected {target:.9f} for FX"
                        )
        return errors

    if xmp.has_crop is not True:
        errors.append(
            f"XMP crs:HasCrop is not True for {aspect}"
        )
    if any(value is None for value in coords):
        errors.append(f"XMP crs:Crop* fields are missing or incomplete for {aspect}")
        return errors
    for name, value, target in zip(
        ("CropLeft", "CropTop", "CropRight", "CropBottom"),
        coords,
        expected,
    ):
        if abs(value - target) > XMP_TOLERANCE:
            errors.append(
                f"XMP crs:{name}={value:.9f}, expected {target:.9f} for {aspect}"
            )
    return errors


def _format_rect(rect: Optional[tuple[int, ...]]) -> str:
    if rect is None:
        return "missing"
    return ",".join(str(value) for value in rect)


@dataclass
class VerificationResult:
    path: Path
    ok: bool
    aspect: Optional[str]
    raw: Optional[RawImage] = None
    crop45: Optional[tuple[int, int, int, int]] = None
    info0b: Optional[Info0B] = None
    xmp: Optional[XmpCrop] = None
    errors: list[str] = field(default_factory=list)


def verify_nef(
    path: Path, aspect: Optional[str] = "auto"
) -> VerificationResult:
    requested = normalize_aspect(aspect)
    errors: list[str] = []
    raw: Optional[RawImage] = None
    crop45: Optional[tuple[int, int, int, int]] = None
    info0b: Optional[Info0B] = None
    xmp: Optional[XmpCrop] = None
    try:
        with FileSource(Path(path)) as source:
            if source.size < 8:
                raise VerifyError("file is too small to be a NEF")
            header = source.read_at(0, 8)
            if header[:2] == b"II":
                endian = "<"
            elif header[:2] == b"MM":
                endian = ">"
            else:
                raise VerifyError("not a TIFF/NEF file: bad byte-order marker")
            if struct.unpack_from(endian + "H", header, 2)[0] != 42:
                raise VerifyError("not a TIFF/NEF file: bad TIFF magic")
            root = TiffContext(base=0, endian=endian)
            ifds = collect_ifds(source, root)

            try:
                raw = select_raw_image(source, ifds)
            except VerifyError as exc:
                errors.append(str(exc))
            try:
                crop45 = find_crop_area(source, ifds)
            except VerifyError as exc:
                errors.append(str(exc))
            try:
                info0b = find_nef_info_0b(source, ifds)
            except VerifyError as exc:
                errors.append(str(exc))
            try:
                xmp = find_xmp_crop(source, ifds)
            except VerifyError as exc:
                errors.append(str(exc))
    except (OSError, VerifyError) as exc:
        return VerificationResult(
            path=Path(path),
            ok=False,
            aspect=requested,
            errors=errors + [str(exc)],
        )

    chosen = requested
    if chosen is None:
        try:
            chosen = _infer_aspect(xmp or XmpCrop())
        except VerifyError as exc:
            errors.append(str(exc))

    if raw is not None and (raw.width, raw.height) != (FULL_WIDTH, FULL_HEIGHT):
        errors.append(
            f"NEF raw dimensions are {raw.width}x{raw.height}, "
            f"expected {FULL_WIDTH}x{FULL_HEIGHT} (IFD 0x{raw.ifd_offset:X})"
        )
    if crop45 is not None and crop45 != FULL_RECT:
        errors.append(
            f"MakerNote 0x0045 is {_format_rect(crop45)}, "
            f"expected {_format_rect(FULL_RECT)}"
        )
    if info0b is not None:
        if info0b.rect != FULL_RECT:
            errors.append(
                f"NEFInfo 0x000B is {_format_rect(info0b.rect)}, "
                f"expected {_format_rect(FULL_RECT)}"
            )
        if not info0b.crc_ok:
            errors.append(
                f"NEFInfo 0x000B CRC mismatch: stored 0x{info0b.stored_crc:04X}, "
                f"computed 0x{info0b.computed_crc:04X}"
            )
    if chosen is not None:
        errors.extend(_validate_xmp(xmp, chosen))

    return VerificationResult(
        path=Path(path),
        ok=not errors,
        aspect=chosen,
        raw=raw,
        crop45=crop45,
        info0b=info0b,
        xmp=xmp,
        errors=errors,
    )


def format_result(result: VerificationResult) -> str:
    status = "PASS" if result.ok else "FAIL"
    raw_text = (
        f"{result.raw.width}x{result.raw.height}@0x{result.raw.ifd_offset:X}"
        if result.raw is not None
        else "missing"
    )
    lines = [
        f"{status} {result.path} aspect={result.aspect or 'unknown'} raw={raw_text}"
    ]
    if result.crop45 is not None or result.info0b is not None:
        info = result.info0b
        info_text = (
            f"{_format_rect(info.rect)} crc=0x{info.stored_crc:04X}"
            f"({'ok' if info.crc_ok else 'bad'})"
            if info is not None
            else "missing"
        )
        lines.append(
            f"  tag 0x0045={_format_rect(result.crop45)} "
            f"NEFInfo 0x000B={info_text}"
        )
    if result.xmp is not None and result.xmp.has_any:
        xmp = result.xmp
        coords = ",".join(
            "missing" if value is None else f"{value:.9f}"
            for value in xmp.coords()
        )
        lines.append(
            f"  xmp HasCrop={xmp.has_crop} CropLeft,Top,Right,Bottom={coords}"
        )
    for error in result.errors:
        lines.append(f"  - {error}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Z6III wide-crop RAW-uncropped NEF metadata offline."
    )
    parser.add_argument(
        "paths", nargs="+", type=Path, help="NEF file(s) to inspect read-only"
    )
    parser.add_argument(
        "--aspect",
        "-a",
        default="auto",
        help="auto, FX, 4:3, 2.39:1, or 65:24",
    )
    args = parser.parse_args(argv)
    try:
        requested = normalize_aspect(args.aspect)
    except ValueError as exc:
        parser.error(str(exc))

    failed = False
    for path in args.paths:
        try:
            result = verify_nef(path, requested)
        except (OSError, VerifyError) as exc:
            result = VerificationResult(
                path=path,
                ok=False,
                aspect=requested,
                errors=[str(exc)],
            )
        print(format_result(result))
        if not result.ok:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
