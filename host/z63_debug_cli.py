"""Controlled Nikon Z6III C2.01 debug bridge CLI over native USB/PTP.

Importing this module does not open a camera. The bridge can read diagnostics
and issue gated key, runtime-toggle, health-smoke, GATE.CFG and debug scratch
commands. Flash/NOR/NAND, internal NVM, firmware loading and arbitrary memory
writes are not exposed by the protocol or CLI.
"""
import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import time
import zlib

from ptp_client import Client, PtpError

BRIDGE_OPERATION = 10
PROTOCOL_VERSION = 2
PROTOCOL_VERSION_V1 = 1
HEADER = 32
MAX_DATA = 768
MAX_PAYLOAD = 64
MAX_CLI_READ = 16 * 1024 * 1024
CONFIG_SLOTS = 8
CONFIG_PRESENT = 1
CONFIG_WRITABLE = 2
PROBE_BYTES = 256
TEST_PAGE = 24
TEST_ALL = 0xFFFFFFFF

STATUS = 1
REGISTERS = 2
READ_MEMORY = 3
MODULES = 4
LOGS = 5
MENU = 6
TRIGGER = 7
WRITE_MEMORY = 9
REMOTE_KEY = 10
REMOTE_TOGGLE = 11
REMOTE_TEST = 12
CONFIG_GET = 13
CONFIG_SET = 14
PROBE_WRITE = 15
PROBE_READ = 16
GATE_GET = 17
GATE_SET = 18
DIAG_DUMP = 19
DIAG_READ = 20
FLAG_CLEAR = 21
FS_STAT = 22
FS_READ_CHUNK = 23
FS_WRITE_BEGIN = 24
FS_WRITE_CHUNK = 25
FS_WRITE_COMMIT = 26
FS_WRITE_ABORT = 27
UI_TAP = 28
UI_GOTO = 29
UI_STATE = 30
FS_LIST = 31
FS_DELETE = 32
FS_BACKUPS = 33
FS_ROLLBACK = 34
FS_AUDIT = 35
PLUGIN_RESULTS = 36
FS_CAPS = 37
SCREENSHOT = 38
V1_OPERATIONS = frozenset((STATUS, REGISTERS, READ_MEMORY, MODULES, LOGS, MENU, TRIGGER))

GATE_MASTER = 0xFFFFFFFF
GATE_FLAG_ENABLE = 1
GATE_FLAG_PERSIST = 2
FLAG_CLEAR_BACKUP = 1
FS_CHUNK = 512
FS_MAX_CHUNK_TARGET = 32768
FS_CAPS_FLAG_READ_BULK = 1
FS_CAPS_FLAG_WRITE_BULK = 2
FS_CAPS_FLAG_UNBOUNDED_READ = 4
FS_CAPS_FLAG_DIAG_AUDIT_BULK = 8
SCREENSHOT_MAX_CHUNK = 32768
SCREENSHOT_WIDTH = 1024
SCREENSHOT_HEIGHT = 682
SCREENSHOT_TOTAL_BYTES = SCREENSHOT_WIDTH * SCREENSHOT_HEIGHT * 3
SCREENSHOT_LAYOUT = "y0y1uv_a8"
FS_MAX_NAME = 48
FS_MAX_FILE_BYTES = 16 * 1024 * 1024
FS_MAX_TOTAL_BYTES = 64 * 1024 * 1024
FS_LIST_PAGE = 8
MAX_REQ_PAYLOAD = FS_CHUNK
FS_CHECK_CRC32 = 1
FS_CHECK_SHA256 = 2
UI_NORM_MAX = 10000
UI_ACTIONS = {"tap": 0, "press": 1, "release": 2}
# Observed with the USB computer indicator on C2.01. This is not an
# interactive menu or a navigation target. Do not infer its stock title.
OBSERVED_USB_PAGE = 1628
# Standalone C2.01 pages only. Plugin subpages can require a parent selection.
MENU_PAGES = {
    "setup": (690, "设定菜单"),
    "fenestra": (0x7000, "扩展功能"),
    "apps": (0x7001, "扩展应用"),
    "photo": (0x7010, "照片功能"),
    "video": (0x7011, "视频功能"),
    "assist": (0x7017, "通用功能"),
    "focus": (0x7012, "对焦与识别"),
    "other": (0x7019, "其他功能"),
    "system": (0x7013, "系统设置"),
    "about": (0x7016, "关于 Fenestra"),
}
UI_PAGE_ALIASES = {
    **{name: page for name, (page, _) in MENU_PAGES.items()},
    # Keep legacy aliases for low-level clients and older Ports.
    "h265": 0x7004,
    "nraw": 0x7005,
    "desqueeze": 0x7006,
    "debug": 0x7018,
}

CARD_MAX_SEGMENTS = 8
CARD_MAX_SEGMENT = 31
CARD_DIR_MAX = FS_MAX_NAME - 1  # FS_LIST directory payload limit in FDBG v2


def _card_segment_valid(segment, *, backup=False):
    if not 1 <= len(segment) <= CARD_MAX_SEGMENT:
        return False
    if segment[0] == "." or segment[-1] == "." or segment[-1] == " ":
        return False
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-+"
    if backup:
        allowed += "~"
    if any(ch not in allowed for ch in segment):
        return False
    base = segment.split(".", 1)[0].upper()
    return not (base in ("CON", "PRN", "AUX", "NUL") or
                (len(base) == 4 and base[:3] in ("COM", "LPT") and
                 base[3] in "123456789"))


def _card_path_valid(name, *, write):
    if not isinstance(name, str) or not name:
        raise ValueError("card path must be a non-empty string")
    try:
        raw = name.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("card path must be ASCII") from exc
    if len(raw) >= FS_MAX_NAME:
        raise ValueError(f"card path must be < {FS_MAX_NAME} bytes (FDBG v2 name field)")
    if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F or ch in '\\:*?"<>|' for ch in name):
        raise ValueError(f"forbidden character in card path: {name!r}")
    parts = name.split("/")
    if len(parts) > CARD_MAX_SEGMENTS or any(not part for part in parts):
        raise ValueError(f"invalid card path: {name!r}")
    if any(part in (".", "..") for part in parts):
        raise ValueError(f"invalid card path segment: {name!r}")
    backup = parts[0].upper() == "BACKUP"
    if write and backup:
        raise ValueError("BACKUP/ is reserved for the camera backup path")
    if write and name.upper() == "AUDIT.LOG":
        raise ValueError("AUDIT.LOG is moved only by the camera audit path")
    for part in parts:
        if not _card_segment_valid(part, backup=(not write and backup)):
            raise ValueError(f"invalid card path segment: {part!r}")
    return raw


def validate_card_name(name):
    """Validate a writable path under A:\\FENESTRA\\ (whole subtree)."""
    return _card_path_valid(name, write=True)


def validate_card_read_path(name):
    """Validate a readable path under A:\\FENESTRA\\ (including BACKUP/)."""
    return _card_path_valid(name, write=False)


def _card_dir_valid(dir_name):
    if not isinstance(dir_name, str):
        return False
    if not dir_name:
        return True
    try:
        validate_card_read_path(dir_name)
    except ValueError:
        return False
    return True


def parse_ui_page(text):
    key = str(text).strip().lower()
    if key in UI_PAGE_ALIASES:
        return UI_PAGE_ALIASES[key]
    for page, title in MENU_PAGES.values():
        if key == title.lower():
            return page
    return int(key, 0)

STATUS_NAMES = {
    0: "ok",
    1: "argument",
    2: "busy",
    3: "unsupported",
    4: "integrity",
    5: "denied",
    6: "bounds",
    7: "stale",
    8: "not_ready",
    9: "no_space",
    10: "low_power",
    11: "rollback_failed",
    12: "not_found",
    13: "timeout",
}
REGISTER_NAMES = (
    "CurrentEL", "DAIF", "TTBR0_EL1", "TTBR1_EL1", "TCR_EL1",
    "MAIR_EL1", "VBAR_EL1", "TPIDRRO_EL0", "CNTPCT_EL0", "CNTFRQ_EL0",
)
TRIGGER_ACTIONS = {"selftest": 1, "ui-refresh": 2, "ui_refresh": 2}
PHASE_NAMES = ("loading", "active", "finished", "stopped", "fault")
PLUGIN_STAGE_NAMES = ("undecided", "create_failed", "isolated", "entered")
PLUGIN_FAIL_NAMES = ("none", "scope_memory", "worker_memory", "task_create", "task_resume", "budget", "other")
FX_RESULT_NAMES = ("ok", "argument", "state", "capability", "budget", "busy", "stale", "timeout", "io",
                   "bounds", "integrity", "close", "empty", "interrupted")
KEY_CODES = {
    "up": 1, "down": 2, "left": 3, "right": 4,
    "ok": 5, "menu": 6, "back": 7,
}
KEY_MASKS = {
    "up": 0x20,
    "down": 0x10,
    "left": 0x40,
    "right": 0x80,
    "ok": 0x1,
    "menu": 0x8000,
    "back": 0x80,
}
WLM_IDS = (
    "ai_model_switch", "battery_guard", "cfgmenu", "compose", "debug_bridge",
    "false_color", "gyro_gcsv", "h265_quality", "nraw_tier", "paired_hdr",
    "photo_presets", "prores_ctrl", "r3d_ne", "raw_quality", "video_color_lut",
)


def _canonical_wlm_name(name):
    stem = str(name).strip().lower().removesuffix(".wlm")
    stem = {"dbgbrdg": "debug_bridge", "afoverly": "af_overlay"}.get(stem, stem)
    if stem in WLM_IDS:
        return stem
    matches = [candidate for candidate in WLM_IDS if len(stem) >= 10 and candidate.startswith(stem)]
    return matches[0] if len(matches) == 1 else stem


class DebugBridgeError(RuntimeError):
    def __init__(self, status, operation=None):
        name = STATUS_NAMES.get(status, f"unknown_{status}")
        self.status = status
        self.operation = operation
        suffix = f" for operation {operation}" if operation is not None else ""
        super().__init__(f"debug bridge response {name}{suffix}")


