"""Independent synthetic byte fixtures for the documented writer subset."""

from __future__ import annotations

from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
from hashlib import sha256
import json
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import hif_reader as hif

CLI = Path(__file__).resolve().parents[1] / "tools" / "hif_reader.py"
# Simple whitespace: default advance, no contours, six signed bearings.
BLANK = b"\x10\x00" + bytes(12)
# Tiny synthetic triangle: one contour, 3 points, packed on-curve bits, a
# coordinate run of 3 int8/int8 pairs. This is not a stock camera glyph.
TRIANGLE = bytes.fromhex("12 00 01 00 00 00 00 00 00 00 00 00 00 00 00 00 "
                         "03 00 07 01 00 C2 00 00 03 00 FD 03")
DEFAULT_ROWS = [(0, 0, 0), (0x20, 1, 1), (0x41, 2, 1), (0x4E2D, 3, 1)]
DEFAULT_GLYPHS = [TRIANGLE, BLANK, TRIANGLE, TRIANGLE]


def file_bytes(rows=None, glyphs=None, chunks=None, version=2, flags=0):
    """Encode coverage test inputs; overrides can construct broken files."""
    rows = DEFAULT_ROWS if rows is None else rows
    glyphs = DEFAULT_GLYPHS if glyphs is None else glyphs
    cmap = struct.pack("<H", len(rows)) + b"".join(struct.pack("<HHH", *row) for row in rows)
    if chunks is None:
        offsets = []
        pos = 0
        for glyph in glyphs:
            offsets.append(pos)
            pos += len(glyph)
        chunks = [(0, 0, offsets)]
    loca = bytearray(struct.pack("<H", len(chunks)))
    for first, base, offsets in chunks:
        loca.extend(struct.pack("<HIH", first, base, len(offsets)))
        for off in offsets:
            loca.extend(struct.pack("<H", off))
    header = (
        b"hif\x01\x00" + bytes([version]) + struct.pack("<H", flags)
        + bytes(32)
        + struct.pack("<III", 52, 52 + len(cmap), 52 + len(cmap) + len(loca))
    )
    return header + cmap + loca + b"".join(glyphs)


def change(data, offset, replacement):
    return data[:offset] + replacement + data[offset + len(replacement):]


