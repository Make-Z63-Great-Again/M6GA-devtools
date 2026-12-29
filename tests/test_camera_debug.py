"""No attached camera required. Confirm before/after semantics and bounded USB calls."""
from contextlib import contextmanager
from importlib.util import find_spec
import json
import struct
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import camera_debug as debug
import camera_mcp
from camera_diagnostics import DiagnosticBridge
from ptp_client import Client
import z63_debug_cli as api


class Device:
    def __init__(self):
        self.firmware = "C 2.01"
        self.dev = True
        self.page, self.row = 0x10a, 10
        self.status_ok = True
        self.entries = self.closed = 0
        self.keys = []
        self.gates = {5: True}
        self.slots = [0] * 8
        self.data = bytes(range(16))
        self.calls = []
        self.delay = False

    @contextmanager
    def session(self, args, *, bridge_factory):
        self.entries += 1
        try:
            assert not args.detach_kernel_driver and not args.usbip
            assert bridge_factory in (debug.ControlBridge, debug.InspectBridge)
            yield None, None, self, {"model": "NIKON Z 6III", "firmware": self.firmware}
        finally:
            self.closed += 1

    def status(self):
        self.calls.append("status")
        return dict(protocol=2, attached=True, enabled=True, preimage_ok=self.status_ok,
                    modules={"total": 13, "active": 13}, logs={"cached": 2, "dropped": 0})

    def gate_get(self, code):
        self.calls.append(("get", code))
        return dict(armed=self.dev if code == 24 else self.gates.get(code, False),
                    visible=True, master_on=True, persisted=True)

    def gate_set(self, code, value, persist):
        assert not persist
        self.calls.append(("set", code))
        self.gates[code] = value
        return self.gate_get(code)

    def ui_state(self):
        return dict(page_id=self.page, selected_row=self.row, live_page=self.page is not None,
                    ui_key_confirmed=True, ui_goto_confirmed=True, preimage_ok=True,
                    master_on=True, armed_mask="0x390ac081004092")

    def ui_key(self, key):
        self.keys.append(key)
        if self.delay:
            raise TimeoutError("local path must not leak")
        if key == "right":
            self.page, self.row = 0x7015, 2
        if key == "back":
            self.page, self.row = 0x10a, 10
        if key == "menu":
            self.page, self.row = None, 0
        return {"injected": True}

    def ui_goto(self, page):
        self.page, self.row = page, 0
        return dict(accepted=True, preimage_ok=True)

    def probe_read(self, start, length):
        return self.data[start:start + length]

    def probe_write(self, start, data):
        assert start == 0 and len(data) == 16
        self.data = data

    def config_get(self, slot):
        return dict(key=slot, value=self.slots[slot], writable=True)

    def config_set(self, slot, value):
        self.slots[slot] = value

    def trigger(self, action, timeout):
        return dict(completed=True, sequence=1, result=0)

    def screenshot(self, timeout):
        return dict(page_id=self.page, selected_row=self.row, width=1024, height=682,
                    data=bytes((16, 16, 128, 128)) * (512 * 682) + bytes([255]) * (1024 * 682))


