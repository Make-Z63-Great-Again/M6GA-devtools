"""Interactive Z6III C2.01 diagnostics. No USB connection on import.

Use the shipped bridge API for each operation. No text-to-command dispatch, file
deployment, arbitrary addresses or controls that bypass a physical camera gate.
"""
import hashlib
from io import BytesIO
import re
import time
from types import SimpleNamespace

import camera_diagnostics as diag
import z63_debug_cli as api

# The FXGT6 bits identify the 13 items in the R10 testing profile. The separate
# GATE_GET feature codes below are not the same thing as catalog bit positions.
PROFILE_BITS = {"cfgmenu": 1, "dbgbrdg": 41, "facereg": 43, "gyroside": 4, "langsw": 48,
                "nlog_nr": 39, "nrawtier": 7, "phottool": 24, "rawprec": 38, "safefmt": 31,
                "theme": 51, "vidrate": 52, "vorient": 53}
FEATURES = {"gyroside": 5, "nrawtier": 8, "phottool": 21, "rawprec": 39, "nlog_nr": 40}
DEVELOPER_MODE = 24
PAGES = {**{name: row[0] for name, row in api.MENU_PAGES.items()},
         "debug": 0x7018, "plugin-page": 0x7014, "choices": 0x7015,
         "quality": 43, "video-root": 0x10a, "file-type": 0x116, "tone": 0x117}
DIRECT = frozenset(api.MENU_PAGES) | {"debug"}
PAGE_NAMES = {code: name for name, code in PAGES.items()}
INFO_FILES = ("BOOT.BIN", "BOOTPKG.BIN", *diag.FILES, "DIAG.TXT")
DEBUG_VERSION = "R11.7"


class InspectBridge(diag.DiagnosticBridge):
    operations = diag.DiagnosticBridge.operations | {api.GATE_GET, api.MENU, api.FS_STAT,
                                                      api.CONFIG_GET, api.FS_CAPS, api.SCREENSHOT}

    def negotiate_fs_chunk(self, target=None):
        # A new screenshot session may need the Port to grow its buffers.
        # It must wait for this exact FS_CAPS job to have been released.
        client = self.client
        if (target != api.SCREENSHOT_MAX_CHUNK or not client.control_available or
                not client.session or client.pending is not None):
            return super().negotiate_fs_chunk(target)
        session, previous = client.session, client.last_id
        self.fs_caps = None
        grant = super().negotiate_fs_chunk(target)
        if (grant != api.FS_CHUNK or client.pending is not None or client.session != session or
                client.last_id != previous + 1 or self.fs_caps != {
                    "max_chunk": api.FS_CHUNK, "granted_chunk": api.FS_CHUNK,
                    "ptp_payload_limit": 0, "flags": 0, "unbounded_read": False}):
            return grant
        job = client.last_id
        reply = client.release(job)
        if reply != dict(request_id=job, state=5, cancel_requested=False,
                         response_bytes=0, terminal=True):
            raise ValueError("unexpected FS_CAPS release")
        time.sleep(0.15)
        if client.pending is not None or client.session != session or client.last_id != job:
            raise Stop("session_changed_after_caps")
        # One follow-up capacity check only. No capture has been sent yet.
        self.fs_caps = None
        return super().negotiate_fs_chunk(target)

    def _request(self, operation, **kwargs):
        if operation == api.FS_STAT and kwargs.get("data", b"").decode("ascii") not in INFO_FILES:
            raise api.DebugBridgeError(5, operation)
        return super()._request(operation, **kwargs)


class ControlBridge(InspectBridge):
    operations = InspectBridge.operations | {api.UI_GOTO, api.REMOTE_KEY, api.TRIGGER,
                                              api.PROBE_READ, api.PROBE_WRITE, api.CONFIG_SET,
                                              api.GATE_SET}

    def _request(self, operation, **kwargs):
        if operation == api.GATE_SET and (kwargs.get("arg0") not in FEATURES.values()
                                          or kwargs.get("arg1") not in (0, 1)):
            raise api.DebugBridgeError(5, operation)
        return super()._request(operation, **kwargs)


class Stop(Exception):
    """Fixed, public error codes. Do not return exception text from the transport."""


def connection_args():
    return SimpleNamespace(timeout=2.5, serial=None, device_index=None,
                           detach_kernel_driver=False, usbip=None, no_fenestra=False)


