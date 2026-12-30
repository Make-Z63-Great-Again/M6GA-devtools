"""One bounded Z6III menu round. Defaults to a local plan with no USB session."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
import zlib

import camera_debug as debug
import camera_diagnostics as diag
from fenestra_devtools import open_session
import z63_debug_cli as api

FILES = ("BOOTPKG.BIN", "BOOT.BIN", "GATE.CFG", "VIDRATE.CFG")
ROOT = debug.PAGES["fenestra"]
SETUP = debug.PAGES["setup"]
VIDEO = debug.PAGES["video-root"]
ROUTES = {"categories": [[SETUP, 0], [ROOT, 0], [ROOT, 1]],
          "h265": [[VIDEO, 9], [VIDEO, 10]]}
KEYS = frozenset(api.KEY_CODES[n] for n in ("up", "down", "right", "back"))
LIMITS = ["menu_ids_and_cursor_only", "no_live_view_or_recording_test",
          "no_screen_pixels_or_row_labels", "no_stock_format_selection"]


class RoundBridge(debug.InspectBridge):
    """No media, gate changes, card writes, confirmation keys, captures or job replay."""
    operations = frozenset((api.STATUS, api.UI_STATE, api.GATE_GET,
                            api.FS_STAT, api.REMOTE_KEY))
    deadline_seconds = 35
    keys = KEYS

    def _request(self, operation, **kwargs):
        if ((operation == api.REMOTE_KEY and kwargs.get("arg0") not in self.keys)
                or (operation == api.GATE_GET and kwargs.get("arg0") != debug.DEVELOPER_MODE)
                or (operation == api.FS_STAT and kwargs.get("data") not in
                    {name.encode("ascii") for name in FILES})):
            raise api.DebugBridgeError(5, operation)
        return super()._request(operation, **kwargs)


class ProbeBridge(RoundBridge):
    operations = RoundBridge.operations - {api.REMOTE_KEY}


def require(condition, error):
    if not condition:
        raise debug.Stop(error)


def reference(folder):
    expected = {}
    for name in FILES:
        path = folder / name
        limit = diag.FILES.get(name, 8 * 1024 * 1024)
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= limit,
                "bad_reference_" + name)
        data = path.read_bytes()
        expected[name] = dict(exists=True, size=len(data),
                              crc32=f"0x{zlib.crc32(data):08x}",
                              sha256=hashlib.sha256(data).hexdigest())
    config = diag.analyze({name: (folder / name).read_bytes() for name in FILES[2:]})
    require(config.get("gate") == {"master": True, "bridge_selected": True} and
            "saved_video" in config, "invalid_saved_profile")
    return expected, config["saved_video"]


def position(ui):
    return ui.get("page_id"), ui.get("selected_row")


def read_ui(bridge):
    ui = debug._ui(bridge)
    require(ui.get("menu_installed") and ui.get("live_page") and
            all(type(n) is int and 0 <= n <= 65535 for n in position(ui)),
            "need_live_installed_menu")
    return ui


def inspect(bridge, expected, log, stage):
    status = bridge.status()
    debug._check_status(status)
    gate = bridge.gate_get(debug.DEVELOPER_MODE)
    counts = diag._number_fields(status["modules"], ("total", "active"))
    log("status", stage=stage, modules=counts, developer=gate.get("armed"),
        persisted=gate.get("persisted"), dropped=status["logs"]["dropped"],
        bridge_ready=True, menu_ready=status.get("menu_snapshot_ready"))
    require(gate.get("master_on") and gate.get("armed") and gate.get("persisted"),
            "developer_not_saved_or_off")
    require(counts == {"total": 13, "active": 13}, "unexpected_module_counts")
    require(status.get("menu_snapshot_ready"), "menu_not_ready")
    for name in FILES:
        stat = bridge.card_stat(name)
        actual = {key: stat.get(key) for key in expected[name]}
        log("file", stage=stage, name=name, matched=actual == expected[name], **actual)
        require(actual == expected[name], "file_mismatch_" + name)
    first = read_ui(bridge)
    log("ui", stage=stage, **first)
    require(set(first.get("r10_active_bits", [])) == set(debug.PROFILE_BITS), "profile_changed")
    for _ in range(2):
        time.sleep(.15)
        sample = read_ui(bridge)
        log("ui", stage=stage, **sample)
        require(sample == first, "unstable_ui")
    return first, status["logs"]["dropped"]


def route(ui):
    if ui.get("page_id") == api.OBSERVED_USB_PAGE:
        return "usb_display"
    return next((name for name, points in ROUTES.items() if list(position(ui)) in points),
                "unsupported_start")


def step(bridge, state, log, key, target, wanted=None):
    """Send a single key from the verified parent, then wait for two matching reads."""
    require(api.KEY_CODES.get(key) in KEYS, "unsafe_key")
    require(debug._developer(bridge), "developer_off")
    before = read_ui(bridge)
    require(before == state, "menu_changed_before_action")
    debug._menu_identity(before)
    require(before.get("ui_key_confirmed"), "key_not_supported")
    log("intent", action=key, start=position(before), target=[target, wanted])
    accepted = bridge.ui_key(key).get("injected")
    log("ack", action=key, accepted=accepted)
    require(accepted is True, "action_rejected")
    last = None
    for _ in range(12):
        time.sleep(.15)
        after = read_ui(bridge)
        log("observe", action=key, **after)
        if position(after) == position(before) and last is None:
            continue
        actual = debug._menu_identity(after)
        require(actual[0] == target and (wanted is None or actual[1] == wanted),
                "unexpected_page_or_row")
        if last == after:
            log("verified", action=key, actual=actual)
            return after
        require(last is None, "cursor_changed_after_action")
        last = after
    raise debug.Stop("transition_not_confirmed")


def categories(bridge, initial, log):
    # C2.01 setup[0] is the extension link, and root[0:2] are photo/video.
    state = initial
    if state["page_id"] == SETUP:
        require(state.get("setup_rows") == 51, "unexpected_setup_layout")
        state = step(bridge, state, log, "right", ROOT)
    require(state["page_id"] == ROOT and state["selected_row"] in (0, 1),
            "root_cursor_outside_first_pair")
    origin = state["selected_row"]
    for row in (origin, 1 - origin):
        child = ("photo", "video")[row]
        require(position(state) == (ROOT, row), "wrong_category_row")
        state = step(bridge, state, log, "right", debug.PAGES[child])
        state = step(bridge, state, log, "back", ROOT, row)
        state = step(bridge, state, log, ("down", "up")[row], ROOT, 1 - row)
    if initial["page_id"] == SETUP:
        state = step(bridge, state, log, "back", SETUP, 0)
    return state, {"observed_pages": ["fenestra", "photo", "video"]}


def h265(bridge, initial, log, saved):
    # The checked C2.01 projection inserts H.265 at 10, after N-RAW at 9.
    state = initial
    index = diag.LEVELS.index(saved["h265_percent"])
    if initial["selected_row"] == 9:
        state = step(bridge, state, log, "down", VIDEO, 10)
    for _ in range(2):
        state = step(bridge, state, log, "right", debug.PAGES["choices"], index)
        state = step(bridge, state, log, "back", VIDEO, 10)
    if initial["selected_row"] == 9:
        state = step(bridge, state, log, "up", VIDEO, 9)
    return state, {"observed_pages": ["video-root", "choices"], "reopened_row": index}


def run(session, baseline, log, *, execute, start):
    expected, video = reference(baseline)
    log("plan", version=debug.DEBUG_VERSION, execute=execute, start=start,
        allowed_starts=ROUTES, saved_reference=video, limits=LIMITS)
    args = debug.connection_args()
    args.timeout = 6
    factory = RoundBridge if execute else ProbeBridge
    with session(args, bridge_factory=factory) as (transport, _, bridge, hello):
        require(diag.target_matches(hello), "wrong_or_unverified_target")
        log("target", model=hello["model"], firmware=hello["firmware"])
        # Only report two presence flags from the DeviceInfo already read on open.
        # No vendor device-mode command is issued and no serial number is exposed.
        info = getattr(transport, "identity", None)
        operations = info.get("operations") if isinstance(info, dict) else None
        if isinstance(operations, (tuple, list)):
            log("advertised_only", change_camera_mode=0x90C2 in operations,
                change_application_mode=0x9435 in operations)
        initial, dropped = inspect(bridge, expected, log, "before")
        name = route(initial)
        log("route", name=name, position=position(initial), input_enabled=execute and name in ROUTES)
        if not execute:
            return {"probe_only": True, "menu": position(initial), "saved_video": video,
                    "route": name, "actions": 0, "navigation_verified": False}
        require(position(initial) == start, "start_position_changed")
        require(name != "usb_display", "usb_display_no_navigation")
        require(name in ROUTES, "unsupported_start")
        debug._menu_identity(initial)
        if name == "categories":
            state, result = categories(bridge, initial, log)
        else:
            state, result = h265(bridge, initial, log, video)
        require(position(state) == position(initial), "cursor_not_restored")
        final, dropped_after = inspect(bridge, expected, log, "after")
        require(position(final) == position(state), "changed_on_recheck")
        require(dropped == dropped_after, "new_log_drops")
        return dict(result, route=name, initial=position(initial), final=position(final),
                    restored_initial=True, saved_video=video, limits=LIMITS,
                    navigation_verified=True)


def main(argv=None, *, session=open_session):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Verified four-file readback")
    parser.add_argument("--log", type=Path, help="New local JSONL evidence, never overwritten")
    parser.add_argument("--start", type=int, nargs=2, metavar=("PAGE", "ROW"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--probe", action="store_true", help="Read live state without controls")
    group.add_argument("--execute", action="store_true", help="Authorized idle camera only")
    args = parser.parse_args(argv)
    if not (args.execute or args.probe):
        _, video = reference(args.baseline)
        print(json.dumps(dict(dry_run=True, allowed_starts=ROUTES, saved_reference=video, limits=LIMITS)))
        return 0
    if args.log is None or (args.execute and
            (not args.start or any(n < 0 or n > 65535 for n in args.start))):
        parser.error("USB needs a new --log and execution needs --start PAGE ROW")
    with args.log.open("x", encoding="utf-8") as fp:
        actions = 0

        def log(event, **data):
            nonlocal actions
            if event == "intent":
                actions += 1
            row = dict(time=datetime.now(timezone.utc).isoformat(), event=event, **data)
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
            fp.flush()
            if event in ("intent", "complete", "stop"):
                os.fsync(fp.fileno())
        try:
            result = run(session, args.baseline, log, execute=args.execute,
                         start=tuple(args.start or ()))
        except Exception as exc:
            details = {"kind": type(exc).__name__, "attempts": actions, "navigation_verified": False}
            if isinstance(exc, debug.Stop):
                reason = str(exc)
            elif isinstance(exc, api.DebugBridgeError):
                reason = "bridge_" + api.STATUS_NAMES.get(exc.status, "error")
            else:
                reason = diag.connection_error(exc, "incomplete_round", details)
            log("stop", error=reason, **details)
            print(json.dumps(dict(ok=False, error=reason, **details)))
            return 2
        log("complete", **result)
        print(json.dumps(dict(ok=True, **result)))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
