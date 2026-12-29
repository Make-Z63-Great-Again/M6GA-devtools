"""Offline regressions for FDBG v2 fast card I/O, request IDs, and transport choice."""

from __future__ import annotations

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

import ptp_client  # noqa: E402
from ptp_client import Client  # noqa: E402
import ptp_transport  # noqa: E402
import ptp_winusb  # noqa: E402
import z63_debug_cli as cli  # noqa: E402


class MockFdbgV2Server:
    """In-memory FXP2 + FDBG v2 camera endpoint covering fast card I/O."""

    def __init__(self):
        self.submitted = None
        self.last_fxp_id = 0
        self.echo_fxp_id = False
        self.force_bad_fdbg_id = None
        self.force_bad_fxp_id = None
        self.corrupt_read_crc_at = None
        self.drop_read_after = None
        self.drop_write_chunk = None
        self.fail_write_chunk_status = None
        self.drop_commit = False
        self.corrupt_commit_sha = False
        self.read_calls = 0
        self.write_chunk_calls = 0
        self.aborted_sessions = []
        self.rollbacks = []
        self.requests = []
        self.files = {
            "GATE.CFG": bytes((i * 17 + 3) & 0xFF for i in range(66000)),
            "PORTS/P_236BBD.BIN": b"port-image-bytes",
        }
        self.backups = {}
        self.entries = {
            "": [
                ("GATE.CFG", 66000, 0),
                ("DIAG.TXT", 128, 0),
                ("FONTS", 0, 1),
                ("PORTS", 0, 1),
                ("SND", 0, 1),
                ("PLUGINS", 0, 1),
                ("BACKUP", 0, 3),
                *[
                    (f"ITEM{i:02d}.TXT", 100 + i, 0)
                    for i in range(12)
                ],
            ],
            "PORTS": [
                ("P_236BBD.BIN", 16, 0),
            ],
            "LOGS": [
                ("BOOT.LOG", 512, 0),
            ],
            "PORTS/CFG": [
                ("CFG01.BIN", 64, 0),
            ],
            "A" * 20: [],
        }
        self.plugins = [
            (f"mod{i:02d}.wlm", 3, 0, 1, 10 + i, 0, 1, 0, 1)
            for i in range(10)
        ]
        self.diag_text = b"FENESTRA_DIAG\n" + (b"line=ok\n" * 100)
        self.diag_dumped = False
        self.sessions = {}
        self.next_sid = 1
        self.write_enabled = True
        self.bulk_chunk = None  # None simulates a legacy 512 B camera endpoint
        self.negotiated_chunk = cli.FS_CHUNK
        self.ptp_limit = 1024

    def hello(self):
        return (
            struct.pack("<4sIQ4I", b"FXP2", 2, 0x123456789, self.ptp_limit, 515, 201, 1)
            + struct.pack("<I", 0) + struct.pack("<I", 4)
            + b"Z6III".ljust(24, b"\0")
        )

    def read(self, opcode, params, maximum):
        if opcode == 0x95E0:
            return self.hello()
        if opcode != 0x95E2 or self.submitted is None:
            raise AssertionError("unexpected PTP read")
        request = self.submitted
        magic, version, backend_op, _session, fxp_id, length, status, crc = \
            struct.unpack_from("<4sHHQIIII", request)
        if (magic, version, backend_op, status) != (b"FXP2", 2, cli.BRIDGE_OPERATION, 0):
            raise AssertionError("unexpected FXP2 submit")
        if zlib.crc32(request[:28] + b"\0" * 4 + request[32:]) != crc:
            raise AssertionError("bad FXP2 request CRC")
        self.last_fxp_id = fxp_id
        reply = self.debug_reply(request[32:32 + length])
        head = bytearray(request[:24])
        if self.force_bad_fxp_id is not None:
            struct.pack_into("<I", head, 16, self.force_bad_fxp_id)
        struct.pack_into("<I", head, 20, len(reply))
        raw = bytes(head) + struct.pack("<I", 0x80000000) + bytes(4) + reply
        crc = zlib.crc32(raw[:28] + bytes(4) + raw[32:]) & 0xFFFFFFFF
        return raw[:28] + struct.pack("<I", crc) + raw[32:]

    def write(self, opcode, params, payload):
        if opcode != 0x95E1 or params:
            raise AssertionError("unexpected PTP write")
        self.submitted = bytes(payload)

    def _reply(self, operation, request_id, status=0, data=b"", *, flags=1, sequence=0):
        echoed_id = request_id
        if self.force_bad_fdbg_id is not None:
            echoed_id = self.force_bad_fdbg_id
        elif self.echo_fxp_id:
            echoed_id = self.last_fxp_id
        return struct.pack(
            "<4sHHIIIIII", b"FDBR", 2, operation, echoed_id, status,
            len(data), flags, sequence, 0,
        ) + data

    def debug_reply(self, request):
        magic, version, op, req_id, arg0, address, arg1, reserved = \
            struct.unpack_from("<4sHHIIQII", request)
        if (magic, version, reserved) != (b"FDBG", 2, 0) or not req_id:
            return self._reply(op, req_id, 4)
        payload = request[32:]
        self.requests.append((op, arg0, address, arg1, payload))
        if op == cli.STATUS:
            data = struct.pack(
                "<14I", 2, 0, 1 if self.write_enabled else 0, 1, 1,
                len(self.plugins), len(self.plugins), 4, 0, 1, 1, 0, 1, 1,
            )
            return self._reply(op, req_id, 0, data)
        if op == cli.READ_MEMORY:
            if address not in (0xA00001234, 0xA00001434) or not 1 <= arg0 <= 512:
                return self._reply(op, req_id, 1)
            return self._reply(op, req_id, 0, bytes((i * 7 + 3) & 0xFF for i in range(arg0)))
        if op == cli.LOGS:
            if address or not 1 <= arg1 <= 8:
                return self._reply(op, req_id, 1)
            body = bytearray(struct.pack("<QII", arg0 + arg1, 0, arg1))
            for seq in range(arg0 + 1, arg0 + arg1 + 1):
                text = f"log-{seq}".encode("ascii")
                body.extend(struct.pack("<4I", seq, seq * 10, 1, len(text)))
                body.extend(text.ljust(48, b"\0"))
            return self._reply(op, req_id, 0, bytes(body))
        if op == cli.FS_LIST:
            dir_name = payload.decode("ascii")
            rows = self.entries.get(dir_name)
            if rows is None:
                return self._reply(op, req_id, 12)  # not_found
            chosen = rows[arg0:arg0 + cli.FS_LIST_PAGE]
            body = bytearray(struct.pack("<II", len(rows), len(chosen)))
            for name, size, flags in chosen:
                body.extend(name.encode("ascii").ljust(48, b"\0"))
                body.extend(struct.pack("<QII", size, flags, 0))
            return self._reply(op, req_id, 0, bytes(body))
        if op == cli.FS_STAT:
            name = payload.decode("ascii")
            blob = self.files.get(name)
            if blob is None:
                return self._reply(op, req_id, 0, struct.pack("<QIIII", 0, 0, 0, 0, 0) + bytes(32))
            crc = zlib.crc32(blob) & 0xFFFFFFFF
            sha = hashlib.sha256(blob).digest()
            return self._reply(op, req_id, 0, struct.pack("<QIIII", len(blob), 1, 0, crc, 0) + sha)
        if op == cli.FS_READ_CHUNK:
            self.read_calls += 1
            if self.drop_read_after is not None and self.read_calls > self.drop_read_after:
                raise RuntimeError("USB disconnected")
            name = payload.decode("ascii")
            blob = self.files.get(name)
            if blob is None:
                return self._reply(op, req_id, 12)
            chunk = blob[address:address + arg0]
            crc = zlib.crc32(chunk) & 0xFFFFFFFF
            if self.corrupt_read_crc_at is not None and self.read_calls == self.corrupt_read_crc_at:
                crc ^= 0x1
            return self._reply(op, req_id, 0, struct.pack("<4I", address, len(chunk), len(blob), crc) + chunk)
        if op == cli.FS_CAPS:
            if self.bulk_chunk is None:
                return self._reply(op, req_id, 3)  # unsupported (legacy camera/plugin)
            granted = max(cli.FS_CHUNK, min(arg0 or cli.FS_CHUNK, self.bulk_chunk))
            self.negotiated_chunk = granted
            pl = (granted + 128 + 63) & ~63 if granted > cli.FS_CHUNK else 1024
            self.ptp_limit = pl
            flags = cli.FS_CAPS_FLAG_UNBOUNDED_READ
            if granted > cli.FS_CHUNK:
                flags |= (cli.FS_CAPS_FLAG_READ_BULK | cli.FS_CAPS_FLAG_WRITE_BULK |
                          cli.FS_CAPS_FLAG_DIAG_AUDIT_BULK)
            return self._reply(op, req_id, 0, struct.pack("<4I", granted, pl, flags, 0))
        if op == cli.FS_WRITE_BEGIN:
            size, crc, mode, name_len, _res, sha, raw_name = struct.unpack("<QIIII32s48s", payload)
            name = raw_name[:name_len].decode("ascii")
            sid = self.next_sid
            self.next_sid += 1
            self.sessions[sid] = {
                "name": name, "size": size, "crc": crc, "sha": sha,
                "mode": mode, "buf": bytearray(),
            }
            return self._reply(op, req_id, 0, struct.pack("<4I", sid, self.negotiated_chunk, 1, 0))
        if op == cli.FS_WRITE_CHUNK:
            self.write_chunk_calls += 1
            if self.drop_write_chunk is not None and self.write_chunk_calls == self.drop_write_chunk:
                raise RuntimeError("USB disconnected")
            if self.fail_write_chunk_status is not None and self.write_chunk_calls == 2:
                return self._reply(op, req_id, self.fail_write_chunk_status)
            sess = self.sessions[arg0]
            if address != len(sess["buf"]):
                return self._reply(op, req_id, 6)
            sess["buf"].extend(payload)
            return self._reply(op, req_id, 0, struct.pack("<4I", arg0, len(payload), 1, 0))
        if op == cli.FS_WRITE_COMMIT:
            if self.drop_commit:
                raise RuntimeError("USB disconnected")
            sess = self.sessions.pop(arg0)
            blob = bytes(sess["buf"])
            if len(blob) != sess["size"] or (zlib.crc32(blob) & 0xFFFFFFFF) != sess["crc"]:
                return self._reply(op, req_id, 4)
            sha = hashlib.sha256(blob).digest()
            if sha != sess["sha"]:
                return self._reply(op, req_id, 4)
            if sess["name"] in self.files:
                self.backups.setdefault(sess["name"], []).append(self.files[sess["name"]])
            self.files[sess["name"]] = blob
            report_sha = bytes([sha[0] ^ 0xFF]) + sha[1:] if self.corrupt_commit_sha else sha
            return self._reply(
                op, req_id, 0,
                struct.pack("<QIIII", len(blob), 1, 0, sess["crc"], 0) + report_sha,
            )
        if op == cli.FS_WRITE_ABORT:
            self.aborted_sessions.append(arg0)
            cleaned = 1 if self.sessions.pop(arg0, None) is not None else 0
            return self._reply(op, req_id, 0, struct.pack("<4I", arg0, cli.FS_CHUNK, 0, cleaned))
        if op == cli.FS_DELETE:
            name = payload.decode("ascii")
            old = self.files.pop(name, None)
            if old is None:
                return self._reply(op, req_id, 0, struct.pack("<4I", 0, 0, 0, 0))
            self.backups.setdefault(name, []).append(old)
            return self._reply(op, req_id, 0, struct.pack("<4I", 1, 1, 1, 0))
        if op == cli.FS_BACKUPS:
            filt = payload.decode("ascii")
            rows = []
            for target, items in sorted(self.backups.items()):
                if filt and target != filt:
                    continue
                for seq, blob in enumerate(items, 1):
                    rows.append((target, seq, 0, len(blob)))
            chosen = rows[arg0:arg0 + cli.FS_LIST_PAGE]
            body = bytearray(struct.pack("<II", len(rows), len(chosen)))
            for target, seq, flags, size in chosen:
                body.extend(target.encode("ascii").ljust(48, b"\0"))
                body.extend(struct.pack("<IIQ", seq, flags, size))
            return self._reply(op, req_id, 0, bytes(body))
        if op == cli.FS_ROLLBACK:
            name = payload.decode("ascii")
            self.rollbacks.append(name)
            items = self.backups.get(name) or []
            if not items:
                return self._reply(op, req_id, 12)
            blob = items.pop()
            self.files[name] = blob
            crc = zlib.crc32(blob) & 0xFFFFFFFF
            sha = hashlib.sha256(blob).digest()
            return self._reply(op, req_id, 0, struct.pack("<QIIII", len(blob), 1, 0, crc, 0) + sha)
        if op == cli.DIAG_DUMP:
            self.diag_dumped = True
            crc = zlib.crc32(self.diag_text) & 0xFFFFFFFF
            return self._reply(op, req_id, 0, struct.pack("<4I", len(self.diag_text), crc, 1, 0))
        if op == cli.DIAG_READ:
            chunk = self.diag_text[arg0:arg0 + arg1]
            crc = zlib.crc32(chunk) & 0xFFFFFFFF
            return self._reply(op, req_id, 0, struct.pack("<4I", arg0, len(chunk), len(self.diag_text), crc) + chunk)
        if op == cli.PLUGIN_RESULTS:
            chosen = self.plugins[arg0:arg0 + arg1]
            body = bytearray(struct.pack("<II", len(self.plugins), len(chosen)))
            for name, stage, result, phase, elapsed, fail_kind, requested, native, created in chosen:
                body.extend(name.encode("ascii").ljust(16, b"\0"))
                body.extend(struct.pack("<8I", stage, result, phase, elapsed, fail_kind, requested, native, created))
            return self._reply(op, req_id, 0, bytes(body))
        return self._reply(op, req_id, 3)