def _check_status(status):
    if status.get("protocol") != 2:
        raise Stop("requires_fdbg_v2")
    if status.get("preimage_ok") is not True:
        raise Stop("preimage_failed")
    if status.get("enabled") is not True or status.get("attached") is not True:
        raise Stop("bridge_not_ready")


def _ui(bridge):
    value = bridge.ui_state()
    if value.get("preimage_ok") is not True or value.get("master_on") is not True:
        raise Stop("ui_or_master_not_ready")
    state = diag._number_fields(value, ("live_page", "menu_installed", "ui_key_confirmed",
                                        "ui_goto_confirmed", "ui_tap_confirmed"))
    if value.get("live_page") is True:
        state.update(diag._number_fields(value, ("page_id", "selected_row")))
        # 0x7019 is the real Other Features page. Unknown stock IDs must never
        # inherit its identity or become valid sources for menu key actions.
        state["page"] = PAGE_NAMES.get(state.get("page_id"), "unmapped")
        if state.get("page_id") == api.OBSERVED_USB_PAGE:
            state["context"] = "usb_indicator_observed"
        if type(value.get("rows")) is int:
            state["setup_rows"] = value["rows"]
    mask = value.get("armed_mask", "")
    if re.fullmatch("0x[0-9a-fA-F]{1,16}", mask):
        state["r10_active_bits"] = [k for k, bit in PROFILE_BITS.items() if int(mask, 16) & (1 << bit)]
    return state


def _developer(bridge):
    gate = bridge.gate_get(DEVELOPER_MODE)
    return gate.get("armed") is True and gate.get("master_on") is True


def _require_developer(bridge):
    if not _developer(bridge):
        raise Stop("enable_developer_mode_on_camera")


def _menu_identity(ui):
    if (not ui.get("live_page") or ui.get("page") not in PAGES or
            PAGES[ui["page"]] != ui.get("page_id") or type(ui.get("selected_row")) is not int):
        raise Stop("need_live_supported_menu")
    return ui["page_id"], ui["selected_row"]


def _inspect(bridge, status, report, detail):
    report.update(menu=_ui(bridge), developer_mode=_developer(bridge))
    report["module_counts"] = diag._number_fields(status["modules"], ("total",))
    report["bridge_log"] = diag._number_fields(status["logs"], ("cached", "dropped"))
    if detail == "permissions":
        return
    skipped = report["unavailable"]
    if detail in ("features", "all"):
        report["features"] = {}
        for name, code in FEATURES.items():
            gate = diag._optional(name, lambda: bridge.gate_get(code), skipped)
            if gate:
                report["features"][name] = diag._number_fields(gate, ("armed", "visible", "persisted"))
    if detail in ("files", "all"):
        report["files"] = {}
        for name in INFO_FILES:
            row = diag._optional(name, lambda: bridge.card_stat(name), skipped)
            if row:
                info = diag._number_fields(row, ("exists", "size"))
                digest = row.get("sha256", "")
                if re.fullmatch("[0-9a-f]{64}", digest) and int(digest, 16):
                    info["reported_sha256"] = digest
                report["files"][name] = info
    if detail in ("ram", "all"):
        report["debug_slots"] = []
        for key in range(8):
            slot = diag._optional("debug_config", lambda: bridge.config_get(key), skipped)
            if not slot:
                break
            descriptor = diag._number_fields(slot, ("key", "value", "writable"))
            descriptor.setdefault("writable", None)
            report["debug_slots"].append(descriptor)


def _trace(bridge, status, report, count, interval_ms):
    report["samples"] = []
    start = time.monotonic()
    for i in range(count):
        if i:
            time.sleep(interval_ms / 1000)
            status = diag._status(bridge)
            _check_status(status)
        sample = {"elapsed_ms": round((time.monotonic() - start) * 1000),
                  "menu": _ui(bridge),
                  "logs": diag._number_fields(status["logs"], ("cached", "dropped")),
                  "modules": diag._number_fields(status["modules"], ("total",))}
        report["samples"].append(sample)
    report["menu_transitions"] = sum(a["menu"] != b["menu"]
                                      for a, b in zip(report["samples"], report["samples"][1:]))
    report["limits"] = ["unchanged_menu_does_not_prove_freeze", "elapsed_time_includes_usb"]


