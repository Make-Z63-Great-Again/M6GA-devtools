"""Unit tests for the offline Z6III wide-crop NEF verifier."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "verify_wide_crop_nef.py"
sys.path.insert(0, str(ROOT / "tools"))
import verify_wide_crop_nef as verify  # noqa: E402

TYPE_BYTE = 1
TYPE_SHORT = 3
TYPE_LONG = 4
TYPE_UNDEFINED = 7
DEFAULT_XMP = object()


def _pad2(buffer: bytearray) -> None:
    if len(buffer) % 2:
        buffer.append(0)


def _add_ifd(
    buffer: bytearray,
    entries: list[tuple[int, int, int, bytes]],
    base: int = 0,
) -> int:
    _pad2(buffer)
    start = len(buffer)
    count = len(entries)
    buffer.extend(b"\x00" * (2 + 12 * count + 4))
    struct.pack_into("<H", buffer, start, count)
    for index, (tag, type_id, value_count, payload) in enumerate(entries):
        expected = verify.TYPE_SIZES[type_id] * value_count
        if len(payload) != expected:
            raise AssertionError(
                f"tag 0x{tag:04X}: payload {len(payload)} != {expected}"
            )
        entry_offset = start + 2 + 12 * index
        struct.pack_into(
            "<HHI", buffer, entry_offset, tag, type_id, value_count
        )
        if len(payload) <= 4:
            buffer[entry_offset + 8:entry_offset + 12] = payload.ljust(4, b"\0")
        else:
            _pad2(buffer)
            data_offset = len(buffer)
            buffer.extend(payload)
            struct.pack_into(
                "<I", buffer, entry_offset + 8, data_offset - base
            )
    struct.pack_into("<I", buffer, start + 2 + 12 * count, 0)
    return start


def _nikon_block(entries: list[tuple[int, int, int, bytes]]) -> bytes:
    block = bytearray(b"Nikon\x00\x02\x10\x00\x00")
    block.extend(b"II*\x00" + struct.pack("<I", 8))
    _add_ifd(block, entries, base=10)
    return bytes(block)


def _info0b_record(rect: tuple[int, int, int, int], corrupt: bool = False) -> bytes:
    record = bytearray(
        b"\x01\x00\x00\x00" + struct.pack("<4H", *rect) + b"\x00\x00\x00\x00"
    )
    crc = verify.crc16_ccitt_false(bytes(record[:12]))
    if corrupt:
        crc ^= 0x0001
    struct.pack_into("<H", record, 12, crc)
    return bytes(record)


def _make_xmp(
    aspect: str,
    *,
    has_crop: object = DEFAULT_XMP,
    coords: tuple[float, float, float, float] | None = None,
    element_form: bool = False,
) -> bytes:
    if coords is None:
        coords = verify.expected_xmp_crop(aspect)
    if has_crop is DEFAULT_XMP:
        has_crop = aspect != "FX"
    crs_uri = verify.XMP_NS
    prefix = (
        b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    )
    suffix = (
        b"</rdf:RDF></x:xmpmeta>"
        b'<?xpacket end="w"?>'
    )
    if aspect == "FX" and has_crop is False:
        description = (
            b'<rdf:Description rdf:about="" xmlns:crs="'
            + crs_uri.encode("ascii")
            + b'" crs:HasCrop="False"/>'
        )
    elif element_form:
        values = [f"{value:.9f}" for value in coords]
        description = (
            b'<rdf:Description rdf:about="" xmlns:crs="'
            + crs_uri.encode("ascii")
            + b'">'
            + f"<crs:HasCrop>{bool(has_crop)}</crs:HasCrop>".encode("ascii")
            + "".join(
                f"<crs:{name}>{value}</crs:{name}>"
                for name, value in zip(
                    ("CropLeft", "CropTop", "CropRight", "CropBottom"),
                    values,
                )
            ).encode("ascii")
            + b"</rdf:Description>"
        )
    else:
        attributes = ""
        if aspect != "FX" or has_crop is not DEFAULT_XMP:
            attributes += f' crs:HasCrop="{bool(has_crop)}"'
        if aspect != "FX" or coords != (0.0, 0.0, 1.0, 1.0):
            for name, value in zip(
                ("CropLeft", "CropTop", "CropRight", "CropBottom"), coords
            ):
                attributes += f' crs:{name}="{value:.9f}"'
        description = (
            b'<rdf:Description rdf:about="" xmlns:crs="'
            + crs_uri.encode("ascii")
            + b'"'
            + attributes.encode("ascii")
            + b"/>"
        )
    packet = prefix + description + suffix
    return packet.ljust(0x238, b" ")


def build_nef(
    aspect: str = "4:3",
    *,
    raw_size: tuple[int, int] = verify.FULL_SIZE,
    preview_size: tuple[int, int] = (1616, 1080),
    crop45: tuple[int, int, int, int] = verify.FULL_RECT,
    info0b_rect: tuple[int, int, int, int] = verify.FULL_RECT,
    corrupt_crc: bool = False,
    crop45_missing: bool = False,
    nefinfo_missing: bool = False,
    xmp: object = DEFAULT_XMP,
) -> bytes:
    if xmp is DEFAULT_XMP:
        xmp = _make_xmp(aspect)
    buffer = bytearray(b"II*\x00" + struct.pack("<I", 0))

    maker_entries = []
    if not crop45_missing:
        maker_entries.append(
            (verify.TAG_CROP_AREA, TYPE_SHORT, 4, struct.pack("<4H", *crop45))
        )
    maker_blob = _nikon_block(maker_entries)
    exif_ifd = _add_ifd(
        buffer,
        [(verify.TAG_MAKER_NOTE, TYPE_UNDEFINED, len(maker_blob), maker_blob)],
    )

    raw_ifd = _add_ifd(
        buffer,
        [
            (verify.TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, struct.pack("<I", 0)),
            (verify.TAG_IMAGE_WIDTH, TYPE_LONG, 1, struct.pack("<I", raw_size[0])),
            (verify.TAG_IMAGE_LENGTH, TYPE_LONG, 1, struct.pack("<I", raw_size[1])),
            (verify.TAG_COMPRESSION, TYPE_SHORT, 1, struct.pack("<H", 34713)),
            (verify.TAG_PHOTOMETRIC, TYPE_SHORT, 1, struct.pack("<H", 32803)),
            (verify.TAG_CFA_REPEAT_PATTERN_DIM, TYPE_SHORT, 2, struct.pack("<2H", 2, 2)),
            (verify.TAG_CFA_PATTERN, TYPE_BYTE, 4, b"\x00\x01\x01\x02"),
        ],
    )

    preview_entries = [
        (verify.TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, struct.pack("<I", 1)),
        (verify.TAG_IMAGE_WIDTH, TYPE_LONG, 1, struct.pack("<I", preview_size[0])),
        (verify.TAG_IMAGE_LENGTH, TYPE_LONG, 1, struct.pack("<I", preview_size[1])),
        (verify.TAG_COMPRESSION, TYPE_SHORT, 1, struct.pack("<H", 6)),
        (verify.TAG_PHOTOMETRIC, TYPE_SHORT, 1, struct.pack("<H", 6)),
    ]
    if not nefinfo_missing:
        record = _info0b_record(info0b_rect, corrupt_crc)
        info_blob = _nikon_block(
            [(verify.TAG_NEF_INFO_0B, TYPE_UNDEFINED, len(record), record)]
        )
        preview_entries.append(
            (verify.TAG_NEF_INFO, TYPE_UNDEFINED, len(info_blob), info_blob)
        )
    preview_ifd = _add_ifd(buffer, preview_entries)

    ifd0_entries = [
        (verify.TAG_NEW_SUBFILE_TYPE, TYPE_LONG, 1, struct.pack("<I", 1)),
        (verify.TAG_IMAGE_WIDTH, TYPE_LONG, 1, struct.pack("<I", 160)),
        (verify.TAG_IMAGE_LENGTH, TYPE_LONG, 1, struct.pack("<I", 120)),
        (verify.TAG_SUB_IFDS, TYPE_LONG, 2, struct.pack("<2I", raw_ifd, preview_ifd)),
        (verify.TAG_EXIF_IFD, TYPE_LONG, 1, struct.pack("<I", exif_ifd)),
    ]
    if xmp is not None:
        xmp_bytes = bytes(xmp)
        ifd0_entries.append(
            (verify.TAG_XMP, TYPE_BYTE, len(xmp_bytes), xmp_bytes)
        )
    ifd0 = _add_ifd(buffer, ifd0_entries)
    struct.pack_into("<I", buffer, 4, ifd0)
    return bytes(buffer)


class WideCropNefVerifierTests(unittest.TestCase):
    def verify_bytes(self, data: bytes, aspect: str = "auto"):
        with tempfile.TemporaryDirectory(prefix="z63-nef-verify-") as temporary:
            path = Path(temporary) / "test.NEF"
            path.write_bytes(data)
            return verify.verify_nef(path, aspect)

    def test_crc16_reference_vector(self):
        self.assertEqual(verify.crc16_ccitt_false(b"123456789"), 0x29B1)

    def test_expected_xmp_crop_matches_firmware_geometry(self):
        self.assertEqual(
            verify.expected_xmp_crop("4:3"),
            (0.055555556, 0.0, 0.944444444, 1.0),
        )
        self.assertEqual(
            verify.expected_xmp_crop("2.39:1"),
            (0.0, 0.186192469, 1.0, 0.813807531),
        )
        self.assertEqual(
            verify.expected_xmp_crop("65:24"),
            (0.0, 0.223076923, 1.0, 0.776923077),
        )
        self.assertEqual(
            verify.expected_xmp_crop("FX"), (0.0, 0.0, 1.0, 1.0)
        )

    def test_supported_aspects_pass_explicit_and_auto(self):
        for aspect in ("4:3", "2.39:1", "65:24", "FX"):
            data = build_nef(aspect)
            for requested in (aspect, "auto"):
                with self.subTest(aspect=aspect, requested=requested):
                    result = self.verify_bytes(data, requested)
                    self.assertTrue(result.ok, result.errors)
                    self.assertEqual(result.aspect, aspect)
                    self.assertEqual(
                        (result.raw.width, result.raw.height),
                        verify.FULL_SIZE,
                    )
                    self.assertEqual(result.crop45, verify.FULL_RECT)
                    self.assertEqual(result.info0b.rect, verify.FULL_RECT)
                    self.assertTrue(result.info0b.crc_ok)

    def test_selects_raw_ifd_instead_of_full_size_preview(self):
        data = build_nef(
            "4:3", raw_size=(5376, 4032), preview_size=verify.FULL_SIZE
        )
        result = self.verify_bytes(data, "4:3")
        self.assertFalse(result.ok)
        self.assertEqual((result.raw.width, result.raw.height), (5376, 4032))
        self.assertTrue(
            any("raw dimensions" in error for error in result.errors),
            result.errors,
        )

    def test_rejects_bad_crop45(self):
        data = build_nef("2.39:1", crop45=(336, 0, 5376, 4032))
        result = self.verify_bytes(data, "2.39:1")
        self.assertFalse(result.ok)
        self.assertTrue(
            any("MakerNote 0x0045" in error for error in result.errors),
            result.errors,
        )

    def test_reports_missing_crop45_and_nefinfo(self):
        missing_crop = self.verify_bytes(
            build_nef("4:3", crop45_missing=True), "4:3"
        )
        self.assertFalse(missing_crop.ok)
        self.assertTrue(
            any(
                "MakerNote tag 0x0045 not found" in error
                for error in missing_crop.errors
            ),
            missing_crop.errors,
        )
        missing_info = self.verify_bytes(
            build_nef("4:3", nefinfo_missing=True), "4:3"
        )
        self.assertFalse(missing_info.ok)
        self.assertTrue(
            any(
                "NEFInfo 0x000B not found" in error
                for error in missing_info.errors
            ),
            missing_info.errors,
        )

    def test_rejects_bad_nefinfo_rect_and_crc(self):
        wrong_rect = build_nef(
            "65:24", info0b_rect=(336, 0, 5376, 4032)
        )
        result = self.verify_bytes(wrong_rect, "65:24")
        self.assertFalse(result.ok)
        self.assertTrue(
            any("NEFInfo 0x000B" in error for error in result.errors),
            result.errors,
        )
        corrupt = build_nef("65:24", corrupt_crc=True)
        result = self.verify_bytes(corrupt, "65:24")
        self.assertFalse(result.ok)
        self.assertTrue(
            any("CRC mismatch" in error for error in result.errors),
            result.errors,
        )

    def test_rejects_wrong_or_unknown_xmp_crop(self):
        data = build_nef("2.39:1")
        result = self.verify_bytes(data, "65:24")
        self.assertFalse(result.ok)
        self.assertTrue(
            any("XMP crs:" in error for error in result.errors),
            result.errors,
        )
        unknown = build_nef(
            "2.39:1",
            xmp=_make_xmp(
                "2.39:1", coords=(0.1, 0.1, 0.9, 0.9)
            ),
        )
        result = self.verify_bytes(unknown, "auto")
        self.assertFalse(result.ok)
        self.assertTrue(
            any("cannot infer aspect" in error for error in result.errors),
            result.errors,
        )

    def test_fx_allows_missing_xmp_but_rejects_crop_flag(self):
        result = self.verify_bytes(build_nef("FX", xmp=None), "auto")
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.aspect, "FX")
        stock_xmp = (
            b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/"/>'
            b'<?xpacket end="w"?>'
        ).ljust(0x238, b" ")
        result = self.verify_bytes(
            build_nef("FX", xmp=stock_xmp), "auto"
        )
        self.assertTrue(result.ok, result.errors)
        cropped = build_nef("FX", xmp=_make_xmp("FX", has_crop=True))
        result = self.verify_bytes(cropped, "FX")
        self.assertFalse(result.ok)
        self.assertTrue(
            any("HasCrop is True for FX" in error for error in result.errors),
            result.errors,
        )

    def test_accepts_xmp_property_elements(self):
        data = build_nef(
            "65:24", xmp=_make_xmp("65:24", element_form=True)
        )
        result = self.verify_bytes(data, "auto")
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.aspect, "65:24")

    def test_truncated_file_returns_failure(self):
        result = self.verify_bytes(b"II*\x00\x08\x00\x00\x00")
        self.assertFalse(result.ok)
        self.assertTrue(result.errors)

    def test_cli_pass_and_fail_exit_codes(self):
        with tempfile.TemporaryDirectory(prefix="z63-nef-cli-") as temporary:
            directory = Path(temporary)
            good = directory / "good.NEF"
            good.write_bytes(build_nef("4:3"))
            bad = directory / "bad.NEF"
            bad.write_bytes(build_nef("4:3", corrupt_crc=True))
            passed = subprocess.run(
                [
                    sys.executable,
                    str(TOOL),
                    str(good),
                    "--aspect",
                    "4:3",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(
                passed.returncode, 0, passed.stdout + passed.stderr
            )
            self.assertTrue(passed.stdout.startswith("PASS "), passed.stdout)
            failed = subprocess.run(
                [
                    sys.executable,
                    str(TOOL),
                    str(bad),
                    "--aspect",
                    "4:3",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(
                failed.returncode, 1, failed.stdout + failed.stderr
            )
            self.assertIn("FAIL ", failed.stdout)
            self.assertIn("CRC mismatch", failed.stdout)


if __name__ == "__main__":
    unittest.main()
