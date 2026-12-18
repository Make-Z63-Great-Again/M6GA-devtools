"""Synthetic/unit and filesystem tests; no real NEF or photo is needed.

All in read-only mode: NEF_XMP_SKIP_FS=1 python3 -B -m unittest -v test_nef_xmp_sidecar_tool
Full tests: python3 -B -m unittest -v test_nef_xmp_sidecar_tool
"""
from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
from decimal import Decimal, localcontext
from fractions import Fraction
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from xml.parsers import expat

import nef_xmp_sidecar_tool as tool


def recipe(width=6048, height=4032, ratio="239:100", squeeze=Fraction(133, 100)):
    return tool.build_xmp("虚构 & DSC_0000.NEF", width, height, ratio, squeeze)


def change(data, crop=None, geometry=None, camera=None):
    root = ET.fromstring(data)
    props = root[0][0].attrib
    names = {"left": "CropLeft", "right": "CropRight", "top": "CropTop", "bottom": "CropBottom"}
    for key, value in (crop or {}).items():
        props[f"{{http://ns.adobe.com/camera-raw-settings/1.0/}}{names[key]}"] = value
    for key, value in (geometry or {}).items():
        props[f"{{urn:nef-xmp-sidecar:geometry:1.0}}{key}"] = value
    for key, value in (camera or {}).items():
        props[f"{{http://ns.adobe.com/camera-raw-settings/1.0/}}{key}"] = value
    return ET.tostring(root, encoding="utf-8")