def _capture(bridge, report):
    _require_developer(bridge)
    before = _ui(bridge)
    expected = _menu_identity(before)
    frame = bridge.screenshot(timeout=8.0)
    if ((frame["page_id"], frame["selected_row"]) != expected or
            _menu_identity(_ui(bridge)) != expected):
        raise Stop("menu_changed_during_capture")
    from menu_screen import decode_screenshot
    image = decode_screenshot(frame["data"], frame["width"], frame["height"])
    png = BytesIO()
    image.save(png, format="PNG")
    report.update(menu=before, width=image.width, height=image.height,
                  png_sha256=hashlib.sha256(png.getvalue()).hexdigest(), png=png.getvalue())


def plan(steps):
    """Compile a checked action:page:row script before USB is opened."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
        raise Stop("need_1_to_12_steps")
    commands = []
    for raw in steps:
        if not isinstance(raw, str) or len(raw) > 50:
            raise Stop("invalid_menu_step")
        match = re.fullmatch(r"([a-z]+):([a-z-]+):([0-9]{1,4})", raw)
        if not match:
            raise Stop("invalid_menu_step")
        action, name, number = match.groups()
        closing = name == "closed" and action in ("back", "menu") and number == "0"
        if closing and len(commands) + 1 != len(steps):
            raise Stop("menu_close_must_be_last")
        if (name not in PAGES and not closing) or action not in {*api.KEY_CODES, "goto", "expect"}:
            raise Stop("unknown_action_or_page")
        if action == "goto" and name not in DIRECT:
            raise Stop("no_direct_jump_to_stock_or_shared_page")
        if action in api.KEY_CODES:
            if not commands:
                raise Stop("require_starting_menu_position")
            if action in ("ok", "right") and commands[-1][1] in ("setup", "system", "debug"):
                raise Stop("protected_settings_page")
        commands.append((action, name, int(number)))
    return commands


def _navigate(bridge, report, commands):
    report["steps"] = []
    previous = None
    if any(cmd[0] != "expect" for cmd in commands):
        _require_developer(bridge)
    for action, name, row in commands:
        current = _ui(bridge)
        if previous is not None and _menu_identity(current) != previous:
            raise Stop("menu_changed_before_action")
        target = (PAGES.get(name), row)
        step = {"action": action, "page": name, "row": row, "matched": False}
        report["steps"].append(step)
        if action == "goto":
            _menu_identity(current)
            if not current.get("ui_goto_confirmed"):
                raise Stop("goto_not_supported")
            report["unverified_action"] = action
            reply = bridge.ui_goto(PAGES[name])
            if not reply["accepted"] or not reply["preimage_ok"]:
                raise Stop("goto_not_accepted")
        elif action != "expect":
            if not current.get("ui_key_confirmed"):
                raise Stop("key_not_supported")
            report["unverified_action"] = action
            if not bridge.ui_key(action).get("injected"):
                raise Stop("key_not_accepted")
        # Acknowledge a key exactly once. Only read UI_STATE while the page settles.
        for _ in range(1 if action == "expect" else 6):
            if action != "expect":
                time.sleep(0.12)
                current = _ui(bridge)
            if name == "closed" and current.get("live_page") is False:
                report["limit"] = "no_menu_page_does_not_verify_preview_pixels"
                break
            if (current.get("live_page") and
                    (current.get("page_id"), current.get("selected_row")) == target):
                break
        else:
            step["observed"] = current
            raise Stop("menu_position_mismatch")
        step["matched"] = True
        previous = target
        report.pop("unverified_action", None)
    report["menu"] = current


def _feature(bridge, report, feature, expected, enabled):
    _require_developer(bridge)
    fid = FEATURES[feature]
    before = bridge.gate_get(fid)
    report.update(feature=feature, before=before["armed"], requested=enabled,
                  storage="may_be_saved_by_camera")
    if not before["visible"] or before["armed"] is not expected:
        raise Stop("feature_changed_or_not_visible")
    if expected is enabled:
        report.update(changed=False, after=expected)
        return
    report["unverified_action"] = "feature_change"
    ack = bridge.gate_set(fid, enabled, persist=False)
    after = bridge.gate_get(fid)
    if ack["armed"] is not enabled or after["armed"] is not enabled:
        raise Stop("feature_readback_mismatch")
    report.update(changed=True, after=enabled, saved_bit=after["persisted"])
    del report["unverified_action"]


def _test(bridge, report, action):
    if action in ("selftest", "ui-refresh"):
        report["unverified_action"] = action
        data = bridge.trigger(action, timeout=2)
        if not data["completed"] or data["result"] != 0:
            raise Stop("trigger_failed")
        report.update(completed=True, sequence=data["sequence"], scope="bridge_ack_only")
    else:
        _require_developer(bridge)
        # A fixed 16-byte scratchpad only. Do not expose its previous contents.
        before = bridge.probe_read(0, 16)
        marker = bytes(v ^ 0x5a for v in before)
        report["unverified_action"] = "scratch_buffer"
        bridge.probe_write(0, marker)
        bridge.probe_write(0, before)
        if bridge.probe_read(0, 16) != before:
            raise Stop("probe_restore_mismatch")
        report.update(bytes=16, verified=True, restored=True, scope="debug_scratch_only")
    report.pop("unverified_action", None)


def _config(bridge, report, slot, expected, value):
    _require_developer(bridge)
    before = bridge.config_get(slot)
    report.update(slot=slot, before=before["value"], requested=value, storage="debug_ram")
    if before.get("writable") is None:
        raise Stop("slot_permission_unreported")
    if before["value"] != expected or before["writable"] is not True or not before.get("present", True):
        raise Stop("slot_changed_or_protected")
    if expected != value:
        report["unverified_action"] = "debug_ram_slot"
        bridge.config_set(slot, value)
    after = bridge.config_get(slot)
    if after["value"] != value:
        raise Stop("slot_readback_mismatch")
    report.update(after=after["value"], changed=expected != value)
    report.pop("unverified_action", None)


def execute(session, operation, **opts):
    """Validate all arguments before opening a transport, including multi-step plans."""
    report = {"ok": False, "operation": operation, "source": "usb", "unavailable": {}}
    try:
        controls = {"menu", "feature", "test", "config"}
        report["read_only"] = operation not in controls
        if operation == "menu":
            commands = plan(opts["steps"])
        elif operation == "inspect":
            if opts["detail"] not in ("permissions", "features", "files", "ram", "all"):
                raise Stop("invalid_inspection")
        elif operation == "trace":
            count, interval = opts["count"], opts["interval_ms"]
            if type(count) is not int or not 2 <= count <= 24 or type(interval) is not int or not 150 <= interval <= 1000 or (count-1)*interval > 10000:
                raise Stop("invalid_trace_window")
        elif operation == "feature":
            if opts["feature"] not in FEATURES or any(type(opts[k]) is not bool for k in ("expected", "enabled")):
                raise Stop("invalid_feature_request")
        elif operation == "config":
            if any(type(opts[k]) is not int or not 0 <= opts[k] < n for k, n in
                   (("slot", 8), ("value", 1 << 32), ("expected", 1 << 32))):
                raise Stop("invalid_debug_slot")
        elif operation == "test":
            if opts["action"] not in ("selftest", "ui-refresh", "loopback"):
                raise Stop("invalid_test")
        elif operation != "screen":
            raise Stop("unknown_operation")
        with session(connection_args(), bridge_factory=ControlBridge if operation in controls else InspectBridge) as (_, _, bridge, hello):
            if not diag.target_matches(hello):
                raise Stop("wrong_or_unverified_target")
            status = diag._status(bridge)
            _check_status(status)
            if operation == "inspect":
                _inspect(bridge, status, report, **opts)
            elif operation == "trace":
                _trace(bridge, status, report, **opts)
            elif operation == "screen":
                _capture(bridge, report)
            elif operation == "menu":
                _navigate(bridge, report, commands)
            elif operation == "feature":
                _feature(bridge, report, **opts)
            elif operation == "config":
                _config(bridge, report, **opts)
            elif operation == "test":
                _test(bridge, report, **opts)
        report["ok"] = True
    except Stop as exc:
        report["error"] = str(exc)
    except api.DebugBridgeError as exc:
        report["error"] = "bridge_" + api.STATUS_NAMES.get(exc.status, "error")
    except (OSError, RuntimeError) as exc:
        report["error"] = diag.connection_error(exc, "connection_unavailable_or_interrupted", report)
    except Exception:
        report["error"] = "invalid_or_incomplete_reply"
    if not report["ok"]:
        report.pop("png", None)
        if "unverified_action" in report:
            report["stop"] = "inspect_before_any_further_action"
    return report
