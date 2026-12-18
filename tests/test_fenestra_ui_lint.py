"""Synthetic unit tests; no camera assets needed."""

from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unicodedata

import fenestra_ui_lint as ui_lint

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
GLYPHS = FIXTURES / "glyph_manifest.json"


def ui_data(text="预览", *, max_chars=100, max_units=200):
    return {
        "schema": ui_lint.UI_SCHEMA,
        "fields": {"label": {"max_chars": max_chars, "max_units": max_units, "required": True}},
        "menus": [{"id": "demo.a", "scope": "root", "priority": 10, "zh-Hans": {"label": text}}],
    }


def manifest_data(covered):
    return {
        "schema": ui_lint.GLYPH_SCHEMA,
        "source": "Synthetic test only",
        "glyphs": sorted({ui_lint.code_point(ord(ch)) for ch in covered}),
    }


def lint_with(raw_ui, covered):
    return ui_lint.lint(ui_lint.parse_ui(raw_ui), ui_lint.parse_coverage(manifest_data(covered)))


def codes(diagnostics):
    return [d.code for d in diagnostics]


class FieldChecks(unittest.TestCase):
    def test_budgets_are_independent_and_exact_limit_passes(self):
        for text, chars, units, expected in (
            ("RAW", 2, 3, ["LENGTH_LIMIT"]),
            ("预览", 2, 3, ["WIDTH_LIMIT"]),
            ("预览", 2, 4, []),
            ("预览", 1, 3, ["LENGTH_LIMIT", "WIDTH_LIMIT"]),
        ):
            with self.subTest(text=text, chars=chars, units=units):
                self.assertEqual(codes(lint_with(ui_data(text, max_chars=chars, max_units=units),
                                                 text)), expected)

    def test_field_specific_config(self):
        raw = ui_data("预览", max_chars=2, max_units=4)
        raw["fields"]["short"] = {"max_chars": 1, "max_units": 4}
        raw["menus"][0]["zh-Hans"]["short"] = "预览"
        findings = lint_with(raw, "预览")
        self.assertEqual(codes(findings), ["LENGTH_LIMIT"])
        self.assertTrue(findings[0].location.endswith(".short"))

    def test_width_weights_and_combining_marks(self):
        text = "A预，·e\u0301"
        self.assertEqual(ui_lint.approximate_width(text, ui_lint.WidthModel()), 7)
        self.assertEqual(ui_lint.approximate_width(text, ui_lint.WidthModel(3, 5, 2)), 18)
        custom = ui_data(text, max_chars=6, max_units=17)
        custom["width"] = dict(narrow=3, wide=5, ambiguous=2)
        result = lint_with(custom, text)
        self.assertEqual(codes(result), ["WIDTH_LIMIT"])
        self.assertIn("18 approximate width units", result[0].message)

    def test_unicode_length_is_not_utf8_utf16_or_grapheme_length(self):
        text = "𠀀e\u0301"
        self.assertEqual(lint_with(ui_data(text, max_chars=3, max_units=3), text), [])
        self.assertEqual(codes(lint_with(ui_data(text, max_chars=2, max_units=3), text)),
                         ["LENGTH_LIMIT"])

    def test_glyph_checks_use_exact_code_points_including_space(self):
        text = "e\u0301 e\u0301é"
        result = lint_with(ui_data(text), "eé")
        self.assertEqual(codes(result), ["MISSING_GLYPH", "MISSING_GLYPH"])
        self.assertEqual([(d.position, d.code_point) for d in result], [(1, "U+0301"), (2, "U+0020")])

    def test_private_use_scalar_is_allowed_if_manifest_lists_it(self):
        self.assertFalse(lint_with(ui_data("\uE000"), "\uE000"))
        self.assertEqual(codes(lint_with(ui_data("\uE000"), "")), ["MISSING_GLYPH"])

    def test_definite_text_issues_are_not_missing_glyphs(self):
        result = lint_with(ui_data("预\uD800\uFDD0\U0010FFFF\uFFFD\n\u0000\u200B\u2028设"), "预")
        self.assertEqual(codes(result), [
            "INVALID_CODE_POINT", "INVALID_CODE_POINT", "INVALID_CODE_POINT", "REPLACEMENT_CHAR",
            "CONTROL_CHAR", "CONTROL_CHAR", "CONTROL_CHAR", "CONTROL_CHAR", "MISSING_GLYPH",
        ])
        self.assertEqual([(d.position, d.code_point) for d in result], [
            (1, "U+D800"), (2, "U+FDD0"), (3, "U+10FFFF"), (4, "U+FFFD"), (5, "U+000A"),
            (6, "U+0000"), (7, "U+200B"), (8, "U+2028"), (9, "U+8BBE"),
        ])

    def test_control_can_coexist_with_likely_mojibake(self):
        result = lint_with(ui_data("ä¸\u00ADæ–‡"), "ä¸æ–‡")
        self.assertEqual(codes(result), ["CONTROL_CHAR", "LIKELY_MOJIBAKE"])
        self.assertEqual(result[0].code_point, "U+00AD")

    def test_empty_spaces_and_control_only_label(self):
        for text, covered, expected in (
            ("", "", ["EMPTY_TEXT"]),
            ("  ", " ", ["EMPTY_TEXT"]),
            ("\t", "", ["EMPTY_TEXT", "CONTROL_CHAR"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(codes(lint_with(ui_data(text), covered)), expected)

    def test_likely_mojibake_warns_separately_only_once_per_field(self):
        for sample in ("前cafÃ©â€™", "åŒ—äº¬", "锟斤拷", "璁剧疆", "涓枃"):
            with self.subTest(sample=sample):
                result = lint_with(ui_data(sample), sample)
                self.assertEqual(codes(result), ["LIKELY_MOJIBAKE"])
                self.assertEqual(result[0].severity, "warning")
                self.assertEqual(result[0].position, 4 if sample.startswith("前") else 0)
        for normal in ("简体中文 Ω", "Café ‘引号’", "São Paulo – RAW", "“Ã”"):
            with self.subTest(normal=normal):
                self.assertFalse(lint_with(ui_data(normal), normal))


class MenuChecks(unittest.TestCase):
    def test_duplicate_menu_id_is_global_priority_collision_is_local(self):
        raw = ui_data()
        base = raw["menus"][0]
        raw["menus"] += [
            dict(base, id="demo.b", scope="other"),
            dict(base, scope="other", priority=20),
            dict(base, id="demo.c"),
            dict(base, id="demo.d"),
            dict(base, id="demo.e", scope="Root"),
        ]
        result = lint_with(raw, "预览")
        self.assertEqual(codes(result), [
            "DUPLICATE_MENU_ID", "PRIORITY_COLLISION", "PRIORITY_COLLISION",
        ])
        self.assertIn("[2]", result[0].location)
        self.assertIn("[3]", result[1].location)
        self.assertIn("UI.menus[0].priority", result[2].message)

    def test_numeric_priority_supports_zero_and_negative_values(self):
        raw = ui_data()
        base = raw["menus"][0]
        raw["menus"] = [dict(base, priority=0), dict(base, id="demo.b", priority=-1)]
        self.assertFalse(lint_with(raw, "预览"))

    def test_diagnostic_order_independent_of_field_object_key_order(self):
        raw = ui_data("超长", max_chars=1, max_units=1)
        raw["fields"]["help"] = {"max_chars": 1, "max_units": 1}
        raw["menus"][0]["zh-Hans"]["help"] = "也超"
        reordered = copy.deepcopy(raw)
        reordered["fields"] = dict(reversed(list(raw["fields"].items())))
        reordered["menus"][0]["zh-Hans"] = dict(reversed(list(raw["menus"][0]["zh-Hans"].items())))
        self.assertEqual(lint_with(raw, ""), lint_with(reordered, ""))
        self.assertTrue(lint_with(raw, "")[0].location.endswith(".help"))


class InputSchemaTests(unittest.TestCase):
    def test_unknown_keys_disallowed(self):
        raw = ui_data()
        raw["width"] = {"amiguous": 1}
        with self.assertRaisesRegex(ui_lint.InputError, "unknown key 'amiguous'"):
            ui_lint.parse_ui(raw)

    def test_required_and_unconfigured_fields(self):
        raw = ui_data()
        raw["menus"][0]["zh-Hans"] = {"title": "预览"}
        with self.assertRaisesRegex(ui_lint.InputError, "missing required field 'label'"):
            ui_lint.parse_ui(raw)
        raw["fields"]["label"]["required"] = False
        with self.assertRaisesRegex(ui_lint.InputError, "unconfigured field 'title'"):
            ui_lint.parse_ui(raw)

    def test_string_types_and_locale_shape(self):
        bad_ui = ui_data(42)
        with self.assertRaisesRegex(ui_lint.InputError, "label: expected a string"):
            ui_lint.parse_ui(bad_ui)
        for value in ([], "预览", {}):
            with self.subTest(value=value):
                raw = ui_data()
                raw["menus"][0]["zh-Hans"] = value
                with self.assertRaisesRegex(ui_lint.InputError, "non-empty object"):
                    ui_lint.parse_ui(raw)

    def test_invalid_schema_versions(self):
        bad_ui = ui_data()
        bad_ui["schema"] = "fenestra-ui-lint/v4321"
        with self.assertRaisesRegex(ui_lint.InputError, "UI.schema: expected"):
            ui_lint.parse_ui(bad_ui)
        bad_glyphs = manifest_data("a")
        bad_glyphs["schema"] = "not-a-coverage-manifest"
        with self.assertRaisesRegex(ui_lint.InputError, "glyph manifest.schema: expected"):
            ui_lint.parse_coverage(bad_glyphs)

    def test_positive_integer_budgets_exclude_boolean_float_and_zero(self):
        for value in (True, "5", 5.0, 0, -1, 2**31):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ui_lint.InputError, "UI.fields.label.max_chars"):
                    ui_lint.parse_ui(ui_data(max_chars=value))
        raw = ui_data()
        raw["width"] = {"ambiguous": False}
        with self.assertRaisesRegex(ui_lint.InputError, "positive integer"):
            ui_lint.parse_ui(raw)

    def test_menu_priority_excludes_booleans_and_nonintegers(self):
        for value in (False, 5.0, "5"):
            with self.subTest(value=value):
                raw = ui_data()
                raw["menus"][0]["priority"] = value
                with self.assertRaisesRegex(ui_lint.InputError, "priority: expected integer"):
                    ui_lint.parse_ui(raw)

    def test_identifiers_must_be_nonempty_ascii_tokens(self):
        for value in ("", "含字", "demo\nid", "demo scope"):
            with self.subTest(value=value):
                raw = ui_data()
                raw["menus"][0]["id"] = value
                with self.assertRaisesRegex(ui_lint.InputError, "ASCII identifier"):
                    ui_lint.parse_ui(raw)

    def test_glyph_entries_must_be_unique_and_usable(self):
        for entries in (
            ["U+0041", "U+0041"], ["0041"], ["U+4e00"], ["U+00041"], ["U+110000"],
            ["U+D800"], ["U+10FFFF"], ["U+0000"], ["U+FFFD"], [41], "U+0041",
        ):
            with self.subTest(entries=entries):
                raw = manifest_data("")
                raw["glyphs"] = entries
                with self.assertRaisesRegex(ui_lint.InputError, "glyph manifest.glyphs"):
                    ui_lint.parse_coverage(raw)

    def test_provenance_is_explicit(self):
        for source in (None, "", " ", "Synthetic\nTest"):
            with self.subTest(source=source):
                raw = manifest_data("预")
                raw["source"] = source
                with self.assertRaisesRegex(ui_lint.InputError, "printable provenance"):
                    ui_lint.parse_coverage(raw)


class CLI(unittest.TestCase):
    def run_linter(self, ui_path, *flags, manifest=GLYPHS, seed="1"):
        return subprocess.run([
            sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "tools" / "fenestra_ui_lint.py"), "--ui", str(ui_path),
            "--glyph-manifest", str(manifest), *flags,
        ], capture_output=True, timeout=10, cwd=HERE,
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONUTF8": "0", "LC_ALL": "C"})

    def test_clean_integration_fixture(self):
        result = self.run_linter(FIXTURES / "ui.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"pass: 0 error(s), 0 warning(s)", result.stdout)
        self.assertIn(b"Widths are estimates", result.stdout)

    def test_combined_findings_and_deterministic_bytes_across_hash_seeds(self):
        fixture = FIXTURES / "ui_with_findings.json"
        result = self.run_linter(fixture, "--format", "json", seed="12")
        repeat = self.run_linter(fixture, "--format", "json", seed="34")
        self.assertEqual((result.returncode, repeat.returncode), (1, 1))
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout, repeat.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "fail")
        self.assertEqual(report["unicode_data_version"], unicodedata.unidata_version)
        self.assertEqual(report["warnings"], 1)
        self.assertEqual(report["errors"], 11)
        self.assertEqual({d["code"] for d in report["diagnostics"]}, {
            "MISSING_GLYPH", "REPLACEMENT_CHAR", "CONTROL_CHAR", "INVALID_CODE_POINT",
            "WIDTH_LIMIT", "DUPLICATE_MENU_ID", "PRIORITY_COLLISION", "LENGTH_LIMIT", "LIKELY_MOJIBAKE",
        })

    def test_warning_is_nonblocking_unless_strict(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            ui_file, manifest_file = Path(tmp) / "ui.json", Path(tmp) / "glyphs.json"
            ui_file.write_text(json.dumps(ui_data("cafÃ©")), encoding="utf-8")
            manifest_file.write_text(json.dumps(manifest_data("cafÃ©")), encoding="utf-8")
            normal = self.run_linter(ui_file, "--format", "json", manifest=manifest_file)
            strict = self.run_linter(ui_file, "--format", "json", "--warnings-as-errors",
                                     manifest=manifest_file)
        self.assertEqual(normal.returncode, 0)
        self.assertEqual(strict.returncode, 1)
        n, s = json.loads(normal.stdout), json.loads(strict.stdout)
        self.assertEqual((n["status"], s["status"]), ("pass", "fail"))
        self.assertEqual(n["diagnostics"], s["diagnostics"])
        self.assertEqual((s["errors"], s["warnings"]), (0, 1))

    def test_invalid_inputs_do_not_look_like_lint_failures(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            file = Path(tmp) / "input.json"
            for raw, expected_code, expected_error in (
                (b'{"schema":"\xff"}', "INVALID_UTF8", "invalid UTF-8 at byte 11"),
                (b'{"n": NaN}', "INPUT_ERROR", "non-JSON number NaN"),
                (br'{"n": {"x": 1, "\u0078": 2}}', "INPUT_ERROR", "duplicate JSON key 'x'"),
                (b'{"schema": }', "INPUT_ERROR", "Expecting value"),
            ):
                with self.subTest(raw=raw[:50]):
                    file.write_bytes(raw)
                    result = self.run_linter(file, "--format", "json")
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stderr, b"")
                    report = json.loads(result.stdout)
                    self.assertEqual(report["status"], "invalid_input")
                    self.assertEqual(report["diagnostics"][0]["code"], expected_code)
                    self.assertIn(expected_error, report["diagnostics"][0]["message"])
            manifest_result = self.run_linter(FIXTURES / "ui.json", "--format", "json", manifest=file)
            self.assertEqual(manifest_result.returncode, 2)
            self.assertIn(b"glyph manifest:1:12: Expecting value", manifest_result.stdout)

    def test_missing_file_has_no_traceback(self):
        result = self.run_linter(HERE / "nonexistent_ui.json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, b"")
        self.assertIn(b"INPUT_ERROR", result.stdout)
        self.assertIn(b"cannot read file", result.stdout)


if __name__ == "__main__":
    unittest.main()
