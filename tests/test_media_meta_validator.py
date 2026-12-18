"""Deterministic fixtures; mdat/idat bytes are placeholders, not decodable media."""
from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
import base64
import hashlib
import io
from contextlib import redirect_stdout
import json
import unittest
from unittest.mock import patch

import media_meta_validator as v


def u(n, width):
    return n.to_bytes(width, "big")


def box(kind, data=b""):
    return u(len(data) + 8, 4) + kind + data


def full(kind, data=b"", version=0, flags=0):
    return box(kind, u(version, 1) + u(flags, 3) + data)


def heif(*, extent=3, pixel_bit=10, primary=1, property_index=3, grid=False,
         broken_ref=False, bad_origin=False, use_idat=False, ext_mdat=False):
    ftyp = box(b"ftyp", b"heic" + u(0, 4) + b"mif1")
    mdat = box(b"mdat", b"abc")
    if ext_mdat:
        mdat = u(1, 4) + b"mdat" + u(19, 8) + b"abc"
    payload_offset = len(ftyp) + (16 if ext_mdat else 8)
    hdlr = full(b"hdlr", b"\0\0\0\0pict" + b"\0" * 12)
    pitm = full(b"pitm", u(primary, 2))
    kind = b"grid" if grid else b"hvc1"
    records = [(1, kind)]
    if grid:
        records += [(2, b"hvc1")]
    iinf = full(b"iinf", u(len(records), 2) + b"".join(
        full(b"infe", u(i, 2) + u(0, 2) + t + b"\0", version=2) for i, t in records))
    iloc = full(b"iloc", b"\x44\x00" + u(len(records), 2) + b"".join(
        u(i, 2) + u(1 if use_idat else 0, 2) + u(1 if bad_origin else 0, 2) +
        u(1, 2) + u(0 if use_idat else payload_offset, 4) + u(extent, 4)
        for i, _ in records), version=1)
    ispe = full(b"ispe", u(16, 4) + u(12, 4))
    pixi = full(b"pixi", b"\x03" + bytes([pixel_bit] * 3))
    header = bytearray(23)
    header[0], header[16], header[17], header[18] = 1, 0xfd, 0xfa, 0xfa
    hvc = box(b"hvcC", header)
    ipco = box(b"ipco", ispe + pixi + hvc)
    assoc = u(1, 2) + (b"\x01\x01" if grid else b"\x03\x01\x02" + u(property_index, 1))
    if grid:
        assoc += u(2, 2) + b"\x03\x01\x02" + u(property_index, 1)
    iprp = box(b"iprp", ipco + full(b"ipma", u(len(records), 4) + assoc))
    iref = full(b"iref", box(b"dimg", u(1, 2) + u(1, 2) + u(3 if broken_ref else 2, 2))) if grid else b""
    idat = box(b"idat", b"abc") if use_idat else b""
    return ftyp + mdat + full(b"meta", hdlr + pitm + iinf + iloc + iprp + iref + idat)


