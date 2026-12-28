"""Offline checks for public docs, skills, CLI wrappers, and sanitization."""

import contextlib
import io
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import unittest
from unittest import mock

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

    def test_fdbg_v2_opcode_contract_and_command_classification(self):
        expected = dict(zip(range(17, 36), (
            "GATE_GET", "GATE_SET", "DIAG_DUMP", "DIAG_READ", "FLAG_CLEAR",
            "FS_STAT", "FS_READ_CHUNK", "FS_WRITE_BEGIN", "FS_WRITE_CHUNK",
            "FS_WRITE_COMMIT", "FS_WRITE_ABORT", "UI_TAP", "UI_GOTO",
            "UI_STATE", "FS_LIST", "FS_DELETE", "FS_BACKUPS", "FS_ROLLBACK",
            "FS_AUDIT")))
        self.assertEqual({name: getattr(cli, name) for name in expected.values()},
                         {name: code for code, name in expected.items()})
        self.assertEqual(cli.WRITE_MEMORY, 9)
        self.assertFalse(set(expected) & cli.V1_OPERATIONS)

        import fenestra_devtools as devtools
        self.assertEqual(devtools.REQUIRED_PROTOCOL, cli.PROTOCOL_VERSION)
        self.assertEqual(devtools.BRIDGE_FEATURE_ID, 24)
        self.assertEqual(devtools.CARD_WRITE_FEATURE_ID, 31)
        self.assertEqual(devtools.CARD_WRITE_FEATURE_ID, cli.FS_LIST)

        source = (ROOT / "host/z63_debug_cli.py").read_text(encoding="utf-8")
        match = re.search(r"choices=sorted\(FORBIDDEN_COMMANDS \| \{(.*?)\}\)\)", source, re.S)
        choices = set(re.findall(r'"([a-z0-9-]+)"', match.group(1))) | cli.FORBIDDEN_COMMANDS
        self.assertEqual(choices - cli.READ_ONLY_COMMANDS - cli.FORBIDDEN_COMMANDS,
                         {"trigger", "key", "toggle", "run-test", "config-set",
                          "probe-write", "pipeline", "dashboard",
                          "gate-set", "diag-read", "flag-clear",
                          "card-put", "card-delete", "card-rollback",
                          "ui-key", "ui-tap", "ui-goto"})
        self.assertFalse(cli.READ_ONLY_COMMANDS - choices)
        self.assertEqual(cli.PLUGIN_RESULTS, 36)
        self.assertNotIn(cli.PLUGIN_RESULTS, cli.V1_OPERATIONS)

        with mock.patch.object(cli.DebugBridgeClient, "_exchange") as exchange:
            bridge = cli.DebugBridgeClient.__new__(cli.DebugBridgeClient)
            bridge.protocol_version = cli.PROTOCOL_VERSION
            bridge.next_request = 0
            def echo(version, operation, request_id, arg0, address, arg1, data):
                reply = b"FDBR" + struct.pack("<HHIIIIII", version, operation, request_id,
                                             0, 24, 1, 0, 0) + struct.pack("<6I", arg0, 1, 0, 1, 0, 0)
                return (reply,) + struct.unpack_from("<4sHHIIIIII", reply)
            exchange.side_effect = echo
            for feature_id in (24, 31, 32):
                bridge.gate_get(feature_id)
                with self.assertRaises(ValueError):
                    bridge.gate_set(feature_id, True)
            for feature_id in (25, 30, 33, 35, 39, 40):
                bridge.gate_get(feature_id)
                bridge.gate_set(feature_id, True)
            for feature_id in (0, 41):
                with self.assertRaises(ValueError):
                    bridge.gate_set(feature_id, True)
            with self.assertRaises(ValueError):
                bridge.gate_get(41)
        self.assertEqual([call.args[1] for call in exchange.call_args_list],
                         [cli.GATE_GET, cli.GATE_GET, cli.GATE_GET] +
                         [cli.GATE_GET, cli.GATE_SET] * 6)
        self.assertEqual([call.args[3] for call in exchange.call_args_list],
                         [24, 31, 32] + [v for fid in (25, 30, 33, 35, 39, 40) for v in (fid, fid)])

        for relative in ("README.md", "docs/z63-debug-bridge.md",
                         "docs/fenestra-dev/ARCHITECTURE.md"):
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"FLASH_WRITE/ERASE\(17/18\)", relative)
        for relative in ("README.md", "docs/z63-debug-bridge.md",
                         "docs/DEBUG-CLI-QUICKSTART.md"):
            text = (ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("feature id `31`", text, relative)


if __name__ == "__main__":
    unittest.main()