def _run_cli(server, argv):
    @contextlib.contextmanager
    def fake_open(_args):
        yield server

    out = io.StringIO()
    with mock.patch.object(cli, "_open_transport", fake_open):
        with contextlib.redirect_stdout(out):
            code = cli.main(argv)
    return code, json.loads(out.getvalue())


class DevtoolFastIoCompatTests(unittest.TestCase):
    def setUp(self):
        self.server = MockFdbgV2Server()
        self.client = Client(self.server)
        self.bridge = cli.DebugBridgeClient(self.client)
        self.bridge.hello()

    def test_card_list_pagination_and_subdirs(self):
        code, doc = _run_cli(self.server, ["card-list"])
        self.assertEqual(code, 0)
        self.assertTrue(doc["command_is_read_only"])
        res = doc["result"]
        self.assertEqual(res["dir"], "")
        self.assertEqual(res["total"], 19)
        self.assertEqual(len(res["entries"]), 19)
        self.assertEqual([e["name"] for e in res["entries"][:2]], ["GATE.CFG", "DIAG.TXT"])
        self.assertTrue(res["entries"][2]["is_dir"])
        self.assertTrue(res["entries"][6]["is_backup"])
        list_ops = [r for r in self.server.requests if r[0] == cli.FS_LIST]
        self.assertEqual([r[1] for r in list_ops], [0, 8, 16])

        # Single-segment directory outside CARD_ALLOWED_DIRS works for read-only listing.
        code_sub, doc_sub = _run_cli(self.server, ["card-list", "--name", "LOGS"])
        self.assertEqual(code_sub, 0)
        self.assertEqual(doc_sub["result"]["entries"][0]["name"], "BOOT.LOG")

        nested = self.bridge.card_list("PORTS/CFG")
        self.assertEqual(nested["total"], 1)
        self.assertEqual(nested["entries"][0]["name"], "CFG01.BIN")
        self.assertEqual(self.bridge.card_list("A" * 20)["total"], 0)

        for bad in ("A\\B", "..", "../A", "A//B", "/A", "A/", "CON", "X" * 48, "bad dir"):
            with self.assertRaises(ValueError, msg=bad):
                self.bridge.card_list(bad)

    def test_read_memory_and_log_cursor_use_arg0(self):
        data = self.bridge.read_memory(0xA00001234, 600)
        self.assertEqual(data, bytes((i * 7 + 3) & 0xFF for i in range(512))
                         + bytes((i * 7 + 3) & 0xFF for i in range(88)))
        reads = [r for r in self.server.requests if r[0] == cli.READ_MEMORY]
        self.assertEqual([(r[1], r[2], r[3]) for r in reads],
                         [(512, 0xA00001234, 0), (88, 0xA00001434, 0)])

        doc = self.bridge.logs(after=4, count=2)
        self.assertEqual(doc["last_sequence"], 6)
        self.assertEqual([r["sequence"] for r in doc["records"]], [5, 6])
        log_requests = [r for r in self.server.requests if r[0] == cli.LOGS]
        self.assertEqual([(r[1], r[2], r[3]) for r in log_requests], [(4, 0, 2)])

    def test_legacy_v2_argument_fallback_is_read_only(self):
        def legacy(raw):
            _, _, op, rid, arg0, address, arg1, _ = struct.unpack_from("<4sHHIIQII", raw)
            if arg0:
                return self.server._reply(op, rid, 1)
            if op == cli.READ_MEMORY:
                return self.server._reply(op, rid, 0, bytes(arg1))
            self.assertEqual((op, address, arg1), (cli.LOGS, 42, 1))
            return self.server._reply(op, rid, 0, bytes(16))

        with mock.patch.object(self.client, "query", side_effect=lambda op, raw: legacy(raw)) as query:
            self.assertEqual(self.bridge.read_memory(0xA00001234, 4), bytes(4))
            self.assertEqual(self.bridge.logs(after=42, count=1)["records"], [])
            with self.assertRaises(cli.DebugBridgeError):
                self.bridge.config_set(1, 7)
            self.assertEqual(query.call_count, 5)

    def test_module_count_alone_is_not_an_empty_listing(self):
        with mock.patch.object(self.bridge, "_request", return_value=(struct.pack("<II", 5, 0), 0)):
            with self.assertRaises(cli.DebugBridgeError) as caught:
                self.bridge.modules()
            self.assertEqual(caught.exception.status, 3)

    def test_reject_unverified_mutation_receipts(self):
        with mock.patch.object(self.bridge, "_request") as request:
            request.return_value = (struct.pack("<4I", 1, 0, 1, 0), 0)
            with self.assertRaisesRegex(ValueError, "delete confirmation"):
                self.bridge.card_delete("TEST.BIN")
            request.return_value = (bytes(56), 0)
            with self.assertRaisesRegex(ValueError, "rollback confirmation"):
                self.bridge.card_rollback("TEST.BIN")
        with mock.patch.object(self.bridge, "diag_dump", return_value={"total_bytes": 1, "crc32": "0"}):
            with self.assertRaisesRegex(ValueError, "differs from dump"):
                self.bridge.diag_read(dump=True)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.bridge.card_write("TEST.BIN", b"test", check_mode=cli.FS_CHECK_CRC32)

    def test_diag_crc_and_ui_acknowledgements(self):
        self.server.diag_text = b"diagnostic" * 140
        self.bridge.max_chunk_target = 512
        result = self.bridge.diag_read()
        self.assertEqual(result["crc32"], f"0x{zlib.crc32(self.server.diag_text):08x}")
        with mock.patch.object(self.bridge, "_request") as request:
            request.return_value = (struct.pack("<4I", 0, 1, 1, 0) + b"x", 0)
            with self.assertRaisesRegex(ValueError, "crc32"):
                self.bridge.diag_read()
            request.return_value = (struct.pack("<5I", 1, 2, 0, 1, 1), 0)
            with self.assertRaisesRegex(ValueError, "acknowledgement"):
                self.bridge.ui_tap(1, 2, "release")
            request.return_value = (struct.pack("<4I", 690, 1, 1, 0), 0)
            with self.assertRaisesRegex(ValueError, "acknowledgement"):
                self.bridge.ui_goto(0x7000)

    def test_chunked_card_read_and_write_backup_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "GATE.CFG"
            code, doc = _run_cli(self.server, ["card-get", "--name", "GATE.CFG", "--output", str(out_path)])
            self.assertEqual(code, 0)
            self.assertTrue(doc["command_is_read_only"])
            expected = self.server.files["GATE.CFG"]
            self.assertEqual(out_path.read_bytes(), expected)
            self.assertEqual(doc["result"]["bytes"], len(expected))
            self.assertEqual(doc["result"]["sha256"], hashlib.sha256(expected).hexdigest())
            # 66,000 bytes / 512 = 129 chunks
            self.assertEqual(self.server.read_calls, 129)

            # Overwrite guard on existing --output file.
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    _run_cli(self.server, ["card-get", "--name", "GATE.CFG", "--output", str(out_path)])

            # Chunked 20,000-byte write creates backup and verifies SHA-256.
            payload = bytes((i * 31 + 7) & 0xFF for i in range(20000))
            in_path = Path(tmp) / "NEW.BIN"
            in_path.write_bytes(payload)
            code, put_doc = _run_cli(self.server, ["card-put", "--name", "PORTS/NEW.BIN", "--input", str(in_path)])
            self.assertEqual(code, 0)
            self.assertFalse(put_doc["command_is_read_only"])
            self.assertEqual(self.server.files["PORTS/NEW.BIN"], payload)
            self.assertEqual(put_doc["result"]["sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual(self.server.write_chunk_calls, (20000 + 511) // 512)

            # Overwrite + delete backs up, backups lists it, rollback restores.
            code, del_doc = _run_cli(self.server, ["card-delete", "--name", "PORTS/NEW.BIN"])
            self.assertEqual(code, 0)
            self.assertEqual(del_doc["result"], {
                "name": "PORTS/NEW.BIN", "existed": True, "backed_up": True, "removed": True,
            })
            code, bak_doc = _run_cli(self.server, ["card-backups", "--name", "PORTS/NEW.BIN"])
            self.assertEqual(code, 0)
            self.assertEqual(bak_doc["result"]["total"], 1)
            code, rb_doc = _run_cli(self.server, ["card-rollback", "--name", "PORTS/NEW.BIN"])
            self.assertEqual(code, 0)
            self.assertTrue(rb_doc["result"]["exists"])
            self.assertEqual(self.server.files["PORTS/NEW.BIN"], payload)

        # Corrupted commit readback triggers automatic rollback.
        self.server.corrupt_commit_sha = True
        with self.assertRaisesRegex(ValueError, "readback verification failed"):
            self.bridge.card_write("PORTS/NEW.BIN", b"bad-readback")
        self.assertIn("PORTS/NEW.BIN", self.server.rollbacks)

        # Corrupted read chunk CRC32 raises immediately.
        self.server.read_calls = 0
        self.server.corrupt_read_crc_at = 2
        with self.assertRaisesRegex(ValueError, "crc32 mismatch"):
            self.bridge.card_read("GATE.CFG")

    def test_diag_read_plugin_results_and_status_names(self):
        code, diag_doc = _run_cli(self.server, ["diag-read"])
        self.assertEqual(code, 0)
        self.assertFalse(diag_doc["command_is_read_only"])
        self.assertIsNone(diag_doc["result"]["dumped"])
        self.assertEqual(diag_doc["result"]["bytes"], len(self.server.diag_text))
        self.assertFalse(self.server.diag_dumped)

        code, dump_doc = _run_cli(self.server, ["diag-read", "--dump"])
        self.assertEqual(code, 0)
        self.assertTrue(self.server.diag_dumped)
        self.assertTrue(dump_doc["result"]["dumped"]["dumped"])

        code, pl_doc = _run_cli(self.server, ["plugin-results", "--page-size", "4"])
        self.assertEqual(code, 0)
        self.assertTrue(pl_doc["command_is_read_only"])
        self.assertEqual(pl_doc["result"]["total"], 10)
        self.assertEqual(len(pl_doc["result"]["plugins"]), 10)
        self.assertEqual(pl_doc["result"]["plugins"][0]["stage_name"], "entered")

        for code_val, name in ((9, "no_space"), (10, "low_power"), (11, "rollback_failed"),
                               (12, "not_found"), (13, "timeout")):
            self.assertEqual(cli.STATUS_NAMES[code_val], name)
            self.assertIn(name, str(cli.DebugBridgeError(code_val, cli.FS_WRITE_COMMIT)))

    def test_request_id_handling_and_mismatch(self):
        # Random starting request id avoids replaying previous host process frames.
        ids = {cli.DebugBridgeClient(Client(self.server)).next_request for _ in range(8)}
        self.assertGreater(len(ids), 1)

        # Shipped debug_bridge.wlm echoes FXP2 job id; accepted safely.
        self.server.echo_fxp_id = True
        status = self.bridge.status()
        self.assertEqual(status["protocol"], 2)
        self.assertTrue(status["write_enabled"])

        # True FDBG request id mismatch is rejected.
        self.server.echo_fxp_id = False
        self.server.force_bad_fdbg_id = 0xDEADBEEF
        with self.assertRaisesRegex(ValueError, "reply identity differs"):
            self.bridge.status()

        # FXP2 layer job id mismatch is rejected before FDBG parsing.
        self.server.force_bad_fdbg_id = None
        self.server.force_bad_fxp_id = 0x12345678
        with self.assertRaisesRegex(ValueError, "FXP2 response identity/length differs"):
            self.bridge.status()

    def test_stop_on_error_never_changes_card_after_ambiguous_commit(self):
        self.server.corrupt_commit_sha = True
        self.server.files['BOOT.BIN'] = b'previous'
        with self.assertRaisesRegex(ValueError, "commit readback"):
            self.bridge.card_write('BOOT.BIN', b'candidate', stop_on_error=True)
        self.assertFalse(self.server.rollbacks)
        self.assertFalse(self.server.aborted_sessions)
        self.assertEqual(self.server.files['BOOT.BIN'], b'candidate')

    def test_stop_on_error_never_submits_abort_after_disconnect(self):
        self.server.drop_commit = True
        with self.assertRaisesRegex(RuntimeError, "USB disconnected"):
            self.bridge.card_write('BOOTPKG.BIN', b'candidate', stop_on_error=True)
        self.assertIsNotNone(self.client.pending)
        self.assertFalse(self.server.aborted_sessions)
        self.assertFalse(self.server.rollbacks)

    def test_stop_on_error_propagates_busy_without_new_mutation(self):
        self.server.fail_write_chunk_status = 2
        with self.assertRaises(cli.DebugBridgeError) as e:
            self.bridge.card_write('BOOT.BIN', b'candidate' * 128, stop_on_error=True)
        self.assertEqual(e.exception.status, 2)
        self.assertFalse(self.server.aborted_sessions)
        self.assertFalse(self.server.rollbacks)

    def test_stop_on_error_still_verifies_large_file(self):
        data = bytes(range(256)) * 4097
        result = self.bridge.card_write('BOOT.BIN', data, stop_on_error=True)
        self.assertEqual(result['size'], len(data))
        self.assertEqual(result['sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.server.files['BOOT.BIN'], data)

    def test_empty_abort_success_does_not_claim_cleanup(self):
        with mock.patch.object(self.bridge, '_request', return_value=(b'', 0)) as request:
            reply = self.bridge.card_abort(39)
        request.assert_called_once_with(cli.FS_WRITE_ABORT, arg0=39)
        self.assertEqual(reply, {'session_id': 39, 'active': None, 'cleaned': None})

    def test_disconnect_mid_transfer_aborts_write_and_leaves_no_partial_file(self):
        payload = bytes(range(256)) * 8
        # Protocol-level failure mid-write clears FXP2 pending and sends FS_WRITE_ABORT.
        self.server.fail_write_chunk_status = 9  # no_space
        with self.assertRaises(cli.DebugBridgeError) as ctx:
            self.bridge.card_write("PORTS/ABORTED.BIN", payload)
        self.assertEqual(ctx.exception.status, 9)
        self.assertEqual(len(self.server.aborted_sessions), 1)
        self.assertNotIn("PORTS/ABORTED.BIN", self.server.files)
        self.server.fail_write_chunk_status = None

        # Transport disconnect mid-write retains uncertain FXP2 job without committing.
        self.server.write_chunk_calls = 0
        self.server.drop_write_chunk = 2
        with self.assertRaisesRegex(RuntimeError, "USB disconnected"):
            self.bridge.card_write("PORTS/PARTIAL.BIN", payload)
        self.assertIsNotNone(self.client.pending)
        self.assertNotIn("PORTS/PARTIAL.BIN", self.server.files)

        # Fresh client after reconnect; disconnect mid-commit also never commits.
        self.client = Client(self.server)
        self.bridge = cli.DebugBridgeClient(self.client)
        self.bridge.hello()
        self.server.drop_write_chunk = None
        self.server.drop_commit = True
        with self.assertRaisesRegex(RuntimeError, "USB disconnected"):
            self.bridge.card_write("PORTS/PARTIAL2.BIN", payload)
        self.assertIsNotNone(self.client.pending)
        self.assertNotIn("PORTS/PARTIAL2.BIN", self.server.files)

        self.server.drop_commit = False
        self.server.read_calls = 0
        self.server.drop_read_after = 3
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "BROKEN.CFG"
            code, err_doc = _run_cli(self.server, ["card-get", "--name", "GATE.CFG", "--output", str(out_path)])
            self.assertEqual(code, 2)
            self.assertFalse(err_doc["ok"])
            self.assertEqual(err_doc["error"]["type"], "RuntimeError")
            self.assertFalse(out_path.exists())

    def test_out_of_bounds_writes_and_forbidden_commands_rejected(self):
        bad_paths = (
            "../GATE.CFG",
            "A:\\GATE.CFG",
            "BACKUP/GATE.CFG",
            "AUDIT.LOG",
            "PORTS/../GATE.CFG",
            "CON.WLM",
            "x" * 45 + ".WLM",
            "bad name.CFG",
            "a.TXT:stream",
        )
        before = len(self.server.requests)
        for name in bad_paths:
            with self.assertRaises(ValueError, msg=name):
                self.bridge.card_write(name, b"x")
        # Full A:\FENESTRA\ subtree is writable (matches M6GA-Fenestra card_fs policy).
        for ok_name in ("LUTS/FUJI.CUBE", "sub/a.CFG", "CUSTOM.DAT"):
            self.assertEqual(cli.validate_card_name(ok_name), ok_name.encode("ascii"))
        self.assertEqual(len(self.server.requests), before)

        for cmd in ("flash-write", "nor-erase", "nand-write", "write-memory"):
            code, doc = _run_cli(self.server, [cmd])
            self.assertEqual(code, 2)
            self.assertFalse(doc["accepted"])
            self.assertFalse(doc["flash_write"])
            self.assertEqual(len(self.server.requests), before)

    def test_bulk_negotiation_boundary_sizes_and_mixed_versions(self):
        # 1. New host + new camera negotiates 32 KiB chunks.
        self.server.bulk_chunk = 32768
        self.server.negotiated_chunk = cli.FS_CHUNK
        self.server.read_calls = 0
        self.server.write_chunk_calls = 0
        self.bridge.hello()
        data, total = self.bridge.card_read("GATE.CFG")
        self.assertEqual(total, 66000)
        self.assertEqual(data, self.server.files["GATE.CFG"])
        self.assertEqual(self.bridge.fs_chunk, 32768)
        self.assertTrue(self.bridge.unbounded_read)
        # 66,000 bytes / 32,768 = 3 round trips (vs 129 at 512 B)
        self.assertEqual(self.server.read_calls, 3)

        # 20,000-byte write uses a single FS_WRITE_CHUNK round trip.
        payload20 = bytes((i * 29 + 5) & 0xFF for i in range(20000))
        self.bridge.card_write("PORTS/BULK20.BIN", payload20)
        self.assertEqual(self.server.files["PORTS/BULK20.BIN"], payload20)
        self.assertEqual(self.server.write_chunk_calls, 1)

        # 2. Boundary file sizes: 0, 1, 511, 512, 513, 32767, 32768, 32769, 66000.
        for size in (0, 1, 511, 512, 513, 32767, 32768, 32769, 66000):
            blob = bytes((i * 7 + size) & 0xFF for i in range(size))
            fname = f"PORTS/B{size}.BIN"
            self.bridge.card_write(fname, blob)
            got, got_total = self.bridge.card_read(fname)
            self.assertEqual(got_total, size, msg=size)
            self.assertEqual(got, blob, msg=size)

        # 3. New host + legacy camera (FS_CAPS -> UNSUPPORTED) falls back to 512 B.
        legacy_server = MockFdbgV2Server()
        legacy_server.bulk_chunk = None
        legacy_client = Client(legacy_server)
        legacy_bridge = cli.DebugBridgeClient(legacy_client)
        legacy_bridge.hello()
        got, total = legacy_bridge.card_read("GATE.CFG")
        self.assertEqual(total, 66000)
        self.assertEqual(got, legacy_server.files["GATE.CFG"])
        self.assertEqual(legacy_bridge.fs_chunk, 512)
        self.assertEqual(legacy_server.read_calls, 129)

        # 4. Legacy host (never sends FS_CAPS) + new camera stays on 512 B cleanly.
        new_server = MockFdbgV2Server()
        new_server.bulk_chunk = 32768
        new_server.negotiated_chunk = cli.FS_CHUNK
        old_host_bridge = cli.DebugBridgeClient(Client(new_server), max_chunk=512)
        old_host_bridge.hello()
        got, _ = old_host_bridge.card_read("GATE.CFG")
        self.assertEqual(got, new_server.files["GATE.CFG"])
        self.assertEqual(new_server.read_calls, 129)
        old_host_bridge.card_write("PORTS/OLDHOST.BIN", b"A" * 1500)
        self.assertEqual(new_server.write_chunk_calls, 3)

        # 5. Mid-transfer disconnect during bulk write aborts cleanly and keeps original intact.
        orig = bytes(range(256)) * 200  # 51,200 bytes (> 1 bulk chunk)
        self.bridge.card_write("PORTS/KEEP.BIN", orig)
        self.server.write_chunk_calls = 0
        self.server.drop_write_chunk = 2
        with self.assertRaisesRegex(RuntimeError, "USB disconnected"):
            self.bridge.card_write("PORTS/KEEP.BIN", b"Z" * 51200)
        self.assertEqual(self.server.files["PORTS/KEEP.BIN"], orig)
        self.server.drop_write_chunk = None

        # 6. Unbounded read streams > 16 MiB without hitting a client cap.
        big_size = 17 * 1024 * 1024
        self.server.files["BIG.BIN"] = b"\x5A" * big_size
        self.client = Client(self.server)
        self.bridge = cli.DebugBridgeClient(self.client)
        self.bridge.hello()
        total_seen = 0
        got_len, reported = self.bridge.card_read_stream(
            "BIG.BIN", lambda chunk: None)
        self.assertEqual(got_len, big_size)
        self.assertEqual(reported, big_size)
        del total_seen

    def test_winusb_and_wpd_transport_selection(self):
        nikon_path = r"\\?\usb#vid_04b0&pid_0454#serial#{6ac27878-a6fa-4155-ba85-f98f491d4f33}"
        other_path = r"\\?\usb#vid_1234&pid_5678#other#{6ac27878-a6fa-4155-ba85-f98f491d4f33}"
        fake_wpd_mod = types.ModuleType("ptp_wpd")
        fake_winusb_mod = types.ModuleType("ptp_winusb")
        created = []

        class FakeWpd:
            def __init__(self, **kwargs):
                created.append(("wpd", kwargs))

        class FakeWinUsb:
            def __init__(self, **kwargs):
                created.append(("winusb", kwargs))

        fake_wpd_mod.WpdPtp = FakeWpd
        fake_winusb_mod.WinUsbPtp = FakeWinUsb
        fake_wpd_mod.diagnose_wpd = lambda **_kw: {"ready": False, "hints": ["no wpd"]}
        fake_winusb_mod.diagnose_winusb = lambda **_kw: {"ready": True, "backend": "winusb"}

        with mock.patch.dict(sys.modules, {"ptp_wpd": fake_wpd_mod, "ptp_winusb": fake_winusb_mod}):
            with mock.patch.object(sys, "platform", "win32"):
                # Nikon WPD present -> selects WpdPtp
                created.clear()
                with mock.patch.object(ptp_transport, "_wpd_interface_paths", return_value=[other_path, nikon_path]):
                    t = ptp_transport.open_native_transport()
                self.assertIsInstance(t, FakeWpd)
                self.assertEqual([c[0] for c in created], ["wpd"])

                # Only non-Nikon WPD -> falls back to WinUsbPtp
                created.clear()
                with mock.patch.object(ptp_transport, "_wpd_interface_paths", return_value=[other_path]):
                    t = ptp_transport.open_native_transport()
                self.assertIsInstance(t, FakeWinUsb)
                self.assertEqual([c[0] for c in created], ["winusb"])

            # diagnose picks winusb when wpd is not ready
            out = io.StringIO()
            with mock.patch.object(sys, "platform", "win32"), contextlib.redirect_stdout(out):
                code = cli.main(["diagnose", "--json"])
            self.assertEqual(code, 0)
            diag = json.loads(out.getvalue())
            self.assertEqual(diag["result"]["selected_backend"], "winusb")
            self.assertTrue(diag["ok"])

        # WinUsbPtp.standard() routes GetStorageIDs through whitelist exchange.
        ws = ptp_winusb.WinUsbPtp.__new__(ptp_winusb.WinUsbPtp)
        ws.opened = True
        ws.tainted = False
        ws.tid = 0
        seen = []

        def fake_exchange(opcode, params, data, maximum, tid, whitelist):
            seen.append((opcode, params, data, maximum, tid, opcode in whitelist))
            return struct.pack("<II", 1, 0x10001)

        ws._exchange = fake_exchange
        raw = ws.standard(0x1004, (), None, 4096)
        self.assertEqual(raw, struct.pack("<II", 1, 0x10001))
        self.assertEqual(seen, [(0x1004, (), None, 4096, 1, True)])
        self.assertIsInstance(ptp_client.HELLO, int)


if __name__ == "__main__":
    unittest.main()
