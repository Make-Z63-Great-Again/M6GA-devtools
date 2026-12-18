#!/usr/bin/env python3
"""Read character coverage from the documented Z63-Ultra HIF writer subset."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from struct import Struct
import sys
import unicodedata
from collections.abc import Sequence

MANIFEST_SCHEMA = "fenestra-hif-coverage/v1"
MAX_BYTES = 4 * 1024 * 1024  # Z63-Ultra zh_font_loader.h
MAX_REL = 60000            # Z63-Ultra ttf2hif.py (writer limit)
HEADER_BYTES = 52
TAG = b"hif\x01\x00\x02"
U8 = Struct("<B")
U16 = Struct("<H")
OFFSETS = Struct("<III")
CMAP_ROW = Struct("<HHH")
LOCA_CHUNK = Struct("<HIH")
# Supported structural fields from the writer and its simple stock-PUA parser.
SIMPLE_FLAGS = 0x07FA
UI_FORBIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})


class HIFError(ValueError):
    """Malformed or unsupported input."""


@dataclass(frozen=True)
class Coverage:
    codepoints: tuple[int, ...]
    excluded_ui: int
    excluded_blank: int
    digest: str

    def manifest(self) -> dict:
        return {
            "schema": MANIFEST_SCHEMA,
            "source": (
                "Z63-Ultra HIF 1.0.2 writer subset; SHA-256=" + self.digest
                + f"; Unicode {unicodedata.unidata_version}"
                + f"; excluded UI-incompatible mappings={self.excluded_ui}"
                + f"; excluded blank non-space mappings={self.excluded_blank}"
            ),
            "glyphs": [point(cp) for cp in self.codepoints],
        }


def point(cp: int) -> str:
    return f"U+{cp:04X}"


class Reader:
    """A cursor bounded by a single table or record."""

    def __init__(self, data: bytes, start: int, end: int, label: str):
        self.data = data
        self.pos = start
        self.end = end
        self.label = label

    def consume(self, size: int) -> int:
        if not 0 <= size <= self.end - self.pos:
            raise HIFError(f"{self.label}: truncated at byte {self.pos} (need {size})")
        start = self.pos
        self.pos += size
        return start

    def read(self, fmt: Struct) -> tuple[int, ...]:
        return fmt.unpack_from(self.data, self.consume(fmt.size))

    def finish(self) -> None:
        if self.pos != self.end:
            raise HIFError(f"{self.label}: {self.end - self.pos} unexpected trailing byte(s)")


def cmap_entries(data: bytes, start: int, end: int) -> list[int]:
    r = Reader(data, start, end, "cmap")
    (rows,) = r.read(U16)
    if rows < 2 or rows * CMAP_ROW.size != end - r.pos:
        raise HIFError("cmap: expected dummy plus at least one range, with exact table size")
    if r.read(CMAP_ROW) != (0, 0, 0):
        raise HIFError("cmap: missing all-zero initial dummy")
    codepoints: list[int] = []
    prev_end = 0
    for _ in range(1, rows):
        cp, gid, count = r.read(CMAP_ROW)
        cp_end = cp + count
        if count == 0 or cp < prev_end or cp_end > 0x10000:
            raise HIFError("cmap: empty, overlapping, unsorted or out-of-BMP range")
        if gid != len(codepoints) + 1 or gid + count > 0x10000:
            raise HIFError("cmap: expected consecutive glyph IDs after .notdef (gid 0)")
        for value in range(cp, cp_end):
            if 0xD800 <= value <= 0xDFFF or 0xFDD0 <= value <= 0xFDEF or value >= 0xFFFE:
                raise HIFError(f"cmap: invalid Unicode scalar or noncharacter {point(value)}")
            codepoints.append(value)
        prev_end = cp_end
    return codepoints


def glyph_offsets(data: bytes, start: int, glyf: int, count: int) -> list[int]:
    r = Reader(data, start, glyf, "loca")
    (chunks,) = r.read(U16)
    if not 1 <= chunks <= count:
        raise HIFError("loca: invalid chunk count")
    offsets: list[int] = []
    for _ in range(chunks):
        first_gid, base, size = r.read(LOCA_CHUNK)
        if first_gid != len(offsets) or not 1 <= size <= count - first_gid:
            raise HIFError("loca: broken glyph ID continuity or invalid chunk size")
        for idx in range(size):
            (rel,) = r.read(U16)
            if (idx == 0 and rel != 0) or rel > MAX_REL:
                raise HIFError("loca: invalid relative offset")
            offset = glyf + base + rel
            if offset >= len(data) or (offsets and offset <= offsets[-1]):
                raise HIFError("loca: glyph offsets out of bounds or not strictly increasing")
            offsets.append(offset)
    r.finish()
    if len(offsets) != count or offsets[0] != glyf:
        raise HIFError("loca: does not cover .notdef and every mapped glyph")
    return offsets + [len(data)]


def has_outline(data: bytes, start: int, end: int, gid: int) -> bool:
    r = Reader(data, start, end, f"glyf[{gid}]")
    (flags,) = r.read(U16)
    if flags & ~SIMPLE_FLAGS:
        raise HIFError(f"{r.label}: unsupported composite or unknown flags 0x{flags:04X}")
    contours = r.read(U16)[0] if flags & 2 else 0
    if flags & 2 and contours == 0:
        raise HIFError(f"{r.label}: contour flag set with zero contours")
    if not flags & 8:
        for shift in (7, 5):   # explicit horizontal / vertical advance
            if (flags >> shift) & 3 == 3:
                r.consume(2)
        r.consume(8 if flags & 0x400 else 12)
        if flags & 0x200:
            r.consume(2)
    if contours:
        (points,) = r.read(U16)
        if points < contours:
            raise HIFError(f"{r.label}: fewer points than contours")
        endpoint_format = U8 if points <= 255 else U16
        prev = -1
        for _ in range(contours - 1):
            (endpoint,) = r.read(endpoint_format)
            if not prev < endpoint < points - 1:
                raise HIFError(f"{r.label}: invalid contour endpoints")
            prev = endpoint
        r.consume((points + 7) // 8)  # packed on-curve flags
        (runs,) = r.read(U16)
        if not 1 <= runs <= points:
            raise HIFError(f"{r.label}: invalid coordinate-run count")
        controls = r.consume(runs)
        n = size = 0
        for ctrl in memoryview(data)[controls:controls + runs]:
            length = (ctrl & 0x3F) + 1
            n += length
            size += length * (4 - bool(ctrl & 0x80) - bool(ctrl & 0x40))
        if n != points:
            raise HIFError(f"{r.label}: coordinate runs do not match point count")
        r.consume(size)
    r.finish()
    return bool(contours)


def parse_hif(data: bytes) -> Coverage:
    """Validate the documented writer subset before emitting any coverage."""
    if not HEADER_BYTES <= len(data) <= MAX_BYTES:
        raise HIFError(f"input size must be between {HEADER_BYTES} and {MAX_BYTES} bytes")
    if data[:6] != TAG:
        raise HIFError("unsupported format: expected Nikon font HIF v1.0.2 (not HEIF photo)")
    if U16.unpack_from(data, 6)[0] != 0:
        raise HIFError("unsupported HIF flags: only flags=0 with direct BMP cmap is documented here")
    cmap, loca, glyf = OFFSETS.unpack_from(data, 0x28)
    if not cmap == HEADER_BYTES < loca < glyf < len(data):
        raise HIFError("expected a 52-byte header and strictly ordered, in-bounds tables")
    codepoints = cmap_entries(data, cmap, loca)
    offsets = glyph_offsets(data, loca, glyf, len(codepoints) + 1)
    if not has_outline(data, offsets[0], offsets[1], 0):
        raise HIFError("glyf[0]: missing .notdef outline")
    accepted: list[int] = []
    excluded_ui = excluded_blank = 0
    for gid, cp in enumerate(codepoints, 1):
        outlined = has_outline(data, offsets[gid], offsets[gid + 1], gid)
        category = unicodedata.category(chr(cp))
        if cp == 0xFFFD or category in UI_FORBIDDEN:
            excluded_ui += 1
        elif not outlined and category != "Zs":
            excluded_blank += 1
        else:
            accepted.append(cp)
    if not accepted:
        raise HIFError("cmap: no usable glyph coverage after filtering")
    return Coverage(tuple(accepted), excluded_ui, excluded_blank, sha256(data).hexdigest())


def read_file(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise HIFError("expected a regular file")
        if info.st_size > MAX_BYTES:
            raise HIFError(f"input exceeds {MAX_BYTES} bytes")
        return stream.read(MAX_BYTES + 1)


def main(argv: Sequence[str] | None = None) -> int:
    cli = argparse.ArgumentParser(
        description="Read coverage from the Z63-Ultra HIF 1.0.2 flags=0 writer subset.")
    cli.add_argument("input", type=Path, help="local font resource; emits manifest on stdout")
    args = cli.parse_args(argv)
    try:
        result = parse_hif(read_file(args.input))
    except (OSError, HIFError) as exc:
        print(f"hif_reader: {exc}", file=sys.stderr)
        return 2
    if result.excluded_ui or result.excluded_blank:
        print(f"hif_reader: omitted {result.excluded_ui} UI-incompatible and "
              f"{result.excluded_blank} blank non-space mappings", file=sys.stderr)
    print(json.dumps(result.manifest(), ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
