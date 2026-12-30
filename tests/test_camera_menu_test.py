"""Exercise the actual menu round with a simulated USB session."""
from contextlib import contextmanager, redirect_stdout
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import camera_menu_test as batch
import z63_debug_cli as api


class MenuRound(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        profile = struct.pack("<8sIQ", b"FXGT6", 1, 0x390ac081004092)
        for name, data in zip(batch.FILES, (b"pkg", b"boot",
                              profile + struct.pack("<I", zlib.crc32(profile)), b"23\r\n")):
            (self.base / name).write_bytes(data)
        self.files, _ = batch.reference(self.base)
        self.page, self.row = 690, 0
        self.actions = []
        self.closed = False
        self.gate = True
        self.hello = {"model": "Nikon Z6III", "firmware": "C 2.01"}
        self.path = self.base / "run.jsonl"
        self.args = ["--baseline", str(self.base), "--log", str(self.path)]
        wait = patch.object(batch.time, "sleep")
        wait.start()
        self.addCleanup(wait.stop)

    @contextmanager
    def session(self, args, *, bridge_factory):
        self.assertIn(bridge_factory, (batch.RoundBridge, batch.ProbeBridge))
        try:
            yield None, None, self, self.hello
        finally:
            self.closed = True

    def status(self):
        return dict(protocol=2, attached=True, enabled=True, preimage_ok=True,
                    menu_snapshot_ready=True, modules={"total": 13, "active": 13},
                    logs={"dropped": 0})

    def gate_get(self, feature):
        self.assertEqual(feature, 24)
        return dict(master_on=True, armed=self.gate, persisted=True)

    def card_stat(self, name):
        return self.files[name]

    def ui_state(self):
        return dict(live_page=True, menu_installed=True, preimage_ok=True,
                    ui_key_confirmed=True, ui_goto_confirmed=True, master_on=True,
                    page_id=self.page, selected_row=self.row, rows=51,
                    armed_mask="0x390ac081004092")

    def ui_key(self, key):
        self.actions.append(key)
        if key == "right" and self.page == 690:
            self.page, self.row = 0x7000, 0
        elif key == "right" and self.page == 0x7000:
            self.page, self.row = (0x7010, 0x7011)[self.row], 3
        elif key == "back" and self.page in (0x7010, 0x7011):
            self.page, self.row = 0x7000, self.page - 0x7010
        elif key == "back" and self.page == 0x7000:
            self.page, self.row = 690, 0
        elif key == "right" and (self.page, self.row) == (266, 10):
            self.page, self.row = 0x7015, 2
        elif key == "back" and self.page == 0x7015:
            self.page, self.row = 266, 10
        elif self.page in (0x7000, 266) and key in ("up", "down"):
            self.row += 1 if key == "down" else -1
        else:
            self.fail("unexpected key")
        return {"injected": True}

    def run_round(self, *argv):
        with redirect_stdout(io.StringIO()) as out:
            rc = batch.main([*self.args, *argv], session=self.session)
        result = json.loads(out.getvalue())
        self.assertEqual(rc, 0 if result.get("ok") or result.get("dry_run") else 2)
        return result

    def execute(self):
        report = self.run_round("--execute", "--start", "690", "0")
        self.assertTrue(self.closed)
        return report

    def test_plan_never_opens_usb_or_creates_evidence(self):
        self.assertTrue(self.run_round()["dry_run"])
        self.assertFalse(self.closed or self.actions or self.path.exists())

    def test_probe_is_read_only_and_report_never_overwritten(self):
        self.assertTrue(self.run_round("--probe")["probe_only"])
        self.assertTrue(self.closed)
        with self.assertRaises(FileExistsError):
            self.execute()
        self.assertEqual(self.actions, [])

    def test_setup_menu_uses_directional_keys_and_restores_cursor(self):
        result = self.execute()
        self.assertTrue(result["ok"] and result["restored_initial"] and result["navigation_verified"])
        self.assertEqual(self.actions, ["right", "right", "back", "down", "right", "back", "up", "back"])
        self.assertEqual(result["saved_video"], {"h265_percent": 45, "prores_grade": "Proxy"})
        self.assertEqual(result["initial"], result["final"])
        rows = list(map(json.loads, self.path.read_text().splitlines()))
        self.assertEqual(sum(r["event"] == "verified" for r in rows), len(self.actions))
        self.assertEqual(sum(r["event"] == "file" for r in rows), 8)
        self.assertEqual(rows[-1]["event"], "complete")

    def test_remembered_second_category_is_preserved(self):
        self.page, self.row = 0x7000, 1
        result = self.run_round("--execute", "--start", str(self.page), "1")
        self.assertTrue(result["restored_initial"])
        self.assertEqual(self.actions, ["right", "back", "up", "right", "back", "down"])
        self.assertEqual((self.page, self.row), (0x7000, 1))

    def test_h265_reopens_twice_and_keeps_saved_selection(self):
        self.page, self.row = 266, 9
        result = self.run_round("--execute", "--start", "266", "9")
        self.assertEqual(self.actions, ["down", "right", "back", "right", "back", "up"])
        self.assertEqual(result["reopened_row"], 2)
        self.assertEqual(result["initial"], result["final"])

    def test_h265_wrong_selection_stops_with_exact_actual_row(self):
        self.page, self.row = 266, 10
        original = self.ui_key

        def wrong(key):
            reply = original(key)
            self.row = 0
            return reply

        with patch.object(self, "ui_key", side_effect=wrong):
            result = self.run_round("--execute", "--start", "266", "10")
        self.assertEqual(result["error"], "unexpected_page_or_row")
        self.assertEqual(self.actions, ["right"])
        self.assertEqual(json.loads(self.path.read_text().splitlines()[-2])["selected_row"], 0)

    def test_usb_indicator_never_receives_any_input(self):
        self.page = 1628
        result = self.run_round("--execute", "--start", "1628", "0")
        self.assertEqual(result["error"], "usb_display_no_navigation")
        self.assertFalse(result["navigation_verified"])
        self.assertEqual(result["attempts"], 0)
        self.assertFalse(self.actions)

    def test_usb_display_probe_reports_blocker_not_successful_navigation(self):
        self.page = 1628
        result = self.run_round("--probe")
        self.assertEqual(result["route"], "usb_display")
        self.assertTrue(result["probe_only"])
        self.assertFalse(result["navigation_verified"])
        self.assertFalse(self.actions)

    def test_unknown_stock_page_cannot_act(self):
        self.page = 500
        self.assertEqual(self.run_round("--execute", "--start", "500", "0")["error"],
                         "unsupported_start")
        self.assertEqual(self.actions, [])

    def test_setup_layout_must_match(self):
        with patch.object(self, "ui_state", return_value=dict(self.ui_state(), rows=50)):
            self.assertEqual(self.execute()["error"], "unexpected_setup_layout")
        self.assertFalse(self.actions)

    def test_wrong_pair_no_actions(self):
        self.files["BOOT.BIN"]["sha256"] = "0" * 64
        self.assertEqual(self.execute()["error"], "file_mismatch_BOOT.BIN")
        self.assertFalse(self.actions)

    def test_wrong_firmware_no_actions(self):
        self.hello["firmware"] = "C 2.02"
        self.assertEqual(self.execute()["error"], "wrong_or_unverified_target")
        self.assertFalse(self.actions)

    def test_no_permission_no_actions(self):
        self.gate = False
        self.assertEqual(self.execute()["error"], "developer_not_saved_or_off")
        self.assertFalse(self.actions)

    def test_start_changed_no_actions(self):
        self.row = 1
        self.assertEqual(self.execute()["error"], "start_position_changed")
        self.assertFalse(self.actions)

    def test_timeout_stops_after_one_action(self):
        with patch.object(self, "ui_key", side_effect=TimeoutError()) as key:
            self.assertEqual(self.execute()["error"], "timeout")
            key.assert_called_once_with("right")

    def test_ack_without_move_has_no_followup(self):
        with patch.object(self, "ui_key", return_value={"injected": True}) as key:
            self.assertEqual(self.execute()["error"], "transition_not_confirmed")
            key.assert_called_once_with("right")

    def test_unexpected_page_stops_without_further_keys(self):
        def jump_elsewhere(key):
            self.page = 0x7019
            return {"injected": True}

        with patch.object(self, "ui_key", side_effect=jump_elsewhere) as key:
            self.assertEqual(self.execute()["error"], "unexpected_page_or_row")
            key.assert_called_once_with("right")

    def test_probe_transport_never_accepts_keys(self):
        bridge = batch.ProbeBridge(Mock(spec=api.Client))
        with self.assertRaises(api.DebugBridgeError):
            bridge._request(api.REMOTE_KEY, arg0=api.KEY_CODES["down"])

    def test_transport_allowlist_never_passes_a_write_or_uncontrolled_action(self):
        bridge = batch.RoundBridge(Mock(spec=api.Client))
        for op, fields in ((api.REMOTE_KEY, {"arg0": api.KEY_CODES["ok"]}),
                           (api.REMOTE_KEY, {"arg0": api.KEY_CODES["menu"]}),
                           (api.UI_GOTO, {"arg0": 0x7000}), (api.PROBE_WRITE, {}),
                           (api.GATE_SET, {}), (api.FS_WRITE_BEGIN, {}),
                           (api.SCREENSHOT, {}), (api.FS_STAT, {"data": b"USER.MOV"})):
            with self.assertRaises(api.DebugBridgeError):
                bridge._request(op, **fields)


if __name__ == "__main__":
    unittest.main()