class DebugBridgeClient:
    def __init__(self, client, *, protocol=None, max_chunk=FS_MAX_CHUNK_TARGET):
        if not isinstance(client, Client):
            raise TypeError("Fenestra Client required")
        if protocol not in (None, PROTOCOL_VERSION_V1, PROTOCOL_VERSION):
            raise ValueError("debug bridge protocol must be 1, 2 or None")
        if max_chunk < FS_CHUNK:
            raise ValueError(f"max_chunk must be >= {FS_CHUNK}")
        self.client = client
        # The on-card worker replays by request id across host processes, so a
        # fixed start would collide with the previous command's cached frame.
        self.next_request = secrets.randbelow(0xFFFFFFFF)
        self.protocol_version = PROTOCOL_VERSION if protocol is None else protocol
        self.max_chunk_target = int(max_chunk)
        self.fs_chunk = FS_CHUNK
        self.fs_caps = None
        self.unbounded_read = False
        self._fs_caps_checked = False

    def hello(self):
        report = self.client.hello()
        if not self.client.capabilities & (1 << (BRIDGE_OPERATION - 1)):
            raise RuntimeError("endpoint does not advertise the C2.01 debug bridge")
        self.fs_chunk = FS_CHUNK
        self.fs_caps = None
        self.unbounded_read = False
        self._fs_caps_checked = False
        return report

    def negotiate_fs_chunk(self, target=None):
        """Opt in to larger FS chunks via FS_CAPS; legacy endpoints stay at 512."""
        want = self.max_chunk_target if target is None else int(target)
        if want <= FS_CHUNK or self.protocol_version == PROTOCOL_VERSION_V1:
            self.fs_chunk = FS_CHUNK
            self._fs_caps_checked = True
            return self.fs_chunk
        try:
            data, _ = self._request(FS_CAPS, arg0=want)
        except (DebugBridgeError, ValueError):
            self.fs_chunk = FS_CHUNK
            self.fs_caps = None
            self._fs_caps_checked = True
            return self.fs_chunk
        if len(data) != 16:
            self.fs_chunk = FS_CHUNK
            self._fs_caps_checked = True
            return self.fs_chunk
        max_chunk, ptp_limit, flags, reserved = struct.unpack("<4I", data)
        if reserved or max_chunk < FS_CHUNK:
            self.fs_chunk = FS_CHUNK
            self._fs_caps_checked = True
            return self.fs_chunk
        granted = min(want, max_chunk)
        if 1024 <= ptp_limit <= 262144 and ptp_limit % 64 == 0:
            if ptp_limit > self.client.payload_limit:
                self.client.payload_limit = ptp_limit
        self.fs_chunk = granted
        self.unbounded_read = bool(flags & FS_CAPS_FLAG_UNBOUNDED_READ)
        self.fs_caps = {
            "max_chunk": max_chunk,
            "granted_chunk": granted,
            "ptp_payload_limit": ptp_limit,
            "flags": flags,
            "unbounded_read": self.unbounded_read,
        }
        self._fs_caps_checked = True
        return self.fs_chunk

    def _ensure_fs_chunk(self, expected_bytes=None):
        if self._fs_caps_checked:
            return self.fs_chunk
        if expected_bytes is not None and expected_bytes <= FS_CHUNK:
            return FS_CHUNK
        if self.max_chunk_target <= FS_CHUNK:
            self._fs_caps_checked = True
            return FS_CHUNK
        return self.negotiate_fs_chunk()

    def _exchange(self, version, operation, request_id, arg0, address, arg1, data):
        if version == PROTOCOL_VERSION_V1:
            if operation == READ_MEMORY:
                arg0, arg1 = 0, arg0
            elif operation == LOGS:
                arg0, address = 0, arg0
        raw = struct.pack(
            "<4sHHIIQII", b"FDBG", version, operation, request_id,
            arg0, address, arg1, 0,
        ) + data
        try:
            reply = self.client.query(BRIDGE_OPERATION, raw)
        except TimeoutError as exc:
            reply = self._recover_timed_out_job(exc)
        except RuntimeError as exc:
            if ("job already pending" in str(exc) and
                    getattr(self.client, "pending", None) is not None):
                raise RuntimeError(
                    f"debug job {self.client.pending[0]} is still pending from an earlier timeout; "
                    "refusing to submit a new request; reconnect USB first, "
                    "request was not replayed") from exc
            raise
        if len(reply) < HEADER:
            raise ValueError("short debug bridge reply")
        magic, echoed_ver, echoed, echoed_id, status, length, flags, sequence, reserved = \
            struct.unpack_from("<4sHHIIIIII", reply)
        # Shipped debug_bridge.wlm echoes the enclosing FXP2 job id instead of the
        # FDBG one. parse_response() already matched that id to this job.
        if echoed_id != request_id and echoed_id == getattr(self.client, "last_id", None):
            echoed_id = request_id
        return reply, magic, echoed_ver, echoed, echoed_id, status, length, flags, sequence, reserved

    def _recover_timed_out_job(self, exc):
        """Resolve a timed-out FXP2 job without ever re-submitting the request.

        If the worker already finished (state=3), fetch its retained reply so the
        result is not lost. If it is still running, request cancellation and wait
        for a terminal state; states 4/5 have already cleared client.pending.
        """
        if (not getattr(self.client, "control_available", False) or
                getattr(self.client, "pending", None) is None):
            raise TimeoutError(
                "debug request timed out and endpoint lacks job control to recover "
                "the pending job; reconnect USB and do not blindly retry writes") from exc
        job_id = self.client.pending[0]
        try:
            status = self.client.job_control(0, request_id=job_id)
            state = status["state"]
            if state == 3:
                return self.client.fetch(timeout=5)
            if state in (4, 5):
                raise TimeoutError(
                    f"debug job {job_id} ended in state {state} after fetch timeout; "
                    "request was not replayed") from exc
            self.client.cancel()
            deadline = time.monotonic() + 3.0
            while True:
                status = self.client.job_control(0, request_id=job_id)
                state = status["state"]
                if state == 3:
                    return self.client.fetch(timeout=5)
                if state in (4, 5):
                    raise TimeoutError(
                        f"debug job {job_id} finished in state {state} after cancellation; "
                        "request was not replayed") from exc
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"debug job {job_id} still running after cancel; kept pending, "
                        "not replayed; reconnect before further commands") from exc
                time.sleep(0.05)
        except (RuntimeError, TimeoutError):
            raise
        except Exception as recover_exc:
            raise TimeoutError(
                f"failed to recover timed-out debug job {job_id} ({recover_exc}); "
                "request was not replayed; reconnect USB") from exc

    def _request(self, operation, *, arg0=0, address=0, arg1=0, data=b""):
        if not 0 <= address < 1 << 64 or not 0 <= arg0 < 1 << 32 or not 0 <= arg1 < 1 << 32:
            raise ValueError("debug bridge request fields must be uint64/uint32")
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("debug bridge payload must be bytes")
        data = bytes(data)
        fs_chunk = getattr(self, "fs_chunk", FS_CHUNK)
        max_req = max(MAX_REQ_PAYLOAD, fs_chunk)
        max_reply = max(MAX_DATA, fs_chunk + 64)
        if len(data) > max_req:
            raise ValueError(f"debug bridge payload exceeds {max_req} bytes")
        if operation == PROBE_WRITE:
            if not data or arg1 != len(data) or len(data) > MAX_PAYLOAD:
                raise ValueError("probe write requires a 1..64 byte payload matching arg1")
        elif operation in (FS_STAT, FS_READ_CHUNK):
            if not data or arg1 != len(data) or len(data) >= FS_MAX_NAME:
                raise ValueError("fs name payload length mismatch")
        elif operation == FS_WRITE_BEGIN:
            if len(data) != 104 or arg1 != 104:
                raise ValueError("fs write begin requires 104-byte descriptor")
        elif operation == FS_WRITE_CHUNK:
            if not data or arg1 != len(data) or len(data) > max_req:
                raise ValueError(f"fs write chunk requires 1..{max_req} byte payload matching arg1")
        elif operation == FS_LIST:
            if arg1 != len(data) or len(data) >= FS_MAX_NAME:
                raise ValueError("fs list directory payload length mismatch")
        elif operation == FS_BACKUPS:
            if arg1 != len(data) or len(data) >= FS_MAX_NAME:
                raise ValueError("fs backups filter payload length mismatch")
        elif operation in (FS_DELETE, FS_ROLLBACK):
            if not data or arg1 != len(data) or len(data) >= FS_MAX_NAME:
                raise ValueError("fs path payload length mismatch")
        elif operation == FS_AUDIT:
            if data or arg1 > max_req:
                raise ValueError("fs audit read requires a bounded empty-payload chunk")
        elif operation == FS_CAPS:
            if data or arg1:
                raise ValueError("fs caps takes no payload")
        elif operation == SCREENSHOT:
            if data or address > 0xFFFFFFFF:
                raise ValueError("screenshot takes an empty payload and a 32-bit token address")
            if arg0 == 0 and arg1 == 0:
                if address:
                    raise ValueError("screenshot start takes address=0")
            elif address == 0 or not 1 <= arg1 <= SCREENSHOT_MAX_CHUNK:
                raise ValueError(
                    f"screenshot read requires 1..{SCREENSHOT_MAX_CHUNK} bytes and a nonzero token")
        elif data:
            raise ValueError("unexpected payload for debug bridge operation")
        if self.protocol_version == PROTOCOL_VERSION_V1 and operation not in V1_OPERATIONS:
            raise DebugBridgeError(3, operation)
        self.next_request = (self.next_request % 0xFFFFFFFF) + 1
        request_id = self.next_request
        req_version = self.protocol_version
        reply, magic, echoed_ver, echoed, echoed_id, status, length, flags, sequence, reserved = \
            self._exchange(req_version, operation, request_id, arg0, address, arg1, data)
        if (req_version == PROTOCOL_VERSION and not data and operation in V1_OPERATIONS and
                (magic, echoed_ver, echoed, echoed_id, status, length, reserved) ==
                (b"FDBR", PROTOCOL_VERSION_V1, operation, request_id, 4, 0, 0) and
                flags & 1 and len(reply) == HEADER):
            self.protocol_version = PROTOCOL_VERSION_V1
            req_version = PROTOCOL_VERSION_V1
            self.next_request = (self.next_request % 0xFFFFFFFF) + 1
            request_id = self.next_request
            reply, magic, echoed_ver, echoed, echoed_id, status, length, flags, sequence, reserved = \
                self._exchange(req_version, operation, request_id, arg0, address, arg1, data)
        if (magic, echoed_ver, echoed, echoed_id) != (b"FDBR", req_version, operation, request_id):
            raise ValueError("debug bridge reply identity differs")
        if reserved or not flags & 1 or length > max_reply or len(reply) != HEADER + length:
            raise ValueError("debug bridge reply bounds/flag differs")
        # Legacy v2 rejects nonzero arg0 for these two read-only commands.
        if status == 1 and not length and req_version == PROTOCOL_VERSION and arg0:
            if operation == READ_MEMORY:
                return self._request(operation, address=address, arg1=arg0)
            if operation == LOGS:
                return self._request(operation, address=arg0, arg1=arg1)
        if status:
            raise DebugBridgeError(status, operation)
        return reply[HEADER:], sequence

    def status(self):
        data, _ = self._request(STATUS)
        if len(data) != 56:
            raise ValueError("debug bridge status length differs")
        values = struct.unpack("<14I", data)
        if self.protocol_version == PROTOCOL_VERSION_V1:
            if values[0] != PROTOCOL_VERSION_V1 or values[1] != 1 or values[2] != 0:
                raise ValueError("debug bridge endpoint is not read-only protocol v1")
            return {
                "protocol": values[0],
                "read_only": True,
                "write_enabled": False,
                "scope": "read_only_v1",
                "flash_write_enabled": False,
                "nvm_write_enabled": False,
                "firmware_write_enabled": False,
                "nor_write_enabled": False,
                "nor_erase_enabled": False,
                "nand_write_enabled": False,
                "nand_erase_enabled": False,
                "arbitrary_memory_write_enabled": False,
                "capabilities": [
                    "registers", "read-memory", "modules", "logs", "menu", "trigger",
                ],
                "enabled": bool(values[3]),
                "attached": bool(values[4]),
                "modules": {"total": values[5], "active": values[6]},
                "logs": {"cached": values[7], "dropped": values[8]},
                "trigger": {
                    "issue_count": values[9],
                    "completed_sequence": values[10],
                    "completed_result": values[11],
                },
                "menu_snapshot_ready": bool(values[12]),
                "preimage_ok": bool(values[13]),
            }
        if values[0] != PROTOCOL_VERSION or values[1] != 0:
            raise ValueError("debug bridge endpoint is not controlled protocol v2")
        return {
            "protocol": values[0],
            "read_only": False,
            "write_enabled": bool(values[2]),
            "scope": "controlled_ram_and_volatile_debug_config",
            "volatile_debug_config": "RAM config[8] via CONFIG_GET/CONFIG_SET (not GATE.CFG)",
            "persistent_gate_config": "A:\\FENESTRA\\GATE.CFG via GATE_GET/GATE_SET only",
            "flash_write_enabled": False,
            "nvm_write_enabled": False,
            "firmware_write_enabled": False,
            "nor_write_enabled": False,
            "nor_erase_enabled": False,
            "nand_write_enabled": False,
            "nand_erase_enabled": False,
            "arbitrary_memory_write_enabled": False,
            "capabilities": [
                "registers", "read-memory", "modules", "logs", "menu", "trigger",
                "remote-key", "debug-config", "debug-probe",
                "card-list", "card-stat", "card-read", "card-write",
                "card-backups", "card-audit", "card-delete", "card-rollback",
                "remote-test", "plugin-results", "remote-toggle", "diag-read", "diag-dump",
            ],
            "enabled": bool(values[3]),
            "attached": bool(values[4]),
            "modules": {"total": values[5], "active": values[6]},
            "logs": {"cached": values[7], "dropped": values[8]},
            "trigger": {
                "issue_count": values[9],
                "completed_sequence": values[10],
                "completed_result": values[11],
            },
            "menu_snapshot_ready": bool(values[12]),
            "preimage_ok": bool(values[13]),
        }

    def registers(self):
        data, _ = self._request(REGISTERS)
        if len(data) != 80:
            raise ValueError("debug bridge register payload length differs")
        values = struct.unpack("<10Q", data)
        return {name: f"0x{value:016x}" for name, value in zip(REGISTER_NAMES, values)}

    def read_memory(self, address, length):
        if type(address) is not int or type(length) is not int:
            raise ValueError("integer address and length required")
        if not 0 <= address < 1 << 64 or length < 1 or address + length > 1 << 64:
            raise ValueError("read requires a valid address and positive length within uint64")
        output = bytearray()
        for offset in range(0, length, 512):
            count = min(512, length - offset)
            if offset:
                time.sleep(0.002)
            data, _ = self._request(
                READ_MEMORY, address=address + offset, arg0=count)
            if len(data) != count:
                raise ValueError("debug bridge short memory read")
            output.extend(data)
        return bytes(output)

    def modules(self, page_size=8):
        if not 1 <= page_size <= 8:
            raise ValueError("module page size must be 1..8")
        cursor = 0
        entries = []
        total = None
        while True:
            data, _ = self._request(MODULES, arg0=cursor, arg1=page_size)
            if len(data) < 8:
                raise ValueError("short module page")
            page_total, count = struct.unpack_from("<II", data, 0)
            if total is None:
                total = page_total
            if total != page_total or count > page_size or cursor + count > total or len(data) != 8 + count * 64:
                raise ValueError("module page geometry differs")
            if not count and cursor < total:
                if not cursor:
                    raise DebugBridgeError(3, MODULES)  # Thin Port has totals only.
                raise ValueError("incomplete module listing")
            for index in range(count):
                record = data[8 + index * 64:8 + (index + 1) * 64]
                name = record[:16].split(b"\0", 1)[0].decode("ascii", "replace")
                digest = record[16:48].hex()
                phase, entered, ui_puts, size = struct.unpack_from("<4I", record, 48)
                entries.append({
                    "index": cursor + index,
                    "file": name,
                    "sha256": None if digest == "0" * 64 else digest,
                    "phase": None if phase == 0xFFFFFFFF else phase,
                    "phase_name": PHASE_NAMES[phase] if phase < len(PHASE_NAMES) else "unknown",
                    "entered": bool(entered),
                    "ui_puts": None if ui_puts == 0xFFFFFFFF else ui_puts,
                    "bytes": None if size == 0xFFFFFFFF else size,
                })
            cursor += count
            if not count or cursor >= total:
                break
        return {"total": total or 0, "modules": entries}

    def plugin_results(self, page_size=8):
        """Startup outcome per plugin (stage/result/elapsed_ms/fail), paged like modules."""
        if not 1 <= page_size <= 8:
            raise ValueError("plugin result page size must be 1..8")
        cursor = 0
        entries = []
        total = None
        while True:
            data, _ = self._request(PLUGIN_RESULTS, arg0=cursor, arg1=page_size)
            if len(data) < 8:
                raise ValueError("short plugin result page")
            page_total, count = struct.unpack_from("<II", data, 0)
            if total is None:
                total = page_total
            if (total != page_total or count > page_size or cursor + count > total or
                    (not count and cursor < total) or len(data) != 8 + count * 48):
                raise ValueError("plugin result page geometry differs")
            for index in range(count):
                record = data[8 + index * 48:8 + (index + 1) * 48]
                name = record[:16].split(b"\0", 1)[0].decode("ascii", "replace")
                stage, result, phase, elapsed_ms, fail_kind, requested, native, created = \
                    struct.unpack_from("<8I", record, 16)
                entries.append({
                    "index": cursor + index,
                    "file": name,
                    "stage": stage,
                    "stage_name": PLUGIN_STAGE_NAMES[stage] if stage < len(PLUGIN_STAGE_NAMES) else "unknown",
                    "result": None if result == 0xFFFFFFFF else result,
                    "result_name": FX_RESULT_NAMES[result] if result < len(FX_RESULT_NAMES) else "unknown",
                    "phase": None if phase == 0xFFFFFFFF else phase,
                    "phase_name": PHASE_NAMES[phase] if phase < len(PHASE_NAMES) else "unknown",
                    "elapsed_ms": None if elapsed_ms == 0xFFFFFFFF else elapsed_ms,
                    "fail_kind": None if fail_kind == 0xFFFFFFFF else fail_kind,
                    "fail_kind_name": PLUGIN_FAIL_NAMES[fail_kind] if fail_kind < len(PLUGIN_FAIL_NAMES) else "unknown",
                    "requested": None if requested == 0xFFFFFFFF else requested,
                    "native": None if native == 0xFFFFFFFF else native,
                    "created": None if created == 0xFFFFFFFF else created,
                })
            cursor += count
            if not count or cursor >= total:
                break
        return {"total": total or 0, "plugins": entries}

    def logs(self, after=0, count=8, all_records=False):
        if type(after) is not int or not 0 <= after < 1 << 32:
            raise ValueError("log cursor must be uint32")
        if type(count) is not int or not 1 <= count <= 8:
            raise ValueError("log page count must be 1..8")
        remaining = 0 if all_records else count
        records = []
        last = after
        dropped = 0
        while True:
            limit = 8 if all_records else min(8, remaining - len(records))
            if limit <= 0:
                break
            data, _ = self._request(LOGS, arg0=last, arg1=limit)
            if len(data) < 16:
                raise ValueError("short log page")
            page_last, dropped, page_count = struct.unpack_from("<QII", data, 0)
            if page_count > limit or len(data) != 16 + page_count * 64:
                raise ValueError("log page geometry differs")
            if page_count and not last < page_last < 1 << 32:
                raise ValueError("log cursor did not advance")
            for index in range(page_count):
                record = data[16 + index * 64:16 + (index + 1) * 64]
                sequence, time_ms, level, text_bytes = struct.unpack_from("<4I", record, 0)
                if text_bytes >= 48 or not last < sequence <= page_last:
                    raise ValueError("log record bounds/order differs")
                last = sequence
                records.append({
                    "sequence": sequence,
                    "time_ms": time_ms,
                    "level": level,
                    "text": record[16:16 + text_bytes].decode("utf-8", "replace"),
                })
            if not page_count:
                break
            if last != page_last:
                raise ValueError("log page cursor differs from final record")
        return {"after": after, "last_sequence": last, "dropped": dropped, "records": records}

    def smoke_snapshot(self):
        steps = {}
        collectors = (
            ("status", self.status),
            ("modules", lambda: self.modules(8)),
            ("logs", lambda: self.logs(after=0, all_records=True)),
            ("menu", self.menu),
            ("registers", self.registers),
        )
        for name, action in collectors:
            try:
                steps[name] = {"ok": True, "data": action()}
            except Exception as error:
                steps[name] = {
                    "ok": False,
                    "error": {
                        "type": type(error).__name__,
                        "message": str(error),
                        "hint": _connection_hint(error),
                    },
                }
        hints = []
        if steps["status"]["ok"]:
            hints = _status_hints(steps["status"]["data"])
        return {
            "ok": all(step["ok"] for step in steps.values()),
            "protocol": self.protocol_version,
            "read_only": True,
            "steps": steps,
            "hints": hints,
        }

    def watch_snapshot(self):
        listing = self.modules()
        return {
            "status": self.status(),
            "modules": listing["modules"],
            "module_total": listing["total"],
            "menu": self.menu(),
        }

    def dashboard_snapshot(self, *, model=None, firmware=None, log_lines=6):
        if not 1 <= log_lines <= 16:
            raise ValueError("dashboard log_lines must be 1..16")
        status = self.status()
        listing = self.modules()
        health_error = None
        try:
            health = self.run_test("all")
            checks = {
                _canonical_wlm_name(check["module"]): check
                for check in health["checks"]
            }
        except Exception as error:
            checks = {}
            health_error = f"{type(error).__name__}: {error}"
        logs = self.logs(after=0, all_records=True)
        loaded = {}
        for entry in listing["modules"]:
            name = _canonical_wlm_name(entry["file"])
            loaded[name] = entry
        tiles = []
        for name in WLM_IDS:
            entry = loaded.get(name)
            check = checks.get(name)
            if entry is None:
                state = "MISS"
            elif check is None:
                state = "ERR" if health_error else "WAIT"
            elif check["result"] != 0 or check["phase_name"] == "fault":
                state = "FAIL"
            elif check["phase_name"] != "active" or not check["entered"]:
                state = "WAIT"
            elif not check["runtime_enabled"]:
                state = "HOLD"
            else:
                state = "OK"
            tiles.append({
                "name": name,
                "state": state,
                "loaded": entry is not None,
                "runtime_enabled": bool(check["runtime_enabled"]) if check else None,
                "result": check["result"] if check else None,
            })
        return {
            "connected": True,
            "model": model,
            "firmware": firmware,
            "status": status,
            "wlm": tiles,
            "logs": logs["records"][-log_lines:],
            "log_dropped": logs["dropped"],
            "health_error": health_error,
        }

    def menu(self):
        data, _ = self._request(MENU)
        if len(data) != 32:
            raise ValueError("debug bridge menu payload length differs")
        installed, rows, catalog, reserved, page, descriptor = struct.unpack("<IIIIQQ", data)
        if reserved:
            raise ValueError("debug bridge menu reserved field differs")
        return {
            "installed": bool(installed),
            "rows": rows,
            "catalog_state": catalog,
            "page_identity": f"0x{page:016x}",
            "descriptor": f"0x{descriptor:016x}",
        }

    def trigger(self, action, wait=True, timeout=5.0):
        if action not in TRIGGER_ACTIONS:
            raise ValueError("action must be selftest or ui-refresh")
        code = TRIGGER_ACTIONS[action]
        data, _ = self._request(TRIGGER, arg0=code)
        if len(data) != 8:
            raise ValueError("debug bridge trigger payload length differs")
        sequence, echoed = struct.unpack("<II", data)
        if not sequence or echoed != code:
            raise ValueError("debug bridge trigger identity differs")
        result = {"sequence": sequence, "action": action, "completed": False, "result": None}
        if not wait:
            return result
        deadline = time.monotonic() + timeout
        while True:
            state = self.status()
            trigger_state = state["trigger"]
            if trigger_state["completed_sequence"] >= sequence:
                result["completed"] = True
                result["result"] = trigger_state["completed_result"]
                return result
            if time.monotonic() >= deadline:
                raise TimeoutError(f"trigger {sequence} not acknowledged; issue state remains queryable")
            time.sleep(0.02)

    def resolve_module(self, target, listing=None):
        text = str(target).strip()
        if not text:
            raise ValueError("module target is required")
        if listing is None:
            listing = self.modules()
        wanted = _canonical_wlm_name(text)
        matches = [
            entry for entry in listing["modules"]
            if _canonical_wlm_name(entry["file"]) == wanted
        ]
        if not matches:
            raise ValueError(f"module {text!r} is not loaded")
        if len(matches) != 1:
            raise ValueError(f"module {text!r} is ambiguous")
        return matches[0]

    def key(self, code):
        name = str(code).lower()
        if name not in KEY_CODES:
            raise ValueError("key code must be one of up/down/left/right/ok/menu/back")
        data, _ = self._request(REMOTE_KEY, arg0=KEY_CODES[name])
        if len(data) == 8:
            # Thin Port returns the key ID and its one-based event bit only.
            echoed, mask = struct.unpack("<2I", data)
            valid = mask == 1 << (KEY_CODES[name] - 1)
        elif len(data) == 16:
            echoed, mask, injected, reserved = struct.unpack("<4I", data)
            valid = mask == KEY_MASKS[name] and injected == 1 and reserved == 0
        else:
            raise ValueError("remote key payload length differs")
        if echoed != KEY_CODES[name] or not valid:
            raise ValueError("remote key acknowledgement differs")
        return {
            "code": name,
            "key_id": echoed,
            "mask": f"0x{mask:08x}",
            "injected": True,
        }

    def toggle(self, module, state):
        if state not in ("on", "off", True, False):
            raise ValueError("state must be on or off")
        enabled = 1 if state in ("on", True) else 0
        entry = self.resolve_module(module)
        data, _ = self._request(REMOTE_TOGGLE, arg0=entry["index"], arg1=enabled)
        if len(data) != 24:
            raise ValueError("remote toggle payload length differs")
        index, readback, applied, phase, entered, reserved = struct.unpack("<6I", data)
        if index != entry["index"] or readback != enabled or applied != 1 or reserved:
            raise ValueError("remote toggle readback differs")
        return {
            "module": entry["file"],
            "index": index,
            "enabled": bool(readback),
            "applied": True,
            "phase": phase,
            "phase_name": PHASE_NAMES[phase] if phase < len(PHASE_NAMES) else "unknown",
            "entered": bool(entered),
        }

    def run_test(self, target="all"):
        listing = self.modules()
        if str(target).lower() == "all":
            selected = TEST_ALL
            expected = [entry["index"] for entry in listing["modules"]]
        else:
            entry = self.resolve_module(target, listing)
            selected = entry["index"]
            expected = [selected]
        by_index = {entry["index"]: entry["file"] for entry in listing["modules"]}
        checks = []
        passed = 0
        total = len(expected)
        for cursor in range(0, max(1, total), TEST_PAGE):
            data, _ = self._request(REMOTE_TEST, arg0=selected, arg1=cursor)
            if len(data) < 16:
                raise ValueError("short remote-test header")
            count, ok, bad, kind = struct.unpack_from("<4I", data)
            if (kind != 1 or count != min(TEST_PAGE, total - cursor) or
                    len(data) != 16 + count * 24 or ok + bad != count):
                raise ValueError("remote-test geometry differs")
            for at in range(count):
                index, result, phase, entered, runtime_enabled, reserved = struct.unpack_from(
                    "<6I", data, 16 + at * 24)
                if index != expected[cursor + at] or reserved or entered > 1 or runtime_enabled > 1:
                    raise ValueError("remote-test record identity differs")
                checks.append({
                    "index": index,
                    "module": by_index[index],
                    "pass": result == 0,
                    "result": result,
                    "result_name": STATUS_NAMES.get(result, f"unknown_{result}"),
                    "phase": phase,
                    "phase_name": PHASE_NAMES[phase] if phase < len(PHASE_NAMES) else "unknown",
                    "entered": bool(entered),
                    "runtime_enabled": bool(runtime_enabled),
                })
            if sum(row["pass"] for row in checks[cursor:]) != ok:
                raise ValueError("remote-test summary differs from records")
            passed += ok
        failed = total - passed
        return {
            "target": "all" if selected == TEST_ALL else str(target),
            "kind": "module_health_smoke",
            "total": total,
            "passed": passed,
            "failed": failed,
            "all_passed": total > 0 and failed == 0,
            "checks": checks,
        }

    def _config(self, operation, key, value=0):
        if type(key) is not int or not 0 <= key < CONFIG_SLOTS:
            raise ValueError(f"config key must be 0..{CONFIG_SLOTS - 1}")
        if not 0 <= value < 1 << 32:
            raise ValueError("config value must be uint32")
        data, _ = self._request(operation, arg0=key, arg1=value)
        # dbgbrdg 0.3.3 reports the slot and value only. A successful read
        # has no write permission bit and cannot acknowledge a write.
        legacy = operation == CONFIG_GET and len(data) == 8
        if legacy:
            echoed, readback = struct.unpack("<2I", data)
            flags, reserved = CONFIG_PRESENT, 0
        elif len(data) == 16:
            echoed, readback, flags, reserved = struct.unpack("<4I", data)
        else:
            raise ValueError("debug config payload length differs")
        if echoed != key or flags & ~(CONFIG_PRESENT | CONFIG_WRITABLE) or reserved:
            raise ValueError("debug config identity/readback differs")
        if operation == CONFIG_SET and (
                flags != (CONFIG_PRESENT | CONFIG_WRITABLE) or readback != value):
            raise ValueError("volatile debug config write was not read back")
        return {
            "key": echoed,
            "value": readback,
            "name": f"debug.config[{echoed}]",
            "storage": "volatile_ram",
            "present": bool(flags & CONFIG_PRESENT),
            "writable": None if legacy else bool(flags & CONFIG_WRITABLE),
            "volatile": True,
        }

    def config_get(self, key):
        return self._config(CONFIG_GET, key)

    def config_set(self, key, value):
        return self._config(CONFIG_SET, key, value)

    def probe_read(self, offset, length):
        if type(offset) is not int or type(length) is not int or \
                offset < 0 or length < 0 or offset + length > PROBE_BYTES:
            raise ValueError(f"probe range must be within 0..{PROBE_BYTES}")
        output = bytearray()
        for at in range(offset, offset + length, MAX_PAYLOAD):
            count = min(MAX_PAYLOAD, offset + length - at)
            data, _ = self._request(PROBE_READ, arg0=at, arg1=count)
            if len(data) != count:
                raise ValueError("debug probe short read")
            output.extend(data)
        return bytes(output)

    def gate_get(self, feature_id=GATE_MASTER):
        if type(feature_id) is not int or (feature_id != GATE_MASTER and
                                           not 1 <= feature_id <= 40):
            raise ValueError("gate feature_id must be 1..40 or master (0xffffffff)")
        data, _ = self._request(GATE_GET, arg0=feature_id)
        if len(data) != 24:
            raise ValueError("debug gate reply length differs")
        fid, master_on, armed, visible, persisted, reserved = struct.unpack("<6I", data)
        if fid != feature_id or master_on > 1 or (fid != GATE_MASTER and armed > 1):
            raise ValueError("debug gate reply identity or flags differ")
        if reserved:
            raise ValueError("debug gate reply reserved non-zero")
        return {
            "feature_id": fid,
            "master_on": bool(master_on),
            "armed": armed if fid == GATE_MASTER else bool(armed),
            "visible": visible if fid == GATE_MASTER else bool(visible),
            "persisted": persisted if fid == GATE_MASTER else bool(persisted),
        }

    def gate_set(self, feature_id, enabled, persist=False):
        if type(feature_id) is not int or (feature_id != GATE_MASTER and
                                           not 1 <= feature_id <= 40):
            raise ValueError("host gate_set is limited to feature_id 1..40 or master")
        if feature_id in (24, 31, 32):
            raise ValueError(
                "host gate_set cannot modify feature_id 24 (developer mode), 31 (card write), "
                "or 32 (format protection); toggle them in the camera menu")
        flags = (GATE_FLAG_ENABLE if enabled else 0) | (GATE_FLAG_PERSIST if persist else 0)
        data, _ = self._request(GATE_SET, arg0=feature_id, arg1=flags)
        if len(data) != 24:
            raise ValueError("debug gate reply length differs")
        fid, master_on, armed, visible, persisted, reserved = struct.unpack("<6I", data)
        if reserved:
            raise ValueError("debug gate reply reserved non-zero")
        return {
            "feature_id": fid,
            "master_on": bool(master_on),
            "armed": armed if fid == GATE_MASTER else bool(armed),
            "visible": visible if fid == GATE_MASTER else bool(visible),
            "persisted": bool(persisted) if fid != GATE_MASTER else persisted,
        }

    def diag_dump(self):
        data, _ = self._request(DIAG_DUMP)
        if len(data) != 16:
            raise ValueError("debug diag dump reply length differs")
        total, crc, dumped, reserved = struct.unpack("<4I", data)
        if reserved or dumped != 1 or not total:
            raise ValueError("invalid debug diag dump confirmation")
        return {"total_bytes": total, "crc32": f"0x{crc:08x}", "dumped": bool(dumped)}

    def diag_read(self, dump=False, max_bytes=None):
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("diag read max_bytes must be non-negative")
        dump_info = self.diag_dump() if dump else None
        chunk_size = self._ensure_fs_chunk(max_bytes)
        out = bytearray()
        offset = 0
        total = None
        crc = 0
        while max_bytes is None or offset < max_bytes:
            want = chunk_size if max_bytes is None else min(chunk_size, max_bytes - offset)
            data, _ = self._request(DIAG_READ, arg0=offset, arg1=want)
            if len(data) < 16:
                raise ValueError("short diag read reply")
            r_off, r_len, r_total, r_crc = struct.unpack_from("<4I", data)
            chunk = data[16:]
            if (r_off != offset or r_len != len(chunk) or r_len > want or offset + r_len > r_total or
                    (not r_len and offset < r_total) or (total is not None and r_total != total)):
                raise ValueError("diag read chunk bounds differ")
            if (zlib.crc32(chunk) & 0xFFFFFFFF) != r_crc:
                raise ValueError("diag read chunk crc32 mismatch")
            total = r_total
            crc = zlib.crc32(chunk, crc) & 0xFFFFFFFF
            out.extend(chunk)
            offset += r_len
            if r_len == 0 or offset >= r_total:
                break
        if dump_info and total is not None and (total != dump_info["total_bytes"] or
                (offset == total and f"0x{crc:08x}" != dump_info["crc32"])):
            raise ValueError("diag read differs from dump")
        return {
            "dumped": dump_info,
            "total_bytes": total if total is not None else len(out),
            "bytes": len(out),
            "crc32": f"0x{crc:08x}",
            "sha256": hashlib.sha256(out).hexdigest(),
            "text": out.decode("utf-8", errors="replace"),
        }

    def flag_clear(self, backup=False):
        flags = FLAG_CLEAR_BACKUP if backup else 0
        data, _ = self._request(FLAG_CLEAR, arg0=flags)
        if len(data) != 16:
            raise ValueError("debug flag clear reply length differs")
        existed, backed_up, cleared, reserved = struct.unpack("<4I", data)
        if reserved:
            raise ValueError("debug flag clear reserved non-zero")
        return {"existed": bool(existed), "backed_up": bool(backed_up), "cleared": bool(cleared)}

    def card_stat(self, name):
        raw_name = validate_card_read_path(name)
        data, _ = self._request(FS_STAT, arg1=len(raw_name), data=raw_name)
        if len(data) != 56:
            raise ValueError("debug fs stat reply length differs")
        size, exists, flags, crc, reserved = struct.unpack_from("<QIIII", data)
        sha = data[24:56].hex()
        if reserved:
            raise ValueError("debug fs stat reserved non-zero")
        return {
            "name": name,
            "path": f"A:\\FENESTRA\\{name}",
            "exists": bool(exists),
            "size": size,
            "flags": flags,
            "crc32": f"0x{crc:08x}",
            "sha256": sha,
        }

    def card_read_stream(self, name, writer, offset=0, max_bytes=None):
        """Stream a card file into writer(chunk) without buffering the whole file."""
        raw_name = validate_card_read_path(name)
        if type(offset) is not int or offset < 0:
            raise ValueError("card read offset must be non-negative")
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("card read max_bytes must be non-negative")
        chunk_size = self._ensure_fs_chunk(max_bytes)
        end = None if max_bytes is None else offset + max_bytes
        total = None
        written = 0
        while end is None or offset < end:
            want = chunk_size if end is None else min(chunk_size, end - offset)
            data, _ = self._request(
                FS_READ_CHUNK, arg0=want, address=offset, arg1=len(raw_name), data=raw_name)
            if len(data) < 16:
                raise ValueError("short fs read chunk reply")
            r_off, r_len, r_total, r_crc = struct.unpack_from("<4I", data)
            chunk = data[16:]
            if r_off != (offset & 0xFFFFFFFF) or r_len != len(chunk):
                raise ValueError("fs read chunk bounds differ")
            if (zlib.crc32(chunk) & 0xFFFFFFFF) != r_crc:
                raise ValueError("fs read chunk crc32 mismatch")
            total = r_total
            if chunk:
                writer(chunk)
                written += r_len
                offset += r_len
            if r_len == 0 or offset >= r_total:
                break
        return written, total if total is not None else written

    def card_read_range(self, name, offset=0, max_bytes=None):
        out = bytearray()
        _written, total = self.card_read_stream(name, out.extend, offset, max_bytes)
        return bytes(out), total

    def card_read(self, name, max_bytes=None):
        return self.card_read_range(name, 0, max_bytes)

    def card_list(self, dir_name=""):
        if dir_name and not _card_dir_valid(dir_name):
            raise ValueError(f"invalid card directory: {dir_name!r}")
        raw_dir = dir_name.encode("ascii")
        cursor = 0
        entries = []
        total = None
        while True:
            data, _ = self._request(FS_LIST, arg0=cursor, arg1=len(raw_dir), data=raw_dir)
            if len(data) < 8:
                raise ValueError("short fs list page")
            page_total, count = struct.unpack_from("<II", data, 0)
            if total is None:
                total = page_total
            if (page_total != total or count > FS_LIST_PAGE or cursor + count > total or
                    (not count and cursor < total) or len(data) != 8 + count * 64):
                raise ValueError("fs list page geometry differs")
            for index in range(count):
                record = data[8 + index * 64:8 + (index + 1) * 64]
                name = record[:48].split(b"\0", 1)[0].decode("ascii", "replace")
                size, flags, reserved = struct.unpack_from("<QII", record, 48)
                if reserved:
                    raise ValueError("fs list record reserved non-zero")
                entries.append({
                    "name": name,
                    "size": size,
                    "is_dir": bool(flags & 1),
                    "is_backup": bool(flags & 2),
                })
            cursor += count
            if not count or cursor >= total:
                break
        return {"dir": dir_name, "total": total or 0, "entries": entries}

    def card_backups(self, name=None):
        raw_filter = validate_card_name(name) if name else b""
        cursor = 0
        entries = []
        total = None
        while True:
            data, _ = self._request(FS_BACKUPS, arg0=cursor, arg1=len(raw_filter), data=raw_filter)
            if len(data) < 8:
                raise ValueError("short fs backups page")
            page_total, count = struct.unpack_from("<II", data, 0)
            if total is None:
                total = page_total
            if (page_total != total or count > FS_LIST_PAGE or cursor + count > total or
                    (not count and cursor < total) or len(data) != 8 + count * 64):
                raise ValueError("fs backups page geometry differs")
            for index in range(count):
                record = data[8 + index * 64:8 + (index + 1) * 64]
                target = record[:48].split(b"\0", 1)[0].decode("ascii", "replace")
                sequence, flags = struct.unpack_from("<II", record, 48)
                size = struct.unpack_from("<Q", record, 56)[0]
                entries.append({
                    "target": target,
                    "sequence": sequence,
                    "flags": flags,
                    "size": size,
                })
            cursor += count
            if not count or cursor >= total:
                break
        return {"filter": name or "", "total": total or 0, "backups": entries}

    def card_delete(self, name):
        raw_name = validate_card_name(name)
        data, _ = self._request(FS_DELETE, arg1=len(raw_name), data=raw_name)
        if len(data) != 16:
            raise ValueError("debug fs delete reply length differs")
        existed, backed_up, removed, reserved = struct.unpack("<4I", data)
        if reserved or (existed, backed_up, removed) not in ((0, 0, 0), (1, 1, 1)):
            raise ValueError("debug fs delete confirmation differs")
        return {
            "name": name,
            "existed": bool(existed),
            "backed_up": bool(backed_up),
            "removed": bool(removed),
        }

    def card_rollback(self, name):
        raw_name = validate_card_name(name)
        data, _ = self._request(FS_ROLLBACK, arg1=len(raw_name), data=raw_name)
        if len(data) != 56:
            raise ValueError("debug fs rollback reply length differs")
        size, exists, flags, crc, reserved = struct.unpack_from("<QIIII", data)
        if reserved or exists != 1:
            raise ValueError("debug fs rollback confirmation differs")
        return {
            "name": name,
            "exists": bool(exists),
            "size": size,
            "flags": flags,
            "crc32": f"0x{crc:08x}",
            "sha256": data[24:56].hex(),
        }

    def card_audit(self, max_bytes=None):
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("audit read bounds differ")
        chunk_size = self._ensure_fs_chunk(max_bytes)
        out = bytearray()
        offset = 0
        total = None
        while max_bytes is None or offset < max_bytes:
            want = chunk_size if max_bytes is None else min(chunk_size, max_bytes - offset)
            data, _ = self._request(FS_AUDIT, address=offset, arg1=want)
            if len(data) < 16:
                raise ValueError("short fs audit reply")
            r_off, r_len, r_total, r_crc = struct.unpack_from("<4I", data)
            chunk = data[16:]
            if r_off != (offset & 0xFFFFFFFF) or r_len != len(chunk):
                raise ValueError("fs audit chunk bounds differ")
            if (zlib.crc32(chunk) & 0xFFFFFFFF) != r_crc:
                raise ValueError("fs audit chunk crc32 mismatch")
            total = r_total
            out.extend(chunk)
            offset += r_len
            if r_len == 0 or offset >= r_total:
                break
        return {
            "total_bytes": total if total is not None else len(out),
            "bytes": len(out),
            "sha256": hashlib.sha256(out).hexdigest(),
            "text": out.decode("utf-8", errors="replace"),
        }

    def card_abort(self, session_id):
        data, _ = self._request(FS_WRITE_ABORT, arg0=session_id)
        if not data:
            # The portable bridge acknowledges the operation without cleanup facts.
            return {"session_id": session_id, "active": None, "cleaned": None}
        if len(data) != 16:
            raise ValueError("debug fs abort reply length differs")
        sid, max_chunk, active, cleaned = struct.unpack("<4I", data)
        return {"session_id": sid, "active": bool(active), "cleaned": bool(cleaned)}

    def card_write(self, name, payload, *, check_mode=FS_CHECK_CRC32 | FS_CHECK_SHA256,
                   stop_on_error=False):
        """With stop_on_error, leave ambiguous state for a read-only reconciliation.

        A lost reply can follow a successful rename. Do not issue an abort or
        rollback for such a transfer. No path or integrity check is relaxed.
        """
        if type(stop_on_error) is not bool:
            raise TypeError("stop_on_error must be a boolean")
        raw_name = validate_card_name(name)
        if check_mode not in (FS_CHECK_SHA256, FS_CHECK_CRC32 | FS_CHECK_SHA256):
            raise ValueError("card upload requires SHA-256")
        payload = bytes(payload)
        self._ensure_fs_chunk(len(payload))
        expected_crc = zlib.crc32(payload) & 0xFFFFFFFF
        expected_sha = hashlib.sha256(payload).digest()
        desc = struct.pack(
            "<QIIII32s48s",
            len(payload), expected_crc, check_mode, len(raw_name), 0,
            expected_sha, raw_name.ljust(FS_MAX_NAME, b"\0"),
        )
        data, _ = self._request(FS_WRITE_BEGIN, arg1=len(desc), data=desc)
        if len(data) != 16:
            raise ValueError("debug fs begin reply length differs")
        sid, max_chunk, active, _ = struct.unpack("<4I", data)
        if not active or max_chunk == 0 or max_chunk > max(FS_CHUNK, getattr(self, "fs_chunk", FS_CHUNK)):
            raise ValueError("invalid fs write session")
        try:
            offset = 0
            while offset < len(payload):
                chunk = payload[offset:offset + max_chunk]
                resp, _ = self._request(
                    FS_WRITE_CHUNK, arg0=sid, address=offset, arg1=len(chunk), data=chunk)
                if len(resp) != 16 or struct.unpack_from("<I", resp)[0] != sid:
                    raise ValueError("debug fs chunk acknowledgement differs")
                offset += len(chunk)
            commit, _ = self._request(FS_WRITE_COMMIT, arg0=sid)
        except Exception:
            if stop_on_error:
                raise
            try:
                self.card_abort(sid)
            except Exception:
                pass
            raise
        if len(commit) != 56:
            raise ValueError("debug fs commit reply length differs")
        size, exists, flags, crc, reserved = struct.unpack_from("<QIIII", commit)
        if reserved or not exists or size != len(payload) or crc != expected_crc or commit[24:56] != expected_sha:
            if stop_on_error:
                raise ValueError("debug fs commit readback verification failed; verify card before further writes")
            try:
                self.card_rollback(name)
            except Exception:
                pass
            raise ValueError("debug fs commit readback verification failed")
        return {
            "name": name,
            "path": f"A:\\FENESTRA\\{name}",
            "session_id": sid,
            "exists": bool(exists),
            "size": size,
            "crc32": f"0x{crc:08x}",
            "sha256": commit[24:56].hex(),
        }

    def ui_key(self, code):
        return self.key(code)

    def ui_tap(self, norm_x, norm_y, action="tap"):
        if type(norm_x) is not int or type(norm_y) is not int:
            raise ValueError("normalized coordinates must be integers")
        if not (0 <= norm_x <= UI_NORM_MAX and 0 <= norm_y <= UI_NORM_MAX):
            raise ValueError(f"normalized coordinates must be 0..{UI_NORM_MAX}")
        if action not in UI_ACTIONS:
            raise ValueError(f"unknown ui tap action: {action!r}")
        data, _ = self._request(
            UI_TAP, arg0=norm_x, arg1=norm_y, address=UI_ACTIONS[action])
        if len(data) != 20:
            raise ValueError("debug ui tap reply length differs")
        rx, ry, act, injected, preimage_ok = struct.unpack("<5I", data)
        if (rx, ry, act, injected, preimage_ok) != (norm_x, norm_y, UI_ACTIONS[action], 1, 1):
            raise ValueError("debug ui tap acknowledgement differs")
        return {
            "norm_x": rx, "norm_y": ry, "action": action,
            "injected": bool(injected), "preimage_ok": bool(preimage_ok),
        }

    def ui_goto(self, page):
        page_id = parse_ui_page(page) if isinstance(page, str) else int(page)
        if page_id <= 0 or page_id > 0xFFFFFFFF:
            raise ValueError("ui page id must be positive uint32")
        data, _ = self._request(UI_GOTO, arg0=page_id)
        if len(data) not in (12, 16):
            raise ValueError("debug ui goto reply length differs")
        pid, accepted, preimage_ok = struct.unpack_from("<3I", data)
        if any(data[12:]) or pid != page_id or accepted > 1 or preimage_ok > 1:
            raise ValueError("debug ui goto acknowledgement differs")
        return {
            "page_id": pid, "page_hex": f"0x{pid:x}",
            "accepted": bool(accepted), "preimage_ok": bool(preimage_ok),
        }

    def ui_state(self):
        data, _ = self._request(UI_STATE)
        if len(data) not in (32, 40):
            raise ValueError("debug ui state reply length differs")
        page_id, selected_row, rows, master_on, armed_mask, flags, preimage_ok, high = \
            struct.unpack_from("<8I", data)
        if len(data) == 32 and high:
            raise ValueError("debug ui state reserved non-zero")
        if master_on > 1 or preimage_ok > 1 or flags & ~15:
            raise ValueError("debug ui state flags differ")
        # Legacy state echoes the last goto, with no live cursor. Never export the pointer.
        live = len(data) == 40 and bool(struct.unpack_from("<Q", data, 32)[0])
        return {
            "live_page": live,
            "page_id": page_id,
            "page_hex": f"0x{page_id:x}",
            "selected_row": selected_row,
            # Compatibility field from UI_STATE. This is the setup count only.
            "rows": rows,
            "master_on": bool(master_on),
            "armed_mask": f"0x{high << 32 | armed_mask:08x}",
            "menu_installed": bool(flags & 1),
            "ui_tap_confirmed": bool(flags & 2),
            "ui_goto_confirmed": bool(flags & 4),
            "ui_key_confirmed": bool(flags & 8),
            "preimage_ok": bool(preimage_ok),
        }

    def screenshot(self, *, chunk_size=SCREENSHOT_MAX_CHUNK, timeout=None):
        """Capture a stable 1024x682 menu frame over FDBG op 38 (RAM only, no card I/O)."""
        if type(chunk_size) is not int or not 1 <= chunk_size <= SCREENSHOT_MAX_CHUNK:
            raise ValueError(f"screenshot chunk_size must be 1..{SCREENSHOT_MAX_CHUNK}")
        if self.protocol_version != PROTOCOL_VERSION:
            raise DebugBridgeError(3, SCREENSHOT)
        if timeout is not None and not 0 < timeout <= 300:
            raise ValueError("screenshot timeout must be in (0, 300] seconds")
        client = self.client
        original_chunk = getattr(client, "default_timeout", 3.0)
        restore_timeout = timeout is not None and hasattr(client, "default_timeout")
        if restore_timeout:
            client.default_timeout = min(original_chunk, timeout)
        try:
            # Port releases negotiated bulk buffers after 10 s idle (including
            # OCR/navigation delays), so rerun FS_CAPS once per captured frame.
            self.negotiate_fs_chunk(SCREENSHOT_MAX_CHUNK)
            caps = self.fs_caps
            payload_limit = getattr(client, "payload_limit", 0)
            if (not caps or not (caps["flags"] & FS_CAPS_FLAG_READ_BULK) or
                    caps["granted_chunk"] < SCREENSHOT_MAX_CHUNK or
                    payload_limit < SCREENSHOT_MAX_CHUNK + 64):
                raise DebugBridgeError(3, SCREENSHOT)
            header, _ = self._request(SCREENSHOT)
            if len(header) != 24:
                raise ValueError("screenshot frame header length differs")
            token, width, height, total, page_id, selected_row = struct.unpack("<6I", header)
            if (not token or width != SCREENSHOT_WIDTH or height != SCREENSHOT_HEIGHT or
                    total != SCREENSHOT_TOTAL_BYTES or total != width * height * 3):
                raise ValueError("screenshot frame geometry or token differs")
            deadline = None if timeout is None else time.monotonic() + timeout
            body = bytearray()
            while len(body) < total:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("screenshot transfer timed out")
                    if restore_timeout:
                        client.default_timeout = max(0.001, min(original_chunk, remaining))
                want = min(chunk_size, total - len(body))
                offset = len(body)
                data, _ = self._request(
                    SCREENSHOT, arg0=offset, arg1=want, address=token)
                if len(data) < 16:
                    raise ValueError("short screenshot chunk reply")
                r_off, r_len, r_total, crc = struct.unpack_from("<4I", data)
                chunk = data[16:]
                if (r_off != offset or r_len != want or r_len != len(chunk) or
                        r_total != total or
                        (zlib.crc32(chunk) & 0xFFFFFFFF) != crc):
                    raise ValueError("screenshot chunk header or CRC32 mismatch")
                body.extend(chunk)
            return {
                "token": token, "width": width, "height": height,
                "page_id": page_id, "selected_row": selected_row,
                "layout": SCREENSHOT_LAYOUT, "data": bytes(body),
            }
        finally:
            if restore_timeout:
                client.default_timeout = original_chunk

    def probe_write(self, offset, data):
        data = bytes(data)
        if type(offset) is not int or offset < 0 or not data or offset + len(data) > PROBE_BYTES:
            raise ValueError(f"probe write must be non-empty within 0..{PROBE_BYTES}")
        for at in range(0, len(data), MAX_PAYLOAD):
            chunk = data[at:at + MAX_PAYLOAD]
            echoed, written = struct.unpack(
                "<II", self._request(
                    PROBE_WRITE, arg0=offset + at, arg1=len(chunk), data=chunk)[0])
            if echoed != offset + at or written != len(chunk):
                raise ValueError("debug probe write acknowledgement differs")
        if self.probe_read(offset, len(data)) != data:
            raise ValueError("debug probe readback differs")
        return {
            "offset": offset,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "readback_verified": True,
        }

    def pipeline(self, keys=("menu", "right", "ok", "back"), module="af_overlay",
                 key_delay=0.2, probe_pattern=None):
        keys = tuple(str(code).strip().lower() for code in keys)
        if not keys or any(code not in KEY_CODES for code in keys):
            raise ValueError("pipeline requires a non-empty whitelist key sequence")
        if not 0.0 <= float(key_delay) <= 5.0:
            raise ValueError("pipeline key delay must be 0..5 seconds")
        key_delay = float(key_delay)
        pattern = (bytes(probe_pattern) if probe_pattern is not None else
                   bytes((index * 73 + 19) & 0xFF for index in range(PROBE_BYTES)))
        if len(pattern) != PROBE_BYTES:
            raise ValueError(f"pipeline probe pattern must be exactly {PROBE_BYTES} bytes")
        report = {
            "pipeline": "z63-debug-remote-pipeline/v1",
            "ok": False,
            "safe_write_scope": "controlled_ram_and_volatile_debug_config",
            "flash_write_enabled": False,
            "nvm_write_enabled": False,
            "firmware_write_enabled": False,
            "nor_write_enabled": False,
            "nor_erase_enabled": False,
            "nand_write_enabled": False,
            "nand_erase_enabled": False,
            "arbitrary_memory_write_enabled": False,
            "key_delay_s": key_delay,
            "steps": [],
        }

        def record(name, action):
            try:
                detail = action()
                report["steps"].append({"name": name, "passed": True, "detail": detail})
                return True
            except Exception as error:
                report["steps"].append({
                    "name": name,
                    "passed": False,
                    "error": {"type": type(error).__name__, "message": str(error)},
                })
                return False

        def require_ready():
            current = self.status()
            if not current["attached"] or not current["enabled"]:
                raise RuntimeError("debug bridge is not attached/enabled; enable USB debug in Fenestra")
            if not current["preimage_ok"]:
                raise RuntimeError("debug bridge preimage check failed; bridge is fail-closed")
            if not current["write_enabled"]:
                raise RuntimeError("controlled debug writes are unavailable in the current session")
            return current

        def key_sequence():
            acknowledgements = []
            for code in keys:
                acknowledgements.append(self.key(code))
                if key_delay:
                    time.sleep(key_delay)
            return {"codes": list(keys), "acknowledgements": acknowledgements}

        def module_toggle():
            entry = self.resolve_module(module)
            initial_check = self.run_test(entry["file"])["checks"][0]
            initially_enabled = bool(initial_check["runtime_enabled"])
            toggles = []
            try:
                for desired in ("off", "on"):
                    toggles.append(self.toggle(entry["file"], desired))
            except DebugBridgeError:
                if toggles:
                    self.toggle(entry["file"], initially_enabled)
                raise
            except Exception:
                self.toggle(entry["file"], initially_enabled)
                raise
            if not initially_enabled:
                toggles.append(self.toggle(entry["file"], "off"))
            return {
                "module": entry["file"],
                "initial_enabled": initially_enabled,
                "final_enabled": initially_enabled,
                "toggles": toggles,
            }

        def config_roundtrip():
            words = []
            for key in range(CONFIG_SLOTS):
                initial = self.config_get(key)["value"]
                written = 0 if initial else 1
                failure = None
                readback = None
                try:
                    set_result = self.config_set(key, written)
                    if set_result["value"] != written:
                        raise RuntimeError(f"config word {key} write readback differs")
                    readback = self.config_get(key)["value"]
                    if readback != written:
                        raise RuntimeError(f"config word {key} get differs from write")
                except Exception as error:
                    failure = error
                restore_result = self.config_set(key, initial)
                restored = self.config_get(key)["value"]
                if restore_result["value"] != initial or restored != initial:
                    raise RuntimeError(f"config word {key} restore differs")
                if failure is not None:
                    raise failure
                words.append({
                    "key": key,
                    "initial": initial,
                    "written": written,
                    "readback": readback,
                    "restored": restored,
                })
            return {
                "name": "debug.config[8] (volatile RAM)",
                "storage": "volatile_ram",
                "volatile": True,
                "words": words,
            }

        def probe_roundtrip():
            original = self.probe_read(0, PROBE_BYTES)
            failure = None
            readback = None
            try:
                self.probe_write(0, pattern)
                readback = self.probe_read(0, PROBE_BYTES)
                if readback != pattern:
                    raise RuntimeError("256-byte probe readback differs from written pattern")
            except Exception as error:
                failure = error
            self.probe_write(0, original)
            restored = self.probe_read(0, PROBE_BYTES)
            if restored != original:
                raise RuntimeError("probe contents were not restored after round-trip")
            if failure is not None:
                raise failure
            return {
                "bytes": PROBE_BYTES,
                "written_sha256": hashlib.sha256(pattern).hexdigest(),
                "readback_sha256": hashlib.sha256(readback).hexdigest(),
                "initial_sha256": hashlib.sha256(original).hexdigest(),
                "restored_sha256": hashlib.sha256(restored).hexdigest(),
                "roundtrip": True,
                "restored": True,
            }

        def health_smoke():
            result = self.run_test("all")
            if not result["all_passed"]:
                raise RuntimeError(
                    f"module health smoke failed: {result['failed']} of {result['total']}")
            return result

        record("status", require_ready)
        record("key-sequence", key_sequence)
        record("module-toggle", module_toggle)
        record("config-ram-roundtrip", config_roundtrip)
        record("probe-256-roundtrip", probe_roundtrip)
        record("module-health-smoke", health_smoke)
        record("final-status", require_ready)
        report["ok"] = all(step["passed"] for step in report["steps"])
        return report


