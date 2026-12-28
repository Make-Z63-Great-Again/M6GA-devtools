"""Offline regressions for remote keys, UI_TAP framing, and job timeout recovery."""

import struct
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))

import ptp_client  # noqa: E402
import z63_debug_cli as cli  # noqa: E402
import z63_debug_preimages as preimages  # noqa: E402


class KeyAndTapTests(unittest.TestCase):
    def setUp(self):
        self.transport = mock.Mock()
        self.client = ptp_client.Client(self.transport)
        self.client.session = 0x1234
        self.client.capabilities = (1 << (cli.BRIDGE_OPERATION - 1))
        self.bridge = cli.DebugBridgeClient(self.client)

    def test_key_masks_match_verified_c201_input_masks(self):
        self.assertEqual(cli.KEY_MASKS, {
            "up": 0x20, "down": 0x10, "left": 0x40, "right": 0x80,
            "ok": 0x1, "menu": 0x8000, "back": 0x80,
        })
        key_ids = {"up": 1, "down": 2, "left": 3, "right": 4, "ok": 5, "menu": 6, "back": 7}
        for name, kid in key_ids.items():
            data = struct.pack("<4I", kid, cli.KEY_MASKS[name], 1, 0)

            def query(op, raw):
                request_id = struct.unpack_from("<I", raw, 8)[0]
                return (b"FDBR" + struct.pack(
                    "<HHIIIIII", cli.PROTOCOL_VERSION, cli.REMOTE_KEY, request_id, 0, 16, 1, 0, 0) + data)

            with mock.patch.object(self.client, "query", side_effect=query):
                self.assertEqual(self.bridge.key(name), {
                    "code": name, "key_id": kid,
                    "mask": f"0x{cli.KEY_MASKS[name]:08x}", "injected": True,
                })

    def test_ui_tap_uses_separate_x_y_and_address_action(self):
        with mock.patch.object(self.bridge, "_request",
                               return_value=(struct.pack("<5I", 1234, 5678, 2, 1, 1), 0)) as req:
            out = self.bridge.ui_tap(1234, 5678, "release")
            req.assert_called_once_with(cli.UI_TAP, arg0=1234, arg1=5678, address=2)
            self.assertEqual(out["norm_x"], 1234)
            self.assertEqual(out["action"], "release")
        with self.assertRaises(ValueError):
            self.bridge.ui_tap(1.5, 2)
        with self.assertRaises(ValueError):
            self.bridge.ui_tap(10001, 2)


class TimeoutRecoveryTests(unittest.TestCase):
    def _make_bridge(self, control=True):
        transport = mock.Mock()
        client = ptp_client.Client(transport)
        client.session = 0x55
        client.control_available = control
        client.capabilities = (1 << (cli.BRIDGE_OPERATION - 1))
        bridge = cli.DebugBridgeClient(client)
        return bridge, client, transport

    def test_timeout_recovers_already_completed_job_without_replay(self):
        bridge, client, transport = self._make_bridge(control=True)
        client.pending = (7, cli.BRIDGE_OPERATION, b"raw")
        client.last_id = 7
        with mock.patch.object(client, "query", side_effect=TimeoutError("fetch timeout")):
            with mock.patch.object(client, "job_control",
                                   return_value={"state": 3, "terminal": True}):
                with mock.patch.object(client, "fetch", return_value=b"R" * 32) as fetch:
                    reply, *_ = bridge._exchange(cli.PROTOCOL_VERSION, cli.STATUS, 1, 0, 0, 0, b"")
                self.assertEqual(reply, b"R" * 32)
                fetch.assert_called_once()
        self.assertEqual(client.transport.write.call_count, 0)

    def test_timeout_running_job_is_cancelled_and_never_replayed(self):
        bridge, client, _ = self._make_bridge(control=True)
        client.pending = (7, cli.BRIDGE_OPERATION, b"raw")
        client.last_id = 7
        with mock.patch.object(client, "job_control",
                               side_effect=[{"state": 2, "terminal": False},
                                            {"state": 4, "terminal": True}]) as jc:
            with mock.patch.object(client, "query", side_effect=TimeoutError("fetch timeout")):
                with self.assertRaisesRegex(TimeoutError, "not replayed"):
                    bridge._exchange(cli.PROTOCOL_VERSION, cli.GATE_SET, 2, 7, 0, 1, b"")
            actions = [call.args[0] for call in jc.call_args_list]
            self.assertIn(1, actions)
        # Mock job_control does not auto-clear pending on state 4; clear like real Client.
        client.pending = None
        self.assertEqual(client.transport.write.call_count, 0)
        # A subsequent command must also refuse while a pending job exists.
        client.pending = (99, cli.BRIDGE_OPERATION, b"raw")
        with self.assertRaisesRegex(RuntimeError, "refusing to submit a new request"):
            bridge._exchange(cli.PROTOCOL_VERSION, cli.STATUS, 1, 0, 0, 0, b"")
        self.assertEqual(client.transport.write.call_count, 0)

    def test_timeout_without_job_control_refuses_and_keeps_pending(self):
        bridge, client, _ = self._make_bridge(control=False)
        client.pending = (7, cli.BRIDGE_OPERATION, b"raw")
        with mock.patch.object(client, "query", side_effect=TimeoutError("fetch timeout")):
            with self.assertRaisesRegex(TimeoutError, "reconnect USB"):
                bridge._exchange(cli.PROTOCOL_VERSION, cli.STATUS, 1, 0, 0, 0, b"")
        self.assertIsNotNone(client.pending)
        self.assertEqual(client.transport.write.call_count, 0)


class PreimageTableTests(unittest.TestCase):
    def test_key_enqueue_window_and_words_pinned(self):
        names = {row[0]: row for row in preimages.WINDOWS}
        self.assertIn("remote.key_enqueue", names)
        row = names["remote.key_enqueue"]
        self.assertEqual((row[1], row[2]), (0x403F903C, 16))
        words = dict(preimages.RUNTIME_CHECKS)
        self.assertEqual(words[0x403F903C], 0xA9BC7BFD)
        self.assertEqual(words[0x403F9048], 0xA9034FF4)


if __name__ == "__main__":
    unittest.main()
