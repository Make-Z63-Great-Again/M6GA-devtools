"""Standalone offline tests for pipeline, watch, tail-log and diagnose CLI."""

from argparse import Namespace
import contextlib
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))

import z63_debug_cli as cli  # noqa: E402
from ptp_client import Client  # noqa: E402


class BridgeServer:
    def __init__(self, *, auto_ack=True):
        self.auto_ack = auto_ack
        self.submitted = None
        self.issue_count = 0
        self.completed_sequence = 0
        self.completed_result = 0
        self.pending_sequence = 0
        self.pending_action = 0
        self.bad_flags = False
        self.debug_config = [0] * cli.CONFIG_SLOTS
        self.debug_config_writes = 0
        self.probe = bytearray(256)
        self.fail_probe = False
        self.failing_modules = {2}
        self.modules = [
            {
                "name": f"mod{i}".encode(),
                "digest": bytes([i]) * 32,
                "phase": i % 5,
                "entered": 1 if i else 0,
                "ui_puts": i,
                "bytes": 1000 + i,
            }
            for i in range(9)
        ]
        self.enabled_modules = [1] * len(self.modules)
        self.log_records = [
            {"sequence": seq, "time": seq * 10, "level": seq & 3,
             "text": f"event{seq}".encode()}
            for seq in range(3, 19)
        ]
        self.log_dropped = 2

    def hello(self):
        return (
            struct.pack("<4sIQ4I", b"FXP2", 2, 0x123456789, 1024, 515, 201, 1)
            + struct.pack("<I", 0) + struct.pack("<I", 4)
            + b"Z6III".ljust(24, b"\0")
        )

    def read(self, opcode, params, maximum):
        if opcode == 0x95E0:
            return self.hello()
        if opcode != 0x95E2 or maximum != 1056 or self.submitted is None:
            raise AssertionError("unexpected PTP read")
        request = self.submitted
        magic, version, backend_op, _session, request_id, length, status, crc = \
            struct.unpack_from("<4sHHQIIII", request)
        if (magic, version, backend_op, status) != (b"FXP2", 2, cli.BRIDGE_OPERATION, 0):
            raise AssertionError("unexpected FXP2 submit")
        if zlib.crc32(request[:28] + b"\0" * 4 + request[32:]) != crc:
            raise AssertionError("bad FXP2 request CRC")
        reply = self.debug_reply(request[32:32 + length])
        head = bytearray(request[:24])
        struct.pack_into("<I", head, 20, len(reply))
        raw = bytes(head) + struct.pack("<I", 0x80000000) + bytes(4) + reply
        crc = zlib.crc32(raw[:28] + bytes(4) + raw[32:]) & 0xFFFFFFFF
        return raw[:28] + struct.pack("<I", crc) + raw[32:]

    def write(self, opcode, params, payload):
        if opcode != 0x95E1 or params:
            raise AssertionError("unexpected PTP write")
        self.submitted = bytes(payload)

    def _reply(self, operation, request_id, status=0, data=b"", *, flags=1, sequence=0):
        return struct.pack(
            "<4sHHIIIIII", b"FDBR", 2, operation, request_id, status,
            len(data), 0 if self.bad_flags else flags, sequence, 0,
        ) + data

    def debug_reply(self, request):
        magic, version, operation, request_id, arg0, address, arg1, reserved = \
            struct.unpack_from("<4sHHIIQII", request)
        if (magic, version, reserved) != (b"FDBG", 2, 0) or not request_id:
            return self._reply(operation, request_id, 4)
        payload = request[32:]
        if operation != cli.PROBE_WRITE and payload:
            return self._reply(operation, request_id, 1)
        if operation == cli.PROBE_WRITE and (not payload or arg1 != len(payload)):
            return self._reply(operation, request_id, 1)
        if operation == cli.WRITE_MEMORY:
            return self._reply(operation, request_id, 5)
        if operation == cli.STATUS:
            if self.pending_sequence and self.auto_ack:
                self.completed_sequence = self.pending_sequence
                self.completed_result = 0
                self.pending_sequence = 0
            data = struct.pack(
                "<14I", 2, 0, 1, 1, 1, len(self.modules), 6,
                min(16, len(self.log_records)), self.log_dropped,
                self.issue_count, self.completed_sequence, self.completed_result, 1, 1)
            return self._reply(operation, request_id, 0, data)
        if operation == cli.MODULES:
            if not 1 <= arg1 <= 8:
                return self._reply(operation, request_id, 1)
            chosen = self.modules[arg0:arg0 + arg1]
            body = bytearray(struct.pack("<II", len(self.modules), len(chosen)))
            for module in chosen:
                body.extend(module["name"].ljust(16, b"\0"))
                body.extend(module["digest"])
                body.extend(struct.pack(
                    "<4I", module["phase"], module["entered"],
                    module["ui_puts"], module["bytes"]))
            return self._reply(operation, request_id, 0, bytes(body))
        if operation == cli.LOGS:
            if address or not 1 <= arg1 <= 8:
                return self._reply(operation, request_id, 1)
            chosen = [row for row in self.log_records if row["sequence"] > arg0][:arg1]
            last = chosen[-1]["sequence"] if chosen else 0
            body = bytearray(struct.pack("<QII", last, self.log_dropped, len(chosen)))
            for row in chosen:
                text = row["text"]
                body.extend(struct.pack(
                    "<4I", row["sequence"], row["time"], row["level"], len(text)))
                body.extend(text.ljust(48, b"\0"))
            return self._reply(operation, request_id, 0, bytes(body))
        if operation == cli.MENU:
            data = struct.pack(
                "<IIIIQQ", 1, 51, 2, 0, 0x0002000070000000, 0xA1001234)
            return self._reply(operation, request_id, 0, data)
        if operation == cli.REMOTE_KEY:
            masks = {1: 1 << 5, 2: 1 << 4, 3: 1 << 6, 4: 1 << 7,
                     5: 1 << 16, 6: 1 << 31, 7: 1 << 30}
            if arg0 not in masks or address or arg1:
                return self._reply(operation, request_id, 1)
            data = struct.pack("<4I", arg0, masks[arg0], 1, 0)
            return self._reply(operation, request_id, 0, data)
        if operation == cli.REMOTE_TOGGLE:
            if arg0 >= len(self.modules) or arg1 not in (0, 1) or address:
                return self._reply(operation, request_id, 6)
            self.enabled_modules[arg0] = arg1
            data = struct.pack("<6I", arg0, arg1, 1, 1, 1, 0)
            return self._reply(operation, request_id, 0, data)
        if operation == cli.REMOTE_TEST:
            if address or (arg1 and arg0 != cli.TEST_ALL):
                return self._reply(operation, request_id, 1)
            if arg0 == cli.TEST_ALL:
                indices = list(range(len(self.modules)))[arg1:arg1 + cli.TEST_PAGE]
            elif arg0 < len(self.modules):
                indices = [arg0]
            else:
                return self._reply(operation, request_id, 6)
            body = bytearray(struct.pack("<4I", len(indices), 0, 0, 1))
            passed = failed = 0
            for index in indices:
                result = 8 if index in self.failing_modules else 0
                if result:
                    failed += 1
                else:
                    passed += 1
                body.extend(struct.pack("<6I", index, result, 1, 1,
                                        self.enabled_modules[index], 0))
            struct.pack_into("<I", body, 4, passed)
            struct.pack_into("<I", body, 8, failed)
            return self._reply(operation, request_id, 0, bytes(body))
        if operation in (cli.CONFIG_GET, cli.CONFIG_SET):
            if address or arg0 >= cli.CONFIG_SLOTS:
                return self._reply(operation, request_id, 6 if arg0 else 1)
            if operation == cli.CONFIG_GET and arg1:
                return self._reply(operation, request_id, 1)
            if operation == cli.CONFIG_SET and arg1 not in (0, 1):
                return self._reply(operation, request_id, 1)
            if operation == cli.CONFIG_SET:
                self.debug_config[arg0] = arg1
                self.debug_config_writes += 1
            data = struct.pack("<4I", arg0, self.debug_config[arg0],
                               cli.CONFIG_PRESENT | cli.CONFIG_WRITABLE, 0)
            return self._reply(operation, request_id, 0, data)
        if operation == cli.PROBE_READ:
            if address or not 1 <= arg1 <= 64 or arg0 + arg1 > len(self.probe):
                return self._reply(operation, request_id, 1)
            return self._reply(operation, request_id, 0, bytes(self.probe[arg0:arg0 + arg1]))
        if operation == cli.PROBE_WRITE:
            if address or len(payload) != arg1 or not 1 <= arg1 <= 64 or arg0 + arg1 > len(self.probe):
                return self._reply(operation, request_id, 1)
            if self.fail_probe:
                return self._reply(operation, request_id, 5)
            self.probe[arg0:arg0 + arg1] = payload
            return self._reply(operation, request_id, 0, struct.pack("<II", arg0, arg1))
        return self._reply(operation, request_id, 3)


