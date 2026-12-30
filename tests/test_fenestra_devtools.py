"""Host regressions for fenestra-devtools read-all/write/rollback/deploy."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))

import fenestra_devtools as devtools
import menu_screen
from fenestra_card_ptp import (
    CardPtpError, StandardCardReader, parse_object_info, parse_ptp_string,
    parse_storage_info, safe_output_path,
)
from ptp_client import Client, PtpError
from ptp_contract import NoUsbDevice
import z63_debug_cli as cli
import ptp_wpd


def ptp_string(text):
    return bytes([len(text) + 1]) + text.encode("utf-16-le") + b"\0\0"


def object_info(storage, fmt, size, name, parent=0, association=0):
    fixed = struct.pack(
        "<IHHIH7IHII", storage, fmt, 0, size, 0, 0, 0, 0,
        0, 0, 0, parent, association, 0, 0)
    return fixed + ptp_string(name) + ptp_string("") + ptp_string("") + ptp_string("")


def storage_info(description="Card", label="NIKON", capacity=64 * 1024 * 1024,
                 free=32 * 1024 * 1024):
    return (struct.pack("<HHHQQI", 4, 2, 0, capacity, free, 100) +
            ptp_string(description) + ptp_string(label))


class FakeStandardTransport:
    def __init__(self):
        self.storage = 0x10001
        self.data = {
            1: (object_info(0, 0x3001, 0, "DCIM", 0, 1), b""),
            2: (object_info(0, 0x3001, 0, "100NCZ63", 1, 1), b""),
            10: (object_info(self.storage, 0x000D, 12000, "DSC_0001.NEF", 2), bytes(
                (i * 7) & 0xff for i in range(12000))),
            11: (object_info(self.storage, 0x8000, 7000, "EDIT.MOV", 2), bytes(
                (i * 13) & 0xff for i in range(7000))),
            12: (object_info(self.storage, 0x3004, 0, "EMPTY.TXT", 2), b""),
        }
        self.handles = [1, 2, 10, 11, 12]
        self.partial_supported = True
        self.unsupported_partial = False
        self.calls = []
        self.partial_max = None
        self.visibility = set(self.handles)

    def standard(self, opcode, params=(), payload=None, maximum=4096):
        self.calls.append((opcode, tuple(params), maximum))
        if payload is not None:
            raise AssertionError("standard read accepted a payload")
        if opcode == 0x1004:
            return struct.pack("<II", 1, self.storage)
        if opcode == 0x1005:
            return storage_info()
        if opcode == 0x1007:
            storage, parent, _ = params
            if storage != self.storage:
                return struct.pack("<I", 0)
            if parent:
                handles = [h for h in self.handles
                           if h in self.visibility and
                           struct.unpack_from("<I", self.data[h][0], 38)[0] == parent]
            else:
                handles = [h for h in self.handles if h in self.visibility]
            return struct.pack("<I", len(handles)) + (
                struct.pack(f"<{len(handles)}I", *handles) if handles else b"")
        if opcode == 0x1008:
            handle = params[0]
            if handle not in self.visibility or handle not in self.data:
                raise PtpError(0x2009)
            return self.data[handle][0]
        if opcode == 0x101B:
            if self.unsupported_partial:
                raise PtpError(0x2005)
            handle, offset, count = params
            if handle not in self.visibility:
                raise PtpError(0x2009)
            blob = self.data[handle][1]
            self.partial_max = count
            return blob[offset:offset + count]
        if opcode == 0x1009:
            handle = params[0]
            if handle not in self.visibility:
                raise PtpError(0x2009)
            return self.data[handle][1]
        raise PtpError(0x2005)


class FakeBridge:
    def __init__(self):
        self.protocol_version = 2
        self.write_enabled = True
        self.files = {"GATE.CFG": b"old-gate", "PORTS/P_236BBD.BIN": b"port-bytes"}
        self.backups = {}
        self.audit = []
        self.recording = False
        self.no_space = False
        self.fail_smoke = False
        self.fail_chunk = False
        self.bad_commit_readback = False
        self.logs_text = []
        self.diag_text = "FENESTRA_DIAG v1\nmaster=1\n"

    def status(self):
        return {
            "protocol": 2, "read_only": False, "write_enabled": self.write_enabled,
            "enabled": True, "attached": True, "preimage_ok": True,
            "modules": {"total": 1, "active": 1}, "logs": {"cached": 0, "dropped": 0},
        }

    def gate_get(self, feature_id):
        master = feature_id == 0xFFFFFFFF
        return {
            "feature_id": feature_id,
            "master_on": True,
            "armed": True if master or feature_id == 24 else
                     (feature_id == 31 and self.write_enabled),
            "visible": True,
            "persisted": True,
        }

    def card_list(self, dir_name=""):
        entries = []
        prefix = dir_name + "/" if dir_name else ""
        for name, blob in sorted(self.files.items()):
            if not name.startswith(prefix):
                continue
            rest = name[len(prefix):]
            if "/" in rest and not dir_name:
                entries.append({"name": prefix + rest.split("/", 1)[0],
                                "size": 0, "is_dir": True, "is_backup": False})
            elif "/" not in rest:
                entries.append({"name": name, "size": len(blob),
                                "is_dir": False, "is_backup": False})
        unique = {e["name"]: e for e in entries}
        return {"dir": dir_name, "total": len(unique), "entries": list(unique.values())}

    def card_stat(self, name):
        blob = self.files.get(name)
        return {
            "name": name,
            "path": f"A:\\FENESTRA\\{name}",
            "exists": blob is not None,
            "size": len(blob) if blob is not None else 0,
            "crc32": f"0x{zlib.crc32(blob or b'') & 0xFFFFFFFF:08x}",
            "sha256": hashlib.sha256(blob or b"").hexdigest(),
        }

    def card_read_range(self, name, offset=0, max_bytes=cli.FS_MAX_FILE_BYTES):
        blob = self.files[name]
        end = min(len(blob), offset + max_bytes)
        return blob[offset:end], len(blob)

    def card_write(self, name, payload):
        cli.validate_card_name(name)
        if not self.write_enabled:
            raise cli.DebugBridgeError(5, cli.FS_WRITE_BEGIN)
        if self.recording:
            raise cli.DebugBridgeError(2, cli.FS_WRITE_BEGIN)
        if self.no_space:
            raise cli.DebugBridgeError(9, cli.FS_WRITE_BEGIN)
        if self.fail_chunk:
            raise cli.DebugBridgeError(4, cli.FS_WRITE_CHUNK)
        if self.bad_commit_readback:
            raise ValueError("debug fs commit readback verification failed")
        old = self.files.get(name)
        if old is not None:
            self.backups.setdefault(name, []).append(old)
        self.files[name] = bytes(payload)
        self.audit.append(f"write {name} {len(payload)}")
        stat = self.card_stat(name)
        return {"name": name, "path": f"A:\\FENESTRA\\{name}", "exists": True,
                "size": stat["size"], "crc32": stat["crc32"], "sha256": stat["sha256"]}

    def card_delete(self, name):
        cli.validate_card_name(name)
        if not self.write_enabled:
            raise cli.DebugBridgeError(5, cli.FS_DELETE)
        if self.recording:
            raise cli.DebugBridgeError(2, cli.FS_DELETE)
        old = self.files.pop(name, None)
        if old is None:
            return {"name": name, "existed": False, "backed_up": False, "removed": False}
        self.backups.setdefault(name, []).append(old)
        self.audit.append(f"delete {name}")
        return {"name": name, "existed": True, "backed_up": True, "removed": True}

    def card_rollback(self, name):
        cli.validate_card_name(name)
        if not self.write_enabled:
            raise cli.DebugBridgeError(5, cli.FS_ROLLBACK)
        if self.recording:
            raise cli.DebugBridgeError(2, cli.FS_ROLLBACK)
        stack = self.backups.get(name)
        if not stack:
            raise cli.DebugBridgeError(12, cli.FS_ROLLBACK)
        blob = stack[-1]
        self.files[name] = blob
        self.audit.append(f"rollback {name}")
        stat = self.card_stat(name)
        return {"name": name, "exists": True, "size": stat["size"],
                "crc32": stat["crc32"], "sha256": stat["sha256"]}

    def card_backups(self, name=None):
        rows = []
        for target, stack in self.backups.items():
            if name and target.lower() != name.lower():
                continue
            for index, blob in enumerate(stack, 1):
                rows.append({"target": target, "sequence": index, "flags": 0,
                             "size": len(blob)})
        rows.sort(key=lambda row: (row["target"], -row["sequence"]))
        return {"filter": name or "", "total": len(rows), "backups": rows}

    def card_audit(self, max_bytes=65536):
        text = ("\n".join(self.audit) + "\n").encode()
        return {"total_bytes": len(text), "bytes": len(text),
                "sha256": hashlib.sha256(text).hexdigest(),
                "text": text.decode()}

    def diag_read(self, dump=False):
        return {"dumped": {"dumped": dump, "total_bytes": len(self.diag_text)},
                "total_bytes": len(self.diag_text), "bytes": len(self.diag_text),
                "text": self.diag_text}

    def logs(self, after=0, count=8, all_records=False):
        return {"after": after, "last_sequence": len(self.logs_text), "dropped": 0,
                "records": [{"sequence": i + 1, "text": text}
                            for i, text in enumerate(self.logs_text)]}

    def modules(self):
        phase = 4 if self.fail_smoke else 1
        return {"total": 1, "modules": [{
            "index": 0, "file": "debug_bridge.wlm", "phase": phase,
            "phase_name": "fault" if self.fail_smoke else "active",
            "entered": True, "ui_puts": 0, "bytes": 100,
        }]}

    def run_test(self, target="all"):
        failed = 1 if self.fail_smoke else 0
        return {"target": target, "kind": "module_health_smoke", "total": 1,
                "passed": 1 - failed, "failed": failed, "all_passed": failed == 0,
                "checks": [{"index": 0, "module": "debug_bridge.wlm",
                            "pass": not self.fail_smoke, "result": 8 if self.fail_smoke else 0}]}


class FakeSession:
    def __init__(self, bridge, transport=None):
        self.bridge = bridge
        self.transport = transport

    @contextlib.contextmanager
    def open(self, args, require_bridge=True):
        self.bridge.protocol_version = getattr(self.bridge, "protocol_version", 2)
        yield self.transport, None, self.bridge, {
            "protocol": 2, "firmware": "C 2.01", "payload_limit": 1024,
            "capabilities": 515,
        }


class StandardPtpTests(unittest.TestCase):
    @unittest.mock.patch('fenestra_devtools.time.sleep')
    @unittest.mock.patch('ptp_transport.open_transport')
    def test_wait_only_for_missing_native_device(self, factory, sleep):
        args = devtools.build_parser().parse_args([
            '--serial', 'camera', 'read-all', '--no-fenestra', '--output', 'unused'])
        missing = unittest.mock.MagicMock()
        missing.__enter__.side_effect = NoUsbDevice
        ready = unittest.mock.MagicMock()
        factory.side_effect = [missing, ready]
        with devtools.open_session(args, require_bridge=False) as (transport, *rest):
            self.assertIs(transport, ready.__enter__.return_value)
            self.assertEqual(rest, [None, None, None])
        sleep.assert_called_once_with(0.25)
        self.assertEqual(factory.call_args_list[0], factory.call_args_list[1])
        self.assertEqual(factory.call_args.kwargs['serial'], 'camera')
        ready.__exit__.assert_called_once()

    @unittest.mock.patch('fenestra_devtools.time.sleep')
    @unittest.mock.patch('ptp_transport.open_transport')
    def test_never_retry_ambiguous_devices_or_transactions(self, factory, sleep):
        for command, exc in [(['doctor'], NoUsbDevice),
                             (['read-all', '--no-fenestra', '--output', 'unused'], RuntimeError),
                             (['read-all', '--no-fenestra', '--output', 'unused'], TimeoutError)]:
            args = devtools.build_parser().parse_args(command)
            factory.return_value.__enter__.side_effect = exc
            with self.assertRaises(exc), devtools.open_session(args, require_bridge=args.command == 'doctor'):
                self.fail('unexpected session')
        sleep.assert_not_called()
        self.assertEqual(factory.call_count, 3)

    @unittest.mock.patch('fenestra_devtools.time.monotonic', side_effect=[0, 0.125, 0.25])
    @unittest.mock.patch('fenestra_devtools.time.sleep')
    @unittest.mock.patch('ptp_transport.open_transport')
    def test_native_enumeration_expires_before_next_probe(self, factory, sleep, clock):
        args = devtools.build_parser().parse_args([
            '--timeout', '0.25', 'read-all', '--no-fenestra', '--output', 'unused'])
        factory.return_value.__enter__.side_effect = NoUsbDevice
        with self.assertRaises(NoUsbDevice), devtools.open_session(args, require_bridge=False):
            self.fail('unexpected session')
        sleep.assert_called_once_with(0.125)
        factory.assert_called_once()

    def test_empty_slot_is_listed_without_sending_storage_requests(self):
        transport = FakeStandardTransport()
        reader = StandardCardReader(transport)
        reader.storage_ids = lambda: [0x20000, transport.storage]
        inventory = reader.inventory()
        self.assertEqual(inventory['storages'][0], {'id': 0x20000, 'available': False})
        self.assertTrue(inventory['entries'])
        self.assertFalse(inventory['errors'])
        self.assertFalse(any(0x20000 in params for _, params, _ in transport.calls))

    def test_standard_only_timeout_is_a_failed_read(self):
        transport = FakeStandardTransport()
        transport.standard = unittest.mock.Mock(side_effect=TimeoutError('PTP timeout'))
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(
                devtools, 'open_session', FakeSession(FakeBridge(), transport).open):
            args = devtools.build_parser().parse_args([
                'read-all', '--no-fenestra', '--output', tmp])
            result = devtools.command_read_all(args)
        self.assertFalse(result['ok'])
        self.assertEqual(result['errors'][0]['error'], 'PTP timeout')
        transport.standard.assert_called_once()

    def test_object_info_and_string_bounds(self):
        raw = object_info(1, 0x000D, 1234, "DSC_0001.NEF", 2)
        parsed = parse_object_info(raw)
        self.assertEqual(parsed["size"], 1234)
        self.assertEqual(parsed["filename"], "DSC_0001.NEF")
        self.assertEqual(parsed["parent"], 2)
        for bad in (raw[:-1], raw + b"\0", b"\0" * 20):
            with self.assertRaises(CardPtpError):
                parse_object_info(bad)
        with self.assertRaises(CardPtpError):
            parse_ptp_string(b"\x02A\0", 0)
        with self.assertRaises(CardPtpError):
            parse_storage_info(storage_info()[:-1])

    def test_inventory_rebuilds_folder_paths_and_handles_bad_names(self):
        transport = FakeStandardTransport()
        reader = StandardCardReader(transport)
        inventory = reader.inventory(include_folders=False)
        paths = {row["path"]: row for row in inventory["entries"]}
        self.assertIn("DCIM/100NCZ63/DSC_0001.NEF", paths)
        self.assertIn("DCIM/100NCZ63/EDIT.MOV", paths)
        self.assertIn("DCIM/100NCZ63/EMPTY.TXT", paths)
        self.assertEqual(inventory["storages"][0]["free_bytes"], 32 * 1024 * 1024)
        # Traversal names are rejected and reported, never downloaded.
        transport.data[13] = (
            object_info(transport.storage, 0x000D, 10, "../escape.NEF", 2),
            b"x" * 10)
        transport.handles.append(13)
        transport.visibility.add(13)
        inventory = reader.inventory(include_folders=False)
        self.assertTrue(any("unsafe" in err["error"] for err in inventory["errors"]))
        self.assertFalse(any("escape" in row["path"] for row in inventory["entries"]))
        self.assertIsNone(parse_ptp_string(b"\0", 0)[0] or None)

    def test_download_partial_chunks_resume_and_sha256(self):
        transport = FakeStandardTransport()
        blob = transport.data[10][1]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "DCIM" / "100NCZ63" / "DSC_0001.NEF"
            reader = StandardCardReader(transport, chunk_size=4096)
            result = reader.download(10, target, expected_size=len(blob),
                                     expected_sha256=hashlib.sha256(blob).hexdigest())
            self.assertEqual(target.read_bytes(), blob)
            self.assertFalse(result["resumed"])
            self.assertEqual(result["sha256"], hashlib.sha256(blob).hexdigest())
            partial_calls = [c for c in transport.calls if c[0] == 0x101B]
            self.assertGreaterEqual(len(partial_calls), 3)
            self.assertEqual(partial_calls[0][1][1], 0)
            self.assertEqual(partial_calls[1][1][1], 4096)
            # Interrupted download resumes from .part offset and still verifies SHA.
            target.unlink()
            part = target.with_name(target.name + ".part")
            part.write_bytes(blob[:5000])
            transport.calls.clear()
            resumed = reader.download(10, target, expected_size=len(blob),
                                      expected_sha256=hashlib.sha256(blob).hexdigest())
            self.assertTrue(resumed["resumed"])
            self.assertEqual(transport.calls[0][1][1], 5000)
            self.assertEqual(target.read_bytes(), blob)

    def test_download_integrity_whole_fallback_and_bounds(self):
        transport = FakeStandardTransport()
        blob = transport.data[11][1]
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "EDIT.MOV"
            reader = StandardCardReader(transport, chunk_size=4096)
            with self.assertRaises(CardPtpError):
                reader.download(11, target, expected_size=len(blob),
                                expected_sha256="00" * 32)
            self.assertFalse(target.exists())
            transport.unsupported_partial = True
            transport.calls.clear()
            result = reader.download(11, target, expected_size=len(blob),
                                     expected_sha256=hashlib.sha256(blob).hexdigest())
            self.assertEqual(result["mode"], "whole")
            self.assertIn(0x1009, [c[0] for c in transport.calls])
            self.assertEqual(target.read_bytes(), blob)
            with self.assertRaises(CardPtpError):
                reader.download(10, Path(temporary) / "short.NEF", expected_size=999999)
            with self.assertRaises(CardPtpError):
                safe_output_path(temporary, "../escape")


class CardFsHostTests(unittest.TestCase):
    def test_camera_card_fs_whitelist_checksum_space_rollback_recording(self):
        required = (
            ROOT / "src" / "z63_debug_card_fs.c",
            ROOT / "src" / "z63_debug_protocol.c",
            ROOT / "src" / "sha256.c",
            ROOT / "src" / "memory.c",
            ROOT / "tests" / "z63_card_fs_fixture.c",
        )
        if not all(path.is_file() for path in required):
            self.skipTest("fenestra-z6iii C sources are not part of the devtools checkout")
        compiler = shutil.which("clang") or shutil.which("gcc")
        if not compiler:
            self.skipTest("host C compiler required")
        build = ROOT / "build"
        build.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="card-fs-", dir=build) as temporary:
            binary = Path(temporary) / "fixture.exe"
            command = [
                compiler, "-std=c11", "-Wall", "-Wextra", "-Werror",
                "-Wconversion", "-Wshadow", "-I", str(ROOT / "include"),
                str(ROOT / "src" / "z63_debug_card_fs.c"),
                str(ROOT / "src" / "z63_debug_protocol.c"),
                str(ROOT / "src" / "sha256.c"),
                str(ROOT / "src" / "memory.c"),
                str(ROOT / "tests" / "z63_card_fs_fixture.c"),
                "-o", str(binary),
            ]
            built = subprocess.run(command, capture_output=True, text=True, timeout=60)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            ran = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            self.assertIn("Z63_CARD_FS_OK", ran.stdout)


class MenuDebugTests(unittest.TestCase):
    status = struct.pack("<14I", 2, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)
    dev_gate = struct.pack("<6I", 24, 1, 1, 1, 0, 0)

    @staticmethod
    def state(page=690, row=0, flags=13, current=1):
        return struct.pack("<8IQ", page, row, 51, 1, 3, flags, 1, 2, current)

    def run_menu(self, steps, *replies, command="menu-debug"):
        bridge = cli.DebugBridgeClient(Client(None))
        bridge._request = unittest.mock.Mock(side_effect=[
            (data, 0) if isinstance(data, bytes) else data for data in (self.status, *replies)])
        output = io.StringIO()
        with unittest.mock.patch.object(devtools, "open_session", FakeSession(bridge).open), \
                contextlib.redirect_stdout(output):
            code = devtools.main([command, *steps.split(), "--execute"])
        self.calls = [(call.args[0], call.kwargs.get("arg0")) for call in bridge._request.call_args_list]
        return code, json.loads(output.getvalue())

    def test_preview_and_invalid_plans_never_connect(self):
        with unittest.mock.patch.object(devtools, "open_session") as connect:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(devtools.main(["menu-debug", "goto:video", "down:1"]), 0)
            doc = json.loads(out.getvalue())
            self.assertTrue(doc["dry_run"] and doc["command_is_read_only"])
            self.assertEqual(doc["plan"][1]["page_id"], 0x7011)
            for steps in (["down:1"], ["goto:setup", "ok"], ["goto:0x701a"],
                          ["goto:setup", "up:-1"], ["goto:setup"] * 65):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(devtools.main(["menu-debug", *steps, "--execute"]), 1)
            connect.assert_not_called()

    def test_open_catalog_and_preview_are_offline_and_bounded(self):
        with unittest.mock.patch.object(devtools, "open_session") as connect:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(devtools.main(["menu-open", "--list"]), 0)
            pages = json.loads(out.getvalue())["pages"]
            self.assertEqual({p["name"]: p["page_id"] for p in pages}, {
                "setup": 690, "fenestra": 0x7000, "apps": 0x7001, "photo": 0x7010,
                "video": 0x7011, "focus": 0x7012, "system": 0x7013, "about": 0x7016,
                "assist": 0x7017, "other": 0x7019})
            for page in pages:
                for target in (page["name"].upper(), page["title"]):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(devtools.main(["menu-open", target]), 0)
                    doc = json.loads(out.getvalue())
                    self.assertTrue(doc["dry_run"] and doc["command_is_read_only"])
                    self.assertEqual([(s["action"], s["page_id"]) for s in doc["plan"]],
                                     [("goto", page["page_id"])])
            for target in ("ok", "screen", "video:2", "0x7014", "0x7015", "0x701a", "nraw", "--list"):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(devtools.main(["menu-open", target, "--execute"]), 1)
            connect.assert_not_called()

    def test_usb_indicator_page_blocks_menu_open_and_automatic_goto(self):
        for command, steps in (("menu-open", "video"), ("menu-debug", "goto:video")):
            rc, _ = self.run_menu(steps, self.state(1628), command=command)
            self.assertEqual(rc, 1)
            self.assertEqual([c[0] for c in self.calls], [cli.STATUS, cli.UI_STATE])

    def test_open_uses_one_native_goto_without_key_or_tap_capability(self):
        page = 0x7011
        # The WLM toggle is off, Port developer mode is on.
        self.status = struct.pack("<14I", 2, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)
        code, doc = self.run_menu("视频功能", self.state(flags=5), self.dev_gate,
                                  struct.pack("<3I", page, 1, 1), self.state(flags=5),
                                  self.state(page, 3, flags=5), command="menu-open")
        self.assertEqual(code, 0, doc)
        self.assertFalse(doc["command_is_read_only"])
        self.assertEqual(doc["steps"][0]["actual"]["selected_row"], 3)
        self.assertEqual(self.calls, [(cli.STATUS, None), (cli.UI_STATE, None), (cli.GATE_GET, 24),
                                      (cli.UI_GOTO, page), (cli.UI_STATE, None), (cli.UI_STATE, None)])

    def test_open_requires_live_state_and_confirmed_developer_gate(self):
        for state in (self.state(current=0), self.state(flags=9), self.state()[:28] + bytes(4)):
            code, doc = self.run_menu("about", state, command="menu-open")
            self.assertEqual(code, 1, doc)
            self.assertEqual(self.calls, [(cli.STATUS, None), (cli.UI_STATE, None)])
        for gate in ((24, 1, 0), (24, 0, 1), (31, 1, 1), (24, 1, 2)):
            code, doc = self.run_menu("photo", self.state(), struct.pack("<6I", *gate, 1, 0, 0),
                                      command="menu-open")
            self.assertEqual(code, 1, doc)
            self.assertEqual(self.calls, [(cli.STATUS, None), (cli.UI_STATE, None), (cli.GATE_GET, 24)])

    def test_open_same_page_is_read_only_and_rejection_never_falls_back(self):
        code, doc = self.run_menu("system", self.state(0x7013), command="menu-open")
        self.assertEqual(code, 0, doc)
        self.assertTrue(doc["command_is_read_only"] and doc["steps"][0]["already_there"])
        self.assertEqual(self.calls, [(cli.STATUS, None), (cli.UI_STATE, None)])
        code, doc = self.run_menu("其他功能", self.state(), self.dev_gate, cli.DebugBridgeError(5, cli.UI_GOTO),
                                  command="menu-open")
        self.assertEqual(code, 2, doc)
        self.assertEqual(self.calls, [(cli.STATUS, None), (cli.UI_STATE, None), (cli.GATE_GET, 24),
                                      (cli.UI_GOTO, 0x7019)])

    def test_open_ack_without_transition_never_replays(self):
        with unittest.mock.patch.object(devtools.time, "monotonic", side_effect=[0, 0, 3, 3]):
            code, doc = self.run_menu("video", self.state(), self.dev_gate,
                                      struct.pack("<3I", 0x7011, 1, 1), self.state(), command="menu-open")
        self.assertEqual(code, 2, doc)
        self.assertEqual(doc["steps"][0]["error"]["type"], "TimeoutError")
        self.assertEqual(self.calls.count((cli.UI_GOTO, 0x7011)), 1)

    def test_live_navigation_polls_only_reads_and_checks_cursor(self):
        page = 0x7000
        code, doc = self.run_menu("goto:fenestra:0 down:1 up:0 expect:fenestra:0",
            self.state(), struct.pack("<3I", page, 1, 1), self.state(), self.state(page),
            struct.pack("<2I", 2, 2), self.state(page, 1),
            struct.pack("<2I", 1, 1), self.state(page), self.state(page))
        self.assertEqual(code, 0, doc)
        self.assertFalse(doc["command_is_read_only"])
        self.assertEqual(doc["initial"]["armed_mask"], "0x200000003")
        self.assertTrue(all(step["ok"] for step in doc["steps"]))
        self.assertEqual([call for call in self.calls if call[0] != cli.UI_STATE],
                         [(cli.STATUS, None), (cli.UI_GOTO, page), (cli.REMOTE_KEY, 2), (cli.REMOTE_KEY, 1)])

    def test_refuse_legacy_null_and_missing_key_before_first_goto(self):
        legacy = struct.pack("<8I", 690, 0, 51, 1, 3, 13, 1, 0)
        for state in (legacy, self.state(current=0), self.state(flags=5), self.state(flags=12)):
            code, doc = self.run_menu("goto:setup down:1", state)
            self.assertEqual(code, 1, doc)
            self.assertEqual(self.calls, [(cli.STATUS, None), (cli.UI_STATE, None)])

    def test_ack_without_transition_times_out_and_stops(self):
        with unittest.mock.patch.object(devtools.time, "monotonic", side_effect=[0, 0, 3, 3]):
            code, doc = self.run_menu("goto:fenestra down:1", self.state(),
                                      struct.pack("<3I", 0x7000, 1, 1), self.state())
        self.assertEqual(code, 2, doc)
        self.assertEqual(len(doc["steps"]), 1)
        self.assertEqual(doc["steps"][0]["actual"]["page_id"], 690)
        self.assertEqual(doc["steps"][0]["error"]["type"], "TimeoutError")

    def test_cursor_stuck_after_valid_ack_never_resends_key(self):
        with unittest.mock.patch.object(devtools.time, "monotonic", side_effect=range(0, 30, 3)):
            code, doc = self.run_menu("expect:setup:0 down:1 up:0", self.state(), self.state(),
                                      struct.pack("<2I", 2, 2), self.state())
        self.assertEqual(code, 2, doc)
        self.assertEqual(doc["steps"][-1]["actual"]["selected_row"], 0)
        self.assertEqual(doc["steps"][-1]["error"]["type"], "TimeoutError")
        self.assertEqual([arg for op, arg in self.calls if op == cli.REMOTE_KEY], [2])

    def test_expect_only_needs_no_control_capability(self):
        code, doc = self.run_menu("expect:setup:0", self.state(flags=1), self.state(flags=1))
        self.assertEqual(code, 0, doc)
        self.assertTrue(doc["command_is_read_only"])
        self.assertEqual({op for op, arg in self.calls}, {cli.STATUS, cli.UI_STATE})

    def test_screen_preview_and_invalid_checks_never_open_device(self):
        args = ["menu-debug", "screen", "--shots", "unused", "--scanout", "test.live"]
        with unittest.mock.patch.object(devtools, "open_session") as connect, \
                unittest.mock.patch.object(menu_screen, "MenuScreen") as screen, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(devtools.main(args + ["--check", "1:title=扩展功能"]), 0)
            for spec in ("0:title=x", "2:selected=x", "1:bad=x", "1:title= "):
                self.assertEqual(devtools.main(args + ["--execute", "--check", spec]), 1)
            self.assertEqual(devtools.main(["menu-debug", "screen", "--execute"]), 1)
            screen.assert_not_called()
            connect.assert_not_called()

    def test_scanout_rejects_torn_truncated_and_oversized_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            live = Path(directory) / "live.bin"
            header = struct.pack("<8sIIQIIQ", b"Z63LIVE1", 4096, 8, 2, 2, 1, 5).ljust(4096, bytes(1))
            live.write_bytes(header + bytes(8))
            self.assertEqual(menu_screen.read_scanout(live), ((2, 1), bytes(8), {"sequence": 2, "frames": 5}))
            for bad in (header[:20], header + bytes(7), header[:24] + struct.pack("<I", 3) + header[28:]):
                live.write_bytes(bad)
                with self.assertRaises(ValueError):
                    menu_screen.read_scanout(live)
            live.write_bytes(header[:16] + struct.pack("<Q", 3) + header[24:] + bytes(8))
            with unittest.mock.patch.object(menu_screen.time, "sleep"), self.assertRaises(TimeoutError):
                menu_screen.read_scanout(live)

    def test_screen_highlight_and_ocr_disagreement_stop_next_key(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("optional Pillow not installed")
        image = Image.new("RGB", (320, 200))
        image.paste((252, 210, 10), (40, 25, 310, 45))
        lines = [(10, 10, "icon"), (10, 105, "扩展功能"), (35, 42, "照片功能"), (58, 42, "视频功能")]
        screen = menu_screen.MenuScreen.__new__(menu_screen.MenuScreen)
        screen.engine = None
        screen.frame = lambda: (image, {"sequence": 2})
        with tempfile.TemporaryDirectory() as directory, \
                unittest.mock.patch.object(menu_screen, "MenuScreen", return_value=screen), \
                unittest.mock.patch.object(menu_screen, "_ocr", return_value=lines), \
                unittest.mock.patch.object(menu_screen, "time") as timer:
            screen.directory = Path(directory)
            timer.monotonic.side_effect = [0, 4]
            code, doc = self.run_menu("expect:setup down:1 --scanout x --shots y --check 1:selected=视频功能",
                                      self.state(), self.state())
            self.assertEqual(code, 2, doc)
            self.assertEqual(len(doc["steps"]), 1)
            evidence = doc["steps"][0]["screen"]
            self.assertEqual((evidence["title"], evidence["selected"]), ("扩展功能", "照片功能"))
            png = (screen.directory / evidence["png"]).read_bytes()
            self.assertEqual(evidence["sha256"], hashlib.sha256(png).hexdigest())
            self.assertNotIn((cli.REMOTE_KEY, 2), self.calls)

    def test_reject_incorrect_ack_lost_reply_and_wrong_page_without_retry(self):
        for replies in ((struct.pack("<2I", 2, 16),), (TimeoutError("lost"),),
                        (struct.pack("<2I", 2, 2), self.state(0x7000, 1))):
            code, doc = self.run_menu("expect:setup:0 down:1 up:0", self.state(), self.state(), *replies)
            self.assertEqual(code, 2, doc)
            self.assertTrue(doc["steps"][0]["ok"])
            self.assertFalse(doc["steps"][1]["ok"])
            self.assertEqual(len(doc["steps"]), 2)
            self.assertEqual(self.calls.count((cli.REMOTE_KEY, 2)), 1)


class DevtoolsCliTests(unittest.TestCase):
    def test_diagnose_never_dumps_and_handles_count_only_port(self):
        bridge = FakeBridge()
        bridge.status = lambda: {"modules": {"total": 5}}
        bridge.diag_read = unittest.mock.Mock(side_effect=cli.DebugBridgeError(12, cli.DIAG_READ))
        bridge.modules = unittest.mock.Mock(side_effect=cli.DebugBridgeError(3, cli.MODULES))
        result = devtools._diagnose_data(bridge)
        bridge.diag_read.assert_called_once_with(dump=False)
        self.assertFalse(result["diag"]["available"])
        self.assertFalse(result["modules"]["available"])
        self.assertEqual(result["modules"]["total"], 5)

    def test_wpd_has_bounded_standard_mtp_builder(self):
        self.assertTrue(callable(getattr(ptp_wpd.WpdPtp, "_mtp_request", None)))

    def test_doctor_requires_write_only_when_requested(self):
        bridge = FakeBridge()
        bridge.write_enabled = False
        session = FakeSession(bridge)
        with unittest.mock.patch.object(devtools, "open_session", session.open):
            read_only = devtools._doctor_checks(bridge)
            required = devtools._doctor_checks(bridge, require_write=True)
        self.assertTrue(read_only["ok"])
        self.assertFalse(required["ok"])
        checks = {row["name"]: row["pass"] for row in read_only["checks"]}
        self.assertFalse(checks["write_permission"])
        self.assertFalse(checks["gate_card_write"])

    def test_validate_card_path_allowlist(self):
        # Full A:\FENESTRA\ subtree is writable (matches M6GA-Fenestra policy).
        good = (
            "GATE.CFG", "debug_br.wlm", "ZH_CN.HIF", "module.jsn", "meta.json",
            "data.NOR", "S_236BBD.0", "S_236BBD.1", "SND/SHUT1.WAV",
            "PORTS/P_236BBD.BIN", "FONTS/ZH_CN.HIF", "A+B-C_1.TXT",
            "PORTS/AUDIT.LOG", "BOOT.BIN", "LUTS/FUJI.CUBE", "LUTS/my.vlt",
            "SUB/CUSTOM.DAT", "A/B/C/D/E.TXT", "noext", "tmp.TMP", "bak.BAK",
            "evil.exe", "B_236BBD.FLG",
            "sub/a.CFG", "README",
        )
        for name in good:
            cli.validate_card_name(name)
        bad = (
            "../GATE.CFG", "A:\\GATE.CFG", "/GATE.CFG", "BACKUP/GATE.CFG",
            "BACKUP/SUB/x.BIN", "AUDIT.LOG", "PORTS/../GATE.CFG",
            "PORTS//X.BIN", ".CFG", "a b.CFG", "CON.WLM", "PORTS/CON.WLM",
            "COM1.TXT", "x" * 44 + ".WLM", "bad@name.TXT", "bad~name.TXT",
            "PORTS/bad#name.BIN", "A/B/C/D/E/F/G/H/I", "x.TXT.",
            "PORTS/x.txt:stream",
        )
        for name in bad:
            with self.assertRaises(ValueError, msg=name):
                cli.validate_card_name(name)
        for name in (
            "B_236BBD.FLG", "README", "README.MD", "PORTS/AUDIT.LOG",
            "AUDIT.LOG", "BOOT.BIN", "LUTS/FUJI.CUBE",
            "BACKUP/00000001_GATE.CFG.BAK",
            "BACKUP/00000001_PORTS~P_236BBD.BIN.BAK",
        ):
            cli.validate_card_read_path(name)
        for name in (
            "BACKUP/../../../x", "bad@name.TXT", "CON.TXT",
            "BACKUP/bad@name", "PORTS/bad#name.BIN", "PORTS/../GATE.CFG",
        ):
            with self.assertRaises(ValueError, msg=name):
                cli.validate_card_read_path(name)

    def test_read_all_cli_combines_standard_ptp_and_fenestra_fallback(self):
        transport = FakeStandardTransport()
        bridge = FakeBridge()
        bridge.files["DIAG.TXT"] = b"diag"
        session = FakeSession(bridge, transport)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "card"
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                code = devtools.main(["read-all", "--output", str(output)])
            self.assertEqual(code, 0)
            self.assertEqual((output / "DCIM/100NCZ63/DSC_0001.NEF").read_bytes(),
                             transport.data[10][1])
            self.assertEqual((output / "DCIM/100NCZ63/EDIT.MOV").read_bytes(),
                             transport.data[11][1])
            self.assertEqual((output / "FENESTRA/GATE.CFG").read_bytes(), b"old-gate")
            self.assertEqual((output / "FENESTRA/PORTS/P_236BBD.BIN").read_bytes(),
                             b"port-bytes")
            # Resume existing partial FENESTRA file.
            (output / "FENESTRA/DIAG.TXT").unlink()
            (output / "FENESTRA/DIAG.TXT.part").write_bytes(b"d")
            (output / "DCIM/100NCZ63/DSC_0001.NEF").unlink()
            (output / "DCIM/100NCZ63/DSC_0001.NEF.part").write_bytes(
                transport.data[10][1][:6000])
            transport.calls.clear()
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                code = devtools.main(["read-all", "--output", str(output)])
            self.assertEqual(code, 0)
            self.assertIn(0x101B, [c[0] for c in transport.calls])
            self.assertEqual((output / "FENESTRA/DIAG.TXT").read_bytes(), b"diag")

    def test_overwrite_does_not_claim_an_unverified_device_backup(self):
        bridge = FakeBridge()
        bridge.write_enabled = True
        session = FakeSession(bridge)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "new.wlm"
            source.write_bytes(b"first")
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                for backup, content in ((False, b"first"), (None, b"second")):
                    source.write_bytes(content)
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = devtools.main(["put", "--name", "new.wlm", "--file", str(source)])
                    self.assertEqual(code, 0, out.getvalue())
                    self.assertIs(json.loads(out.getvalue())["backup_created"], backup)
                    self.assertEqual(bridge.files["new.wlm"], content)

    def test_put_delete_rollback_audit_and_permission_default_off(self):
        bridge = FakeBridge()
        session = FakeSession(bridge)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "new.wlm"
            source.write_bytes(b"new-module-bytes")
            output = io.StringIO()
            bridge.write_enabled = False
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(output):
                    code = devtools.main(["put", "--name", "new.wlm", "--file", str(source)])
            self.assertEqual(code, 1)
            self.assertNotIn("new.wlm", bridge.files)
            self.assertIn("Developer Mode", output.getvalue())
            bridge.write_enabled = True
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(output):
                    self.assertEqual(devtools.main([
                        "put", "--name", "GATE.CFG", "--file", str(source)]), 0)
                    self.assertEqual(bridge.files["GATE.CFG"], b"new-module-bytes")
                    self.assertEqual(devtools.main(["rollback", "--name", "GATE.CFG"]), 0)
                    self.assertEqual(bridge.files["GATE.CFG"], b"old-gate")
                    self.assertEqual(devtools.main(["delete", "--name", "GATE.CFG"]), 0)
                    self.assertNotIn("GATE.CFG", bridge.files)
                    self.assertEqual(devtools.main(["rollback", "--name", "GATE.CFG"]), 0)
                    self.assertEqual(bridge.files["GATE.CFG"], b"old-gate")
                    self.assertEqual(devtools.main(["audit"]), 0)
            self.assertTrue(any("rollback GATE.CFG" in line for line in bridge.audit))

    def test_recording_and_no_space_refusals(self):
        bridge = FakeBridge()
        session = FakeSession(bridge)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "mod.wlm"
            source.write_bytes(b"abc")
            bridge.recording = True
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(devtools.main([
                        "put", "--name", "mod.wlm", "--file", str(source)]), 1)
            self.assertNotIn("mod.wlm", bridge.files)
            bridge.recording = False
            bridge.no_space = True
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(devtools.main([
                        "put", "--name", "mod.wlm", "--file", str(source)]), 1)
            self.assertNotIn("mod.wlm", bridge.files)

    def test_deploy_restart_success_and_auto_rollback(self):
        bridge = FakeBridge()
        session = FakeSession(bridge)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            module = root / "debug_bridge.wlm"
            module.write_bytes(b"v2-module")
            config = root / "GATE.CFG"
            config.write_bytes(b"new-gate")
            state_path = root / "deploy-state.json"
            output = io.StringIO()
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(output):
                    code = devtools.main([
                        "deploy", "--item", f"GATE.CFG={config}",
                        "--item", f"debug_bridge.wlm={module}",
                        "--state", str(state_path)])
            self.assertEqual(code, 2)
            state = json.loads(state_path.read_text())
            self.assertEqual(state["phase"], "awaiting_manual_restart")
            self.assertFalse(state["reload"]["hot_reload_safe"])
            self.assertEqual(bridge.files["GATE.CFG"], b"new-gate")
            self.assertEqual(bridge.files["debug_bridge.wlm"], b"v2-module")
            # Successful post-restart conclusion.
            output = io.StringIO()
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(output):
                    code = devtools.main(["conclude", "--state", str(state_path)])
            self.assertEqual(code, 0)
            state = json.loads(state_path.read_text())
            self.assertEqual(state["phase"], "verified")
            # Second deploy fails smoke after restart -> automatic rollback.
            module.write_bytes(b"v3-broken")
            bridge.fail_smoke = True
            bridge.logs_text = ["module fault: smoke failed"]
            state_path2 = root / "deploy2-state.json"
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(io.StringIO()):
                    devtools.main([
                        "deploy", "--item", f"GATE.CFG={config}",
                        "--item", f"debug_bridge.wlm={module}",
                        "--item", f"new.TXT={module}",
                        "--state", str(state_path2)])
            # GATE.CFG had new-gate before deploy2; debug_bridge had v2-module.
            self.assertEqual(bridge.files["debug_bridge.wlm"], b"v3-broken")
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(io.StringIO()):
                    code = devtools.main(["conclude", "--state", str(state_path2)])
            self.assertEqual(code, 2)
            state2 = json.loads(state_path2.read_text())
            self.assertEqual(state2["phase"], "rolled_back")
            self.assertEqual(bridge.files["debug_bridge.wlm"], b"v2-module")
            self.assertNotIn("new.TXT", bridge.files)

    def test_deploy_recovers_current_item_only_if_still_owned(self):
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as tmp:
                bridge = FakeBridge()
                stat = bridge.card_stat
                calls = 0

                def readback(name):
                    nonlocal calls
                    calls += 1
                    if calls == 3:  # before, write receipt, independent readback
                        if changed:
                            bridge.files[name] = b"replacement"
                        raise IOError("readback unavailable")
                    return stat(name)

                bridge.card_stat = readback
                state = devtools._deploy_upload(bridge, [("ONE.TXT", None, b"one")], Path(tmp) / "state.json")
                self.assertFalse(state["ok"])
                self.assertEqual(state["phase"], "rollback_failed" if changed else "rolled_back")
                self.assertEqual(bridge.files.get("ONE.TXT"), b"replacement" if changed else None)

    def test_deploy_upload_failure_auto_rolls_back_and_rollback_state(self):
        bridge = FakeBridge()
        session = FakeSession(bridge)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first.TXT"
            second = root / "second.TXT"
            first.write_bytes(b"first")
            second.write_bytes(b"second")
            state_path = root / "state.json"
            original = bridge.card_write

            def fail_second(name, payload):
                if name == "second.TXT":
                    raise cli.DebugBridgeError(9, cli.FS_WRITE_BEGIN)
                return original(name, payload)

            bridge.card_write = fail_second
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(io.StringIO()):
                    code = devtools.main([
                        "deploy", "--item", f"first.TXT={first}",
                        "--item", f"second.TXT={second}", "--state", str(state_path)])
            self.assertEqual(code, 2)
            self.assertNotIn("first.TXT", bridge.files)
            state = json.loads(state_path.read_text())
            self.assertEqual(state["phase"], "rolled_back")
            # One-click rollback of a deploy state.
            bridge.card_write = original
            state_path2 = root / "state2.json"
            with unittest.mock.patch.object(devtools, "open_session", session.open):
                with contextlib.redirect_stdout(io.StringIO()):
                    devtools.main(["deploy", "--item", f"GATE.CFG={first}",
                                   "--state", str(state_path2)])
                    self.assertEqual(bridge.files["GATE.CFG"], b"first")
                    self.assertEqual(devtools.main(["rollback", "--state", str(state_path2)]), 0)
            self.assertEqual(bridge.files["GATE.CFG"], b"old-gate")


if __name__ == "__main__":
    unittest.main()
