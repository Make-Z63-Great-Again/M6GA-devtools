from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import zh_font_bench as bench
import zh_layout_stress as layout


class LayoutTests(unittest.TestCase):
    def case(self, text, box, reserved=0):
        return dict(id="t", surface="i-menu", font="f", text=text,
                    box_px=box, reserved_px=reserved)

    def test_mixed_overflow_uses_actual_advances(self):
        got = layout.check_case(self.case("中Wi", 30, 5), {"中": 16, "W": 10, "i": 2, "…": 5})
        self.assertEqual((got["text_px"], got["budget_px"], got["remaining_px"]), (28, 25, -3))
        self.assertEqual((got["shown"], got["shown_px"]), ("中…", 21))

    def test_boundary_and_reserved(self):
        got = layout.check_case(self.case("中文", 34, 2), {"中": 16, "文": 16})
        self.assertEqual((got["status"], got["text_px"], got["shown"]), ("tight", 32, "中文"))
        self.assertEqual(layout.check_case(self.case("中文", 35, 1),
                         {"中": 16, "文": 16})["status"], "fit")

    def test_unknown_is_not_estimated(self):
        got = layout.check_case(self.case("中文", 30), {"中": 16, "…": 8})
        self.assertEqual((got["status"], got["missing"], got["text_px"]), ("unmeasured", ["文"], None))

    def test_missing_ellipsis_and_no_room_distinguished(self):
        case = self.case("中", 2)
        self.assertEqual(layout.check_case(case, {"中": 6})["truncation"], "ellipsis_unmeasured")
        got = layout.check_case(case, {"中": 6, "…": 3})
        self.assertEqual((got["truncation"], got["shown_px"]), ("no_room_for_ellipsis", 0))

    def test_no_partial_combining_cluster(self):
        got = layout.check_case(self.case("中a\u0301", 6), {"中": 6, "a": 3})
        self.assertEqual((got["status"], got["unsupported"]), ("unsupported", ["U+0301"]))

    def test_invalid_metric_and_impossible_reservation(self):
        with self.assertRaises(ValueError):
            layout.validate_metrics(dict(schema=layout.METRIC_SCHEMA, source="x", fonts={"f": {"中": True}}))
        with self.assertRaises(ValueError):
            layout.validate_scenarios(dict(schema=layout.SCENARIO_SCHEMA, source="x",
                        cases=[self.case("中", 3, 4)]), {"f": {"中": 2}})


class BenchTests(unittest.TestCase):
    def test_comments_compatibility_and_non_bmp(self):
        self.assertEqual(bench.parse_list("# heading\n中 # one\nU+20000\nU+F900\n", 3),
                         [0x4E2D, 0x20000, 0xF900])

    def test_exact_unique_han_validation(self):
        for text, error in [("中\nU+4E2D", "duplicate"), ("A", "not an assigned Han"),
                            ("U+D800", "invalid Unicode scalar"), ("中", "expected 3500")]:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, error):
                bench.parse_list(text)

    def test_manifest_duplicates_not_counted(self):
        d = {"schema": bench.SCHEMA, "source": "fixture", "codepoints": ["中", "U+4E2D"]}
        with self.assertRaisesRegex(ValueError, "duplicate"):
            bench.parse_manifest(json.dumps(d))

    def test_manifest_rejects_invalid_scalar_and_schema(self):
        with self.assertRaisesRegex(ValueError, "invalid Unicode scalar"):
            bench.parse_manifest(json.dumps(dict(schema=bench.SCHEMA,
                                             source="fixture", codepoints=["U+110000"])))
        with self.assertRaisesRegex(ValueError, "expected"):
            bench.parse_manifest('{"schema":"not a lookup manifest"}')

    def test_order_is_stable_and_hits_are_exact(self):
        q = [0x4E00, 0x4E01, 0x4E02, 0x4E03]
        first = bench.shuffled(q, 77)
        self.assertEqual(first, bench.shuffled(list(reversed(q)), 77))
        for x in (q, first):
            result = bench.bench({q[0]: True}, x, 2, 3, {q[0]})
            self.assertEqual((result["hits_per_pass"], result["misses_per_pass"],
                              result["lookups_per_sample"]), (1, 3, 12))
        with self.assertRaises(RuntimeError):
            bench.bench({}, q, 1, 1, {q[0]})


class CLITests(unittest.TestCase):
    def layout_run(self, *args):
        path = Path(layout.__file__)
        return subprocess.run([sys.executable, "-B", str(path), *args],
                              text=True, capture_output=True, check=False)

    def test_demo_expected_truncations(self):
        p = self.layout_run("--demo", "--gate")
        d = json.loads(p.stdout)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertEqual(d["metric_mode"], "synthetic")
        self.assertEqual(d["counts"]["overflow"], 2)
        self.assertEqual({c["id"]: c["shown"] for c in d["cases"] if c["status"] == "overflow"},
                         {"evf-message": "当前拍摄设置…", "i-menu-tile": "自动对焦…"})
        self.assertTrue(all(c["shown_px"] <= c["budget_px"] for c in d["cases"]))

    def test_supplied_profiles_and_boxes(self):
        with tempfile.TemporaryDirectory() as t:
            f, c = Path(t) / "metrics.json", Path(t) / "cases.json"
            f.write_text(json.dumps(dict(schema=layout.METRIC_SCHEMA, source="fixture-measured",
                                         fonts={"f": {"中": 9}})), encoding="utf-8")
            c.write_text(json.dumps(dict(schema=layout.SCENARIO_SCHEMA, source="fixture-box",
                                         cases=[dict(id="t", surface="LCD", font="f", text="中",
                                                     box_px=10, reserved_px=0)])), encoding="utf-8")
            p = self.layout_run("--metrics", str(f), "--scenarios", str(c), "--gate")
        self.assertEqual(p.returncode, 0, p.stderr)
        d = json.loads(p.stdout)
        self.assertEqual((d["metric_mode"], d["scenario_source"], d["cases"][0]["text_px"]),
                         ("user_supplied_unverified", "fixture-box", 9))

    def test_full_cli_fixture_coverage_and_gate(self):
        # Generated contiguous scalars are artificial test data, not a frequency list.
        cps = list(range(0x4E00, 0x4E00 + 3500))
        with tempfile.TemporaryDirectory() as t:
            h, m = Path(t) / "han.txt", Path(t) / "manifest.json"
            h.write_text("\n".join(map(bench.tag, cps)), encoding="utf-8")
            m.write_text(json.dumps(dict(schema=bench.SCHEMA, source="generated fixture",
                                         codepoints=list(map(bench.tag, cps[1:])))), encoding="utf-8")
            p = subprocess.run([sys.executable, "-B", bench.__file__,
                    "--han-list", str(h), "--han-source", "generated fixture", "--manifest", str(m),
                    "--samples", "2", "--passes", "2", "--require-full"],
                    text=True, capture_output=True, check=False)
        self.assertEqual(p.returncode, 1, p.stderr)
        d = json.loads(p.stdout)
        self.assertEqual(d["coverage"]["hits"], 3499)
        self.assertEqual(d["coverage"]["missing_codepoints"], ["U+4E00"])
        self.assertEqual(d["workloads"]["stable_shuffled"]["lookups_per_sample"], 7000)


if __name__ == "__main__":
    unittest.main()