def _open_transport(args):
    if sys.platform == "win32" and not os.environ.get("FENESTRA_PTP_PROCESS_CONFIG"):
        from ptp_transport import transport_options
        options = transport_options(
            serial=args.serial,
            device_index=args.device_index,
            detach_kernel_driver=args.detach_kernel_driver,
        )
        from ptp_wpd import WpdPtp, diagnose_wpd
        try:
            wpd = diagnose_wpd(
                serial=options["serial"], device_index=options["device_index"])
        except Exception:
            wpd = {"ready": False, "nikon_interfaces": 0, "selection_error": None, "hints": []}
        if wpd.get("nikon_interfaces", 0):
            if not wpd.get("ready"):
                detail = wpd.get("selection_error") or "; ".join(wpd.get("hints", []))
                raise RuntimeError("Nikon WPD/PTP device unavailable: " + (detail or "selection failed"))
            return WpdPtp(
                profile=options["profile"],
                serial=options["serial"],
                device_index=options["device_index"],
            )
        from ptp_winusb import WinUsbPtp
        return WinUsbPtp(
            timeout_ms=options["timeout_ms"],
            profile=options["profile"],
            serial=options["serial"],
            device_index=options["device_index"],
        )
    from ptp_transport import open_transport
    return open_transport(
        serial=args.serial,
        device_index=args.device_index,
        detach_kernel_driver=args.detach_kernel_driver,
    )


