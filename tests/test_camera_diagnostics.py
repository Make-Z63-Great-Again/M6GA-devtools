"""Run without a camera. Fail on any unexpected command, including a write."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import camera_diagnostics as diag
import fenestra_devtools as dev
from z63_debug_cli import DebugBridgeError
from ptp_client import PtpError
from ptp_contract import NoUsbDevice


def sample_records():
    profile = struct.pack("<8sIQ", b"FXGT6", 1, 1 << 41)
    return {
        "BOOTDIAG.TXT": b"v0.5.2-beta.13 warm cycle=3 package_rc=0/ok\nmaster=1 loader_rc=0/ok",
        "BOOTREC.TXT": b"v0.5.2-beta.13 warm cycle=3\n#2 dbgbrdg load=12/empty worker=0 rows=0 menu=0/ok\n",
        "VIDRATE.CFG": b"20\r\n",
        "VIDRATE.LOG": b"ms 11 take 1 phase 1 h265 45 row 49 stock 225000000 used 101250000 row_applied 1 bits 10 source copy seq 1 skipped 0\n",
        "GATE.CFG": profile + struct.pack("<I", zlib.crc32(profile)),
    }


class Fixture:
    protocol = 2
    model = "Nikon Z6III"
    ready = True
    legacy_menu = False
    unavailable = False

    def __init__(self):
        self.requests = []
        self.files = sample_records()
        self.closed = False

    @contextmanager
    def session(self, args, *, bridge_factory):
        assert bridge_factory is diag.DiagnosticBridge
        try:
            yield None, None, self, {"firmware": "C 2.01", "model": self.model, "session": "sensitive"}
        finally:
            self.closed = True

    def status(self):
        self.requests.append("status")
        return {"protocol": self.protocol, "enabled": True, "attached": True,
                "preimage_ok": self.ready, "modules": {"total": 13}, "logs": {"dropped": 0}}

    def ui_state(self):
        self.requests.append("ui_state")
        return {"page_id": 266, "rows": 46, "live_page": not self.legacy_menu,
                "preimage_ok": True, "selected_row": 10}

    def logs(self, **kwargs):
        self.requests.append("logs")
        return {"records": [{"time_ms": 12, "level": 1, "text": "sensitive"}]}

    def plugin_results(self):
        self.requests.append("results")
        if self.unavailable:
            raise DebugBridgeError(3)
        return {"plugins": [{"file": "vidrate.wlm", "phase": 1, "untrusted": "sensitive"}]}

    def card_read(self, name, max_bytes):
        self.requests.append(name)
        if name not in self.files:
            raise DebugBridgeError(12)
        data = self.files[name]
        return data[:max_bytes], len(data)

    def card_read_range(self, name, offset, limit):
        self.requests.append("tail")
        data = self.files[name]
        return data[offset:offset + limit], len(data)


class DiagnosticsTests(unittest.TestCase):
    def test_mac_usb_phase_is_recorded_without_changing_transaction_recovery(self):
        from unittest.mock import Mock
        from ptp_usb import UsbPtp, HEADER
        for opcode, stage, direction in ((0x1001, "get_device_info", "out"),
                                         (0x1002, "open_session", "in"),
                                         (0x95e0, "hello", "in")):
            t = UsbPtp()
            t.device, t.ep_in, t.ep_out = Mock(), 0x81, 0x02
            t.device.write.side_effect = lambda ep, data, timeout: len(data)
            if direction == "out":
                t.device.write.side_effect = TimeoutError("sensitive")
            elif opcode == 0x1002:
                t.device.read.return_value = HEADER.pack(12, 3, 0x201e, 0)
            else:
                t.device.read.side_effect = TimeoutError("sensitive")
            def opening(*args, **kwargs):
                t._exchange(opcode, (), None, 0, 0)
            reply = diag.live(opening, object())
            self.assertEqual(reply["error_stage"], stage)
            self.assertEqual(reply["usb_direction"], direction)
            self.assertEqual(reply["error"], "ptp_session_already_open" if opcode == 0x1002 else "timeout")
            self.assertNotIn("sensitive", json.dumps(reply))
            self.assertIs(t.tainted, opcode != 0x1002)
            t.device.write.assert_called_once()

    def test_connection_errors_are_typed_redacted_and_never_replayed(self):
        import errno
        import camera_debug as debug
        class UsbTimeout(OSError):
            pass
        for problem, label in (
            (PtpError(0x201e), "ptp_session_already_open"),
            (PtpError(0x2019), "ptp_device_busy"),
            (PtpError(0x2005), "ptp_operation_unsupported"),
            (NoUsbDevice("sensitive"), "no_usb_device"),
            (UsbTimeout(errno.ETIMEDOUT, "sensitive"), "timeout"),
        ):
            for entry in (lambda session: diag.live(session, object(), samples=2),
                          lambda session: debug.execute(session, "inspect", detail="permissions")):
                with self.subTest(error=label), patch.object(dev, "open_session", side_effect=problem) as session:
                    out = entry(session)
                    session.assert_called_once()
                    self.assertFalse(out["ok"])
                    self.assertEqual(out["error"], label)
                    self.assertNotIn("sensitive", json.dumps(out))
        for exc in (PtpError(0x2020), RuntimeError("sensitive 0x201e")):
            with patch.object(dev, "open_session", side_effect=exc) as session:
                out = diag.live(session, object())
                self.assertEqual(out["error"], "connection_unavailable")
                self.assertNotIn("sensitive", json.dumps(out))

    def test_archive_no_session_and_no_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(dev, "open_session") as op:
            root = Path(tmp)
            for name, value in sample_records().items():
                (root / name).write_bytes(value)
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(dev.main(["ai-debug", "--snapshot", tmp]), 0)
            diagnostic = json.loads(output.getvalue())
            self.assertEqual(diagnostic["command"], "ai-debug")
            self.assertIs(diagnostic["command_is_read_only"], True)
            report = diagnostic["report"]
            self.assertTrue(report["gate"]["bridge_selected"])
            self.assertTrue(report["workers"]["dbgbrdg"]["not_loaded_at_boot"])
            self.assertEqual(report["findings"], [])
            self.assertEqual(report["takes"][0]["used"], 101250000)
            self.assertEqual(report["saved_video"], {"h265_percent": 45, "prores_grade": "HQ"})
            (root / "VIDRATE.LOG").unlink()
            try:
                (root / "VIDRATE.LOG").symlink_to(root / "BOOTREC.TXT")
            except OSError:
                pass
            self.assertIn("VIDRATE.LOG", diag.snapshot(tmp)["report"]["missing_records"])
            op.assert_not_called()

    def test_malformed_records_and_worker_failure(self):
        f = sample_records()
        f.update({"GATE.CFG": bytes(24), "VIDRATE.CFG": b"7", "BOOTREC.TXT":
                  b"v0.5.2-beta.12 cold cycle=1\n#1 vidrate load=0/ok worker=5 rc=2/state"})
        f["VIDRATE.LOG"] = f["VIDRATE.LOG"].replace(b"skipped 0", b"skipped 2")
        self.assertEqual(set(diag.analyze(f)["findings"]), {
            "unknown_or_invalid_profile", "unknown_video_config", "boot_records_disagree",
            "worker_error:vidrate", "rate_copy_incomplete"})

    def test_one_session_allowlist_and_redaction(self):
        m = Fixture()
        with patch.object(diag.time, "sleep"):
            out = diag.live(m.session, None, 2)
        self.assertTrue(out["ok"] and out["read_only"] and m.closed)
        self.assertEqual(m.requests, ["status", "ui_state"] * 2 + ["logs", "results", *diag.FILES])
        menu = out["samples"][-1]["menu"]
        self.assertEqual(menu["selected_row"], 10)
        self.assertEqual(menu["setup_rows"], 46)
        self.assertNotIn("rows", menu)
        self.assertNotIn("sensitive", json.dumps(out))
        self.assertEqual(out["report"]["takes"][0]["h265"], 45)

    def test_legacy_and_denied(self):
        m = Fixture()
        m.protocol = 1
        self.assertTrue(diag.live(m.session, None)["ok"])
        self.assertEqual(m.requests, ["status", "logs"])
        m = Fixture()
        m.unavailable = m.legacy_menu = True
        del m.files["VIDRATE.LOG"]
        out = diag.live(m.session, None)
        self.assertNotIn("page_id", out["samples"][0]["menu"])
        self.assertEqual(out["unavailable"], {"plugins": "unsupported", "VIDRATE.LOG": "not_found"})

    def test_stop_bad_preimage_wrong_body_or_timeout(self):
        m = Fixture()
        m.ready = False
        self.assertFalse(diag.live(m.session, None)["ok"])
        self.assertEqual(m.requests, ["status"])
        m = Fixture()
        m.model = "Other"
        self.assertFalse(diag.live(m.session, None)["ok"])
        self.assertEqual(m.requests, [])
        m = Fixture()
        with patch.object(m, "status", side_effect=TimeoutError("sensitive")) as op:
            out = diag.live(m.session, None)
            self.assertEqual(out["error"], "timeout")
            self.assertEqual(op.call_count, 1)
            self.assertTrue(m.closed)
            self.assertNotIn("sensitive", json.dumps(out))

    def test_demand_warmup_and_log_tail(self):
        m = Fixture()
        m.files["VIDRATE.LOG"] = b"x" * 9000 + b"\n" + m.files["VIDRATE.LOG"]
        status = m.status()
        with patch.object(m, "status", side_effect=[DebugBridgeError(8), DebugBridgeError(2), status]), \
                patch.object(diag.time, "sleep") as pause:
            out = diag.live(m.session, None)
            self.assertTrue(out["ok"])
            self.assertEqual(pause.call_count, 2)
            self.assertEqual(len(out["report"]["takes"]), 1)
            self.assertIn("tail", m.requests)

    def test_invalid_count_is_offline(self):
        for number in (0, -1, 5, True, 1.5):
            m = Fixture()
            self.assertFalse(diag.live(m.session, None, number)["ok"])
            self.assertEqual(m.requests, [])


if __name__ == "__main__":
    unittest.main()
