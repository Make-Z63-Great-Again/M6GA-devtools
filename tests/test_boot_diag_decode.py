"""Synthetic 76-byte control-page snapshot checks for boot-diag-decode.py."""

import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "boot_diag_decode", ROOT / "tools" / "boot-diag-decode.py")
decode_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(decode_module)


class BootDiagDecodeTests(unittest.TestCase):
    def test_decode_ready_snapshot(self):
        raw = bytearray(76)
        struct.pack_into("<I", raw, 0, 4)
        struct.pack_into("<I", raw, 4, (1 << 1) | (1 << 3) | (1 << 5))
        struct.pack_into("<Q", raw, 8, 0x1122334455667788)
        struct.pack_into("<I", raw, 16, 0x46584441)
        struct.pack_into("<I", raw, 20, 8)
        struct.pack_into("<I", raw, 24, 0)
        struct.pack_into("<I", raw, 28, 3)
        struct.pack_into("<I", raw, 32, 0x7F)
        struct.pack_into("<I", raw, 36, 7)
        struct.pack_into("<Q", raw, 40, 0x70000000)
        struct.pack_into("<I", raw, 48, 1)
        struct.pack_into("<I", raw, 60, 0x1234)
        for offset, value in ((64, 1), (68, 2), (72, 3)):
            struct.pack_into("<I", raw, offset, value)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "BOOT-DIAG-76.bin"
            path.write_bytes(raw)
            result = decode_module.decode(path)
        self.assertEqual(result["source"], "BOOT-DIAG-76.bin")
        self.assertEqual(result["phase_name"], "READY")
        self.assertEqual(result["gate_bits"], ["ATTACHED", "READY", "COMMITTED"])
        self.assertEqual(result["drive"], "A")
        self.assertEqual(result["core_stage_name"], "COMPLETE")
        self.assertEqual(result["core_result_name"], "OK")
        self.assertEqual(result["loader_abi"], 3)
        self.assertEqual(result["loader_flags"], "0x0000007f")
        self.assertEqual(result["mount_latch_name"], "READY")
        self.assertEqual(result["diag_words"], ["0x00000001", "0x00000002", "0x00000003"])
        self.assertEqual(len(result["raw_hex"]), 152)

    def test_decode_boot_drive_b(self):
        raw = bytearray(76)
        struct.pack_into("<I", raw, 0, 4)
        struct.pack_into("<I", raw, 16, 0x46584442)  # FXD'B' (active slot B:)
        struct.pack_into("<I", raw, 20, 8)
        struct.pack_into("<I", raw, 28, 3)
        struct.pack_into("<I", raw, 48, 1)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "BOOT-DIAG-76.bin"
            path.write_bytes(raw)
            result = decode_module.decode(path)
        self.assertEqual(result["drive"], "B")
        self.assertEqual(result["phase_name"], "READY")
        self.assertEqual(result["core_stage_name"], "COMPLETE")

    def test_rejects_wrong_length(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "short.bin"
            path.write_bytes(bytes(75))
            with self.assertRaises(ValueError):
                decode_module.decode(path)


if __name__ == "__main__":
    unittest.main()
