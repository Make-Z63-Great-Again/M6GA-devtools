"""Bounded Z6III diagnostics. No raw log lines or user-selected USB operations."""
import errno
import re
import struct
import time
import zlib
from pathlib import Path

from ptp_client import PtpError
from ptp_contract import NoUsbDevice
from z63_debug_cli import (
    DebugBridgeClient, DebugBridgeError, FS_CHUNK, FS_READ_CHUNK, LOGS,
    PLUGIN_RESULTS, STATUS, STATUS_NAMES, UI_STATE,
)

# Only known, small text records. Never fetch a directory, media, a dump or code.
FILES = {"BOOTDIAG.TXT": 4096, "BOOTREC.TXT": 8192, "GATE.CFG": 24,
         "VIDRATE.CFG": 32, "VIDRATE.LOG": 8192}
LEVELS = (100, 60, 45, 30, 20)
GRADES = ("HQ", "422", "LT", "Proxy")
BRIDGE_BIT = 41
MAX_SAMPLES = 4


def connection_error(exc, fallback, report):
    """Report known USB failures without copying exception text or probing again."""
    if isinstance(exc, (PtpError, OSError)):
        stage = {0x1001: "get_device_info", 0x1002: "open_session", 0x1003: "close_session",
                 0x95e0: "hello", 0x95e1: "submit", 0x95e2: "fetch", 0x95e3: "control"
                 }.get(getattr(exc, "ptp_opcode", None))
        direction = getattr(exc, "usb_direction", None)
        if stage and direction in ("in", "out"):
            report.update(error_stage=stage, usb_direction=direction)
    if isinstance(exc, PtpError):
        return {0x201e: "ptp_session_already_open", 0x2019: "ptp_device_busy",
                0x2005: "ptp_operation_unsupported"}.get(exc.code, fallback)
    if isinstance(exc, NoUsbDevice):
        return "no_usb_device"
    # PyUSB raises an OSError subclass, not the built-in TimeoutError.
    if isinstance(exc, TimeoutError) or (isinstance(exc, OSError) and exc.errno == errno.ETIMEDOUT):
        return "timeout"
    return fallback


class DiagnosticBridge(DebugBridgeClient):
    """Small, bounded read-only subset of FDBG, including its timeout policy."""

    operations = frozenset((STATUS, UI_STATE, LOGS, PLUGIN_RESULTS, FS_READ_CHUNK))
    request_budget = 96
    deadline_seconds = 18

    def __init__(self, client):
        super().__init__(client, max_chunk=FS_CHUNK)
        self.remaining = self.request_budget
        self.deadline = time.monotonic() + self.deadline_seconds

    def _request(self, operation, **kwargs):
        if operation not in self.operations:
            raise DebugBridgeError(5, operation)
        if operation == FS_READ_CHUNK:
            name = kwargs.get("data", b"").decode("ascii")
            if name not in FILES or not 0 < kwargs.get("arg0", 0) <= min(FS_CHUNK, FILES[name]):
                raise DebugBridgeError(5, operation)
        if self.remaining <= 0 or time.monotonic() >= self.deadline:
            raise TimeoutError("diagnostic budget exhausted")
        self.remaining -= 1
        return super()._request(operation, **kwargs)

    def _recover_timed_out_job(self, exc):
        # The interactive CLI may recover or cancel a pending job. An unattended
        # diagnostic never sends a follow-up control command on an uncertain link.
        raise exc


def target_matches(hello):
    model = re.sub("[^a-z0-9]", "", str(hello.get("model", "")).lower())
    return hello.get("firmware") == "C 2.01" and model in ("nikonz6iii", "z6iii")


def _numbers(line, keys):
    fields = dict(re.findall(r"\b([a-z0-9_]+)[= ](\d{1,12})(?=\s|/|$)", line))
    return {key: int(fields[key]) for key in keys if key in fields}


def _boot(data):
    log = data.decode("ascii", errors="replace")
    version = re.match(r"(v\d{1,3}\.\d{1,3}\.\d{1,3}(?:-beta\.\d{1,4})?)\s", log)
    report = _numbers(log, ("cycle", "package_rc", "startup", "journal_rc", "config_rc",
                             "master", "font_rc", "native_ready_mask", "pending_mask", "loader_rc"))
    if version:
        report["log_version"] = version.group(1)
    return report