class Controls(unittest.TestCase):
    def setUp(self):
        self.d = Device()
        no_wait = patch.object(debug.time, "sleep")
        no_wait.start()
        self.addCleanup(no_wait.stop)

    def call(self, op, **args):
        result = debug.execute(self.d.session, op, **args)
        self.assertEqual(self.d.entries, self.d.closed)
        return result

    def test_inspect_and_trace(self):
        report = self.call("inspect", detail="permissions")
        self.assertTrue(report["ok"] and report["developer_mode"])
        self.assertEqual(len(report["menu"]["r10_active_bits"]), 13)
        self.assertEqual(report["module_counts"], {"total": 13})
        with patch.object(self.d, "card_stat", create=True, side_effect=api.DebugBridgeError(12)):
            detailed = self.call("inspect", detail="all")
        self.assertTrue(detailed["ok"])
        self.assertEqual(list(detailed["unavailable"]), list(debug.INFO_FILES))
        self.assertEqual(len(detailed["debug_slots"]), 8)
        report = self.call("trace", count=6, interval_ms=300)
        self.assertEqual(len(report["samples"]), 6)
        self.assertEqual(report["menu_transitions"], 0)

    def test_unmapped_page_is_not_the_other_features_menu(self):
        self.d.page, self.d.row = 1628, 0
        menu = self.call("inspect", detail="permissions")["menu"]
        self.assertEqual((menu["page"], menu["page_id"]), ("unmapped", 1628))
        with self.assertRaises(debug.Stop):
            debug._menu_identity(menu)
        with patch.object(self.d, "screenshot") as capture:
            self.assertEqual(self.call("screen")["error"], "need_live_supported_menu")
            capture.assert_not_called()
        self.assertFalse(self.call("menu", steps=["expect:other:0", "down:other:1"])["ok"])
        with patch.object(self.d, "ui_goto") as jump:
            self.assertEqual(self.call("menu", steps=["goto:fenestra:0"])["error"],
                             "need_live_supported_menu")
            jump.assert_not_called()
        self.assertFalse(self.d.keys)
        self.d.page = 0x7019
        menu = self.call("inspect", detail="permissions")["menu"]
        self.assertEqual(menu["page"], "other")
        self.assertEqual(debug._menu_identity(menu), (0x7019, 0))

    def test_legacy_config_read_does_not_grant_writes(self):
        bridge = debug.ControlBridge(Client(None))
        reply = struct.pack("<II", 3, 71)
        with patch.object(bridge, "_request", return_value=(reply, 0)) as request:
            slot = bridge.config_get(3)
            self.assertEqual((slot["key"], slot["value"]), (3, 71))
            self.assertIsNone(slot["writable"])
            self.assertTrue(slot["present"])
            request.assert_called_once_with(api.CONFIG_GET, arg0=3, arg1=0)
        with patch.object(self.d, "config_get", return_value=slot), patch.object(self.d, "config_set") as write:
            result = self.call("config", slot=3, expected=71, value=72)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "slot_permission_unreported")
            write.assert_not_called()

    def test_config_shape_identity_and_write_ack(self):
        bridge = debug.ControlBridge(Client(None))
        for wire in (b"", bytes(7), bytes(12), bytes(17), struct.pack("<2I", 1, 0),
                     struct.pack("<4I", 3, 71, 4, 0), struct.pack("<4I", 3, 71, 3, 1)):
            with patch.object(bridge, "_request", return_value=(wire, 0)), self.assertRaises(ValueError):
                bridge.config_get(3)
        for wire in (struct.pack("<2I", 3, 71), struct.pack("<4I", 3, 70, 3, 0),
                     struct.pack("<4I", 3, 71, 1, 0)):
            with patch.object(bridge, "_request", return_value=(wire, 0)), self.assertRaises(ValueError):
                bridge.config_set(3, 71)
        with patch.object(bridge, "_request", return_value=(struct.pack("<4I", 3, 71, 3, 0), 0)):
            self.assertTrue(bridge.config_set(3, 71)["writable"])

    def test_screen_can_release_only_its_verified_caps_reply(self):
        legacy = struct.pack("<4I", 512, 0, 0, 0)
        bulk = struct.pack("<4I", 32768, 32832, api.FS_CAPS_FLAG_READ_BULK, 0)
        for mode in ("ready", "deferred", "timeout", "denied", "stale", "pending",
                     "bad_release", "no_control", "short", "no_room", "wrong_session"):
            with self.subTest(mode=mode):
                client = Client(None)
                client.control_available = mode != "no_control"
                client.session = 0x100000001
                client.last_id = 2
                client.release = Mock(return_value=dict(request_id=3, state=5, cancel_requested=False,
                                                        response_bytes=0, terminal=True))
                if mode == "bad_release":
                    client.release.return_value["request_id"] = 4
                bridge = debug.InspectBridge(client)
                ops = []

                def caps(op, **kwargs):
                    self.assertEqual((op, kwargs), (api.FS_CAPS, {"arg0": 32768}))
                    ops.append(op)
                    client.last_id += 1
                    if mode == "stale":
                        client.last_id += 1
                    if mode == "wrong_session":
                        client.session += 1
                    if mode == "pending":
                        client.pending = (3, 10, b"")
                    if mode == "timeout":
                        raise TimeoutError
                    if mode == "denied":
                        raise api.DebugBridgeError(5, api.FS_CAPS)
                    if mode == "short":
                        return legacy[:8], 0
                    return (bulk if mode == "ready" or (mode == "deferred" and len(ops) > 1)
                            else legacy), 0

                with patch.object(bridge, "_request", side_effect=caps):
                    if mode == "timeout":
                        with self.assertRaises(TimeoutError):
                            bridge.negotiate_fs_chunk(32768)
                    elif mode == "bad_release":
                        with self.assertRaises(ValueError):
                            bridge.negotiate_fs_chunk(32768)
                    else:
                        got = bridge.negotiate_fs_chunk(32768)
                        self.assertEqual(got, 32768 if mode in ("ready", "deferred") else 512)
                self.assertEqual(len(ops), 2 if mode in ("deferred", "no_room") else 1)
                if mode in ("deferred", "no_room", "bad_release"):
                    client.release.assert_called_once_with(3)
                else:
                    client.release.assert_not_called()

    def test_validate_before_opening(self):
        for steps in ([], ["right:choices:2"], ["goto:choices:0"], ["goto:unknown:1"],
                      ["goto:setup:1", "ok:video:0"], ["goto:video:0"] * 13,
                      ["goto:video:0", "menu:closed:0", "menu:setup:0"]):
            self.assertFalse(self.call("menu", steps=steps)["ok"])
        for value in ("master", "dbgbrdg", "safefmt", "dev_mode", "card_write", 24):
            self.assertFalse(self.call("feature", feature=value, expected=True, enabled=False)["ok"])
        self.assertFalse(self.call("config", slot=True, value=9, expected=0)["ok"])
        self.assertFalse(self.call("trace", count=24, interval_ms=1000)["ok"])
        self.assertFalse(self.call("test", action="write")["ok"])
        self.assertEqual(self.d.entries, 0)

    def test_connect_target_and_gate(self):
        self.d.firmware = "C 2.02"
        self.assertEqual(self.call("screen")["error"], "wrong_or_unverified_target")
        self.assertEqual(self.d.calls, [])
        self.d.firmware = "C 2.01"
        self.d.status_ok = False
        self.assertEqual(self.call("screen")["error"], "preimage_failed")
        self.d.status_ok = True
        self.d.dev = False
        for op, opts in (("menu", dict(steps=["goto:video:0"])), ("screen", {}),
                         ("test", dict(action="loopback")), ("config", dict(slot=0, expected=0, value=5)),
                         ("feature", dict(feature="gyroside", expected=True, enabled=False))):
            self.assertEqual(self.call(op, **opts)["error"], "enable_developer_mode_on_camera")
        self.assertFalse(self.d.keys)

    def test_position_verified_after_every_action(self):
        result = self.call("menu", steps=["expect:video-root:10", "right:choices:2",
                                          "back:video-root:10", "menu:closed:0"])
        self.assertTrue(result["ok"])
        self.assertEqual(self.d.keys, ["right", "back", "menu"])
        self.assertIn("limit", result)
        self.assertEqual(self.call("menu", steps=["goto:video:0"])["error"], "need_live_supported_menu")
        self.d.page = debug.PAGES["setup"]
        self.assertTrue(self.call("menu", steps=["goto:video:0"])["ok"])

    def test_stop_at_first_mismatch_or_timeout(self):
        steps = ["expect:video-root:10", "right:choices:0", "back:video-root:10"]
        self.assertEqual(self.call("menu", steps=steps)["error"], "menu_position_mismatch")
        self.assertEqual(self.d.keys, ["right"])
        self.d = Device()
        self.d.delay = True
        result = self.call("menu", steps=steps)
        self.assertEqual(self.d.keys, ["right"])
        self.assertEqual(result["error"], "timeout")
        self.assertEqual(result["unverified_action"], "right")
        self.assertNotIn("local path", json.dumps(result))

    def test_compare_change_restore(self):
        for before in (True, False):
            result = self.call("feature", feature="gyroside", expected=before, enabled=not before)
            self.assertTrue(result["ok"])
            self.assertEqual(result["after"], not before)
        self.assertFalse(self.call("feature", feature="gyroside", expected=False, enabled=True)["ok"])
        self.assertEqual(self.d.calls.count(("set", 5)), 2)
        self.assertTrue(self.call("config", slot=7, expected=0, value=23)["ok"])
        self.assertFalse(self.call("config", slot=7, expected=0, value=1)["ok"])
        self.assertTrue(self.call("config", slot=7, expected=23, value=0)["ok"])
        old = self.d.data
        self.assertTrue(self.call("test", action="loopback")["restored"])
        self.assertEqual(self.d.data, old)
        self.assertTrue(self.call("test", action="selftest")["ok"])

    def test_mcp_screenshot_needs_explicit_idle_confirmation_before_usb(self):
        usb = Mock(return_value={"ok": True})
        for flag in (None, False, 1, "true"):
            with self.subTest(flag=flag):
                result = camera_mcp.request_menu_screen(usb, flag)
                self.assertFalse(result["ok"])
                self.assertFalse(result["usb_opened"])
                self.assertEqual(result["error"], "idle_menu_confirmation_required")
        usb.assert_not_called()
        self.assertTrue(camera_mcp.request_menu_screen(usb, True)["ok"])
        usb.assert_called_once_with("screen")

    @unittest.skipUnless(find_spec("PIL"), "optional Pillow")
    def test_screen_is_stable_or_discarded(self):
        report = self.call("screen")
        self.assertTrue(report["ok"] and report["png"].startswith(b"\x89PNG"))
        before = self.d.ui_state()
        with patch.object(self.d, "ui_state", side_effect=[before, dict(before, selected_row=1)]):
            report = self.call("screen")
        self.assertEqual(report["error"], "menu_changed_during_capture")
        self.assertNotIn("png", report)

    def test_real_bridge_whitelist_and_timeout(self):
        client = Client(None)
        client.pending = (17,)
        client.control_available = True
        with patch.object(client, "query", side_effect=TimeoutError) as query, \
                patch.object(client, "job_control") as control:
            reader = DiagnosticBridge(client)
            with self.assertRaises(TimeoutError):
                reader.status()
            for op in [api.REMOTE_KEY, api.GATE_SET, api.READ_MEMORY, api.FS_WRITE_BEGIN]:
                with self.assertRaises(api.DebugBridgeError):
                    reader._request(op)
            with self.assertRaises(api.DebugBridgeError):
                reader.card_read("OTHER.LOG", max_bytes=20)
            with self.assertRaises(api.DebugBridgeError):
                debug.ControlBridge(client)._request(api.GATE_SET, arg0=31, arg1=1)
            query.assert_called_once()
            control.assert_not_called()

    def test_lab_only_accepts_registered_job_names(self):
        with patch.object(camera_mcp.subprocess, "run") as call:
            self.assertFalse(camera_mcp.offline_lab(Path(__file__), "unknown")["ok"])
            call.assert_not_called()
            call.return_value = Mock(returncode=0, stdout=b'{"schema":1,"ok":true,"checks":[]}')
            self.assertFalse(camera_mcp.offline_lab(Path(__file__), "all")["ok"])