def request_frame(operation, request_id, *, arg0=0, address=0, arg1=0, data=b"",
                  protocol=PROTOCOL_VERSION):
    """Build a wire frame for offline protocol fixtures and rejection tests."""
    if not 0 <= address < 1 << 64 or not 0 <= arg0 < 1 << 32 or not 0 <= arg1 < 1 << 32:
        raise ValueError("debug bridge request fields must be uint64/uint32")
    data = bytes(data)
    if len(data) > MAX_PAYLOAD:
        raise ValueError(f"debug bridge payload exceeds {MAX_PAYLOAD} bytes")
    return struct.pack(
        "<4sHHIIQII", b"FDBG", protocol, operation, request_id,
        arg0, address, arg1, 0,
    ) + data


FORBIDDEN_COMMANDS = {
    "flash-write", "flash-erase", "nor-write", "nor-erase",
    "nand-write", "nand-erase", "write-memory",
}


def forbidden_command(name):
    """Return the rejection reason for a write/erase command name, else None."""
    if name in FORBIDDEN_COMMANDS:
        return ("Flash/NOR/NAND write and erase operations are prohibited; "
                "only controlled RAM and volatile debug config are available; "
                "GATE.CFG changes require GATE_SET")
    return None


READ_ONLY_COMMANDS = {
    "diagnose", "doctor", "smoke", "status", "registers", "read", "modules",
    "logs", "menu", "config-get", "probe-read", "watch", "tail-log",
    "gate-get", "card-stat", "card-get", "card-list", "card-backups",
    "card-audit", "ui-state", "plugin-results",
}