def analyze(files):
    """Convert untrusted records into typed evidence, never instructions."""
    findings = []
    result = {"boot": _boot(files.get("BOOTDIAG.TXT", b"")), "workers": {}, "takes": []}
    boot = result["boot"]
    for key in ("package_rc", "journal_rc", "config_rc", "font_rc", "loader_rc"):
        if boot.get(key, 0):
            findings.append("boot_" + key)
    if boot.get("master") == 0:
        findings.append("master_off_at_boot")
    raw = files.get("GATE.CFG")
    if raw is not None:
        if len(raw) == 24 and raw[:8] == b"FXGT6\0\0\0" and zlib.crc32(raw[:20]) == int.from_bytes(raw[20:], "little"):
            master, bits = struct.unpack_from("<IQ", raw, 8)
            if master in (0, 1):
                result["gate"] = {"master": bool(master), "bridge_selected": bool(bits & (1 << BRIDGE_BIT))}
                if not master or not result["gate"]["bridge_selected"]:
                    findings.append("bridge_off_in_saved_profile")
            else:
                findings.append("invalid_gate_master")
        else:
            findings.append("unknown_or_invalid_profile")
    record = files.get("BOOTREC.TXT", b"")
    rec = _boot(record)
    if any(k in boot and k in rec and boot[k] != rec[k] for k in ("cycle", "log_version")):
        findings.append("boot_records_disagree")
    for line in record.decode("ascii", "replace").splitlines():
        match = re.match(r"^#\d+ ([a-z0-9_]{1,15}) ", line, re.I)
        if not match:
            continue
        name = match.group(1).lower()
        row = _numbers(line, ("load", "worker", "rc", "rows", "menu"))
        if row.get("worker") == 5 or row.get("load", 0) not in (0, 12) or row.get("menu", 0):
            findings.append("worker_error:" + name)
        # load=12/empty is expected for a worker which has not been requested.
        if row.get("worker") == 0 and row.get("load") == 12:
            row["not_loaded_at_boot"] = True
        result["workers"][name] = row
    cfg = files.get("VIDRATE.CFG")
    if cfg is not None:
        if re.fullmatch(rb"[0-4][0-3]", cfg.strip()):
            result["saved_video"] = {"h265_percent": LEVELS[cfg.strip()[0] - 48],
                                     "prores_grade": GRADES[cfg.strip()[1] - 48]}
        else:
            findings.append("unknown_video_config")
    for line in files.get("VIDRATE.LOG", b"").decode("ascii", "replace").splitlines():
        if not line.startswith("ms "):
            continue
        values = _numbers(line, ("ms", "take", "phase", "h265", "row", "stock", "used", "bits",
                                 "row_applied", "skipped", "prores", "ready", "reason", "seq"))
        if " source poll " in line:
            result["last_rate_poll"] = values
        elif " source copy " in line and values.get("take"):
            result["takes"].append(values)
    result["takes"] = result["takes"][-8:]
    for take in result["takes"]:
        if take.get("skipped") or take.get("row_applied") == 0 and take.get("h265", 100) < 100:
            findings.append("rate_copy_incomplete")
    if "saved_video" in result and result["takes"]:
        if result["takes"][-1].get("h265") != result["saved_video"]["h265_percent"]:
            findings.append("saved_rate_differs_from_last_copy")
    result["findings"] = list(dict.fromkeys(findings))
    result["missing_records"] = [name for name in FILES if name not in files]
    result["limits"] = ["log_version_is_last_boot", "target_is_not_average_bitrate",
                        "boot_worker_status_is_not_live", "no_inference_of_gyro_calibration_or_freeze"]
    return result


def _failure(source, reason):
    return {"source": source, "read_only": True, "ok": False, "error": reason}


def snapshot(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        return _failure("snapshot", "snapshot_unavailable")
    records = {}
    for name, limit in FILES.items():
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            if name == "VIDRATE.LOG":
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - limit))
            data = stream.read(limit + 1)
        if len(data) <= limit:
            records[name] = data
    if not (set(records) & {"BOOTDIAG.TXT", "BOOTREC.TXT", "VIDRATE.LOG"}):
        return _failure("snapshot", "no_diagnostic_records")
    report = analyze(records)
    return {"source": "snapshot", "read_only": True, "ok": True, "report": report}


def _status(bridge):
    # Only retry an explicit BUSY/NOT_READY reply during demand loading. Never
    # submit another operation after a timeout or ambiguous transport failure.
    for attempt in range(4):
        try:
            return bridge.status()
        except DebugBridgeError as exc:
            if exc.status not in (2, 8) or attempt == 3:
                raise
            time.sleep(0.18)