class FlakyBridgeServer(BridgeServer):
    def __init__(self):
        super().__init__()
        self.drop_next_fetch = True

    def read(self, opcode, params, maximum):
        if opcode == 0x95E2 and self.drop_next_fetch:
            self.drop_next_fetch = False
            raise RuntimeError("USB disconnected")
        return super().read(opcode, params, maximum)


class TrackingContext:
    def __init__(self, value):
        self.value = value
        self.exits = 0

    def __enter__(self):
        return self.value

    def __exit__(self, *args):
        self.exits += 1
        return False


def monitor_args(command, **overrides):
    values = {
        "command": command, "color": "never", "jsonl": None, "after": 0,
        "timeout": 5.0, "cycles": 1, "interval": 0, "reconnect_delay": 0,
        "serial": None, "device_index": None, "detach_kernel_driver": False,
        "once": False, "log_lines": 6,
    }
    values.update(overrides)
    return Namespace(**values)


def dashboard_server():
    server = BridgeServer()
    loaded = [name for name in cli.WLM_IDS if name != "raw_quality"]
    server.modules = []
    for index, name in enumerate(loaded):
        server.modules.append({
            "name": name[:15].encode(),
            "digest": hashlib.sha256(("digest-" + name).encode()).digest(),
            "phase": 1, "entered": 1, "ui_puts": index, "bytes": 2000 + index,
        })
    server.enabled_modules = [1] * len(server.modules)
    index = {name: at for at, name in enumerate(loaded)}
    server.failing_modules = {index["debug_bridge"]}
    server.enabled_modules[index["cfgmenu"]] = 0
    server.log_records = [
        {"sequence": seq, "time": seq * 10, "level": seq % 4,
         "text": f"record-{seq}".encode()}
        for seq in range(1, 11)
    ]
    server.log_records[-1]["text"] = b"line1\n\x1b[31mline2"
    server.log_dropped = 0
    return server


