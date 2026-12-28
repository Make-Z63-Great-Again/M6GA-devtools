"""Offline regressions for FDBG v2 SCREENSHOT(38) and --usb-screen."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))

import fenestra_devtools as devtools  # noqa: E402
import menu_screen  # noqa: E402
from ptp_client import Client  # noqa: E402
import z63_debug_cli as cli  # noqa: E402

W, H = 1024, 682
TOTAL = W * H * 3
try:
    from PIL import Image  # noqa: F401
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def make_body(tag, width=W, height=H):
    """Build Y0 Y1 U V + A8 bytes with brightness and a yellow highlight band."""
    pairs = width // 2
    y0 = 30 + tag % 180
    band_y = 40 + (tag % 8) * 40
    normal = bytes((y0, (y0 + 7) % 250, 128, 128)) * pairs
    yellow = bytes((190, 190, 60, 200)) * pairs
    color = bytearray()
    for y in range(height):
        color.extend(yellow if band_y <= y < band_y + 40 else normal)
    return bytes(color) + bytes((255,)) * (width * height)


class FakeFdbgCamera:
    """In-memory FXP2 + FDBG v2 endpoint with no card I/O operations."""

    def __init__(self):
        self.submitted = None
        self.requests = []
        self.cards_touched = 0
        self.bulk_chunk = 32768
        self.fs_caps_flags = cli.FS_CAPS_FLAG_READ_BULK
        self.fs_caps_ptp_limit = 65536
        self.developer_mode = True
        self.bridge_enabled = True
        self.legacy_ui_state = False
        self.page = 690
        self.row = 0
        self.token = 77  # deliberately constant across frames
        self.frames = []  # optional pre-seeded bodies consumed per screenshot start
        self.start_override = None  # raw bytes for the 24 B frame header reply
        self.fail_status = {}  # op -> status code
        self.chunk_mutator = None  # fn(index, header_fields, data) -> reply data
        self.block_on_chunk = False
        self._body = None
        self._start_count = 0
        self._chunk_index = 0

    def hello(self):
        return (
            struct.pack("<4sIQ4I", b"FXP2", 2, 0x123456789, 1024, 515, 201, 1)
            + struct.pack("<I", 0) + struct.pack("<I", 4)
            + b"Z6III".ljust(24, b"\0")
        )

    def read(self, opcode, params, maximum):
        if opcode == 0x95E0:
            return self.hello()
        if opcode != 0x95E2 or self.submitted is None:
            raise AssertionError("unexpected PTP read")
        request = self.submitted
        magic, version, backend_op, _session, _fxp_id, length, status, crc = \
            struct.unpack_from("<4sHHQIIII", request)
        if (magic, version, backend_op, status) != (b"FXP2", 2, cli.BRIDGE_OPERATION, 0):
            raise AssertionError("unexpected FXP2 submit")
        if zlib.crc32(request[:28] + bytes(4) + request[32:]) != crc:
            raise AssertionError("bad FXP2 request CRC")
        reply = self._fdbg(request[32:32 + length])
        raw = bytes(request[:20]) + struct.pack("<II", len(reply), 0x80000000) + bytes(4) + reply
        crc = zlib.crc32(raw[:28] + bytes(4) + raw[32:]) & 0xFFFFFFFF
        raw = raw[:28] + struct.pack("<I", crc) + raw[32:]
        if len(raw) > maximum:
            raise AssertionError(f"FXP2 reply {len(raw)} exceeds negotiated frame limit {maximum}")
        return raw

    def write(self, opcode, params, payload):
        if opcode != 0x95E1 or params:
            raise AssertionError("unexpected PTP write")
        self.submitted = bytes(payload)

    def _reply(self, op, req_id, status=0, data=b""):
        return struct.pack(
            "<4sHHIIIIII", b"FDBR", 2, op, req_id, status, len(data), 1, 0, 0) + data

    def _ui_state(self):
        if self.legacy_ui_state:
            return struct.pack("<8I", self.page, self.row, 51, 1, 3, 15, 1, 0)
        return struct.pack("<8IQ", self.page, self.row, 51, 1, 3, 15, 1, 0, 0x12345678)

    def _fdbg(self, raw):
        magic, version, op, req_id, arg0, address, arg1, reserved = \
            struct.unpack_from("<4sHHIIQII", raw)
        if (magic, version, reserved) != (b"FDBG", 2, 0) or not req_id:
            return self._reply(op, req_id, 4)
        payload = raw[32:]
        self.requests.append((op, arg0, address, arg1, payload))
        if op in self.fail_status:
            return self._reply(op, req_id, self.fail_status[op])
        if op == cli.STATUS:
            enabled = 1 if self.bridge_enabled else 0
            return self._reply(op, req_id, 0, struct.pack(
                "<14I", 2, 0, 1, enabled, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1))
        if op == cli.GATE_GET:
            if arg0 == 0xFFFFFFFF:
                return self._reply(op, req_id, 0, struct.pack("<6I", arg0, 1, 1, 1, 1, 0))
            armed = 1 if (arg0 == 24 and self.developer_mode) else 0
            return self._reply(op, req_id, 0, struct.pack("<6I", arg0, 1, armed, 1, 1, 0))
        if op == cli.UI_STATE:
            return self._reply(op, req_id, 0, self._ui_state())
        if op == cli.UI_GOTO:
            self.page = arg0
            return self._reply(op, req_id, 0, struct.pack("<3I", arg0, 1, 1))
        if op == cli.REMOTE_KEY:
            if arg0 == 1:
                self.row = max(0, self.row - 1)
            elif arg0 == 2:
                self.row = min(50, self.row + 1)
            else:
                return self._reply(op, req_id, 1)
            return self._reply(op, req_id, 0, struct.pack("<2I", arg0, 1 << (arg0 - 1)))
        if op == cli.FS_CAPS:
            if self.bulk_chunk is None:
                return self._reply(op, req_id, 3)
            granted = max(cli.FS_CHUNK, min(arg0 or cli.FS_CHUNK, self.bulk_chunk))
            return self._reply(op, req_id, 0, struct.pack(
                "<4I", granted, self.fs_caps_ptp_limit, self.fs_caps_flags, 0))
        if op == cli.SCREENSHOT:
            if payload:
                return self._reply(op, req_id, 1)
            if arg0 == 0 and arg1 == 0:
                if address != 0:
                    return self._reply(op, req_id, 1)
                if self.start_override is not None:
                    return self._reply(op, req_id, 0, self.start_override)
                body = self.frames.pop(0) if self.frames else make_body(self.page * 7 + self.row)
                self._body = body
                self._start_count += 1
                self._chunk_index = 0
                return self._reply(op, req_id, 0, struct.pack(
                    "<6I", self.token, W, H, TOTAL, self.page, self.row))
            if address != self.token or self._body is None:
                return self._reply(op, req_id, 7)
            if self.block_on_chunk:
                raise TimeoutError("simulated stalled USB fetch")
            offset = arg0
            chunk = self._body[offset:offset + arg1]
            r_len = len(chunk)
            data = struct.pack("<4I", offset, r_len, TOTAL, zlib.crc32(chunk) & 0xFFFFFFFF) + chunk
            if self.chunk_mutator is not None:
                data = self.chunk_mutator(self._chunk_index, (offset, r_len, TOTAL), data)
            self._chunk_index += 1
            return self._reply(op, req_id, 0, data)
        if op in (cli.FS_STAT, cli.FS_READ_CHUNK, cli.FS_LIST, cli.FS_WRITE_BEGIN, cli.FS_AUDIT):
            self.cards_touched += 1
        return self._reply(op, req_id, 3)

    def ops(self):
        return [r[0] for r in self.requests]


class WireBridge:
    def __init__(self, camera):
        self.camera = camera
        self.transport = camera
        self.sessions_opened = 0

    @contextlib.contextmanager
    def open(self, args, require_bridge=True):
        self.sessions_opened += 1
        client = Client(self.transport)
        client.hello()
        bridge = cli.DebugBridgeClient(client)
        yield self.transport, client, bridge, {"protocol": 2, "payload_limit": client.payload_limit}


class ScreenshotProtocolTests(unittest.TestCase):
    def setUp(self):
        self.camera = FakeFdbgCamera()
        self.client = Client(self.camera)
        self.client.hello()
        self.bridge = cli.DebugBridgeClient(self.client)

    def test_32k_chunks_negotiate_payload_limit_and_exact_layout(self):
        self.assertEqual(self.client.payload_limit, 1024)
        shot = self.bridge.screenshot()
        self.assertEqual(self.client.payload_limit, 65536)
        self.assertEqual((shot["token"], shot["width"], shot["height"]), (77, W, H))
        self.assertEqual(shot["data"], self.camera._body)
        self.assertEqual(len(shot["data"]), TOTAL)
        caps = [r for r in self.camera.requests if r[0] == cli.FS_CAPS]
        self.assertEqual(len(caps), 1)
        self.assertEqual((caps[0][1], caps[0][3], caps[0][4]), (32768, 0, b""))
        reads = [r for r in self.camera.requests if r[0] == cli.SCREENSHOT]
        self.assertEqual((reads[0][1], reads[0][2], reads[0][3]), (0, 0, 0))
        self.assertTrue(all(r[4] == b"" for r in self.camera.requests))
        expected_offsets = list(range(0, TOTAL, 32768))
        self.assertEqual([(r[1], r[2], r[3]) for r in reads[1:]],
                         [(off, 77, min(32768, TOTAL - off)) for off in expected_offsets])
        self.assertEqual(self.camera.cards_touched, 0)

    def test_fs_caps_reruns_once_per_frame_not_per_chunk(self):
        self.bridge.screenshot()
        self.bridge.screenshot()
        ops = self.camera.ops()
        self.assertEqual(ops.count(cli.FS_CAPS), 2)
        first_caps = ops.index(cli.FS_CAPS)
        second_caps = ops.index(cli.FS_CAPS, first_caps + 1)
        self.assertEqual(ops[first_caps + 1], cli.SCREENSHOT)
        self.assertNotIn(cli.FS_CAPS, ops[first_caps + 1:second_caps])
        self.assertEqual(ops[second_caps + 1], cli.SCREENSHOT)
        self.assertNotIn(cli.FS_CAPS, ops[second_caps + 1:])

    def test_rejects_unsupported_caps_v1_and_geometry_errors(self):
        for bulk_chunk, flags, limit in (
                (None, cli.FS_CAPS_FLAG_READ_BULK, 65536),
                (512, cli.FS_CAPS_FLAG_READ_BULK, 65536),
                (16384, cli.FS_CAPS_FLAG_READ_BULK, 65536),
                (32768, 0, 65536),
                (32768, cli.FS_CAPS_FLAG_READ_BULK, 1024),
                (32768, cli.FS_CAPS_FLAG_READ_BULK, 32704)):
            cam = FakeFdbgCamera()
            cam.bulk_chunk, cam.fs_caps_flags, cam.fs_caps_ptp_limit = bulk_chunk, flags, limit
            client = Client(cam)
            client.hello()
            bridge = cli.DebugBridgeClient(client)
            with self.assertRaises(cli.DebugBridgeError) as caught:
                bridge.screenshot()
            self.assertEqual((caught.exception.status, caught.exception.operation), (3, 38))
            self.assertNotIn(cli.SCREENSHOT, cam.ops())
            self.assertNotIn(cli.FS_READ_CHUNK, cam.ops())

        v1 = cli.DebugBridgeClient(Client(None), protocol=1)
        v1._request = mock.Mock()
        with self.assertRaises(cli.DebugBridgeError):
            v1.screenshot()
        v1._request.assert_not_called()

        self.bridge.protocol_version = 1
        with self.assertRaises(cli.DebugBridgeError):
            self.bridge.screenshot()
        self.assertEqual(self.camera.ops(), [])

        bad_headers = (
            struct.pack("<6I", 0, W, H, TOTAL, 690, 0),
            struct.pack("<6I", 77, 1000, H, 1000 * H * 3, 690, 0),
            struct.pack("<6I", 77, W, 600, W * 600 * 3, 690, 0),
            struct.pack("<6I", 77, W, H, TOTAL - 1, 690, 0),
            struct.pack("<5I", 77, W, H, TOTAL, 690),
            struct.pack("<7I", 77, W, H, TOTAL, 690, 0, 0),
        )
        for header in bad_headers:
            cam = FakeFdbgCamera()
            cam.start_override = header
            client = Client(cam)
            client.hello()
            bridge = cli.DebugBridgeClient(client)
            with self.assertRaises(ValueError):
                bridge.screenshot()

    def test_chunk_offset_length_total_crc_and_short_reply_rejected(self):
        def mutate_header(field, delta):
            def apply(index, _fields, data):
                if index != 2:
                    return data
                vals = list(struct.unpack_from("<4I", data))
                vals[field] += delta
                return struct.pack("<4I", *vals) + data[16:]
            return apply

        cases = [
            mutate_header(0, 4),
            mutate_header(1, -1),
            mutate_header(1, 1),
            mutate_header(2, 1),
            lambda i, _f, d: d if i != 2 else d[:16] + d[17:],
            lambda i, _f, d: d[:40] + bytes([d[40] ^ 0xFF]) + d[41:] if i == 2 else d,
            lambda i, _f, d: d[:15] if i == 2 else d,
        ]
        for mutator in cases:
            cam = FakeFdbgCamera()
            cam.chunk_mutator = mutator
            client = Client(cam)
            client.hello()
            bridge = cli.DebugBridgeClient(client)
            with self.assertRaises(ValueError, msg=str(mutator)):
                bridge.screenshot()
            shot_reads = [r for r in cam.requests if r[0] == cli.SCREENSHOT]
            self.assertEqual(len(shot_reads), 1 + 3)
            self.assertEqual(shot_reads[-1][1], 2 * 32768)

    def test_request_validation_and_timeout_bounds(self):
        with self.assertRaises(ValueError):
            self.bridge.screenshot(chunk_size=0)
        with self.assertRaises(ValueError):
            self.bridge.screenshot(chunk_size=32769)
        with self.assertRaises(ValueError):
            self.bridge.screenshot(timeout=0)
        with self.assertRaises(ValueError):
            self.bridge.screenshot(timeout=301)
        with self.assertRaises(ValueError):
            self.bridge._request(cli.SCREENSHOT, arg0=0, arg1=10, address=0)
        with self.assertRaises(ValueError):
            self.bridge._request(cli.SCREENSHOT, arg0=0, arg1=0, address=99)
        with self.assertRaises(ValueError):
            self.bridge._request(cli.SCREENSHOT, arg0=0, arg1=32769, address=77)

        self.camera.block_on_chunk = True
        with self.assertRaises(TimeoutError):
            self.bridge.screenshot(timeout=1.0)
        self.assertEqual(self.client.default_timeout, 3)


@unittest.skipUnless(HAS_PIL, "optional Pillow not installed")
class ScreenshotDecodeTests(unittest.TestCase):
    def test_full_range_bt601_and_alpha_on_black(self):
        width = W
        pair_a = bytes((235, 16, 128, 128))
        pair_b = bytes((235, 235, 128, 128))
        row = pair_a * (width // 4) + pair_b * (width // 4)
        color = row * H
        alpha_row = bytes((255,)) * (width // 2) + bytes((128, 0)) * (width // 4)
        body = color + alpha_row * H
        image = menu_screen.decode_screenshot(body, W, H)
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (W, H))
        self.assertEqual(image.getpixel((0, 0)), (235, 235, 235))
        self.assertEqual(image.getpixel((1, 0)), (16, 16, 16))
        self.assertEqual(image.getpixel((width // 2 + 1, 0)), (0, 0, 0))
        half = image.getpixel((width // 2, 0))[0]
        self.assertTrue(110 <= half <= 124, half)
        for bad_body, w, h in ((body[:-1], W, H), (body, 1023, H), (body, W, 0)):
            with self.assertRaises(ValueError):
                menu_screen.decode_screenshot(bad_body, w, h)


@unittest.skipUnless(HAS_PIL, "optional Pillow not installed")
class UsbScreenCliTests(unittest.TestCase):
    def setUp(self):
        self.titles = {690: "设定菜单", 0x7000: "扩展功能", 0x7011: "视频功能"}
        self.row_texts = {0: "照片功能", 1: "视频功能", 2: "对焦设置"}

    def run_cli(self, camera, argv, *, bridge_box=None):
        async def fake_ocr(_engine, image):
            yellow_y = None
            for y in range(H):
                r, g, b = image.getpixel((W // 2, y))
                if r > 185 and 145 < g <= r and b < 105:
                    yellow_y = y
                    break
            band_center = (yellow_y or 40) + 20
            title = self.titles.get(camera.page, "设定菜单")
            selected = self.row_texts.get(camera.row, f"行{camera.row}")
            return [(10, 140, title), (band_center, 140, selected)]

        box = bridge_box if bridge_box is not None else WireBridge(camera)
        with mock.patch.object(menu_screen, "_create_ocr_engine", return_value=object()), \
                mock.patch.object(menu_screen, "_ocr", side_effect=fake_ocr), \
                mock.patch.object(devtools, "open_session", box.open), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = devtools.main(argv)
            return code, json.loads(out.getvalue())

    def test_screen_uses_one_session_one_capture_and_saves_verified_png(self):
        camera = FakeFdbgCamera()
        box = WireBridge(camera)
        with tempfile.TemporaryDirectory() as tmp:
            shots = Path(tmp) / "shots"
            code, doc = self.run_cli(camera, [
                "menu-debug", "screen", "--usb-screen", "--shots", str(shots),
                "--check", "1:title=设定菜单", "--check", "1:selected=照片功能", "--execute"],
                bridge_box=box)
            self.assertEqual(code, 0, doc)
            self.assertTrue(doc["command_is_read_only"])
            self.assertEqual(doc["screen_source"], "usb-screen")
            self.assertEqual(box.sessions_opened, 1)
            self.assertEqual(camera.ops().count(cli.SCREENSHOT), 1 + 64)
            self.assertEqual(camera.ops().count(cli.FS_CAPS), 1)
            self.assertFalse(set(camera.ops()) & {cli.UI_GOTO, cli.REMOTE_KEY, cli.UI_TAP})
            self.assertEqual(camera.cards_touched, 0)
            screen = doc["steps"][0]["screen"]
            self.assertEqual(screen["size"], [W, H])
            self.assertEqual((screen["title"], screen["selected"]), ("设定菜单", "照片功能"))
            png = (shots / screen["png"]).read_bytes()
            self.assertEqual(hashlib.sha256(png).hexdigest(), screen["sha256"])
            self.assertTrue(screen["pixel_sha256"])

    def test_navigation_reuses_session_and_avoids_duplicate_captures(self):
        camera = FakeFdbgCamera()
        camera.page = 690
        box = WireBridge(camera)
        with tempfile.TemporaryDirectory() as tmp:
            shots = Path(tmp) / "shots"
            code, doc = self.run_cli(camera, [
                "menu-debug", "expect:setup:0", "goto:fenestra:0", "down:1", "up:0",
                "--usb-screen", "--shots", str(shots), "--execute"], bridge_box=box)
            self.assertEqual(code, 0, doc)
            self.assertEqual(box.sessions_opened, 1)
            self.assertTrue(all(s["ok"] for s in doc["steps"]))
            # Step 1 expect reuses preflight frame; 3 actions each capture once -> 4 starts total.
            starts = [r for r in camera.requests
                      if r[0] == cli.SCREENSHOT and r[1] == 0 and r[3] == 0]
            self.assertEqual(len(starts), 4)
            self.assertEqual(camera.ops().count(cli.FS_CAPS), 4)
            self.assertEqual(camera.ops().count(cli.UI_GOTO), 1)
            self.assertEqual(camera.ops().count(cli.REMOTE_KEY), 2)
            self.assertEqual(doc["steps"][0]["screen"]["png"], "step-01.png")
            self.assertTrue((shots / "step-04.png").is_file())

    def test_actions_compare_pixel_digest_not_token(self):
        camera = FakeFdbgCamera()
        camera.page = 0x7000
        camera.row = 0
        # Non-moving goto on the same page/row has no pixel-change requirement.
        camera.frames = [make_body(10), make_body(10)]
        with tempfile.TemporaryDirectory() as tmp:
            code, doc = self.run_cli(camera, [
                "menu-debug", "goto:fenestra:0",
                "--usb-screen", "--shots", str(Path(tmp) / "ok"), "--execute"])
            self.assertEqual(code, 0, doc)

        # Moving action whose captured pixels equal the baseline fails and stops next key.
        camera = FakeFdbgCamera()
        camera.page = 0x7000
        camera.row = 0
        same = make_body(10)
        # Preflight frame is `same`; the down key moves the cursor to row 1 in
        # UI_STATE, but the captured overlay pixels stay identical to `same`.
        camera.frames = [same, same]
        with tempfile.TemporaryDirectory() as tmp:
            code, doc = self.run_cli(camera, [
                "menu-debug", "expect:fenestra:0", "down:1", "up:0",
                "--usb-screen", "--shots", str(Path(tmp) / "stale"), "--execute"])
            self.assertEqual(code, 2, doc)
            self.assertTrue(doc["steps"][0]["ok"])
            self.assertFalse(doc["steps"][1]["ok"])
            self.assertIn("unchanged pixels", doc["steps"][1]["error"]["message"])
            self.assertEqual(camera.token, 77)
            self.assertEqual(camera.ops().count(cli.REMOTE_KEY), 1)

    def test_stops_before_menu_action_on_legacy_bridge_or_missing_gates(self):
        camera = FakeFdbgCamera()
        camera.fail_status[cli.SCREENSHOT] = 3
        with tempfile.TemporaryDirectory() as tmp:
            code, doc = self.run_cli(camera, [
                "menu-debug", "goto:video:1", "down:2", "--usb-screen",
                "--shots", str(Path(tmp) / "legacy"), "--execute"])
            self.assertEqual(code, 1, doc)
            self.assertEqual(doc["error"]["status"], 3)
            self.assertNotIn(cli.UI_GOTO, camera.ops())
            self.assertNotIn(cli.REMOTE_KEY, camera.ops())

        camera = FakeFdbgCamera()
        camera.bulk_chunk = None
        with tempfile.TemporaryDirectory() as tmp:
            code, doc = self.run_cli(camera, [
                "menu-open", "video", "--usb-screen",
                "--shots", str(Path(tmp) / "nocaps"), "--execute"])
            self.assertEqual(code, 1, doc)
            self.assertEqual(doc["error"]["status"], 3)
            self.assertNotIn(cli.SCREENSHOT, camera.ops())
            self.assertNotIn(cli.UI_GOTO, camera.ops())

        for mutator in ("gate", "ui32"):
            camera = FakeFdbgCamera()
            if mutator == "gate":
                camera.developer_mode = False
            else:
                camera.legacy_ui_state = True
            with tempfile.TemporaryDirectory() as tmp:
                code, _doc = self.run_cli(camera, [
                    "menu-debug", "goto:video:1", "--usb-screen",
                    "--shots", str(Path(tmp) / mutator), "--execute"])
                self.assertEqual(code, 1)
                self.assertNotIn(cli.SCREENSHOT, camera.ops())
                self.assertNotIn(cli.UI_GOTO, camera.ops())
                self.assertNotIn(cli.REMOTE_KEY, camera.ops())

    def test_captured_page_row_and_ocr_mismatch_stop_next_action(self):
        camera = FakeFdbgCamera()
        camera.page = 0x7000
        camera.row = 0

        orig_fdbg = camera._fdbg
        state = {"starts": 0}

        def wrapped(raw):
            _magic, _version, op, req_id, arg0, _addr, arg1, _res = \
                struct.unpack_from("<4sHHIIQII", raw)
            if op == cli.SCREENSHOT and arg0 == 0 and arg1 == 0:
                state["starts"] += 1
                if state["starts"] == 3:
                    # After the second down key moved camera.row to 2, screenshot claims row 9.
                    saved = camera.row
                    camera.row = 9
                    reply = orig_fdbg(raw)
                    camera.row = saved
                    return reply
            return orig_fdbg(raw)

        camera._fdbg = wrapped
        with tempfile.TemporaryDirectory() as tmp:
            code, doc = self.run_cli(camera, [
                "menu-debug", "expect:fenestra:0", "down:1", "down:2", "down:3", "--usb-screen",
                "--shots", str(Path(tmp) / "row"), "--execute"])
            self.assertEqual(code, 2, doc)
            self.assertTrue(doc["steps"][0]["ok"])
            self.assertTrue(doc["steps"][1]["ok"])
            self.assertFalse(doc["steps"][2]["ok"])
            self.assertIn("captured selected_row differs", doc["steps"][2]["error"]["message"])
            self.assertIn("screen", doc["steps"][2])
            self.assertEqual(len(doc["steps"]), 3)
            self.assertEqual(camera.ops().count(cli.REMOTE_KEY), 2)

        camera = FakeFdbgCamera()
        with tempfile.TemporaryDirectory() as tmp:
            code, doc = self.run_cli(camera, [
                "menu-debug", "expect:setup:0", "down:1", "--usb-screen",
                "--shots", str(Path(tmp) / "ocr"), "--check", "1:selected=不存在的菜单项", "--execute"])
            self.assertEqual(code, 2, doc)
            self.assertFalse(doc["steps"][0]["ok"])
            self.assertNotIn(cli.REMOTE_KEY, camera.ops())
            self.assertIn("screen", doc["steps"][0])
            starts = [r for r in camera.requests
                      if r[0] == cli.SCREENSHOT and r[1] == 0 and r[3] == 0]
            self.assertEqual(len(starts), 1)

    def test_menu_open_with_usb_screen_and_offline_argument_gates(self):
        camera = FakeFdbgCamera()
        camera.page = 690
        with tempfile.TemporaryDirectory() as tmp:
            code, doc = self.run_cli(camera, [
                "menu-open", "video", "--usb-screen",
                "--shots", str(Path(tmp) / "open"), "--check", "1:title=视频功能", "--execute"])
            self.assertEqual(code, 0, doc)
            self.assertEqual(camera.ops().count(cli.UI_GOTO), 1)
            self.assertNotIn(cli.REMOTE_KEY, camera.ops())
            self.assertEqual(doc["steps"][0]["screen"]["page_id"], 0x7011)

        with mock.patch.object(devtools, "open_session") as connect:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = devtools.main(["menu-debug", "goto:video", "--usb-screen", "--shots", "preview"])
                doc = json.loads(out.getvalue())
            self.assertEqual(code, 0)
            self.assertTrue(doc["dry_run"] and doc["ok"])
            self.assertEqual(doc["screen_source"], "usb-screen")

            for argv in (
                    ["menu-debug", "goto:video", "--usb-screen", "--execute"],
                    ["menu-debug", "screen", "--usb-screen", "--execute"],
                    ["menu-debug", "screen", "--usb-screen", "--shots", "x", "--execute",
                     "--check", "2:title=bad"],
                    ["menu-open", "--list", "--usb-screen"]):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(devtools.main(argv), 1, argv)
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stderr(io.StringIO()):
                    devtools.build_parser().parse_args([
                        "menu-debug", "screen", "--usb-screen", "--scanout", "live.bin"])
            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