def shift_group():
    entries = {}
    manifest = {"schema": "synthetic_pixel_shift_v1", "width": 16, "height": 12,
                "reference": "frame-0.fixture", "frames": []}
    for i in range(4):
        name = f"frame-{i}.fixture"
        data = bytes([1, 2, 3, i])
        entries[name] = data
        manifest["frames"].append({"index": i, "name": name, "offset_half_px": [i // 2, i % 2],
                                   "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return manifest, entries


def encode(m):
    return json.dumps(m).encode()


GENERATED_AVIF = (
        (8, "AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUIAAADrbWV0YQAAAAAAAAAhaGRscgAAAAAAAAAAcGljdAAAAAAAAAAAAAAAAAAAAAAOcGl0bQAAAAAAAQAAAB5pbG9jAAAAAEQAAAEAAQAAAAEAAAETAAAAIwAAAChpaW5mAAAAAAABAAAAGmluZmUCAAAAAAEAAGF2MDFDb2xvcgAAAABqaXBycAAAAEtpcGNvAAAAFGlzcGUAAAAAAAAAYAAAAEAAAAAQcGl4aQAAAAADCAgIAAAADGF2MUOBAAwAAAAAE2NvbHJuY2x4AAIAAgACgAAAABdpcG1hAAAAAAAAAAEAAQQBAoMEAAAAK21kYXQSAAoGGBlv/8iEMhcXwAAAQED0QUhOzVktuQvyEQHUM1w1cw=="),
        (10, "AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUIAAADrbWV0YQAAAAAAAAAhaGRscgAAAAAAAAAAcGljdAAAAAAAAAAAAAAAAAAAAAAOcGl0bQAAAAAAAQAAAB5pbG9jAAAAAEQAAAEAAQAAAAEAAAETAAAAJQAAAChpaW5mAAAAAAABAAAAGmluZmUCAAAAAAEAAGF2MDFDb2xvcgAAAABqaXBycAAAAEtpcGNvAAAAFGlzcGUAAAAAAAAAYAAAAEAAAAAQcGl4aQAAAAADCgoKAAAADGF2MUOBAEwAAAAAE2NvbHJuY2x4AAIAAgACgAAAABdpcG1hAAAAAAAAAAEAAQQBAoMEAAAALW1kYXQSAAoGGBlv/8yEMhkXwAAQAAQA0Jir9aoWi4nT0F7kVZzHo2dg"),
        (12, "AAAAHGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZgAAAOttZXRhAAAAAAAAACFoZGxyAAAAAAAAAABwaWN0AAAAAAAAAAAAAAAAAAAAAA5waXRtAAAAAAABAAAAHmlsb2MAAAAARAAAAQABAAAAAQAAAQ8AAAAlAAAAKGlpbmYAAAAAAAEAAAAaaW5mZQIAAAAAAQAAYXYwMUNvbG9yAAAAAGppcHJwAAAAS2lwY28AAAAUaXNwZQAAAAAAAABgAAAAQAAAABBwaXhpAAAAAAMMDAwAAAAMYXYxQ4FAbAAAAAATY29scm5jbHgAAgACAAKAAAAAF2lwbWEAAAAAAAAAAQABBAECgwQAAAAtbWRhdBIACgdYGW//znCAMhgXwAAEAAQA0Jirdzvd/lOKqRnxingVVN8="),
)


class HEIF(unittest.TestCase):
    def test_libavif_generated_witnesses(self):
        for bits, witness in GENERATED_AVIF:
            with self.subTest(bits=bits):
                report = v.validate_heif(base64.b64decode(witness, validate=True))
                self.assertEqual(report["primary"]["bits"], [bits] * 3)
                self.assertEqual(report["items"][0]["codec_bits"], [bits] * 3)
                self.assertEqual(report["primary"]["size"], [96, 64])

    def test_primary_direct_depth(self):
        got = v.validate_heif(heif())
        self.assertEqual(got["primary"], {"id": 1, "type": "hvc1", "size": [16, 12],
                                         "bits": [10, 10, 10], "source": "pixi"})
        self.assertEqual(got["items"][0]["codec_bits"], [10] * 3)
        self.assertEqual(got["extent_count"], 1)

    def test_grid_dependency_and_inferred_depth(self):
        got = v.validate_heif(heif(grid=True))
        self.assertEqual(got["primary"]["source"], "consistent dimg tile metadata")
        self.assertEqual(got["references"], [{"type": "dimg", "from": 1, "to": 2}])

    def test_idat_and_extended_header(self):
        for payload in (heif(use_idat=True), heif(ext_mdat=True)):
            self.assertEqual(v.validate_heif(payload)["extent_count"], 1)

    def test_all_truncations(self):
        data = heif(grid=True)
        for i in range(len(data)):
            with self.subTest(i=i), self.assertRaises(v.Invalid):
                v.validate_heif(data[:i])

    def test_invalid_structure(self):
        for p in (heif(extent=4), heif(use_idat=True, extent=4), heif(bad_origin=True),
                  heif(property_index=4), heif(property_index=0x80), heif(primary=5),
                  heif(grid=True, broken_ref=True), heif(pixel_bit=8), heif(pixel_bit=0),
                  heif() + box(b"meta"), heif() + b"junk",
                  heif() + u(0xffffffff, 4) + b"mdat"):
            with self.subTest(p=p), self.assertRaises(v.Invalid):
                v.validate_heif(p)

    def test_bad_extended_or_uuid_headers_and_eof_child(self):
        for p in (u(1, 4) + b"mdat" + u(8, 8), u(11, 4) + b"uuid" + b"xxx",
                  heif().replace(b"\x00\x00\x00\x20hdlr", b"\x00\x00\x00\x00hdlr", 1)):
            with self.assertRaises(v.Invalid):
                v.validate_heif(p)

    def test_resource_bounds(self):
        with patch.object(v, "MAX_BOXES", 3), self.assertRaises(v.Invalid):
            v.validate_heif(heif())
        with patch.object(v, "MAX_HEIF", 100), self.assertRaises(v.Invalid):
            v.validate_heif(heif())


RDF = b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'


class XMP(unittest.TestCase):
    def test_packet(self):
        p = (b'<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/">' +
             RDF + b'<rdf:Description a="a &amp; b"/></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')
        self.assertEqual(v.validate_xmp(p)["nodes"], 3)
        self.assertEqual(v.validate_xmp(RDF + b"</rdf:RDF>")["nodes"], 1)

    def test_block_dtd_and_entities(self):
        for p in (b'<!DOCTYPE RDF SYSTEM "https://example.invalid/external.dtd">',
                  b'<!DOCTYPE RDF [<!ENTITY a "abc">]>', b'<!DOCTYPE RDF []>'):
            with self.assertRaisesRegex(v.Invalid, "DTD/entity"):
                v.validate_xmp(p + RDF + b"</rdf:RDF>")
        with self.assertRaises(v.Invalid):
            v.validate_xmp(RDF + b"&madeup;</rdf:RDF>")

    def test_limits_and_malformed(self):
        for p in (b"\xff", b"<foo/>", RDF, RDF + b'<x/>' * 2048 + b"</rdf:RDF>",
                  RDF + b"<x>" * 24 + b"</x>" * 24 + b"</rdf:RDF>",
                  b"<?xml version='1.0' encoding='iso-8859-1'?>" + RDF + b"</rdf:RDF>",
                  (RDF + b"</rdf:RDF>").decode().encode("utf-16"),
                  RDF + b" " * v.MAX_XMP + b"</rdf:RDF>",
                  RDF + b'<node a="1" a="2"/></rdf:RDF>'):
            with self.subTest(p=p[:20]), self.assertRaises(v.Invalid):
                v.validate_xmp(p)


class Geometry(unittest.TestCase):
    def test_exact_half_up_then_crop(self):
        result = v.desqueeze_crop(101, 40, 3, 2, [12, 4, 140, 36])
        self.assertEqual(result["desqueezed"], [152, 40])
        self.assertEqual(result["output"], [140, 36])
        self.assertFalse(result["resampled"])
        self.assertEqual(v.desqueeze_crop(101, 40, 3, 2)["output"], [152, 40])

    def test_cli_geometry_entry_point(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(v.main(["geometry", "101", "40", "3", "2", "--crop", "12", "4", "140", "36"]), 0)
        self.assertEqual(json.loads(out.getvalue())["output"], [140, 36])

    def test_invalid_geometry(self):
        for args in ((0, 10, 2, 1), (10, 10, 2, 0), (10, 10, 1, 2),
                     (10, 10, 1.5, 1), (10, 10, True, 1), (10, 10, 2, 1, [5, 0, 16, 2]),
                     (10, 10, 2, 1, [0, 0, 0, 1]), (10, 10, 2, 1, [0, True, 2, 1])):
            with self.subTest(args=args), self.assertRaises(v.Invalid):
                v.desqueeze_crop(*args)


class Shift(unittest.TestCase):
    def test_fixture_evidence(self):
        m, entries = shift_group()
        self.assertEqual(v.validate_shift_manifest(encode(m), entries)["bytes"], 16)

    def test_bad_group_references_names_and_digests(self):
        for field, value in (("name", "../outside.fixture"), ("name", "frame-1.fixture"),
                             ("name", "actual.nef"), ("bytes", 3), ("sha256", "0" * 64),
                             ("index", True), ("offset_half_px", [1, 99])):
            m, entries = shift_group()
            m["frames"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(v.Invalid):
                v.validate_shift_manifest(encode(m), entries)
        for key, val in (("reference", "unlisted.fixture"), ("width", True),
                         ("height", 0), ("schema", "camera_pixel_shift")):
            m, entries = shift_group()
            m[key] = val
            with self.subTest(key=key), self.assertRaises(v.Invalid):
                v.validate_shift_manifest(encode(m), entries)

    def test_bad_json_and_undeclared_files(self):
        m, entries = shift_group()
        with self.assertRaises(v.Invalid):
            v.validate_shift_manifest(b'{"schema":"first","schema":"second"}', entries)
        with self.assertRaises(v.Invalid):
            v.validate_shift_manifest(b"[" * 4000 + b"]" * 4000, entries)
        entries["not-present.fixture"] = b"a"
        with self.assertRaises(v.Invalid):
            v.validate_shift_manifest(encode(m), entries)


if __name__ == "__main__":
    unittest.main()