class GeometryTests(unittest.TestCase):
    def test_numeric_witness_both_clipping_axes_and_every_preset(self):
        # Independently chosen examples. The expected values refer to the
        # de-squeezed *continuous* virtual plane, not rounded export pixels.
        examples = [
            (6000, 4000, 4, 3, Fraction(1), (Fraction(16000, 3), 4000), "x"),
            (6000, 4000, 239, 100, Fraction(133, 100), (7980, Fraction(798000, 239)), "y"),
            (6000, 4000, 65, 24, Fraction(2), (Fraction(32500, 3), 4000), "x"),
            (4000, 6000, 65, 24, Fraction(1), (4000, Fraction(96000, 65)), "y"),
            (4000, 3000, 4, 3, Fraction(1), (4000, 3000), "neither"),
            (3600, 3600, 4, 3, Fraction(4, 3), (4800, 3600), "neither"),
            (6048, 4032, 239, 100, Fraction(133, 100), (Fraction(201096, 25), Fraction(804384, 239)), "y"),
        ]
        for w, h, a, b, s, expected, axis in examples:
            with self.subTest(w=w, h=h, aspect=(a, b), factor=s):
                document = recipe(w, h, f"{a}:{b}", s)
                info = tool.verify_xmp(document)
                # Read the XML from an independent parser, not the verifier's output.
                d = ET.fromstring(document)[0][0]
                uri = "{http://ns.adobe.com/camera-raw-settings/1.0/}"
                with localcontext() as ctx:
                    ctx.prec = 40
                    l, t, r, bot = (Decimal(d.attrib[uri + "Crop" + k])
                                    for k in ("Left", "Top", "Right", "Bottom"))
                    sf = Decimal(s.numerator) / s.denominator
                    raw_span_y = (bot - t) * h
                    display = ((r - l) * w * sf, raw_span_y)
                    target_area = tuple(Decimal(Fraction(px).numerator) / Fraction(px).denominator for px in expected)
                    for actual, target in zip(display, target_area):
                        self.assertLess(abs(actual - target), Decimal("1e-10"))
                    # Invert a display width obtained from published aspect
                    # and the observed Y axis. Check result in RAW pixel space.
                    exact_display_width = raw_span_y * a / b
                    inverse_width_px = exact_display_width / sf
                    self.assertLess(abs(inverse_width_px - (r - l) * w), Decimal("1e-10"))
                    self.assertLess(abs(display[0] / display[1] - Decimal(a) / b), Decimal("1e-12"))
                self.assertEqual(l > 0, axis == "x")
                self.assertEqual(t > 0, axis == "y")
                self.assertEqual(info["inverse_check"], "passed")
                self.assertFalse(info["editor_application_verified"])

    def test_independent_verifier_never_calls_planner(self):
        data = recipe()
        with patch.object(tool, "crop_edges", side_effect=AssertionError("planner called")):
            self.assertEqual(tool.verify_xmp(data)["target_display_aspect"], "239:100")

    def test_points_remain_ordered_at_near_limit(self):
        for w, h in ((2, 1_000_000), (1_000_000, 1)):
            info = tool.verify_xmp(recipe(w, h, "4:3", Fraction(1)))
            self.assertEqual(info["inverse_check"], "passed")
        with self.assertRaisesRegex(ValueError, "fewer"):
            recipe(1_000_000, 1, "4:3", Fraction(8))

    def test_wrong_squeeze_or_ratio_detected(self):
        data = recipe()
        for geometry in ({"HorizontalDesqueeze": "1:1"}, {"DisplayAspect": "65:24"}):
            with self.subTest(geometry=geometry), self.assertRaisesRegex(ValueError, "aspect"):
                tool.verify_xmp(change(data, geometry=geometry))

    def test_tiny_tamper_inside_ratio_tolerance_fails_inverse(self):
        with self.assertRaisesRegex(ValueError, "inverse projection"):
            tool.verify_xmp(change(recipe(6000, 4000, "4:3", Fraction(1)),
                                   crop={"left": "0.0555555555565556",
                                         "right": "0.9444444444434444"}))

    def test_geometry_and_profile_fail_closed(self):
        inputs = [
            change(recipe(), crop={"left": "0.1", "right": "1"}),
            change(recipe(), crop={"left": "0.9", "right": "0.1"}),
            change(recipe(), crop={"left": "0.1", "right": "0.9"}),
            change(recipe(), crop={"top": "NaN"}),
            change(recipe(), crop={"top": "1e-10"}),
            change(recipe(), crop={"bottom": "1.0000000000000001"}),
            change(recipe(), geometry={"SourceWidth": "1000001"}),
            change(recipe(), geometry={"SourceHeight": "0"}),
            change(recipe(), geometry={"HorizontalDesqueeze": "nan"}),
            change(recipe(), geometry={"HorizontalDesqueeze": "4:0"}),
            change(recipe(), geometry={"HorizontalDesqueeze": "8.01"}),
            change(recipe(), camera={"RawFileName": "../../anything.NEF"}),
            change(recipe(), camera={"HasCrop": "False"}),
            change(recipe(), camera={"CropAngle": "1"}),
        ]
        for i, data in enumerate(inputs):
            with self.subTest(case=i), self.assertRaises(ValueError):
                tool.verify_xmp(data)

    def test_unicode_label_roundtrip_and_rejected_path(self):
        self.assertEqual(tool.verify_xmp(recipe())["raw_name_label_only"], "虚构 & DSC_0000.NEF")
        for value in ("/tmp/DSC.NEF", "C:" + "\\foo.NEF", "..\nfoo.NEF", "a.tiff", ".nef", "a"*252+".nef"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                tool.raw_basename(value)


class XMLTests(unittest.TestCase):
    def test_rejects_dtd_before_parsing_its_contents(self):
        xml = recipe().split(b"\n", 1)[1]
        bad = (b"<!DOCTYPE x:xmpmeta>" + xml,
               b"<!DOCTYPE x:xmpmeta [<!ENTITY unused 'text'>]>" + xml,
               b"<!DOCTYPE x:xmpmeta SYSTEM 'urn:unused'>" + xml)
        for data in bad:
            with self.subTest(data=data[:40]), self.assertRaisesRegex(ValueError, "forbidden"):
                tool.verify_xmp(data)

    def test_encoding_limits_and_invalid_utf8(self):
        for data in (b" " * (tool.MAX_XML + 1), recipe() + b"\xff",
                     recipe().decode("utf-8").encode("utf-16"),
                     recipe().replace(b"utf-8'", b"iso-8859-1'")):
            with self.subTest(prefix=data[:24]), self.assertRaises((ValueError, expat.ExpatError)):
                tool.verify_xmp(data)
        self.assertEqual(tool.verify_xmp(b"\xef\xbb\xbf" + recipe())["inverse_check"], "passed")

    def test_bounded_structure_duplicate_fields_and_bad_xml(self):
        data = recipe()
        for bad in (data[:-20], data.replace(b"<rdf:RDF>", b"<rdf:RDF><bad/>"),
                    data.replace(b"</rdf:RDF>", b"<rdf:Description/></rdf:RDF>"),
                    data.replace(b'crs:HasCrop="True"', b'crs:HasCrop="True" crs:HasCrop="False"'),
                    data.replace(b'crs:HasCrop="True"', b'crs:Unsupported="True"'),
                    data.replace(b"<rdf:RDF>", b"<rdf:RDF>" + b"<n>" * 40 + b"</n>" * 40),
                    data.replace(b"<rdf:RDF>", b"<rdf:RDF>unexpected text")):
            with self.subTest(bad=bad[:28]), self.assertRaises((ValueError, expat.ExpatError)):
                tool.verify_xmp(bad)

    def test_prefixes_do_not_define_namespace(self):
        data = recipe().replace(b"xmlns:crs=", b"xmlns:other=").replace(b"crs:", b"other:")
        self.assertEqual(tool.verify_xmp(data)["inverse_check"], "passed")
        with self.assertRaises(ValueError):
            tool.verify_xmp(data.replace(b"http://ns.adobe.com", b"https://other.invalid"))


class CLIUnitTests(unittest.TestCase):
    def cli(self, *argv):
        with patch("sys.stdout", new_callable=StringIO) as out, patch("sys.stderr", new_callable=StringIO) as err:
            code = tool.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_create_without_opening_nef_and_verify_uses_sidecar_only(self):
        with patch.object(tool, "write_new") as write, patch.object(tool, "read_limited") as read:
            code, out, err = self.cli("create", "--raw-name", "not-present.nef", "--width", "6048",
                                      "--height", "4032", "--ratio", "65:24", "--squeeze", "4:3",
                                      "--output", "isolated.xmp")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(write.call_args.args[0], Path("isolated.xmp"))
            read.assert_not_called()
            read.return_value = write.call_args.args[1]
            code, verify_out, err = self.cli("verify", "isolated.xmp")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(verify_out), json.loads(out))
            read.assert_called_once_with(Path("isolated.xmp"))

    def test_rejects_nef_output_and_input_before_io(self):
        with patch.object(tool, "write_new") as write, patch.object(tool, "read_limited") as read:
            code, out, err = self.cli("create", "--raw-name", "not-present.nef", "--width", "6048",
                                      "--height", "4032", "--ratio", "4:3", "--output", "must-not-open.nef")
            self.assertEqual((code, out), (1, ""))
            self.assertIn("extension", err)
            self.assertEqual(self.cli("verify", "must-not-open.nef")[0], 1)
            self.assertEqual(self.cli("verify", "must-not-open.nef:stream.xmp")[0], 1)
            write.assert_not_called()
            read.assert_not_called()