class ReaderTests(unittest.TestCase):
    def test_manifest_matches_linter_schema_and_hash(self):
        data = file_bytes()
        manifest = hif.parse_hif(data).manifest()
        self.assertEqual(set(manifest), {"schema", "source", "glyphs"})
        self.assertEqual(manifest["schema"], "fenestra-hif-coverage/v1")
        self.assertEqual(manifest["glyphs"], ["U+0020", "U+0041", "U+4E2D"])
        self.assertIn(sha256(data).hexdigest(), manifest["source"])
        self.assertTrue(manifest["source"].isprintable())

    def test_range_expansion_is_sorted_and_private_use_is_kept(self):
        rows = [(0, 0, 0), (0x41, 1, 2), (0x4E2D, 3, 1), (0xE78D, 4, 1)]
        result = hif.parse_hif(file_bytes(rows=rows, glyphs=[TRIANGLE] * 5))
        self.assertEqual(result.codepoints, (0x41, 0x42, 0x4E2D, 0xE78D))

    def test_multiple_chunks_are_consecutive(self):
        rows = [(0, 0, 0), (0x41, 1, 3)]
        width = len(TRIANGLE)
        chunks = [(0, 0, [0, width]), (2, width * 2, [0, width])]
        data = file_bytes(rows=rows, glyphs=[TRIANGLE] * 4, chunks=chunks)
        self.assertEqual(hif.parse_hif(data).codepoints, (0x41, 0x42, 0x43))

    def test_variable_width_glyph_payload_records(self):
        # Space uses explicit horizontal advance; the other glyph carries
        # abbreviated bearings, 2 contours and both int16 deltas per point.
        space = b"\x90\x01\x90\x01" + bytes(12)
        outlined = (struct.pack("<HH", 0x0412, 2) + bytes(8)
                    + struct.pack("<HBBH", 4, 1, 15, 1) + b"\x03" + bytes(16))
        font = file_bytes(glyphs=[TRIANGLE, space, outlined, TRIANGLE])
        self.assertEqual(hif.parse_hif(font).codepoints, (32, 65, 0x4E2D))

    def test_256_outline_points_use_16_bit_contour_endpoints(self):
        prefix = struct.pack("<HH", 0x12, 2) + bytes(12)
        four_runs = bytes([0xFF] * 4) + bytes(256 * 2)
        large = prefix + struct.pack("<HH", 256, 127) + bytes(32) + struct.pack("<H", 4) + four_runs
        font = file_bytes(glyphs=[TRIANGLE, BLANK, large, TRIANGLE])
        self.assertEqual(hif.parse_hif(font).codepoints, (32, 65, 0x4E2D))

    def test_blank_visible_mapping_and_non_ui_codepoints_are_not_coverage(self):
        rows = [(0, 0, 0), (0, 1, 1), (32, 2, 1), (65, 3, 1),
                (0x200B, 4, 1), (0x2028, 5, 2), (0x3000, 7, 1), (0xFFFD, 8, 1)]
        data = file_bytes(rows=rows, glyphs=[TRIANGLE] + [BLANK] * 8)
        result = hif.parse_hif(data)
        self.assertEqual(result.codepoints, (32, 0x3000))
        self.assertEqual(result.excluded_ui, 5)
        self.assertEqual(result.excluded_blank, 1)

    def test_no_usable_coverage_rejected(self):
        rows = [(0, 0, 0), (0xFFFD, 1, 1)]
        with self.assertRaisesRegex(hif.HIFError, "no usable glyph"):
            hif.parse_hif(file_bytes(rows=rows, glyphs=[TRIANGLE, TRIANGLE]))

    def test_truncation_at_every_byte_fails_closed(self):
        data = file_bytes()
        for index in range(len(data)):
            with self.subTest(index=index), self.assertRaises(hif.HIFError):
                hif.parse_hif(data[:index])

    def test_rejects_heif_and_unknown_versions(self):
        for data in (b"\x00\x00\x00\x18ftypheic" + bytes(52),
                     file_bytes(version=1), file_bytes(version=3),
                     change(file_bytes(), 3, b"\x02"), change(file_bytes(), 4, b"\x01")):
            with self.subTest(prefix=data[:8]), self.assertRaisesRegex(hif.HIFError, "unsupported format"):
                hif.parse_hif(data)

    def test_rejects_flags_including_stock_multicmap_and_reserved(self):
        for flags in (1, 2, 4, 6, 0x8000):
            with self.subTest(flags=flags), self.assertRaisesRegex(hif.HIFError, "unsupported HIF flags"):
                hif.parse_hif(file_bytes(flags=flags))

    def test_rejects_bad_header_offsets(self):
        data = file_bytes()
        for index, offset in ((0x28, 51), (0x28, 53), (0x2C, 52),
                              (0x30, 52), (0x30, len(data)), (0x30, 0xFFFFFFFF)):
            with self.subTest(index=index, offset=offset), self.assertRaisesRegex(hif.HIFError, "ordered"):
                hif.parse_hif(change(data, index, struct.pack("<I", offset)))

    def test_cmap_count_mismatch(self):
        data = file_bytes()
        for size in (0, 1, 3, 5, 65535):
            with self.subTest(size=size), self.assertRaisesRegex(hif.HIFError, "exact table size"):
                hif.parse_hif(change(data, 52, struct.pack("<H", size)))

    def test_cmap_dummy_must_be_zero(self):
        bad = [(32, 0, 0)] + DEFAULT_ROWS[1:]
        with self.assertRaisesRegex(hif.HIFError, "dummy"):
            hif.parse_hif(file_bytes(rows=bad))

    def test_cmap_range_errors(self):
        for rows in (
            [(0x41, 1, 2), (0x42, 3, 1)],   # overlap
            [(0x42, 1, 1), (0x41, 2, 1)],   # descending
            [(0x41, 1, 0)],                 # empty
            [(0xFFFF, 1, 2)],               # BMP overflow
        ):
            with self.subTest(rows=rows), self.assertRaisesRegex(hif.HIFError, "range"):
                hif.parse_hif(file_bytes(rows=[(0, 0, 0)] + rows))

    def test_cmap_gids_never_use_notdef_or_skip_alias_and_overflow(self):
        for rows in (
            [(0x41, 0, 1)],
            [(0x41, 2, 1)],
            [(0x41, 1, 1), (0x42, 1, 1)],
            [(0x00, 1, 65535), (0xFFFF, 0, 1)],  # cannot reach gid 65536
        ):
            with self.subTest(rows=rows), self.assertRaises(hif.HIFError):
                hif.parse_hif(file_bytes(rows=[(0, 0, 0)] + rows))

    def test_invalid_unicode_ranges(self):
        for cp, count in ((0xD800, 1), (0xD7FF, 2), (0xDFFF, 1),
                          (0xFDD0, 1), (0xFDEF, 1), (0xFFFE, 1), (0xFFFF, 1)):
            with self.subTest(cp=cp, count=count), self.assertRaisesRegex(hif.HIFError, "Unicode"):
                hif.parse_hif(file_bytes(rows=[(0, 0, 0), (cp, 1, count)]))

    def test_loca_rejects_bad_chunks(self):
        for chunks in (
            [],
            [(0, 0, [])],
            [(1, 0, [0, 27, 41, 68])],
            [(0, 1, [0, 27, 41, 68])],
            [(0, 0, [1, 27, 41, 68])],
            [(0, 0, [0, 27, 27, 68])],
            [(0, 0, [0, 41, 27, 68])],
            [(0, 0, [0, 27, 41, 60001])],
            [(0, 0, [0, 27, 41, 100])],
            [(0, 0, [0, 27, 41])],
            [(0, 0, [0]), (2, 27, [0, 14, 41])],
            [(0, 0xFFFFFFFF, [0, 27, 41, 68])],
        ):
            with self.subTest(chunks=chunks), self.assertRaisesRegex(hif.HIFError, "loca"):
                hif.parse_hif(file_bytes(chunks=chunks))

    def test_loca_rejects_trailing_data(self):
        data = file_bytes()
        glyf, = struct.unpack_from("<I", data, 0x30)
        data = change(data, 0x30, struct.pack("<I", glyf + 1))
        data = data[:glyf] + b"\x00" + data[glyf:]
        with self.assertRaisesRegex(hif.HIFError, "trailing"):
            hif.parse_hif(data)

    def test_bounds_on_glyf_table_and_each_record(self):
        for bad_record in (TRIANGLE[:-1], TRIANGLE + b"\x00", TRIANGLE[:2], bytes(1)):
            with self.subTest(record=bad_record), self.assertRaisesRegex(hif.HIFError, r"glyf\[2\]"):
                hif.parse_hif(file_bytes(glyphs=[TRIANGLE, BLANK, bad_record, TRIANGLE]))
        with self.assertRaisesRegex(hif.HIFError, "trailing"):
            hif.parse_hif(file_bytes() + b"\x00")

    def test_glyf_unsupported_flags_fail(self):
        for flags in (0x13, 0x16, 0x812):
            bad_record = change(TRIANGLE, 0, struct.pack("<H", flags))
            with self.subTest(flags=flags), self.assertRaisesRegex(hif.HIFError, "unsupported composite"):
                hif.parse_hif(file_bytes(glyphs=[TRIANGLE, BLANK, bad_record, TRIANGLE]))

    def test_notdef_must_have_outline(self):
        with self.assertRaisesRegex(hif.HIFError, r"\.notdef"):
            hif.parse_hif(file_bytes(glyphs=[BLANK, BLANK, TRIANGLE, TRIANGLE]))

    def test_glyf_rejects_inconsistent_contour_and_run_counts(self):
        for offset, value, error in (
            (2, 0, "zero contours"), (2, 4, "fewer points"),
            (19, 0, "run count"), (19, 4, "run count"),
            (21, 0xC3, "point count"), (21, 0x02, "truncated"),
        ):
            bad_record = change(TRIANGLE, offset, bytes([value]))
            with self.subTest(offset=offset, value=value), self.assertRaisesRegex(hif.HIFError, error):
                hif.parse_hif(file_bytes(glyphs=[TRIANGLE, BLANK, bad_record, TRIANGLE]))

    def test_contour_endpoint_cannot_consume_last_contour(self):
        # 2 contours with the first ending at point 2 leaves the second empty.
        two = change(TRIANGLE, 2, b"\x02")
        bad_record = two[:18] + b"\x02" + two[18:]
        with self.assertRaisesRegex(hif.HIFError, "contour endpoints"):
            hif.parse_hif(file_bytes(glyphs=[TRIANGLE, BLANK, bad_record, TRIANGLE]))

    def test_bounded_reader_and_parser(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "font.hif"
            path.write_bytes(file_bytes())
            with patch.object(hif, "MAX_BYTES", 100):
                with self.assertRaisesRegex(hif.HIFError, "exceeds"):
                    hif.read_file(path)
                with self.assertRaisesRegex(hif.HIFError, "size"):
                    hif.parse_hif(file_bytes())

    def test_corrupted_inputs_have_only_valid_results_or_structured_errors(self):
        rng = random.Random(5101)
        data = file_bytes()
        for _ in range(600):
            offset = rng.randrange(len(data))
            sample = change(data, offset, bytes([data[offset] ^ (1 << rng.randrange(8))]))
            try:
                result = hif.parse_hif(sample)
            except hif.HIFError:
                continue
            self.assertEqual(result.digest, sha256(sample).hexdigest())
            self.assertEqual(tuple(sorted(set(result.codepoints))), result.codepoints)


class CLITests(unittest.TestCase):
    def invoke(self, path):
        return subprocess.run([sys.executable, "-B", str(CLI), str(path)],
                              capture_output=True, text=True, timeout=5, check=False)

    def test_cli_outputs_clean_deterministic_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ZH_CN.HIF"
            path.write_bytes(file_bytes())
            a = self.invoke(path)
            self.assertEqual((a.returncode, a.stderr), (0, ""))
            self.assertEqual(json.loads(a.stdout), hif.parse_hif(path.read_bytes()).manifest())
            self.assertEqual(a.stdout, self.invoke(path).stdout)

    def test_cli_warns_on_filtering_but_stdout_remains_json(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "font.hif"
            rows = DEFAULT_ROWS + [(0xFFFD, 4, 1)]
            path.write_bytes(file_bytes(rows, DEFAULT_GLYPHS + [TRIANGLE]))
            result = self.invoke(path)
            self.assertEqual(result.returncode, 0)
            self.assertIn("1 UI-incompatible", result.stderr)
            self.assertNotIn("U+FFFD", json.loads(result.stdout)["glyphs"])

    def test_cli_never_emits_partial_output(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "font.hif"
            for inp in (None, b"", file_bytes()[:-3]):
                if inp is not None:
                    path.write_bytes(inp)
                result = self.invoke(path)
                self.assertEqual((result.returncode, result.stdout), (2, ""))
                self.assertTrue(result.stderr.startswith("hif_reader: "))

    def test_cli_refuses_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            result = self.invoke(temp)
            self.assertEqual((result.returncode, result.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
