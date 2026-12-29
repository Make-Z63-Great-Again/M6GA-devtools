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
        self.assertIn(bridge_factory, (batch.RoundBridge, batch.MenuOnceBridge))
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

    def ui_goto(self, page):
        self.actions.append(page)
        self.page, self.row = page, 0 if page == batch.ROOT else 3
        return dict(accepted=True, preimage_ok=True)

    def ui_key(self, key):
        self.assertEqual(self.page, batch.ROOT)
        self.actions.append(key)
        self.row += 1 if key == "down" else -1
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

    def test_round_starts_on_setup_and_only_moves_cursor_on_known_root(self):
        result = self.execute()
        self.assertTrue(result["ok"] and result["root_cursor_restored"])
        self.assertFalse(result["restored_initial"])
        self.assertEqual(self.actions, [0x7000, 0x7011, 0x7010, 0x7000, "down", "up"])
        self.assertEqual(result["saved_video"], {"h265_percent": 45, "prores_grade": "Proxy"})
        rows = list(map(json.loads, self.path.read_text().splitlines()))
        self.assertEqual(sum(r["event"] == "verified" for r in rows), len(self.actions))
        self.assertEqual(sum(r["event"] == "file" for r in rows), 8)
        self.assertEqual(rows[-1]["event"], "complete")

    def test_unmapped_origin_cannot_jump_or_receive_cursor_keys(self):
        self.page = 1628
        result = self.run_round("--execute", "--start", "1628", "0")
        self.assertEqual(result["error"], "need_live_supported_menu")
        self.assertFalse(self.actions)

    def test_authorized_menu_once_no_transition_has_no_followup(self):
        self.page = 1628
        with patch.object(self, "ui_key", return_value={"injected": True}) as key:
            self.assertEqual(self.run_round("--menu-once")["error"], "menu_ack_no_transition")
            key.assert_called_once_with("menu")
        self.assertFalse(self.actions)
        self.assertEqual(sum(row["event"] == "file" for row in
                             map(json.loads, self.path.read_text().splitlines())), 8)

    def test_authorized_menu_once_reaches_setup_and_stops(self):
        self.page = 1628

        def arrive(key):
            self.page = 690
            self.actions.append(key)
            return {"injected": True}

        with patch.object(self, "ui_key", side_effect=arrive):
            result = self.run_round("--menu-once")
        self.assertEqual(result["reached"], "setup")
        self.assertEqual(self.actions, ["menu"])

    def test_menu_once_timeout_stops_after_one_request(self):
        self.page = 1628
        with patch.object(self, "ui_key", side_effect=TimeoutError()) as key:
            self.assertEqual(self.run_round("--menu-once")["error"], "timeout")
            key.assert_called_once_with("menu")
        self.assertFalse(self.actions)

    def test_menu_once_wrong_state_cannot_act(self):
        self.assertEqual(self.run_round("--menu-once")["error"], "wrong_entry_state")
        self.assertFalse(self.actions)

    def test_entry_transport_never_allows_a_second_action_or_page_jump(self):
        bridge = batch.MenuOnceBridge(Mock(spec=api.Client))
        with self.assertRaises(api.DebugBridgeError):
            bridge._request(api.UI_GOTO, arg0=batch.ROOT)
        with self.assertRaises(api.DebugBridgeError):
            bridge._request(api.REMOTE_KEY, arg0=api.KEY_CODES["down"])
        with patch.object(batch.debug.InspectBridge, "_request", side_effect=TimeoutError()) as send:
            with self.assertRaises(TimeoutError):
                bridge._request(api.REMOTE_KEY, arg0=api.KEY_CODES["menu"])
            with self.assertRaises(api.DebugBridgeError):
                bridge._request(api.REMOTE_KEY, arg0=api.KEY_CODES["menu"])
            send.assert_called_once()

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
        with patch.object(self, "ui_goto", side_effect=TimeoutError()) as action:
            self.assertEqual(self.execute()["error"], "timeout")
            action.assert_called_once_with(batch.ROOT)

    def test_ack_without_move_fails_and_no_replay(self):
        with patch.object(self, "ui_goto", return_value={"accepted": True, "preimage_ok": True}) as action:
            self.assertEqual(self.execute()["error"], "transition_not_confirmed")
            action.assert_called_once_with(batch.ROOT)

    def test_unexpected_page_stops_without_keys(self):
        original = self.ui_goto
        with patch.object(self, "ui_goto", side_effect=lambda page: original(0x7019)):
            self.assertEqual(self.execute()["error"], "unexpected_page_or_row")
        self.assertEqual(self.actions, [0x7019])

    def test_unconfirmed_key_has_no_followup_key(self):
        with patch.object(self, "ui_key", return_value={"injected": True}) as key:
            self.assertEqual(self.execute()["error"], "transition_not_confirmed")
            key.assert_called_once_with("down")

    def test_transport_allowlist_never_passes_a_write_or_uncontrolled_action(self):
        bridge = batch.RoundBridge(Mock(spec=api.Client))
        for op, fields in ((api.REMOTE_KEY, {"arg0": api.KEY_CODES["ok"]}),
                           (api.UI_GOTO, {"arg0": 1628}), (api.PROBE_WRITE, {}),
                           (api.GATE_SET, {}), (api.FS_WRITE_BEGIN, {}),
                           (api.SCREENSHOT, {}), (api.FS_STAT, {"data": b"USER.MOV"})):
            with self.assertRaises(api.DebugBridgeError):
                bridge._request(op, **fields)


if __name__ == "__main__":
    unittest.main()
