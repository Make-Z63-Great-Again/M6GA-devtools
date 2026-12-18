"""Offline tests for the zero-dependency WLM scaffold generator."""

from pathlib import Path
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fenestra_new_wlm as scaffold  # noqa: E402


def glyph_manifest_for(*texts):
    points = sorted({ord(char) for text in texts for char in text})
    return {
        "schema": "fenestra-hif-coverage/v1",
        "source": "synthetic test coverage",
        "glyphs": [f"U+{point:04X}" for point in points],
    }


class NewWlmTests(unittest.TestCase):
    def test_generate_scaffold_with_glyph_manifest_and_run_host_test(self):
        with tempfile.TemporaryDirectory(prefix="wlm-scaffold-test-") as temporary:
            temp = Path(temporary)
            glyphs = temp / "glyphs.json"
            glyphs.write_text(json.dumps(glyph_manifest_for(
                "N-RAW 画质", *scaffold.FIXED_UI_TEXTS)), encoding="utf-8")
            out = temp / "demo_nraw"
            report = scaffold.generate(
                "demo_nraw", "nraw_tier", "N-RAW 画质", out,
                "0.2.0", glyphs)
            self.assertEqual(report["provider_binding"], "camera.video.codec_nraw")
            self.assertEqual(report["native_location"], "video.record.quality.nraw")
            for name in ("demo_nraw.c", "demo_nraw.h", "demo_nraw.manifest.json",
                         "demo_nraw.preimages.json", "demo_nraw.glyphs.json",
                         "tests/test_demo_nraw.py"):
                self.assertTrue((out / name).is_file(), name)
            manifest = json.loads((out / "demo_nraw.manifest.json").read_text(
                encoding="utf-8"))
            self.assertEqual(manifest["feature_id"], "nraw_tier")
            self.assertEqual(manifest["package_id"], "demo_nraw")
            self.assertEqual(manifest["version"], "0.2.0")
            self.assertEqual(manifest["required_capabilities"], 0x310000)
            header = (out / "demo_nraw.h").read_text(encoding="ascii")
            self.assertIn('#define FENESTRA_WLM_FEATURE_ID "nraw_tier"', header)
            self.assertIn(
                '#define FENESTRA_WLM_PROVIDER_BINDING "camera.video.codec_nraw"',
                header)
            preimages = json.loads((out / "demo_nraw.preimages.json").read_text(
                encoding="utf-8"))
            self.assertFalse(preimages["verified"])
            self.assertTrue(preimages["fail_closed"])
            self.assertEqual(preimages["windows"], [])
            generated = subprocess.run(
                [sys.executable, "-B", "-m", "unittest", "discover",
                 "-s", "tests", "-p", "test_*.py", "-v"],
                cwd=out, capture_output=True, text=True, timeout=30)
            self.assertEqual(generated.returncode, 0,
                             generated.stdout + generated.stderr)
            self.assertNotIn("skipped=", generated.stderr)
            for path in out.rglob("*"):
                if path.is_file():
                    text = path.read_text(encoding="utf-8")
                    forbidden = (r"(?<![A-Za-z])[C-Z]:\\" + "|/" + "Users/" +
                                 "|/" + "home/" + r"|eg\.bi|" + "236bbd" + "87")
                    self.assertIsNone(re.search(
                        forbidden, text),
                        path)
            sdk_header = ROOT / "include" / "fenestra_sdk.h"
            compiler = shutil.which("clang") or shutil.which("gcc")
            if sdk_header.is_file() and compiler:
                built = subprocess.run(
                    [compiler, "-std=c11", "-Wall", "-Wextra", "-Werror",
                     "-Wconversion", "-Wshadow", "-fsyntax-only",
                     "-I", str(ROOT / "include"), "-I", str(out),
                     str(out / "demo_nraw.c")],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(built.returncode, 0, built.stdout + built.stderr)

    def test_providerless_category_is_supported(self):
        with tempfile.TemporaryDirectory(prefix="wlm-scaffold-test-") as temporary:
            out = Path(temporary) / "batt"
            report = scaffold.generate("batt", "battery_guard", "Status", out)
            self.assertIsNone(report["provider_binding"])
            header = (out / "batt.h").read_text(encoding="ascii")
            self.assertIn("#define FENESTRA_WLM_HAS_PROVIDER 0u", header)
            self.assertIn('#define FENESTRA_WLM_PROVIDER_BINDING ""', header)

    def test_invalid_inputs_fail_closed(self):
        with tempfile.TemporaryDirectory(prefix="wlm-scaffold-test-") as temporary:
            base = Path(temporary)
            cases = [
                ("Bad", "nraw_tier", "Text"),
                ("con", "nraw_tier", "Text"),
                ("demo", "unknown_gate", "Text"),
                ("demo", "nraw_tier", "bad\x00text"),
                ("demo", "nraw_tier", "璁剧疆"),
                ("demo", "nraw_tier", "中" * 16),
            ]
            for index, (module, category, text) in enumerate(cases):
                with self.subTest(module=module, category=category, text=text):
                    with self.assertRaises(ValueError):
                        scaffold.generate(
                            module, category, text, base / f"out{index}")
            missing_glyphs = base / "missing.json"
            missing_glyphs.write_text(json.dumps(glyph_manifest_for("N-RAW")),
                                      encoding="utf-8")
            with self.assertRaises(ValueError):
                scaffold.generate("demo", "nraw_tier", "N-RAW 画质",
                                  base / "glyph-failure", glyph_manifest=missing_glyphs)
            occupied = base / "occupied"
            occupied.mkdir()
            with self.assertRaises(FileExistsError):
                scaffold.generate("demo", "nraw_tier", "N-RAW", occupied)

    def test_extension_gate_catalog_alignment(self):
        expected = {
            "battery_guard", "cfgmenu", "compose", "false_color", "gyro_gcsv",
            "h265_quality", "ai_model_switch", "nraw_tier", "paired_hdr",
            "photo_presets", "prores_ctrl", "r3d_ne", "raw_quality",
            "video_color_lut", "zh_font",
        }
        self.assertEqual(set(scaffold.CATEGORIES), expected)
        catalog = ROOT / "core/extension_gate/z63_feature_catalog.c"
        if not catalog.is_file():
            self.skipTest("feature catalog is not part of the exported devtools bundle")
        text = catalog.read_text(encoding="utf-8")
        pairs = re.findall(
            r'Z63_FEATURE_[A-Z0-9_]+,\s*"([^"]+)",\s*(?:"([^"]+)"|0),', text)
        found = {feature: provider or None for feature, provider in pairs}
        self.assertEqual(set(found), expected)
        for feature, (provider, _location) in scaffold.CATEGORIES.items():
            self.assertEqual(provider, found[feature], feature)


if __name__ == "__main__":
    unittest.main()
