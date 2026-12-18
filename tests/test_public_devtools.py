"""Offline checks for public docs, skills, CLI wrappers, and sanitization."""

import contextlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import z63_debug_cli as cli  # noqa: E402

DOCS = (
    "docs/fenestra-dev/ARCHITECTURE.md",
    "docs/fenestra-dev/C201-ADDRESS-TABLE.md",
    "docs/fenestra-dev/PLUGIN-GUIDE.md",
    "docs/fenestra-dev/DEVTOOLS.md",
    "docs/z63-debug-bridge.md",
)
SKILLS = (
    "skills/z63-fenestra-dev/SKILL.md",
    "skills/z63-fenestra-native-menu/SKILL.md",
    "skills/z63-fenestra-font-zh/SKILL.md",
    "skills/z63-fenestra-debug-bridge/SKILL.md",
)


class PublicDevtoolsTests(unittest.TestCase):
    def test_sanitization_gate_passes(self):
        result = subprocess.run(
            [sys.executable, "-B", "tools/check_public_sanitization.py"],
            cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("sanitization passed", result.stdout)

    def test_docs_and_skills_have_required_contracts(self):
        for relative in DOCS + SKILLS:
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertNotIn("E:" + "\\", text, relative)
        architecture = (ROOT / DOCS[0]).read_text(encoding="utf-8")
        self.assertIn("[0x41800000, 0x451f8fff]", architecture)
        self.assertIn("flags=0x3", architecture)
        address = (ROOT / DOCS[1]).read_text(encoding="utf-8")
        self.assertIn("0x221d", address)
        self.assertIn("bit 9", address)
        guide = (ROOT / DOCS[2]).read_text(encoding="utf-8")
        self.assertIn("hif_reader.py", guide)
        self.assertIn("stock_zh_glyph_guard.py", guide)
        self.assertIn("core.hooks", guide)
        self.assertIn("FX_SDK_NATIVE", guide)
        self.assertIn("内部 NVM", guide)
        debug = (ROOT / DOCS[4]).read_text(encoding="utf-8")
        self.assertIn("--json", debug)
        self.assertIn("flash-write", debug)
        for relative in SKILLS:
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), relative)
            self.assertIn("name:", text, relative)
            self.assertIn("description:", text, relative)

    def test_cli_json_flag_and_forbidden_commands(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["flash-write", "--json"]), 2)
        document = json.loads(output.getvalue())
        self.assertEqual(document["command"], "flash-write")
        self.assertFalse(document["accepted"])
        self.assertFalse(document["flash_write"])
        for command in sorted(cli.FORBIDDEN_COMMANDS):
            self.assertIsNotNone(cli.forbidden_command(command))
        self.assertIn("--json", (ROOT / "scripts/z63_debug_cli.ps1").read_text(encoding="utf-8"))
        self.assertIn("--json", (ROOT / "scripts/z63_debug_cli.sh").read_text(encoding="utf-8"))
        debug = (ROOT / DOCS[4]).read_text(encoding="utf-8")
        samples = re.findall(r"```json\n(.*?)\n```", debug, flags=re.DOTALL)
        self.assertGreaterEqual(len(samples), 2)
        for sample in samples:
            self.assertIsInstance(json.loads(sample), dict)


if __name__ == "__main__":
    unittest.main()