def _status_hints(status):
    hints = []
    if not isinstance(status, dict):
        return hints
    if not status.get("enabled", True):
        hints.append(
            "USB debug is disabled (default on boot). Enable it explicitly in the camera menu.")
    if not status.get("attached", True):
        hints.append(
            "status.attached=false: verify dbgbrdg.wlm (debug_bridge) is loaded, GATE.CFG enables Fenestra, "
            "and Developer Mode is enabled in the camera menu.")
    modules = status.get("modules")
    if isinstance(modules, dict) and modules.get("total", 0) == 0:
        hints.append(
            "modules.total=0: verify the card FENESTRA directory contains .wlm modules "
            "and GATE.CFG permits module loading.")
    if not status.get("preimage_ok", True):
        hints.append(
            "preimage_ok=false: firmware preimage mismatch detected; stop controlled writes "
            "and verify C2.01 target inputs.")
    return hints


def _connection_hint(error):
    text = str(error).lower()
    if isinstance(error, PtpError) and error.code == 0x2005:
        return "Camera rejected this PTP operation. Check that the current boot provides the Fenestra FXP2 endpoint."
    if isinstance(error, DebugBridgeError) and error.status == 3 and error.operation == MODULES:
        return "Module details unavailable on this endpoint. Use status for module counts."
    if "read_only_v1" in text:
        return ("Connected endpoint uses read-only protocol v1; remote control and write "
                "commands require protocol v2.")
    if "short debug bridge reply" in text or "reply identity differs" in text:
        return ("USB/PTP reply was incomplete or out of sync; reconnect the camera and close "
                "other apps that may access it.")
    if "status length differs" in text:
        return "Debug bridge status payload size mismatch; confirm C2.01 protocol v1 or v2."
    if "comtypes" in text:
        return "Install Windows host dependencies with: python -m pip install -r requirements-host.txt"
    if "no nikon" in text or "nikon usb" in text or "nikon wpd" in text:
        return "Reconnect the Nikon camera, verify USB/PTP mode, or pass --serial/--device-index."
    if "cfg_win" in text or "configret" in text or "windows portable device" in text:
        return ("Check that the camera is powered on and connected by USB, close other camera apps, "
                "and confirm it appears under Windows Device Manager > Portable Devices.")
    if "permission" in text or "access" in text or "claim" in text:
        return "Close applications that may own the camera and verify OS permission for the PTP interface."
    if "debug bridge" in text or "protocol" in text or "advertise" in text:
        return "Confirm the C2.01 dbgbrdg.wlm (debug_bridge) is loaded and both Fenestra and Developer Mode are enabled."
    return "Run `z63-debug diagnose` and verify the USB connection, selected device and firmware build."