@unittest.skipIf(os.environ.get("NEF_XMP_SKIP_FS") == "1", "read-only runner; full filesystem tests require scratch")
class FilesystemTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.raw = self.folder / "fictional.NEF"
        self.raw.write_bytes(b"synthetic sentinel, not a photograph or a real NEF")
        self.before = hashlib.sha256(self.raw.read_bytes()).digest()
        self.sidecar = self.folder / "fictional.xmp"

    def invoke(self, *args):
        return subprocess.run([sys.executable, "-B", str(Path(tool.__file__).resolve()), *args],
                              capture_output=True, text=True, cwd=self.folder, timeout=5)

    def create(self):
        return self.invoke("create", "--raw-name", self.raw.name, "--width", "6048", "--height", "4032",
                           "--ratio", "239:100", "--squeeze", "1.33", "--output", self.sidecar.name)

    def check_raw(self):
        self.assertEqual(hashlib.sha256(self.raw.read_bytes()).digest(), self.before)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), sorted([self.raw.name, self.sidecar.name]))

    def test_exclusive_new_sidecar_cli_replay_and_nef_digest(self):
        created = self.create()
        self.assertEqual(created.returncode, 0, created.stderr)
        verified = self.invoke("verify", self.sidecar.name)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(json.loads(created.stdout), json.loads(verified.stdout))
        before_sidecar = self.sidecar.read_bytes()
        retry = self.create()
        self.assertEqual(retry.returncode, 1)
        self.assertEqual(self.sidecar.read_bytes(), before_sidecar)
        self.check_raw()

    def test_existing_symlink_or_hardlink_is_not_replaced(self):
        for link_type in ("hard", "symbolic"):
            with self.subTest(link_type=link_type):
                if link_type == "hard":
                    os.link(self.raw, self.sidecar)
                else:
                    self.sidecar.symlink_to(self.raw.name)
                self.assertEqual(self.create().returncode, 1)
                self.assertTrue(self.raw.samefile(self.sidecar))
                self.check_raw()
                self.sidecar.unlink()

    def test_malformed_and_oversized_files_are_read_only(self):
        for payload in (b"<bad>", b" " * (tool.MAX_XML + 1)):
            self.sidecar.write_bytes(payload)
            self.assertEqual(self.invoke("verify", self.sidecar.name).returncode, 1)
            self.assertEqual(self.sidecar.read_bytes(), payload)
            self.check_raw()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "requires FIFO support")
    def test_fifo_is_rejected_without_blocking(self):
        os.mkfifo(self.sidecar)
        self.assertEqual(self.invoke("verify", self.sidecar.name).returncode, 1)
        self.check_raw()


if __name__ == "__main__":
    unittest.main()
