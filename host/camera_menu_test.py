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
ROUTE = ("fenestra", "video", "photo", "fenestra")
TARGETS = frozenset(debug.PAGES[n] for n in ROUTE)
KEYS = frozenset(api.KEY_CODES[n] for n in ("up", "down"))
LIMITS = ["menu_ids_and_cursor_only", "no_live_view_or_recording_test",
          "no_screen_pixels_or_row_labels", "no_stock_format_selection"]


class RoundBridge(debug.InspectBridge):
    """No media, gate changes, card writes, confirmation keys, captures or job replay."""
    operations = frozenset((api.STATUS, api.UI_STATE, api.GATE_GET,
                            api.FS_STAT, api.UI_GOTO, api.REMOTE_KEY))
    deadline_seconds = 35
    keys = KEYS

    def _request(self, operation, **kwargs):
        if ((operation == api.UI_GOTO and kwargs.get("arg0") not in TARGETS)
                or (operation == api.REMOTE_KEY and kwargs.get("arg0") not in self.keys)
                or (operation == api.GATE_GET and kwargs.get("arg0") != debug.DEVELOPER_MODE)
                or (operation == api.FS_STAT and kwargs.get("data") not in
                    {name.encode("ascii") for name in FILES})):
            raise api.DebugBridgeError(5, operation)
        return super()._request(operation, **kwargs)


class MenuOnceBridge(RoundBridge):
    """This round can enqueue MENU exactly once. Never authorize UI_GOTO."""
    operations = RoundBridge.operations - {api.UI_GOTO}
    keys = frozenset((api.KEY_CODES['menu'],))
    menu_sent = False

    def _request(self, operation, **kwargs):
        if operation == api.REMOTE_KEY:
            if self.menu_sent or kwargs.get("arg0") != api.KEY_CODES["menu"]:
                raise api.DebugBridgeError(5, operation)
            self.menu_sent = True
        return super()._request(operation, **kwargs)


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


def move(bridge, state, log, *, page=None, key=None):
    """An absolute, allowlisted page request or one verified adjacent cursor step."""
    require((page is None) != (key is None), "invalid_move")
    require(debug._developer(bridge), "developer_off")
    before = read_ui(bridge)
    require(before == state, "menu_changed_before_action")
    page_id, row = position(before)
    if page is not None:
        debug._menu_identity(before)
        require(page in ROUTE and before.get("ui_goto_confirmed"), "goto_not_supported")
        target = debug.PAGES[page]
        if target == page_id:
            log("already_there", page=page, row=row)
            return before
        action, wanted = "goto", None
    else:
        require(before.get("ui_key_confirmed") and page_id == ROOT and row in (0, 1),
                "not_at_known_cursor_pair")
        require((row, key) in ((0, "down"), (1, "up")), "unsafe_key")
        target, action, wanted = ROOT, key, 1 - row
    log("intent", action=action, start=[page_id, row], target=[target, wanted])
    if page is not None:
        reply = bridge.ui_goto(target)
        accepted = reply.get("accepted") and reply.get("preimage_ok")
    else:
        accepted = bridge.ui_key(key).get("injected")
    log("ack", action=action, accepted=accepted)
    require(accepted is True, "action_rejected")
    last = None
    # An acknowledgement is not proof. Only poll state, never repeat an action.
    for _ in range(12):
        time.sleep(.15)
        after = read_ui(bridge)
        log("observe", action=action, **after)
        actual = position(after)
        if actual == (page_id, row) and last is None:
            continue
        require(actual[0] == target and (wanted is None or actual[1] == wanted),
                "unexpected_page_or_row")
        if last == after:
            log("verified", action=action, actual=actual)
            return after
        require(last is None, "cursor_changed_after_action")
        last = after
    raise debug.Stop("transition_not_confirmed")