def _optional(name, operation, skipped):
    try:
        return operation()
    except DebugBridgeError as exc:
        if exc.status not in (3, 5, 8, 12):
            raise
        skipped[name] = STATUS_NAMES[exc.status]
        return None


def _read_records(bridge, skipped):
    records = {}
    for name, limit in FILES.items():
        reply = _optional(name, lambda: bridge.card_read(name, max_bytes=limit), skipped)
        if reply is None:
            continue
        data, total = reply
        if total > limit and name == "VIDRATE.LOG":
            reply = _optional(name, lambda: bridge.card_read_range(name, total-limit, limit), skipped)
            if reply is None:
                continue
            data, final = reply
            if total != final or len(data) != limit:
                skipped[name] = "changed_during_read"
                continue
        elif len(data) != total or total > limit:
            skipped[name] = "incomplete_or_oversized"
            continue
        records[name] = data
    return records


def _number_fields(data, names):
    return {key: data[key] for key in names if type(data.get(key)) in (int, bool)}


def _sample(bridge, status, skipped):
    current = _number_fields(status, ("protocol", "enabled", "attached", "preimage_ok", "menu_snapshot_ready"))
    for dest, group, key in (("module_count", "modules", "total"), ("log_drops", "logs", "dropped")):
        value = status.get(group, {}).get(key)
        if type(value) is int and 0 <= value < 1 << 32:
            current[dest] = value
    if status.get("protocol") == 2:
        ui = _optional("ui", bridge.ui_state, skipped)
        if ui:
            current["menu"] = _number_fields(ui, ("menu_installed", "live_page", "master_on", "preimage_ok"))
            if ui.get("live_page") is True:
                current["menu"].update(_number_fields(ui, ("page_id", "selected_row")))
                # UI_STATE + 8 is s->setup.count, even on a different page.
                if type(ui.get("rows")) is int:
                    current["menu"]["setup_rows"] = ui["rows"]
    return current


def _diagnose(bridge, hello, samples, out):
    if not target_matches(hello):
        return "wrong_or_unverified_target"
    skipped = out["unavailable"]
    for i in range(samples):
        if i:
            time.sleep(0.6)
        status = _status(bridge)
        if status.get("protocol") not in (1, 2) or status.get("preimage_ok") is not True:
            return "protocol_or_preimage_failed"
        if status.get("enabled") is not True or status.get("attached") is not True:
            return "bridge_not_ready"
        current = _sample(bridge, status, skipped)
        out["samples"].append(current)
        if current.get("menu", {}).get("preimage_ok") is False:
            return "menu_preimage_failed"
    logs = _optional("logs", lambda: bridge.logs(after=0, count=8, all_records=False), skipped)
    if logs:
        out["log_events"] = [_number_fields(entry, ("sequence", "time_ms", "level"))
                             for entry in logs["records"][:8]]
    if status["protocol"] == 1:
        skipped["extended"] = "legacy_read_only"
        return None
    result = _optional("plugins", bridge.plugin_results, skipped)
    if result:
        out["plugins"] = []
        for item in result["plugins"][:64]:
            name = item.get("file", "")
            if re.fullmatch(r"[a-zA-Z0-9_-]{1,15}(?:[.]wlm)?", name, re.I):
                out["plugins"].append(dict(file=name.lower(), **_number_fields(
                    item, ("stage", "result", "phase", "elapsed_ms", "fail_kind"))))
    out["report"] = analyze(_read_records(bridge, skipped))
    # On the thin Port MODULES supplies only a count. BOOTREC contains historical
    # worker states. Never pass them off as the live plugin list.
    out["plugin_evidence"] = ("plugin_results" if result else
                              "last_boot_only" if out["report"]["workers"] else "unavailable")
    return None


def live(session, args, samples=1):
    if type(samples) is not int or not 1 <= samples <= MAX_SAMPLES:
        return _failure("usb", "invalid_sample_count")
    out = {"source": "usb", "read_only": True, "samples": [], "unavailable": {}, "ok": False}
    try:
        with session(args, bridge_factory=DiagnosticBridge) as (_, _, bridge, hello):
            error = _diagnose(bridge, hello, samples, out)
    except DebugBridgeError as exc:
        error = "bridge_" + STATUS_NAMES.get(exc.status, "error")
    except Exception as exc:
        # Do not echo local paths, camera identity, USB traffic or exception text.
        error = connection_error(exc, "session_interrupted" if out["samples"] else "connection_unavailable", out)
    if error:
        out["error"] = error
    else:
        out["ok"] = True
    return out
