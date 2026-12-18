"""Offline unit tests for fenestra_deploy.py and fenestra_smoke.py."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
HOST = ROOT / "host"
for entry in (TOOLS, HOST):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import fenestra_deploy as deploy  # noqa: E402
import fenestra_smoke as smoke  # noqa: E402
import z63_debug_cli as cli  # noqa: E402


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FenestraDeployTests(unittest.TestCase):
    def _make_card_and_src(self, root: Path):
        card = root / "card"
        fen = card / "FENESTRA"
        fen.mkdir(parents=True)
        (fen / "GATE.CFG").write_bytes(b"gate-original")
        (fen / "S_236BBD.BIN").write_bytes(b"state-original")
        (fen / "B_236BBD.FLG").write_bytes(b"flag-original")
        (fen / "keep_me.wlm").write_bytes(b"keep-original")
        (fen / "debug_bridge.wlm").write_bytes(b"old-bridge")
        (card / "ROOT_INFO.TXT").write_bytes(b"root-original")
        dcim = card / "DCIM"
        dcim.mkdir()
        (dcim / "PHOTO.JPG").write_bytes(b"photo-bytes")

        src = root / "src"
        src.mkdir()
        (src / "GATE.CFG").write_bytes(b"gate-attacker")
        (src / "S_236BBD.BIN").write_bytes(b"state-attacker")
        (src / "B_236BBD.FLG").write_bytes(b"flag-attacker")
        (src / "debug_bridge.wlm").write_bytes(b"new-bridge")
        (src / "new_mod.wlm").write_bytes(b"new-mod")
        backup = root / "backups"
        return card, src, backup

    def test_dry_run_makes_no_changes_and_lists_protected_skips(self):
        with tempfile.TemporaryDirectory() as tmp:
            card, src, backup = self._make_card_and_src(Path(tmp))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = deploy.main([
                    "--card", str(card), "--src", str(src), "--dry-run",
                ])
            self.assertEqual(code, 0)
            report = json.loads(output.getvalue())
            self.assertTrue(report["ok"])
            self.assertEqual(report["mode"], "dry-run")
            self.assertFalse(report["backup_created"])
            self.assertFalse(backup.exists())
            self.assertEqual(
                sorted(report["skipped_protected"]),
                ["B_236BBD.FLG", "GATE.CFG", "S_236BBD.BIN"],
            )
            self.assertEqual(
                [item["path"] for item in report["planned_updates"]],
                ["debug_bridge.wlm", "new_mod.wlm"],
            )
            self.assertEqual((card / "FENESTRA" / "debug_bridge.wlm").read_bytes(), b"old-bridge")
            self.assertFalse((card / "FENESTRA" / "new_mod.wlm").exists())

    def test_apply_backs_up_updates_only_selected_and_preserves_protected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            card, src, backup = self._make_card_and_src(root)
            report_path = root / "deploy-report.json"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = deploy.main([
                    "--card", str(card),
                    "--src", str(src),
                    "--backup-dir", str(backup),
                    "--only", "debug_bridge.wlm",
                    "--report", str(report_path),
                ])
            self.assertEqual(code, 0)
            report = json.loads(output.getvalue())
            self.assertEqual(report, json.loads(report_path.read_text(encoding="utf-8")))
            self.assertTrue(report["ok"])
            self.assertTrue(report["backup_created"])
            self.assertTrue(report["backup_verified"])
            self.assertTrue(report["deploy_verified"])
            self.assertTrue(report["protected_verified"])
            self.assertEqual(report["filtered_out"], ["new_mod.wlm"])
            self.assertEqual((card / "FENESTRA" / "debug_bridge.wlm").read_bytes(), b"new-bridge")
            self.assertFalse((card / "FENESTRA" / "new_mod.wlm").exists())
            self.assertEqual((card / "FENESTRA" / "GATE.CFG").read_bytes(), b"gate-original")
            self.assertEqual((card / "FENESTRA" / "S_236BBD.BIN").read_bytes(), b"state-original")
            self.assertEqual((card / "FENESTRA" / "B_236BBD.FLG").read_bytes(), b"flag-original")
            self.assertEqual((card / "FENESTRA" / "keep_me.wlm").read_bytes(), b"keep-original")
            self.assertEqual((card / "ROOT_INFO.TXT").read_bytes(), b"root-original")
            self.assertEqual((card / "DCIM" / "PHOTO.JPG").read_bytes(), b"photo-bytes")

            backup_dir = Path(report["backup_path"])
            self.assertEqual((backup_dir / "debug_bridge.wlm").read_bytes(), b"old-bridge")
            self.assertEqual((backup_dir / "GATE.CFG").read_bytes(), b"gate-original")
            manifest = json.loads((backup_dir / "backup-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(
                manifest["files"]["debug_bridge.wlm"]["sha256"],
                _sha256(b"old-bridge"),
            )
            self.assertEqual(
                report["updated_files"][0]["dst_sha256"],
                _sha256(b"new-bridge"),
            )

    def test_rejects_backup_dir_inside_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            card, src, _ = self._make_card_and_src(Path(tmp))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = deploy.main([
                    "--card", str(card),
                    "--src", str(src),
                    "--backup-dir", str(card / "backups"),
                ])
            self.assertEqual(code, 2)
            report = json.loads(output.getvalue())
            self.assertFalse(report["ok"])
            self.assertIn("outside --card", report["error"]["message"])


class FenestraSmokeWrapperTests(unittest.TestCase):
    def test_smoke_wrapper_delegates_to_cli_smoke(self):
        with mock.patch.object(cli, "main", return_value=0) as patched:
            code = smoke.main(["--timeout", "3"])
        self.assertEqual(code, 0)
        patched.assert_called_once_with(["smoke", "--timeout", "3"])


if __name__ == "__main__":
    unittest.main()