def menu_once(bridge, initial, expected, dropped, log):
    """Observe one physical-style MENU event, without guessing a destination."""
    require(position(initial) == (1628, 0), "wrong_entry_state")
    require(initial.get("ui_key_confirmed") and debug._developer(bridge), "menu_key_not_allowed")
    require(read_ui(bridge) == initial, "menu_changed_before_action")
    log("intent", action="menu", start=position(initial), max_actions=1)
    reply = bridge.ui_key("menu")
    log("ack", action="menu", accepted=reply.get("injected"))
    require(reply.get("injected") is True, "action_rejected")
    observed = None
    for _ in range(12):
        time.sleep(.2)
        current = debug._ui(bridge)
        log("observe", action="menu", **current)
        if current == observed and position(current) != position(initial):
            break
        observed = current
    # No further controls, including on timeouts or unexpected pages.
    final, final_drops = inspect(bridge, expected, log, "after")
    require(final_drops == dropped, "new_log_drops")
    require(final == current, "unstable_after_menu")
    changed = position(final) != position(initial)
    log("entry_result", changed=changed, supported=final.get("page") in debug.PAGES,
        final=position(final))
    require(changed, "menu_ack_no_transition")
    debug._menu_identity(final)
    return dict(initial=position(initial), final=position(final), actions=["menu"],
                reached=final["page"], limits=LIMITS)


def run(session, baseline, log, *, execute, start, entry=False):
    expected, video = reference(baseline)
    log("plan", version=debug.DEBUG_VERSION, execute=execute or entry, start=start,
        go=list(ROUTE) if execute else [], keys="menu_once" if entry else
        ("one adjacent pair on extension root" if execute else "none"),
        saved_reference=video, limits=LIMITS)
    args = debug.connection_args()
    args.timeout = 6
    factory = MenuOnceBridge if entry else RoundBridge
    with session(args, bridge_factory=factory) as (_, _, bridge, hello):
        require(diag.target_matches(hello), "wrong_or_unverified_target")
        log("target", model=hello["model"], firmware=hello["firmware"])
        initial, dropped = inspect(bridge, expected, log, "before")
        if entry:
            return menu_once(bridge, initial, expected, dropped, log)
        if not execute:
            return {"probe_only": True, "menu": position(initial), "saved_video": video}
        require(position(initial) == start, "start_position_changed")
        debug._menu_identity(initial)
        state = initial
        for name in ROUTE:
            state = move(bridge, state, log, page=name)
        home = state
        require(home["selected_row"] in (0, 1), "root_cursor_outside_first_pair")
        keys = ("down", "up") if home["selected_row"] == 0 else ("up", "down")
        for key in keys:
            state = move(bridge, state, log, key=key)
        require(position(state) == position(home), "cursor_not_restored")
        if initial["page_id"] in TARGETS and initial["page_id"] != ROOT:
            state = move(bridge, state, log, page=initial["page"])
        final, dropped_after = inspect(bridge, expected, log, "after")
        require(position(final) == position(state), "changed_on_recheck")
        require(dropped == dropped_after, "new_log_drops")
        return {"initial": position(initial), "final": position(final),
                "restored_initial": position(final) == position(initial),
                "root_cursor_restored": True, "saved_video": video,
                "verified_pages": list(dict.fromkeys(ROUTE)), "limits": LIMITS}


def main(argv=None, *, session=open_session):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Verified four-file readback")
    parser.add_argument("--log", type=Path, help="New local JSONL evidence, never overwritten")
    parser.add_argument("--start", type=int, nargs=2, metavar=("PAGE", "ROW"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--probe", action="store_true", help="Read live state without controls")
    group.add_argument("--execute", action="store_true", help="Authorized idle camera only")
    group.add_argument("--menu-once", action="store_true",
                       help="Explicitly authorized idle USB display at 1628/0. MENU once, then read-only.")
    args = parser.parse_args(argv)
    if not (args.execute or args.probe or args.menu_once):
        _, video = reference(args.baseline)
        print(json.dumps(dict(dry_run=True, route=ROUTE, saved_reference=video, limits=LIMITS)))
        return 0
    if args.log is None or (args.execute and
            (not args.start or any(n < 0 or n > 65535 for n in args.start))):
        parser.error("USB needs a new --log and execution needs --start PAGE ROW")
    with args.log.open("x", encoding="utf-8") as fp:
        def log(event, **data):
            row = dict(time=datetime.now(timezone.utc).isoformat(), event=event, **data)
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
            fp.flush()
            if event in ("intent", "complete", "stop"):
                os.fsync(fp.fileno())
        try:
            result = run(session, args.baseline, log, execute=args.execute,
                         start=(1628, 0) if args.menu_once else tuple(args.start or ()), entry=args.menu_once)
        except Exception as exc:
            details = {"kind": type(exc).__name__}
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