def _read_available_memory():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        state = MEMORYSTATUSEX()
        state.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
            raise OSError("GlobalMemoryStatusEx failed")
        return int(state.ullAvailPhys), int(state.ullTotalPhys)
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        values = {}
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] in ("MemAvailable:", "MemTotal:"):
                values[parts[0]] = int(parts[1]) * 1024
        if "MemAvailable:" in values and "MemTotal:" in values:
            return values["MemAvailable:"], values["MemTotal:"]
    return None, None


def _system_drive_path():
    if sys.platform == "win32":
        drive = os.environ.get("SystemDrive", "C:").rstrip("\\/")
        return drive + os.sep
    return os.sep


def _diagnose_transports(serial, device_index):
    if sys.platform == "darwin" or sys.platform.startswith("linux"):
        from ptp_usb import UsbPtp
        info = {"platform": sys.platform, "bus": "USB", "backend": "pyusb", "hints": []}
        try:
            number = UsbPtp(serial=serial, device_index=device_index).diagnose()
            info.update(ready=True, interface=number, nikon_interfaces=1)
        except Exception as error:
            hint = "Install PyUSB and libusb, then check Nikon USB/PTP mode and device selection."
            info.update(ready=False, error_kind=type(error).__name__, hints=[hint])
        return {"pyusb": info}
    from ptp_wpd import diagnose_wpd
    from ptp_winusb import diagnose_winusb
    reports = {}
    for name, probe in (("wpd", diagnose_wpd), ("winusb", diagnose_winusb)):
        try:
            reports[name] = probe(serial=serial, device_index=device_index)
        except Exception as error:
            reports[name] = {"ready": False, "error": str(error), "hints": [_connection_hint(error)]}
    return reports


def run_doctor(*, serial=None, device_index=None, magpie_usage_path=None,
               disk_path=None, min_ram_gb=6.0, min_disk_gb=50.0,
               max_usage_mb=50.0):
    """Run lightweight read-only host environment checks."""
    import shutil

    warnings = []

    try:
        avail_bytes, total_bytes = _read_available_memory()
    except Exception as error:
        memory = {"status": "unknown", "error": str(error), "threshold_gb": min_ram_gb}
    else:
        if avail_bytes is None:
            memory = {"status": "unknown", "threshold_gb": min_ram_gb}
        else:
            avail_gb = round(avail_bytes / (1024 ** 3), 2)
            total_gb = round(total_bytes / (1024 ** 3), 2) if total_bytes else None
            mem_ok = avail_bytes >= int(min_ram_gb * (1024 ** 3))
            memory = {
                "status": "ok" if mem_ok else "warn",
                "available_bytes": avail_bytes,
                "available_gb": avail_gb,
                "total_gb": total_gb,
                "threshold_gb": min_ram_gb,
            }
            if not mem_ok:
                warnings.append(
                    f"Available memory is {avail_gb} GiB (< {min_ram_gb} GiB threshold); "
                    "close heavy apps before builds or long debug sessions.")

    target_disk = disk_path if disk_path is not None else _system_drive_path()
    try:
        usage = shutil.disk_usage(target_disk)
        free_gb = round(usage.free / (1024 ** 3), 2)
        total_gb = round(usage.total / (1024 ** 3), 2)
        disk_ok = usage.free >= int(min_disk_gb * (1024 ** 3))
        disk = {
            "status": "ok" if disk_ok else "warn",
            "path": str(target_disk),
            "free_bytes": int(usage.free),
            "free_gb": free_gb,
            "total_gb": total_gb,
            "threshold_gb": min_disk_gb,
        }
        if not disk_ok:
            warnings.append(
                f"System disk free space on {target_disk} is {free_gb} GiB "
                f"(< {min_disk_gb} GiB threshold).")
    except OSError as error:
        disk = {
            "status": "unknown",
            "path": str(target_disk),
            "error": str(error),
            "threshold_gb": min_disk_gb,
        }

    usage_path = (Path(magpie_usage_path) if magpie_usage_path is not None
                  else Path.home() / ".config" / "magpie" / "usage.jsonl")
    usage_label = (str(magpie_usage_path) if magpie_usage_path is not None
                   else "~/.config/magpie/usage.jsonl")
    if usage_path.is_file():
        size_bytes = int(usage_path.stat().st_size)
        size_mb = round(size_bytes / (1024 ** 2), 2)
        usage_ok = size_bytes <= int(max_usage_mb * (1024 ** 2))
        magpie_usage = {
            "status": "ok" if usage_ok else "warn",
            "path": usage_label,
            "exists": True,
            "bytes": size_bytes,
            "size_mb": size_mb,
            "threshold_mb": max_usage_mb,
        }
        if not usage_ok:
            warnings.append(
                f"magpie usage.jsonl is {size_mb} MiB (> {max_usage_mb} MiB threshold); "
                "consider rotating or archiving it.")
    else:
        magpie_usage = {
            "status": "ok",
            "path": usage_label,
            "exists": False,
            "bytes": 0,
            "size_mb": 0.0,
            "threshold_mb": max_usage_mb,
        }

    reports = _diagnose_transports(serial, device_index)
    selected = next((k for k, info in reports.items() if info.get("ready")), None)
    backends = {"status": "ok" if selected else "warn", "selected_backend": selected}
    for name, info in reports.items():
        backends[name] = {"ready": bool(info.get("ready")), "backend": info.get("backend"),
                          "nikon_interfaces": info.get("nikon_interfaces", 0),
                          "error": info.get("error") or info.get("error_kind")}
    if not selected:
        warnings.append(
            "No Nikon PTP interface is currently ready; reconnect the camera "
            "or run `diagnose` for detailed backend hints.")

    return {
        "status": "warn" if warnings else "ok",
        "healthy": not warnings,
        "memory": memory,
        "disk": disk,
        "magpie_usage": magpie_usage,
        "backends": backends,
        "warnings": warnings,
    }


def _ansi(text, code):
    return f"\x1b[{code}m{text}\x1b[0m"


