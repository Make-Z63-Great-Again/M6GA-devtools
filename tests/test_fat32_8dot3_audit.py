"""Unit tests for the read-only FAT32 8.3 name audit."""

import contextlib
import csv
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fat32_8dot3_audit as audit  # noqa: E402


class Fat32NameAuditTests(unittest.TestCase):
    def test_name_boundaries(self):
        self.assertFalse(audit.risks("DEBUG_BR.WLM"))
        self.assertFalse(audit.risks("P_236BBD.BIN"))
        self.assertEqual(audit.risks("DEBUG_~1.WLM"), ["TILDE", "C201_INVALID"])
        self.assertEqual(audit.risks("debug_bridge.wlm"), ["SFN_RISK"])
        self.assertEqual(audit.risks("a" * 27 + ".wlm"), ["SFN_RISK"])
        self.assertIn("C201_INVALID", audit.risks("a" * 28 + ".wlm"))
        self.assertIn("WIN_RESERVED", audit.risks("COM1.wlm"))
        for name in ("long name", "FENESTRA2", "X.Y.Z", "A.JSON", "B~1", "中文"):
            self.assertTrue(audit.risks(name, directory=True), name)

    def test_mapping_has_30_unique_safe_short_names(self):
        with (ROOT / "tools" / "fat32_8dot3_mapping.tsv").open(encoding="ascii") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        self.assertEqual(len(rows), 15)
        names = [row[key] for row in rows
                 for key in ("short_wlm", "optional_archive_only")]
        self.assertEqual(len({name.upper() for name in names}), 30)
        self.assertFalse(any(map(audit.risks, names)))

    def test_scan_flags_risky_names_without_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "DEBUG_BR.WLM").write_bytes(b"synthetic")
            (root / "debug_bridge.wlm").write_bytes(b"synthetic")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                flagged = audit.scan(root)
            self.assertTrue(flagged)
            text = output.getvalue()
            self.assertIn("SFN_RISK\tdebug_bridge.wlm", text)
            self.assertNotIn("DEBUG_BR.WLM\t", text)


if __name__ == "__main__":
    unittest.main()
