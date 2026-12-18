"""Offline smoke tests for the C2.01 controlled debug CLI and PTP preimage profile."""

from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import ptp_contract  # noqa: E402
import z63_debug_cli  # noqa: E402
import z63_ptp_profile  # noqa: E402


class DebugCliSmokeTests(unittest.TestCase):
    def test_imports_are_inert_and_read_only(self):
        self.assertEqual(z63_debug_cli.BRIDGE_OPERATION, 10)
        self.assertEqual(z63_debug_cli.WRITE_MEMORY, 9)
        self.assertEqual(z63_debug_cli.PROTOCOL_VERSION, 2)
        self.assertFalse(hasattr(z63_debug_cli, "transport"))
        self.assertIn("z63-c202", ptp_contract.PROFILES)
        self.assertIn("C 2.01", ptp_contract.PROFILES["z63-c202"][1])
        self.assertEqual(len(z63_ptp_profile.HOOKS), 3)
        self.assertEqual(len(z63_ptp_profile.CALLBACKS), 5)

    def test_cli_help_runs_without_device(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(HOST / "z63_debug_cli.py"), "--help"],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Controlled Nikon Z6III C2.01 debug bridge CLI", proc.stdout)

    def test_verify_preimages_help_runs_without_firmware(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "tools" / "verify_c201_ptp_preimages.py"), "--help"],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Verify C2.01 PTP hook/callback preimages", proc.stdout)