def _color_enabled(mode, stream):
    if mode == "always":
        return True
    if mode == "never":
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def _diff_paths(before, after, prefix=""):
    if type(before) is not type(after):
        return [prefix or "root"]
    if isinstance(before, dict):
        paths = []
        for key in sorted(set(before) | set(after)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in before or key not in after:
                paths.append(path)
            else:
                paths.extend(_diff_paths(before[key], after[key], path))
        return paths
    if isinstance(before, list):
        paths = []
        for index in range(max(len(before), len(after))):
            path = f"{prefix}[{index}]" if prefix else f"[{index}]"
            if index >= len(before) or index >= len(after):
                paths.append(path)
            else:
                paths.extend(_diff_paths(before[index], after[index], path))
        return paths
    return [] if before == after else [prefix or "root"]


def _render_watch_diff(previous, current, color):
    before = json.dumps(previous, indent=2, ensure_ascii=False).splitlines()
    after = json.dumps(current, indent=2, ensure_ascii=False).splitlines()
    diff = list(difflib.unified_diff(
        before, after, fromfile="previous", tofile="current", lineterm=""))
    if not diff:
        return "[watch] no changes"
    if not color:
        return "\n".join(diff)
    rendered = []
    for line in diff:
        if line.startswith("+++") or line.startswith("---"):
            rendered.append(line)
        elif line.startswith("+"):
            rendered.append(_ansi(line, 32))
        elif line.startswith("-"):
            rendered.append(_ansi(line, 31))
        elif line.startswith("@@"):
            rendered.append(_ansi(line, 36))
        else:
            rendered.append(line)
    return "\n".join(rendered)


def _render_log(record, color):
    level = int(record["level"])
    line = (f"[log {record['sequence']}] t={record['time_ms']}ms "
            f"level={level} text={json.dumps(record['text'], ensure_ascii=False)}")
    if not color:
        return line
    code = 31 if level >= 3 else 33 if level == 2 else 36
    return _ansi(line, code)


def _run_monitor(args, *, output=None, sleep_fn=None, transport_factory=None):
    """Shared reconnect/streaming loop for watch and tail-log."""
    output = output or sys.stdout
    sleep_fn = sleep_fn or time.sleep
    transport_factory = transport_factory or _open_transport
    color = _color_enabled(args.color, output)
    jsonl_to_stdout = args.jsonl == "-"
    jsonl_file = None
    if jsonl_to_stdout:
        jsonl_file = output
    elif args.jsonl:
        try:
            jsonl_file = Path(args.jsonl).open("x", encoding="utf-8", newline="\n")
        except OSError as error:
            output.write(json.dumps({
                "command": args.command,
                "ok": False,
                "error": {
                    "type": type(error).__name__,
                    "message": str(error),
                    "hint": "Choose a new writable --jsonl path; existing files are preserved.",
                },
            }, indent=2, ensure_ascii=False) + "\n")
            output.flush()
            return 2

    def stream_event(name, **fields):
        payload = {
            "stream": f"z63-debug-{args.command}/v1",
            "event": name,
            "flash_write": False,
            "nvm_write": False,
            "firmware_write": False,
            "nor_write": False,
            "nor_erase": False,
            "nand_write": False,
            "nand_erase": False,
            "arbitrary_memory_write": False,
            **fields,
        }
        if jsonl_file is not None:
            jsonl_file.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
            jsonl_file.flush()
        return payload

    def show(text):
        if jsonl_to_stdout:
            return
        output.write(text + "\n")
        output.flush()

    connection = None
    bridge = None
    connected_before = False
    previous = None
    cursor = args.after
    samples = 0

    def connect_now():
        context = transport_factory(args)
        try:
            transport = context.__enter__()
            client = Client(transport, timeout=min(30.0, max(3.0, args.timeout)))
            candidate = DebugBridgeClient(client)
            hello = candidate.hello()
        except BaseException:
            try:
                context.__exit__(*sys.exc_info())
            except Exception:
                pass
            raise
        return context, candidate, hello

    def close_connection():
        nonlocal connection, bridge
        if connection is not None:
            old = connection
            connection = None
            try:
                old.__exit__(None, None, None)
            except Exception:
                pass
        bridge = None

    try:
        while args.cycles == 0 or samples < args.cycles:
            if bridge is None:
                try:
                    connection, bridge, hello = connect_now()
                except KeyboardInterrupt:
                    raise
                except Exception as error:
                    stream_event("disconnected", reconnect=True, error={
                        "type": type(error).__name__, "message": str(error),
                    }, hint=_connection_hint(error))
                    show(f"[disconnected] {error}; reconnecting")
                    if args.reconnect_delay:
                        sleep_fn(args.reconnect_delay)
                    continue
                stream_event(
                    "connected", reconnected=connected_before,
                    firmware=hello.get("firmware"), payload_limit=hello.get("payload_limit"),
                    model=hello.get("model"))
                prefix = "reconnected" if connected_before else "connected"
                show(f"[{prefix}] {hello.get('model') or 'Z6III'} "
                     f"{hello.get('firmware') or 'unknown firmware'}")
                connected_before = True
            try:
                if args.command == "watch":
                    current = bridge.watch_snapshot()
                    changes = _diff_paths(previous, current) if previous is not None else []
                    samples += 1
                    stream_event("sample", sequence=samples, changes=changes, data=current)
                    if previous is None:
                        show(f"--- watch sample {samples} ---\n" +
                             json.dumps(current, indent=2, ensure_ascii=False))
                    else:
                        show(_render_watch_diff(previous, current, color))
                    previous = current
                else:
                    page = bridge.logs(after=cursor, all_records=True)
                    for record in page["records"]:
                        cursor = max(cursor, record["sequence"])
                        stream_event("log", **record)
                        show(_render_log(record, color))
                    samples += 1
            except KeyboardInterrupt:
                raise
            except Exception as error:
                close_connection()
                stream_event("disconnected", reconnect=True, error={
                    "type": type(error).__name__, "message": str(error),
                }, hint=_connection_hint(error))
                show(f"[disconnected] {error}; reconnecting")
                if args.reconnect_delay:
                    sleep_fn(args.reconnect_delay)
                continue
            if args.cycles and samples >= args.cycles:
                break
            if args.interval:
                sleep_fn(args.interval)
        stream_event("stopped", reason="cycles_complete", cycles=samples)
        show(f"[stopped] cycles={samples}")
        return 0
    except KeyboardInterrupt:
        stream_event("stopped", reason="interrupted", cycles=samples)
        show("[stopped] interrupted")
        return 130
    finally:
        close_connection()
        if jsonl_file is not None and not jsonl_to_stdout:
            try:
                jsonl_file.close()
            except Exception:
                pass


DASHBOARD_SHORTCUTS = {
    "w": "up", "a": "left", "s": "down", "d": "right",
    "o": "ok", "\r": "ok", "\n": "ok", "enter": "ok",
    "m": "menu", "b": "back", "\x08": "back", "\x7f": "back",
    "up": "up", "down": "down", "left": "left", "right": "right",
}
DASHBOARD_COLORS = {
    "OK": 32, "HOLD": 33, "FAIL": 31, "WAIT": 36,
    "MISS": 90, "ERR": 31, "DOWN": 31,
}


def _safe_dashboard_text(text, limit=96):
    cleaned = []
    for char in str(text):
        code = ord(char)
        if char in "\r\n\t":
            cleaned.append({" ": " ", "\r": "\\r", "\n": "\\n", "\t": "\\t"}[char])
        elif char.isprintable():
            cleaned.append(char)
        else:
            cleaned.append(f"\\x{code:02x}" if code < 256 else f"\\u{code:04x}")
    rendered = "".join(cleaned)
    return rendered if len(rendered) <= limit else rendered[:limit - 1] + "…"


def _render_dashboard(snapshot, color, *, error=None, last_action=None, frame=1):
    lines = ["Z6III C2.01 DEBUG DASHBOARD"]
    if snapshot is None:
        connection = "DISCONNECTED"
        detail = error or "waiting for camera"
        head = f"{connection} | {detail}"
        if color:
            connection_text = _ansi(connection, 31)
            head = f"{connection_text} | {_safe_dashboard_text(detail)}"
        lines.append(f"frame {frame} | {head}")
        status = None
        tiles = [{"name": name, "state": "DOWN"} for name in WLM_IDS]
        logs = []
        dropped = 0
    else:
        status = snapshot["status"]
        model = snapshot.get("model") or "Z6III"
        firmware = snapshot.get("firmware") or "unknown firmware"
        connection = "CONNECTED"
        if color:
            connection = _ansi(connection, 32)
        lines.append(
            f"frame {frame} | {connection} | model={_safe_dashboard_text(model, 32)} "
            f"| firmware={_safe_dashboard_text(firmware, 32)}")
        yesno = lambda value: "yes" if value else "no"
        lines.append(
            f"gate: enabled={yesno(status['enabled'])} attached={yesno(status['attached'])} "
            f"writes={yesno(status['write_enabled'])} preimage={yesno(status['preimage_ok'])} "
            f"modules={status['modules']['active']}/{status['modules']['total']} "
            f"logs={status['logs']['cached']} dropped={status['logs']['dropped']}")
        if snapshot.get("health_error"):
            lines.append("health: " + _safe_dashboard_text(snapshot["health_error"], 96))
        tiles = snapshot["wlm"]
        logs = snapshot["logs"]
        dropped = snapshot["log_dropped"]
    lines.append("WLM HEALTH (15)")
    for row in range(0, len(WLM_IDS), 5):
        cells = []
        for tile in tiles[row:row + 5]:
            state = tile["state"]
            cell = f"[{state.center(4)}] {tile['name']:<16}"
            if color:
                cell = _ansi(cell, DASHBOARD_COLORS.get(state, 37))
            cells.append(cell)
        lines.append("  ".join(cells))
    lines.append(
        "KEYS: w=up a=left s=down d=right o/Enter=ok m=menu "
        "b/Backspace=back r=refresh q=quit")
    if last_action:
        lines.append("last action: " + _safe_dashboard_text(last_action, 120))
    if snapshot is None:
        lines.append("RECENT LOGS (unavailable while disconnected)")
    else:
        lines.append(f"RECENT LOGS (showing {len(logs)}, dropped={dropped})")
        if not logs:
            lines.append("  (no cached logs)")
        for record in logs:
            lines.append(
                f"  #{record['sequence']:04d} t={record['time_ms']}ms "
                f"L{record['level']} {_safe_dashboard_text(record['text'], 88)}")
    return "\n".join(lines)


def _dispatch_dashboard_action(bridge, token):
    if token is None:
        return None
    text = token.lower() if isinstance(token, str) else token
    if text == "q":
        return {"action": "quit", "ok": True}
    if text == "r":
        return {"action": "refresh", "ok": True}
    code = DASHBOARD_SHORTCUTS.get(text)
    if code is None:
        return None
    if bridge is None:
        return {"action": "key", "key": code, "ok": False, "error": "disconnected"}
    try:
        acknowledgement = bridge.key(code)
        return {"action": "key", "key": code, "ok": True,
                "mask": acknowledgement["mask"]}
    except Exception as error:
        return {"action": "key", "key": code, "ok": False,
                "error": f"{type(error).__name__}: {error}"}


class _TerminalKeyReader:
    def __init__(self, stream=None):
        self.stream = stream or sys.stdin
        self._msvcrt = None
        self._select = None
        self._termios = None
        self._fd = None
        self._saved = None
        if not getattr(self.stream, "isatty", lambda: False)():
            return
        if os.name == "nt":
            try:
                import msvcrt
                self._msvcrt = msvcrt
            except Exception:
                return
        else:
            try:
                import select
                import termios
                import tty
                self._select = select
                self._termios = termios
                self._fd = self.stream.fileno()
                self._saved = termios.tcgetattr(self._fd)
                tty.setcbreak(self._fd)
            except Exception:
                self._saved = None

    def read(self):
        if self._msvcrt is not None:
            if not self._msvcrt.kbhit():
                return None
            char = self._msvcrt.getwch()
            if char in ("\x00", "\xe0"):
                second = self._msvcrt.getwch()
                return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(second)
            return char
        if self._select is None or self._saved is None:
            return None
        ready, _, _ = self._select.select([self.stream], [], [], 0)
        if not ready:
            return None
        char = self.stream.read(1)
        if char == "\x1b":
            sequence = char
            for _ in range(2):
                ready, _, _ = self._select.select([self.stream], [], [], 0.01)
                if not ready:
                    break
                sequence += self.stream.read(1)
            return {"\x1b[A": "up", "\x1b[B": "down",
                    "\x1b[C": "right", "\x1b[D": "left"}.get(sequence)
        return char

    def close(self):
        if self._termios is not None and self._saved is not None:
            try:
                self._termios.tcsetattr(
                    self._fd, self._termios.TCSADRAIN, self._saved)
            except Exception:
                pass
            self._saved = None


def _run_dashboard(args, *, output=None, sleep_fn=None, transport_factory=None,
                   key_reader=None):
    output = output or sys.stdout
    sleep_fn = sleep_fn or time.sleep
    transport_factory = transport_factory or _open_transport
    color = _color_enabled(args.color, output)
    reader = None if args.once else (key_reader if key_reader is not None
                                    else _TerminalKeyReader())
    live_screen = bool(getattr(output, "isatty", lambda: False)()) and not args.once
    context = None
    bridge = None

    def close_connection():
        nonlocal context, bridge
        if context is not None:
            old = context
            context = None
            try:
                old.__exit__(None, None, None)
            except Exception:
                pass
        bridge = None

    def connect_now():
        nonlocal context, bridge
        candidate_context = transport_factory(args)
        try:
            transport = candidate_context.__enter__()
            client = Client(transport, timeout=min(30.0, max(3.0, args.timeout)))
            candidate = DebugBridgeClient(client)
            hello = candidate.hello()
        except BaseException:
            try:
                candidate_context.__exit__(*sys.exc_info())
            except Exception:
                pass
            raise
        context = candidate_context
        bridge = candidate
        return hello

    if args.once:
        try:
            hello = connect_now()
            snapshot = bridge.dashboard_snapshot(
                model=hello.get("model"), firmware=hello.get("firmware"),
                log_lines=args.log_lines)
            output.write(_render_dashboard(snapshot, color, frame=1) + "\n")
            output.flush()
            return 0
        except Exception as error:
            output.write(_render_dashboard(
                None, color, error=f"{type(error).__name__}: {error}", frame=1) + "\n")
            output.flush()
            return 2
        finally:
            close_connection()

    frame = 0
    cycles = 0
    last_action = None
    last_error = None
    hello = {}
    try:
        if live_screen:
            output.write("\x1b[?1049h\x1b[?25l")
            output.flush()
        while args.cycles == 0 or cycles < args.cycles:
            if bridge is None:
                try:
                    hello = connect_now()
                    last_error = None
                except KeyboardInterrupt:
                    raise
                except Exception as error:
                    frame += 1
                    last_error = f"{type(error).__name__}: {error}"
                    prefix = "\x1b[2J\x1b[H" if live_screen else ""
                    output.write(prefix + _render_dashboard(
                        None, color, error=last_error, last_action=last_action,
                        frame=frame) + "\n")
                    output.flush()
                    token = reader.read() if reader else None
                    action = _dispatch_dashboard_action(None, token)
                    if action and action["action"] == "quit":
                        return 0
                    if args.reconnect_delay:
                        sleep_fn(args.reconnect_delay)
                    continue
            try:
                snapshot = bridge.dashboard_snapshot(
                    model=hello.get("model"), firmware=hello.get("firmware"),
                    log_lines=args.log_lines)
                frame += 1
                cycles += 1
                prefix = "\x1b[2J\x1b[H" if live_screen else ("\n" if frame > 1 else "")
                output.write(prefix + _render_dashboard(
                    snapshot, color, last_action=last_action, frame=frame) + "\n")
                output.flush()
            except KeyboardInterrupt:
                raise
            except Exception as error:
                close_connection()
                frame += 1
                last_error = f"{type(error).__name__}: {error}"
                prefix = "\x1b[2J\x1b[H" if live_screen else ("\n" if frame > 1 else "")
                output.write(prefix + _render_dashboard(
                    None, color, error=last_error, last_action=last_action,
                    frame=frame) + "\n")
                output.flush()
                if args.reconnect_delay:
                    sleep_fn(args.reconnect_delay)
                continue
            token = reader.read() if reader else None
            action = _dispatch_dashboard_action(bridge, token)
            if action:
                if action["action"] == "quit":
                    return 0
                if action["action"] == "key":
                    if action["ok"]:
                        last_action = f"key {action['key']} injected ({action['mask']})"
                    else:
                        last_action = f"key {action['key']} failed: {action['error']}"
                elif action["action"] == "refresh":
                    last_action = "refresh requested"
            if args.cycles and cycles >= args.cycles:
                break
            if args.interval and action is None:
                sleep_fn(args.interval)
        return 0
    except KeyboardInterrupt:
        return 130
    finally:
        if reader is not None:
            reader.close()
        if live_screen:
            output.write("\x1b[?25h\x1b[?1049l")
            output.flush()
        close_connection()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=sorted(FORBIDDEN_COMMANDS | {
        "status", "registers", "read", "modules", "logs", "menu", "trigger",
        "key", "toggle", "run-test", "config-get", "config-set",
        "probe-read", "probe-write", "pipeline", "diagnose", "doctor", "smoke",
        "watch", "tail-log", "dashboard",
        "gate-get", "gate-set", "diag-read", "flag-clear",
        "card-stat", "card-get", "card-put", "card-list", "card-delete",
        "card-backups", "card-rollback", "card-audit",
        "ui-key", "ui-tap", "ui-goto", "ui-state", "plugin-results"}))
    parser.add_argument("--address", type=lambda value: int(value, 0))
    parser.add_argument("--length", type=lambda value: int(value, 0), default=256)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--page-size", type=int, default=8)
    parser.add_argument("--after", type=lambda value: int(value, 0), default=0)
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--all", action="store_true", dest="all_records")
    parser.add_argument("--action", choices=sorted(TRIGGER_ACTIONS), default="selftest")
    parser.add_argument("--no-wait", action="store_true")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--code", choices=sorted(KEY_CODES))
    parser.add_argument("--module")
    parser.add_argument("--state", choices=("on", "off"))
    parser.add_argument("--target", default="all")
    parser.add_argument("--key", type=lambda value: int(value, 0))
    parser.add_argument("--value", type=lambda value: int(value, 0))
    parser.add_argument("--offset", type=lambda value: int(value, 0))
    parser.add_argument("--hex", dest="hex_text")
    parser.add_argument("--feature", default="master",
                        help="gate-get: feature id 1..40 or master; gate-set: 1..40 or master (24/31/32 hard-rejected)")
    parser.add_argument("--persist", action="store_true",
                        help="gate-set: persist change to GATE.CFG")
    parser.add_argument("--dump", action="store_true",
                        help="diag-read: trigger DIAG.TXT export before reading")
    parser.add_argument("--backup", action="store_true",
                        help="flag-clear: back up B_236BBD.FLG to .BAK before delete")
    parser.add_argument("--name", help="card-stat/card-get/card-put/card-delete/card-rollback/card-list/card-backups: path inside A:\\FENESTRA\\")
    parser.add_argument("--input", dest="input_path", type=Path,
                        help="card-put: local source file path")
    parser.add_argument("--x", type=int, help="ui-tap: normalized X (0..10000)")
    parser.add_argument("--y", type=int, help="ui-tap: normalized Y (0..10000)")
    parser.add_argument("--tap-action", choices=sorted(UI_ACTIONS), default="tap",
                        help="ui-tap: tap/press/release")
    parser.add_argument("--page", help="ui-goto: " + "/".join(UI_PAGE_ALIASES) + " or page id")
    parser.add_argument("--json", action="store_true",
                        help="emit deterministic JSON (the default; explicit for wrappers)")
    parser.add_argument("--keys", help="comma-separated whitelist keys for pipeline")
    parser.add_argument("--key-delay", type=float, default=0.2)
    parser.add_argument("--report", type=Path, help="exclusive new JSON report path for pipeline/smoke")
    parser.add_argument("--magpie-usage", type=Path, help="doctor: override magpie usage.jsonl path")
    parser.add_argument("--interval", type=float, default=1.0,
                        help="watch/tail-log polling interval in seconds")
    parser.add_argument("--cycles", type=int, default=0,
                        help="watch/tail-log poll count; 0 runs until Ctrl+C")
    parser.add_argument("--reconnect-delay", type=float, default=1.0,
                        help="delay before reconnecting after an error")
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto",
                        help="ANSI change highlighting for watch/tail-log")
    parser.add_argument("--jsonl", help="exclusive new JSONL stream file, or - for stdout")
    parser.add_argument("--once", action="store_true",
                        help="dashboard: print one static snapshot and exit")
    parser.add_argument("--log-lines", type=int, default=6,
                        help="dashboard: number of recent log records to show")
    parser.add_argument("--serial")
    parser.add_argument("--device-index", type=int)
    parser.add_argument("--detach-kernel-driver", action="store_true")
    args = parser.parse_args(argv)

    refusal = forbidden_command(args.command)
    if refusal is not None:
        print(json.dumps({
            "command": args.command,
            "accepted": False,
            "reason": refusal,
            "flash_write": False,
            "nvm_write": False,
            "firmware_write": False,
            "nor_write": False,
            "nor_erase": False,
            "nand_write": False,
            "nand_erase": False,
            "arbitrary_memory_write": False,
        }, indent=2, ensure_ascii=False))
        return 2

    if args.command == "read":
        if args.address is None or not 0 <= args.address < 1 << 64:
            parser.error("read requires a uint64 --address")
        if args.length < 1 or args.address + args.length > 1 << 64:
            parser.error("read requires positive --length within uint64")
        if args.output is not None and (args.output.exists() or args.output.is_symlink()):
            parser.error("--output must not already exist")
    elif args.command == "card-get":
        if not args.name:
            parser.error("card-get requires --name")
        if args.output is not None and (args.output.exists() or args.output.is_symlink()):
            parser.error("--output must not already exist")
    elif args.command == "card-list":
        if args.name is not None and ("/" in args.name or "\\" in args.name):
            parser.error("card-list --name is a single directory name")
    elif args.command == "card-delete":
        if not args.name:
            parser.error("card-delete requires --name")
    elif args.command == "card-backups":
        if args.output is not None:
            parser.error("--output is not valid with card-backups")
    elif args.command == "card-rollback":
        if not args.name:
            parser.error("card-rollback requires --name")
    elif args.address is not None or args.output is not None:
        parser.error("--address/--output are only valid with read (or --output with card-get)")
    if args.command not in ("modules", "plugin-results") and args.page_size != 8:
        parser.error("--page-size is only valid with modules or plugin-results")
    if args.command not in ("logs", "tail-log") and args.after:
        parser.error("--after is only valid with logs or tail-log")
    if args.command != "logs" and (args.count != 8 or args.all_records):
        parser.error("--count/--all are only valid with logs")
    if args.command in ("logs", "tail-log"):
        if args.after < 0 or args.after >= 1 << 32:
            parser.error("--after must be a uint32 log cursor (0..4294967295)")
        if not 1 <= args.count <= 8:
            parser.error("--count must be 1..8 (use --all to fetch all buffered log records)")
    if args.command in ("modules", "plugin-results") and not 1 <= args.page_size <= 8:
        parser.error("--page-size must be 1..8")
    if args.command != "trigger" and (args.action != "selftest" or args.no_wait):
        parser.error("--action/--no-wait are only valid with trigger")
    if args.command in ("key", "ui-key") and args.code is None:
        parser.error(f"{args.command} requires --code")
    if args.command not in ("key", "ui-key") and args.code is not None:
        parser.error("--code is only valid with key/ui-key")
    if args.command == "toggle":
        if not args.module or args.state is None:
            parser.error("toggle requires --module and --state")
    elif args.command == "gate-set":
        if args.state is None:
            parser.error("gate-set requires --state on|off")
    elif args.command == "pipeline":
        if args.state is not None:
            parser.error("--state is only valid with toggle/gate-set")
    elif args.module is not None or args.state is not None:
        parser.error("--module/--state are only valid with toggle/gate-set")
    if args.command in ("card-stat", "card-get", "card-put") and not args.name:
        parser.error(f"{args.command} requires --name")
    if args.command not in (
            "card-stat", "card-get", "card-put", "card-list",
            "card-delete", "card-backups", "card-rollback") and args.name is not None:
        parser.error("--name is only valid with card-* commands")
    if args.command == "card-put" and (args.input_path is None or not args.input_path.is_file()):
        parser.error("card-put requires an existing --input file")
    if args.command != "card-put" and args.input_path is not None:
        parser.error("--input is only valid with card-put")
    if args.command == "ui-tap" and (args.x is None or args.y is None):
        parser.error("ui-tap requires --x and --y")
    if args.command != "ui-tap" and (args.x is not None or args.y is not None or args.tap_action != "tap"):
        parser.error("--x/--y/--tap-action are only valid with ui-tap")
    if args.command == "ui-goto" and not args.page:
        parser.error("ui-goto requires --page")
    if args.command != "ui-goto" and args.page is not None:
        parser.error("--page is only valid with ui-goto")
    if args.command not in ("gate-get", "gate-set") and args.feature != "master":
        parser.error("--feature is only valid with gate-get/gate-set")
    if args.command != "gate-set" and args.persist:
        parser.error("--persist is only valid with gate-set")
    if args.command != "diag-read" and args.dump:
        parser.error("--dump is only valid with diag-read")
    if args.command != "flag-clear" and args.backup:
        parser.error("--backup is only valid with flag-clear")
    if args.command == "run-test" and not args.target:
        parser.error("run-test --target cannot be empty")
    if args.command != "run-test" and args.target != "all":
        parser.error("--target is only valid with run-test")
    if args.command in ("config-get", "config-set"):
        if args.key is None:
            parser.error(f"{args.command} requires --key")
        if args.command == "config-set" and args.value is None:
            parser.error("config-set requires --value")
    elif args.key is not None or args.value is not None:
        parser.error("--key/--value are only valid with config-get/config-set")
    if args.command in ("probe-read", "probe-write"):
        if args.offset is None:
            parser.error(f"{args.command} requires --offset")
    elif args.offset is not None:
        parser.error("--offset is only valid with probe-read/probe-write")
    if args.command == "probe-write":
        if args.hex_text is None:
            parser.error("probe-write requires --hex")
        try:
            probe_data = bytes.fromhex(args.hex_text)
        except ValueError as error:
            parser.error(f"invalid --hex: {error}")
    elif args.hex_text is not None:
        parser.error("--hex is only valid with probe-write")
    else:
        probe_data = b""
    pipeline_keys = None
    if args.command in ("pipeline", "smoke"):
        if args.report is not None and (args.report.exists() or args.report.is_symlink()):
            parser.error("--report must not already exist")
    elif args.report is not None:
        parser.error("--report is only valid with pipeline or smoke")
    if args.command != "doctor" and args.magpie_usage is not None:
        parser.error("--magpie-usage is only valid with doctor")
    if args.command == "pipeline":
        text = args.keys if args.keys is not None else "menu,right,ok,back"
        pipeline_keys = tuple(part.strip().lower() for part in text.split(",") if part.strip())
        if not pipeline_keys or any(code not in KEY_CODES for code in pipeline_keys):
            parser.error("pipeline --keys must be a non-empty comma-separated whitelist sequence")
        if not 0.0 <= args.key_delay <= 5.0:
            parser.error("--key-delay must be 0..5 seconds")
    else:
        if args.keys is not None:
            parser.error("--keys is only valid with pipeline")
        if args.key_delay != 0.2:
            parser.error("--key-delay is only valid with pipeline")
    is_monitor = args.command in ("watch", "tail-log")
    is_dashboard = args.command == "dashboard"
    if is_monitor or is_dashboard:
        if not 0.0 <= args.interval <= 3600.0:
            parser.error("--interval must be 0..3600 seconds")
        if not 0 <= args.cycles <= 1_000_000_000:
            parser.error("--cycles must be 0..1000000000")
        if not 0.0 <= args.reconnect_delay <= 60.0:
            parser.error("--reconnect-delay must be 0..60 seconds")
        if is_monitor and args.jsonl and args.jsonl != "-":
            stream_path = Path(args.jsonl)
            if stream_path.exists() or stream_path.is_symlink():
                parser.error("--jsonl must not already exist")
        if is_dashboard and args.jsonl is not None:
            parser.error("--jsonl is only valid with watch or tail-log")
    else:
        for value, default, option in (
                (args.interval, 1.0, "--interval"),
                (args.cycles, 0, "--cycles"),
                (args.reconnect_delay, 1.0, "--reconnect-delay"),
                (args.color, "auto", "--color")):
            if value != default:
                parser.error(f"{option} is only valid with watch, tail-log or dashboard")
        if args.jsonl is not None:
            parser.error("--jsonl is only valid with watch or tail-log")
    if is_dashboard:
        if not 1 <= args.log_lines <= 16:
            parser.error("--log-lines must be 1..16")
    else:
        if args.once:
            parser.error("--once is only valid with dashboard")
        if args.log_lines != 6:
            parser.error("--log-lines is only valid with dashboard")
    if not 0 < args.timeout <= 300:
        parser.error("--timeout must be 0..300 seconds")

    if args.command == "doctor":
        result = run_doctor(
            serial=args.serial,
            device_index=args.device_index,
            magpie_usage_path=args.magpie_usage,
        )
        summary = {
            "command": "doctor",
            "ok": True,
            "healthy": bool(result.get("healthy")),
            "read_only": True,
            "command_is_read_only": True,
            "flash_write": False,
            "nvm_write": False,
            "firmware_write": False,
            "nor_write": False,
            "nor_erase": False,
            "nand_write": False,
            "nand_erase": False,
            "arbitrary_memory_write": False,
            "result": result,
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    if args.command == "diagnose":
        from ptp_transport import transport_options
        options = transport_options(
            serial=args.serial,
            device_index=args.device_index,
            detach_kernel_driver=args.detach_kernel_driver,
        )
        reports = _diagnose_transports(options["serial"], options["device_index"])
        selected = next((k for k, info in reports.items() if info.get("ready")), None)
        result = dict(next(iter(reports.values())))
        if "winusb" in reports:
            result["winusb"] = reports["winusb"]
            if not result.get("hints") and reports["winusb"].get("hints"):
                result["hints"] = list(reports["winusb"]["hints"])
        result["selected_backend"] = selected
        result["ready"] = bool(selected)
        summary = {
            "command": "diagnose",
            "ok": bool(result.get("ready")),
            "read_only": True,
            "command_is_read_only": True,
            "flash_write": False,
            "nvm_write": False,
            "firmware_write": False,
            "nor_write": False,
            "nor_erase": False,
            "nand_write": False,
            "nand_erase": False,
            "arbitrary_memory_write": False,
            "result": result,
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0 if summary["ok"] else 2

    if is_monitor:
        return _run_monitor(args)
    if is_dashboard:
        return _run_dashboard(args)

    exit_code = 0
    try:
        with _open_transport(args) as transport:
            client = Client(transport, timeout=min(30.0, max(3.0, args.timeout)))
            bridge = DebugBridgeClient(client)
            hello = bridge.hello()
            if args.command == "status":
                result = bridge.status()
            elif args.command == "registers":
                result = bridge.registers()
            elif args.command == "read":
                data = bridge.read_memory(args.address, args.length)
                result = {
                    "address": f"0x{args.address:016x}",
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "atomic_snapshot": False,
                }
                if args.output is not None:
                    with args.output.open("xb") as stream:
                        stream.write(data)
                    result["output"] = str(args.output.resolve())
                else:
                    result["hex"] = data.hex()
            elif args.command == "modules":
                result = bridge.modules(args.page_size)
            elif args.command == "plugin-results":
                result = bridge.plugin_results(args.page_size)
            elif args.command == "logs":
                result = bridge.logs(args.after, args.count, args.all_records)
            elif args.command == "menu":
                result = bridge.menu()
            elif args.command == "trigger":
                result = bridge.trigger(args.action, not args.no_wait, args.timeout)
            elif args.command == "key":
                result = bridge.key(args.code)
            elif args.command == "toggle":
                result = bridge.toggle(args.module, args.state)
            elif args.command == "run-test":
                result = bridge.run_test(args.target)
            elif args.command == "config-get":
                result = bridge.config_get(args.key)
            elif args.command == "config-set":
                result = bridge.config_set(args.key, args.value)
            elif args.command == "probe-read":
                data = bridge.probe_read(args.offset, args.length)
                result = {
                    "offset": args.offset,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "hex": data.hex(),
                }
            elif args.command == "probe-write":
                result = bridge.probe_write(args.offset, probe_data)
            elif args.command == "gate-get":
                fid = GATE_MASTER if args.feature.lower() == "master" else int(args.feature, 0)
                result = bridge.gate_get(fid)
            elif args.command == "gate-set":
                fid = GATE_MASTER if args.feature.lower() == "master" else int(args.feature, 0)
                result = bridge.gate_set(fid, args.state == "on", persist=args.persist)
            elif args.command == "diag-read":
                result = bridge.diag_read(dump=args.dump)
            elif args.command == "flag-clear":
                result = bridge.flag_clear(backup=args.backup)
            elif args.command == "card-stat":
                result = bridge.card_stat(args.name)
            elif args.command == "card-get":
                data, total = bridge.card_read(args.name)
                result = {
                    "name": args.name,
                    "path": f"A:\\FENESTRA\\{args.name}",
                    "total_bytes": total,
                    "bytes": len(data),
                    "crc32": f"0x{(zlib.crc32(data) & 0xFFFFFFFF):08x}",
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
                if args.output is not None:
                    with args.output.open("xb") as stream:
                        stream.write(data)
                    result["output"] = str(args.output.resolve())
                else:
                    result["hex"] = data.hex()
            elif args.command == "card-put":
                payload = args.input_path.read_bytes()
                result = bridge.card_write(args.name, payload)
            elif args.command == "card-list":
                result = bridge.card_list(args.name or "")
            elif args.command == "card-delete":
                result = bridge.card_delete(args.name)
            elif args.command == "card-backups":
                result = bridge.card_backups(args.name)
            elif args.command == "card-rollback":
                result = bridge.card_rollback(args.name)
            elif args.command == "card-audit":
                result = bridge.card_audit()
            elif args.command in ("ui-key", "ui-tap", "ui-goto"):
                source = bridge.ui_state()
                if not source["live_page"] or source["page_id"] == OBSERVED_USB_PAGE:
                    raise RuntimeError("An interactive menu is required. No UI input sent.")
                if args.command == "ui-key":
                    result = bridge.ui_key(args.code)
                elif args.command == "ui-tap":
                    result = bridge.ui_tap(args.x, args.y, args.tap_action)
                else:
                    result = bridge.ui_goto(args.page)
            elif args.command == "ui-state":
                result = bridge.ui_state()
            elif args.command == "smoke":
                result = bridge.smoke_snapshot()
            else:
                result = bridge.pipeline(
                    pipeline_keys, args.module or "af_overlay", args.key_delay)
            summary = {
                "command": args.command,
                "ok": bool(result.get("ok", True)) if args.command in ("pipeline", "smoke") else True,
                "read_only": bridge.protocol_version == PROTOCOL_VERSION_V1 or args.command == "smoke",
                "protocol": bridge.protocol_version,
                "command_is_read_only": args.command in READ_ONLY_COMMANDS,
                "flash_write": False,
                "nvm_write": False,
                "firmware_write": False,
                "nor_write": False,
                "nor_erase": False,
                "nand_write": False,
                "nand_erase": False,
                "arbitrary_memory_write": False,
                "firmware": hello.get("firmware"),
                "payload_limit": hello.get("payload_limit"),
                "result": result,
            }
            if args.command == "status":
                hints = _status_hints(result)
                if hints:
                    summary["hints"] = hints
            elif args.command == "smoke" and result.get("hints"):
                summary["hints"] = list(result["hints"])
            if hello.get("model"):
                summary["model"] = hello["model"]
            if args.command in ("pipeline", "smoke") and not summary["ok"]:
                exit_code = 2
            if args.report is not None:
                with args.report.open("xb") as stream:
                    stream.write((json.dumps(summary, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        return exit_code
    except Exception as error:
        summary = {
            "command": args.command,
            "ok": False,
            "read_only": False,
            "command_is_read_only": args.command in READ_ONLY_COMMANDS,
            "flash_write": False,
            "nvm_write": False,
            "firmware_write": False,
            "nor_write": False,
            "nor_erase": False,
            "nand_write": False,
            "nand_erase": False,
            "arbitrary_memory_write": False,
            "error": {
                "type": type(error).__name__,
                "message": str(error),
                "hint": _connection_hint(error),
            },
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
