"""Unit tests for the offline stock glyph gate; no hardware or font is used."""
from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
import contextlib
import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import stock_zh_glyph_guard as guard


def manifest(face, text):
    return {
        "version": 1,
        "face": face,
        "evidence": "synthetic example, not a device claim",
        "codepoints": [f"U+{ord(c):04X}" for c in sorted(set(text))],
    }


def label(**fields):
    return dict(id="reset", text="厂设", **fields)


class GlyphGuardTests(unittest.TestCase):
    def cli(self, labels, stock, misans=None, emit=True):
        files = {
            "labels.json": {"version": 1, "labels": labels},
            "stock.json": stock,
            "misans.json": misans,
        }

        def read(path):
            item = files[path.name]
            return item if isinstance(item, bytes) else json.dumps(item).encode("ascii")

        argv = ["--labels", "labels.json", "--stock", "stock.json"]
        if misans is not None:
            argv += ["--misans", "misans.json"]
        if emit:
            argv += ["--header", "output.h"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(Path, "read_bytes", read):
            with patch.object(guard, "write_header") as write:
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    result = guard.main(argv)
                header = write.call_args.args[1] if write.called else None
        return result, json.loads(stdout.getvalue()) if stdout.getvalue() else None, header, stderr.getvalue()

    def test_original_and_evidence_hash(self):
        stock = manifest("stock", "厂设")
        code, report, header, _ = self.cli([label(curated="重置")], stock)
        self.assertEqual(code, 0)
        self.assertEqual(report["labels"][0]["selected"], "text")
        self.assertIsNone(report["misans"])
        self.assertIsNone(report["labels"][0]["candidates"]["text"]["misans_missing"])
        self.assertEqual(report["stock"]["manifest_sha256"],
                         hashlib.sha256(json.dumps(stock).encode("ascii")).hexdigest())
        self.assertIn(guard.c_literal("厂设"), header)

    def test_curated_exact_and_misans_cannot_select(self):
        code, report, header, _ = self.cli(
            [label(curated="重置", ascii_fallback="Reset")],
            manifest("stock", "重置Reset"),
            manifest("misans", "厂设"),
        )
        self.assertEqual(code, 0)
        row = report["labels"][0]
        self.assertEqual(row["selected"], "curated")
        self.assertEqual(row["candidates"]["text"]["stock_missing"], ["U+5382", "U+8BBE"])
        self.assertEqual(row["candidates"]["text"]["misans_missing"], [])
        self.assertNotIn(guard.c_literal("厂设"), header)

    def test_verified_ascii_is_exact(self):
        fallback = 'Reset "C" \\ ??/ 9'
        code, report, header, _ = self.cli(
            [label(curated="重置", ascii_fallback=fallback)], manifest("stock", fallback))
        self.assertEqual(code, 0)
        row = report["labels"][0]
        self.assertEqual(row["selected"], "ascii_fallback")
        self.assertEqual(row["candidates"]["ascii_fallback"]["text"], fallback)
        escaped = guard.c_literal(fallback)
        self.assertIn(escaped, header)
        self.assertEqual(bytes.fromhex(escaped[1:-1].replace(r"\x", "")).decode(), fallback)
        self.assertNotIn("??/", header)

    def test_fail_closed_with_ascii_unverified_and_misans_complete(self):
        code, report, header, _ = self.cli([label(ascii_fallback="Reset")],
                                            manifest("stock", "Rst"), manifest("misans", "厂设Reset"))
        self.assertEqual(code, 1)
        self.assertFalse(report["passed"])
        row = report["labels"][0]
        self.assertIsNone(row["selected"])
        self.assertEqual(row["candidates"]["ascii_fallback"]["stock_missing"], ["U+0065"])
        self.assertIsNone(header)

    def test_one_bad_row_blocks_entire_header(self):
        code, report, header, _ = self.cli(
            [dict(id="pass", text="OK"), dict(id="fail", text="厂")], manifest("stock", "OK"))
        self.assertEqual(code, 1)
        self.assertEqual([row["selected"] for row in report["labels"]], [None, "text"])
        self.assertIsNone(header)

    def test_deterministic_header_and_audit_only(self):
        stock = manifest("stock", "OK")
        labels = [dict(id="Zlast", text="OK"), dict(id="Afirst", text="OK")]
        a = self.cli(labels, stock)
        b = self.cli(list(reversed(labels)), stock)
        self.assertEqual(a, b)
        self.assertEqual(self.cli(labels, stock, emit=False)[2], None)

    def test_invalid_labels_guard_source_and_display(self):
        invalid = [
            {"id": 'break\n#include "x"', "text": "OK"},
            label(curated=""),
            label(ascii_fallback="   "),
            label(ascii_fallback="É"),
            label(ascii_fallback="OK\n"),
            label(ascii_fallback="OK\x7f"),
            label(ascii_fallback="OK\0"),
            {"id": "x", "text": "A\u0301"},
            {"id": "x", "text": "厂\ufe0f"},
            {"id": "x", "text": "厂\ud800"},
            {"id": "x", "text": "厂\u202e"},
            {"id": "x", "text": "厂" * 86},
        ]
        for row in invalid:
            with self.subTest(row=row):
                code, report, header, error = self.cli([row], manifest("stock", "OK"))
                self.assertEqual((code, report, header), (2, None, None))
                self.assertIn("glyph guard:", error)

    def test_invalid_coverage_and_duplicate_ids(self):
        good = manifest("stock", "厂设")
        invalid = [
            dict(good, face="misans"),
            dict(good, version=True),
            dict(good, evidence=""),
            dict(good, codepoints=["U+D800"]),
            dict(good, codepoints=["U+110000"]),
            dict(good, codepoints=["U+5382-U+53FF"]),
            dict(good, codepoints=["U+5382", "U+005382"]),
            b'{"version":1,"version":1,"face":"stock","evidence":"sample","codepoints":[]}',
            b"\xff",
        ]
        for coverage in invalid:
            with self.subTest(coverage=coverage):
                self.assertEqual(self.cli([label()], coverage)[0], 2)
        self.assertEqual(self.cli([label(), label()], good)[0], 2)
        self.assertEqual(self.cli([], good)[0], 2)

    def test_stock_coverage_cannot_be_implicit(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as exc:
                guard.main(["--labels", "labels.json"])
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("--stock", stderr.getvalue())

    def test_header_alias_is_rejected_before_read(self):
        stderr = io.StringIO()
        with patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected read")):
            with contextlib.redirect_stderr(stderr):
                code = guard.main(["--labels", "labels.json", "--stock", "stock.json",
                                   "--header", "./labels.json"])
        self.assertEqual(code, 2)
        self.assertIn("alias", stderr.getvalue())

    def test_c_byte_escaping_handles_hex_adjacency_and_quote(self):
        self.assertEqual(guard.c_literal('厂A"\\?'), r'"\xE5\x8E\x82\x41\x22\x5C\x3F"')


if __name__ == "__main__":
    unittest.main()