class DebugStreamTests(unittest.TestCase):
    def setUp(self):
        self.server = BridgeServer()
        self.transport = self.server
        self.client = Client(self.transport)
        self.bridge = cli.DebugBridgeClient(self.client)
        self.bridge.hello()

    def test_health_checks_every_page_and_validates_counts(self):
        self.server.modules *= 3
        self.server.enabled_modules *= 3
        self.server.failing_modules = {26}
        report = self.bridge.run_test()
        self.assertEqual((report["total"], report["passed"], report["failed"]), (27, 26, 1))
        self.assertFalse(report["checks"][26]["pass"])
        with mock.patch.object(self.bridge, "modules", return_value={"modules": [{"index": 0, "file": "a"}]}):
            bad = struct.pack("<10I", 1, 1, 0, 1, 0, 8, 4, 0, 0, 0)
            with mock.patch.object(self.bridge, "_request", return_value=(bad, 0)):
                with self.assertRaisesRegex(ValueError, "summary"):
                    self.bridge.run_test()

    def test_plugin_results_reject_stalled_pages_and_decode_unknown_values(self):
        page = struct.pack("<II16s8I", 1, 1, b"mod0", 3, 0, 1, *([0xFFFFFFFF] * 5))
        with mock.patch.object(self.bridge, "_request", return_value=(page, 0)):
            self.assertIsNone(self.bridge.plugin_results()["plugins"][0]["elapsed_ms"])
        with mock.patch.object(self.bridge, "_request", return_value=(struct.pack("<II", 1, 0), 0)):
            with self.assertRaisesRegex(ValueError, "geometry"):
                self.bridge.plugin_results()

    def test_default_pipeline_restores_overlay_on_interrupted_toggle(self):
        self.server.modules[0]["name"] = b"afoverly.wlm"
        self.server.modules[1]["name"] = b"dbgbrdg.wlm"
        self.assertEqual(self.bridge.resolve_module("debug_bridge")["index"], 1)
        self.assertEqual(self.bridge.resolve_module("af_overlay")["index"], 0)
        original = self.bridge.toggle

        def interrupt(module, state):
            if state == "on":
                raise IOError("interrupted")
            return original(module, state)

        with mock.patch.object(self.bridge, "toggle", side_effect=interrupt):
            report = self.bridge.pipeline(key_delay=0)
        self.assertFalse(report["ok"])
        self.assertEqual(self.server.enabled_modules[0], 1)

    def test_pipeline_roundtrip_and_restore_gate_cfg_probe_and_module(self):
        self.server.failing_modules = set()
        report = self.bridge.pipeline(
            ("menu", "right", "ok", "back"), "mod0", key_delay=0)
        self.assertTrue(report["ok"])
        self.assertEqual([step["name"] for step in report["steps"]], [
            "status", "key-sequence", "module-toggle", "config-ram-roundtrip",
            "probe-256-roundtrip", "module-health-smoke", "final-status",
        ])
        details = {step["name"]: step["detail"] for step in report["steps"]}
        self.assertEqual(details["key-sequence"]["codes"],
                         ["menu", "right", "ok", "back"])
        self.assertEqual([item["enabled"] for item in details["module-toggle"]["toggles"]],
                         [False, True])
        words = details["config-ram-roundtrip"]["words"]
        self.assertEqual(len(words), cli.CONFIG_SLOTS)
        self.assertEqual([word["key"] for word in words],
                         list(range(cli.CONFIG_SLOTS)))
        for word in words:
            self.assertTrue(word["restored"] == word["initial"])
        self.assertEqual(details["config-ram-roundtrip"]["storage"],
                         "volatile_ram")
        self.assertTrue(details["config-ram-roundtrip"]["volatile"])
        probe = details["probe-256-roundtrip"]
        self.assertEqual(probe["written_sha256"], probe["readback_sha256"])
        self.assertEqual(self.server.debug_config, [0] * cli.CONFIG_SLOTS)
        self.assertEqual(self.server.debug_config_writes,
                         2 * cli.CONFIG_SLOTS)
        self.assertEqual(self.server.probe, bytearray(256))

    def test_pipeline_failure_is_reported_and_other_steps_continue(self):
        self.server.failing_modules = set()
        self.server.fail_probe = True
        report = self.bridge.pipeline(("right",), "mod0", key_delay=0)
        self.assertFalse(report["ok"])
        steps = {step["name"]: step for step in report["steps"]}
        self.assertFalse(steps["probe-256-roundtrip"]["passed"])
        self.assertTrue(steps["config-ram-roundtrip"]["passed"])
        self.assertTrue(steps["module-health-smoke"]["passed"])
        self.assertTrue(steps["final-status"]["passed"])

    def test_watch_stream_jsonl_diff_highlight_and_safety_flags(self):
        self.server.failing_modules = set()
        with tempfile.TemporaryDirectory(prefix="z63-watch-") as temporary:
            stream_path = Path(temporary) / "watch.jsonl"
            output = io.StringIO()
            state = {"mutated": False}

            def sleep_hook(_seconds):
                if not state["mutated"]:
                    state["mutated"] = True
                    self.server.modules[0]["phase"] = 1

            code = cli._run_monitor(
                monitor_args("watch", color="always", jsonl=str(stream_path),
                             cycles=2, interval=0.01),
                output=output, sleep_fn=sleep_hook,
                transport_factory=lambda _args: contextlib.nullcontext(self.transport),
            )
            self.assertEqual(code, 0)
            self.assertIn("\x1b[32m", output.getvalue())
            self.assertIn("\x1b[31m", output.getvalue())
            events = [json.loads(line) for line in stream_path.read_text(
                encoding="utf-8").splitlines()]
            self.assertEqual([event["event"] for event in events],
                             ["connected", "sample", "sample", "stopped"])
            self.assertIn("modules[0].phase", events[2]["changes"])
            for event in events:
                self.assertEqual(event["stream"], "z63-debug-watch/v1")
                for flag in ("flash_write", "nvm_write", "firmware_write",
                             "nor_write", "nor_erase", "nand_write",
                             "nand_erase", "arbitrary_memory_write"):
                    self.assertFalse(event[flag], flag)

    def test_tail_log_resumes_cursor_and_highlights_levels(self):
        output = io.StringIO()
        code = cli._run_monitor(
            monitor_args("tail-log", after=3, cycles=1, color="always"),
            output=output,
            transport_factory=lambda _args: contextlib.nullcontext(self.transport),
        )
        self.assertEqual(code, 0)
        self.assertIn("[log 4]", output.getvalue())
        self.assertIn("\x1b[", output.getvalue())
        self.server.log_records.append({
            "sequence": 19, "time": 190, "level": 3, "text": b"new-error",
        })
        with tempfile.TemporaryDirectory(prefix="z63-tail-") as temporary:
            stream_path = Path(temporary) / "tail.jsonl"
            code = cli._run_monitor(
                monitor_args("tail-log", after=18, cycles=1, jsonl=str(stream_path)),
                output=io.StringIO(),
                transport_factory=lambda _args: contextlib.nullcontext(self.transport),
            )
            self.assertEqual(code, 0)
            events = [json.loads(line) for line in stream_path.read_text(
                encoding="utf-8").splitlines()]
            logs = [event for event in events if event["event"] == "log"]
            self.assertEqual([event["sequence"] for event in logs], [19])
            self.assertEqual(logs[0]["text"], "new-error")

    def test_watch_reconnects_and_ctrl_c_is_graceful(self):
        flaky = FlakyBridgeServer()
        healthy = BridgeServer()
        attempts = {"count": 0}

        def factory(_args):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("WPD temporarily unavailable")
            if attempts["count"] == 2:
                return contextlib.nullcontext(flaky)
            return contextlib.nullcontext(healthy)

        with tempfile.TemporaryDirectory(prefix="z63-reconnect-") as temporary:
            stream_path = Path(temporary) / "reconnect.jsonl"
            output = io.StringIO()
            code = cli._run_monitor(
                monitor_args("watch", cycles=1, jsonl=str(stream_path)),
                output=output, sleep_fn=lambda _seconds: None,
                transport_factory=factory,
            )
            self.assertEqual(code, 0)
            self.assertEqual(attempts["count"], 3)
            events = [json.loads(line) for line in stream_path.read_text(
                encoding="utf-8").splitlines()]
            self.assertEqual([event["event"] for event in events],
                             ["disconnected", "connected", "disconnected",
                              "connected", "sample", "stopped"])
            self.assertIn("reconnecting", output.getvalue())
        context = TrackingContext(self.transport)
        with tempfile.TemporaryDirectory(prefix="z63-watch-stop-") as temporary:
            stream_path = Path(temporary) / "stop.jsonl"
            output = io.StringIO()

            def interrupt(_seconds):
                raise KeyboardInterrupt

            code = cli._run_monitor(
                monitor_args("tail-log", cycles=0, interval=0.01,
                             jsonl=str(stream_path)),
                output=output, sleep_fn=interrupt,
                transport_factory=lambda _args: context,
            )
            self.assertEqual(code, 130)
            self.assertEqual(context.exits, 1)
            events = [json.loads(line) for line in stream_path.read_text(
                encoding="utf-8").splitlines()]
            self.assertEqual(events[-1]["event"], "stopped")
            self.assertEqual(events[-1]["reason"], "interrupted")

    def test_jsonl_stdout_pure_and_existing_path_preserved(self):
        output = io.StringIO()
        code = cli._run_monitor(
            monitor_args("watch", cycles=1, jsonl="-", color="always"),
            output=output,
            transport_factory=lambda _args: contextlib.nullcontext(self.transport),
        )
        self.assertEqual(code, 0)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([event["event"] for event in events],
                         ["connected", "sample", "stopped"])
        with tempfile.TemporaryDirectory(prefix="z63-watch-existing-") as temporary:
            existing = Path(temporary) / "exists.jsonl"
            existing.write_text("keep\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    cli.main(["watch", "--jsonl", str(existing)])
            self.assertEqual(caught.exception.code, 2)
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep\n")

    def test_pyusb_diagnostics_only_read_interface_and_hide_serials(self):
        from ptp_usb import UsbPtp
        usb = types.ModuleType("usb")
        usb.util = mock.Mock()
        camera = mock.Mock()
        interface = types.SimpleNamespace(bInterfaceClass=6, bInterfaceSubClass=1,
                                          bInterfaceProtocol=1, bAlternateSetting=0,
                                          bInterfaceNumber=2)
        camera.get_active_configuration.return_value = [interface]
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.dict(sys.modules, {"usb": usb, "usb.util": usb.util}), \
                mock.patch.object(UsbPtp, "_find_device", return_value=camera) as find:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["diagnose", "--json"]), 0)
            result = json.loads(output.getvalue())["result"]
            self.assertEqual((result["selected_backend"], result["interface"]), ("pyusb", 2))
            usb.util.dispose_resources.assert_called_once_with(camera)
            usb.util.claim_interface.assert_not_called()
            self.assertEqual(cli.run_doctor()["backends"]["selected_backend"], "pyusb")
            find.side_effect = RuntimeError("serials=private")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["diagnose", "--json"]), 2)
            self.assertNotIn("private", output.getvalue())
        self.assertIn("module counts", cli._connection_hint(cli.DebugBridgeError(3, cli.MODULES)))
        self.assertIn("FXP2", cli._connection_hint(cli.PtpError(0x2005)))

    @mock.patch.object(sys, "platform", "win32")
    def test_cli_pipeline_report_diagnose_and_forbidden_json(self):
        self.server.failing_modules = set()
        with tempfile.TemporaryDirectory(prefix="z63-pipeline-") as temporary:
            report_path = Path(temporary) / "report.json"
            output = io.StringIO()
            with mock.patch.object(
                    cli, "_open_transport",
                    return_value=contextlib.nullcontext(self.transport)):
                with contextlib.redirect_stdout(output):
                    code = cli.main([
                        "pipeline", "--keys", "menu,right,ok", "--module", "mod0",
                        "--key-delay", "0", "--report", str(report_path), "--json",
                    ])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output.getvalue()),
                             json.loads(report_path.read_text(encoding="utf-8")))
        ready = {"ready": True, "hints": [], "total_interfaces": 1,
                 "nikon_interfaces": 1, "interfaces": []}
        winusb_unready = {
            "platform": "win32", "bus": "WinUSB", "ready": False,
            "nikon_interfaces": 0, "interfaces": [],
            "hints": ["No Windows USB device interfaces were found"],
        }
        output = io.StringIO()
        with mock.patch("ptp_wpd.diagnose_wpd", return_value=ready), \
                mock.patch("ptp_winusb.diagnose_winusb", return_value=winusb_unready):
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["diagnose", "--json"]), 0)
        document = json.loads(output.getvalue())
        self.assertTrue(document["ok"])
        self.assertEqual(document["result"]["selected_backend"], "wpd")
        self.assertEqual(document["result"]["winusb"], winusb_unready)
        not_ready = dict(ready, ready=False, hints=["Connect a Nikon camera"])
        winusb_ready = dict(winusb_unready, ready=True, nikon_interfaces=1,
                            interfaces=[{"path": "USB#VID_04B0&PID_0454", "nikon": True}])
        output = io.StringIO()
        with mock.patch("ptp_wpd.diagnose_wpd", return_value=not_ready), \
                mock.patch("ptp_winusb.diagnose_winusb", return_value=winusb_ready):
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["diagnose", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["result"]["selected_backend"],
                         "winusb")
        output = io.StringIO()
        winusb_unready = dict(winusb_unready, hints=["Connect a WinUSB camera"])
        with mock.patch("ptp_wpd.diagnose_wpd", return_value=not_ready), \
                mock.patch("ptp_winusb.diagnose_winusb", return_value=winusb_unready):
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["diagnose", "--json"]), 2)
        document = json.loads(output.getvalue())
        self.assertFalse(document["ok"])
        self.assertIsNone(document["result"]["selected_backend"])
        self.assertEqual(document["result"]["hints"], ["Connect a Nikon camera"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["flash-write", "--json"]), 2)
        refusal = json.loads(output.getvalue())
        self.assertFalse(refusal["accepted"])
        self.assertFalse(refusal["flash_write"])
        self.assertFalse(refusal["nor_write"])
        self.assertFalse(refusal["nand_erase"])

    def test_windows_wpd_falls_back_to_winusb_only_without_nikon_wpd(self):
        args = types.SimpleNamespace(
            serial=None, device_index=None, detach_kernel_driver=False)
        options = {
            "profile": "auto", "serial": None, "device_index": None,
            "timeout_ms": 5000, "detach_kernel_driver": False,
        }
        no_nikon = {"ready": False, "nikon_interfaces": 0, "hints": ["no Nikon WPD"]}
        with mock.patch.object(cli.sys, "platform", "win32"), \
                mock.patch("ptp_transport.transport_options", return_value=options), \
                mock.patch("ptp_wpd.diagnose_wpd", return_value=no_nikon), \
                mock.patch("ptp_wpd.WpdPtp") as wpd_cls, \
                mock.patch("ptp_winusb.WinUsbPtp") as winusb_cls:
            selected = cli._open_transport(args)
        self.assertIs(selected, winusb_cls.return_value)
        wpd_cls.assert_not_called()
        wpd_ready = dict(no_nikon, ready=True, nikon_interfaces=1, hints=[])
        with mock.patch.object(cli.sys, "platform", "win32"), \
                mock.patch("ptp_transport.transport_options", return_value=options), \
                mock.patch("ptp_wpd.diagnose_wpd", return_value=wpd_ready), \
                mock.patch("ptp_wpd.WpdPtp") as wpd_cls, \
                mock.patch("ptp_winusb.WinUsbPtp") as winusb_cls:
            selected = cli._open_transport(args)
        self.assertIs(selected, wpd_cls.return_value)
        winusb_cls.assert_not_called()
        ambiguous = dict(wpd_ready, ready=False,
                         selection_error="expected one Nikon WPD device")
        with mock.patch.object(cli.sys, "platform", "win32"), \
                mock.patch("ptp_transport.transport_options", return_value=options), \
                mock.patch("ptp_wpd.diagnose_wpd", return_value=ambiguous), \
                mock.patch("ptp_wpd.WpdPtp") as wpd_cls, \
                mock.patch("ptp_winusb.WinUsbPtp") as winusb_cls:
            with self.assertRaises(RuntimeError):
                cli._open_transport(args)
        wpd_cls.assert_not_called()
        winusb_cls.assert_not_called()

    def test_dashboard_once_snapshot_grid_logs_and_redaction(self):
        server = dashboard_server()
        output = io.StringIO()
        with mock.patch.object(
                cli, "_open_transport",
                return_value=contextlib.nullcontext(server)):
            with contextlib.redirect_stdout(output):
                code = cli.main([
                    "dashboard", "--once", "--color", "never", "--log-lines", "3",
                ])
        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("CONNECTED", text)
        self.assertIn("WLM HEALTH (15)", text)
        for name in cli.WLM_IDS:
            self.assertEqual(text.count(name), 1, name)
        self.assertIn("[ OK ]", text)
        self.assertIn("[HOLD] cfgmenu", text)
        self.assertIn("[FAIL] debug_bridge", text)
        self.assertIn("[MISS] raw_quality", text)
        self.assertIn("#0008", text)
        self.assertIn("#0010", text)
        self.assertNotIn("#0001", text)
        self.assertIn("line1\\n\\x1b[31mline2", text)
        self.assertNotIn("\x1b[31m", text)
        self.assertNotIn(str(int("123456789", 16)), text)
        self.assertNotIn(hashlib.sha256(b"digest-cfgmenu").hexdigest(), text)

    def test_dashboard_disconnected_once_shows_all_15_down_tiles(self):
        output = io.StringIO()
        with mock.patch.object(
                cli, "_open_transport", side_effect=RuntimeError("offline test")):
            with contextlib.redirect_stdout(output):
                code = cli.main(["dashboard", "--once", "--color", "never"])
        self.assertEqual(code, 2)
        text = output.getvalue()
        self.assertIn("DISCONNECTED", text)
        self.assertIn("offline test", text)
        self.assertEqual(text.count("[DOWN]"), 15)
        for name in cli.WLM_IDS:
            self.assertIn(name, text)

    def test_dashboard_quick_key_whitelist_and_controls(self):
        for token, expected in (
                ("w", "up"), ("a", "left"), ("s", "down"), ("d", "right"),
                ("o", "ok"), ("enter", "ok"), ("m", "menu"), ("b", "back"),
                ("\x08", "back"), ("up", "up"), ("down", "down"),
                ("left", "left"), ("right", "right")):
            action = cli._dispatch_dashboard_action(self.bridge, token)
            self.assertEqual((action["action"], action["key"], action["ok"]),
                             ("key", expected, True))
            self.assertEqual(action["mask"], f"0x{cli.KEY_MASKS[expected]:08x}")
        self.assertEqual(cli._dispatch_dashboard_action(self.bridge, "q")["action"], "quit")
        self.assertEqual(cli._dispatch_dashboard_action(self.bridge, "r")["action"], "refresh")
        self.assertIsNone(cli._dispatch_dashboard_action(self.bridge, "x"))
        disconnected = cli._dispatch_dashboard_action(None, "w")
        self.assertFalse(disconnected["ok"])
        self.assertEqual(disconnected["error"], "disconnected")

    def test_dashboard_interactive_shortcut_refreshes_and_q_closes(self):
        server = dashboard_server()
        context = TrackingContext(server)

        class Reader:
            def __init__(self):
                self.tokens = iter(("w", "q"))
                self.closed = False

            def read(self):
                return next(self.tokens, None)

            def close(self):
                self.closed = True

        reader = Reader()
        output = io.StringIO()
        code = cli._run_dashboard(
            monitor_args("dashboard", cycles=2, color="always", interval=0),
            output=output, sleep_fn=lambda _seconds: None,
            transport_factory=lambda _args: context, key_reader=reader,
        )
        self.assertEqual(code, 0)
        self.assertTrue(reader.closed)
        self.assertEqual(context.exits, 1)
        text = output.getvalue()
        self.assertIn("\x1b[32m", text)
        self.assertIn("last action: key up injected", text)
        self.assertEqual(text.count("Z6III C2.01 DEBUG DASHBOARD"), 2)


if __name__ == "__main__":
    unittest.main()
