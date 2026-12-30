"""Fenestra Z6III DevTools: card access, deployment and controlled menu checks.

Importing this module never opens a camera. Requests are explicit CLI commands
that speak standard PTP/MTP reads and the camera's fail-closed FDBG v2 card FS.
"""
import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import time
import zlib

from ptp_client import Client, PtpError
from z63_debug_cli import (
    BRIDGE_OPERATION, DebugBridgeClient, DebugBridgeError,
    _connection_hint,
    FS_CHUNK, FS_MAX_FILE_BYTES, FS_MAX_TOTAL_BYTES,
    MENU_PAGES, OBSERVED_USB_PAGE, parse_ui_page, validate_card_name, validate_card_read_path,
)
from fenestra_card_ptp import (
    CardPtpError, DEFAULT_CHUNK, MAX_STANDARD_OBJECT, StandardCardReader,
    safe_output_path,
)

REQUIRED_PROTOCOL = 2
BRIDGE_FEATURE_ID = 24
CARD_WRITE_FEATURE_ID = 31


def _json_bytes(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _write_json(path, document):
    if path is None:
        return
    target = Path(path)
    if target.is_symlink():
        raise ValueError("state path must not be a symlink")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, target)


def _read_json(path):
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise ValueError("state file is missing or is a symlink")
    return json.loads(target.read_text(encoding="utf-8"))


@contextmanager
def open_session(args, *, require_bridge=True, bridge_factory=None):
    stack = ExitStack()
    timeout = 10.0 if args.timeout is None else args.timeout
    timeout_ms = int(timeout * 1000)
    if not 1 <= timeout_ms <= 300000:
        raise ValueError("timeout must be between 0.001 and 300 seconds")
    standard_only = not require_bridge and args.no_fenestra
    try:
        if getattr(args, "usbip", None):
            from ptp_usbip import UsbIpPtp
            transport = stack.enter_context(UsbIpPtp(
                args.usbip, timeout_ms=timeout_ms, wait_for_boot=args.timeout is None))
        else:
            from ptp_contract import NoUsbDevice
            from ptp_transport import open_transport
            deadline = time.monotonic() + timeout
            while True:
                try:
                    transport = stack.enter_context(open_transport(
                        serial=args.serial,
                        device_index=args.device_index,
                        timeout_ms=timeout_ms if args.timeout is not None else None,
                        detach_kernel_driver=args.detach_kernel_driver,
                    ))
                    break
                except NoUsbDevice:
                    # Only a standard read may wait for a device to appear.
                    remaining = deadline - time.monotonic()
                    if not standard_only or remaining <= 0:
                        raise
                    time.sleep(min(0.25, remaining))
                    if time.monotonic() >= deadline:
                        raise
        if standard_only:
            yield transport, None, None, None
            return
        client = Client(transport, timeout=min(300.0, max(3.0, timeout)))
        hello = client.hello()
        bridge = None
        if client.capabilities & (1 << (BRIDGE_OPERATION - 1)):
            bridge = (bridge_factory or DebugBridgeClient)(client)
        elif require_bridge:
            raise RuntimeError(
                "endpoint does not advertise FDBG card operations (op 10); "
                "v0.4.0-alpha.3 exposes core PTP ops only and alpha.4 requires "
                "dbgbrdg.wlm (debug_bridge) loaded and enabled (use "
                "ptp_client.py hello/identity/status or "
                "read-all --no-fenestra)"
            )
        yield transport, client, bridge, hello
    finally:
        stack.close()


def _status_document(bridge):
    status = bridge.status()
    if status.get("protocol") != REQUIRED_PROTOCOL:
        raise RuntimeError(f"FDBG v2 required, endpoint reports {status.get('protocol')}")
    return status


def _gate_or_none(bridge, feature_id):
    try:
        return bridge.gate_get(feature_id)
    except (DebugBridgeError, ValueError):
        return None


def _download_fenestra(bridge, name, dest, stat, *, force=False):
    if dest.is_symlink():
        raise CardPtpError(f"refusing symlink destination: {dest}")
    part = dest.with_name(dest.name + ".part")
    if part.is_symlink():
        raise CardPtpError(f"refusing symlink partial file: {part}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = int(stat["size"])
    expected_sha = str(stat["sha256"]).lower()
    if dest.exists() and not force:
        if dest.stat().st_size == size and _sha256_file(dest) == expected_sha:
            return {"path": str(dest.resolve()), "bytes": size, "sha256": expected_sha,
                    "resumed": False, "skipped": True, "mode": "existing"}
    offset = part.stat().st_size if part.exists() else 0
    if offset > size:
        offset = 0
    resumed = offset > 0
    if offset == 0 and part.exists():
        part.unlink()
    digest = hashlib.sha256()
    if offset:
        with part.open("rb") as stream:
            while True:
                block = stream.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
    with part.open("ab" if resumed else "wb") as stream:
        if hasattr(bridge, "card_read_stream"):
            def _write_chunk(chunk):
                nonlocal offset
                stream.write(chunk)
                digest.update(chunk)
                offset += len(chunk)

            _written, total = bridge.card_read_stream(name, _write_chunk, offset, size - offset)
            if total != size:
                raise CardPtpError("FENESTRA read total changed")
        else:
            while offset < size:
                block, total = bridge.card_read_range(name, offset, size - offset)
                if total != size:
                    raise CardPtpError("FENESTRA read total changed")
                if not block:
                    break
                stream.write(block)
                digest.update(block)
                offset += len(block)
    final_size = part.stat().st_size
    if final_size != size:
        raise CardPtpError(f"FENESTRA download size differs: {final_size} != {size}")
    final_sha = digest.hexdigest()
    if final_sha != expected_sha:
        raise CardPtpError("FENESTRA download sha256 differs")
    os.replace(part, dest)
    return {"path": str(dest.resolve()), "bytes": final_size, "sha256": final_sha,
            "resumed": resumed, "skipped": False, "mode": "debug_bridge"}


def _sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def command_read_all(args):
    output_root = Path(args.output)
    output_root.mkdir(parents=True, exist_ok=True)
    if output_root.is_symlink():
        raise ValueError("output root must not be a symlink")
    result = {
        "ok": True,
        "command": "read-all",
        "output": str(output_root.resolve()),
        "storages": [],
        "files": [],
        "fenestra": [],
        "errors": [],
        "verification": {"sha256_checked": True, "resume_supported": True},
    }
    prefix = args.path.replace("\\", "/").lstrip("/") if args.path else ""
    downloaded = set()
    with open_session(args, require_bridge=False) as (transport, client, bridge, hello):
        reader = None
        if not args.no_ptp:
            if not hasattr(transport, "standard"):
                result["errors"].append({"source": "ptp", "error": "transport lacks standard PTP reads"})
            else:
                reader = StandardCardReader(transport, chunk_size=args.chunk_size)
                try:
                    inventory = reader.inventory(include_folders=False)
                    result["storages"] = inventory["storages"]
                    result["errors"].extend(inventory["errors"])
                except Exception as exc:
                    inventory = {"entries": [], "errors": []}
                    result["errors"].append({"source": "ptp_inventory", "error": str(exc)})
                for entry in inventory["entries"]:
                    path = entry["path"]
                    if prefix and not (path == prefix or path.startswith(prefix + "/")):
                        continue
                    if path in downloaded:
                        continue
                    try:
                        target = safe_output_path(output_root, path)
                        expected_size = entry["size"] if entry["size"] > 0 else None
                        item = reader.download(
                            entry["handle"], target, expected_size=expected_size,
                            force=args.force)
                        item.update({
                            "path": path,
                            "source": "standard_ptp",
                            "handle": entry["handle"],
                            "format": entry["format"],
                        })
                        downloaded.add(path)
                        result["files"].append(item)
                    except Exception as exc:
                        result["ok"] = False
                        result["errors"].append({"path": path, "error": str(exc)})
                        if args.fail_fast:
                            break
        if not args.no_fenestra and bridge is not None:
            try:
                status = bridge.status()
                if status.get("protocol") != REQUIRED_PROTOCOL:
                    raise DebugBridgeError(3, 31)
                queue = [""]
                seen_dirs = set()
                entries = []
                while queue:
                    directory = queue.pop(0)
                    if directory in seen_dirs:
                        continue
                    seen_dirs.add(directory)
                    page = bridge.card_list(directory)
                    for entry in page["entries"]:
                        rel = entry["name"]
                        if directory and not rel.startswith(directory + "/"):
                            rel = directory + "/" + rel
                        if entry["is_dir"]:
                            if rel not in seen_dirs:
                                queue.append(rel)
                        else:
                            entries.append({"name": rel, "size": entry["size"]})
                for entry in sorted(entries, key=lambda row: row["name"]):
                    name = entry["name"]
                    logical = "FENESTRA/" + name
                    if prefix and not (logical == prefix or logical.startswith(prefix + "/")):
                        continue
                    if logical in downloaded:
                        continue
                    try:
                        stat = bridge.card_stat(name)
                        if not stat["exists"]:
                            continue
                        target = safe_output_path(output_root, logical)
                        item = _download_fenestra(bridge, name, target, stat, force=args.force)
                        item.update({"path": logical, "source": "debug_bridge",
                                     "name": name, "size": stat["size"],
                                     "card_sha256": stat["sha256"]})
                        downloaded.add(logical)
                        result["fenestra"].append(item)
                    except Exception as exc:
                        result["ok"] = False
                        result["errors"].append({"path": logical, "error": str(exc)})
                        if args.fail_fast:
                            break
            except Exception as exc:
                result["errors"].append({"source": "fenestra", "error": str(exc)})
                if not args.no_ptp:
                    result["ok"] = False
        if args.no_fenestra and result["errors"]:
            result["ok"] = False
        result["totals"] = {
            "standard_files": len(result["files"]),
            "fenestra_files": len(result["fenestra"]),
            "bytes": sum(f["bytes"] for f in (*result["files"], *result["fenestra"])),
            "errors": len(result["errors"]),
        }
    return result


def _require_write(status):
    if status.get("protocol") != REQUIRED_PROTOCOL:
        raise RuntimeError("FDBG v2 required")
    if not status.get("write_enabled"):
        raise PermissionError(
            "Card write permission is disabled. Enable Developer Mode "
            "(开发者模式) in the camera Fenestra > System menu; it turns on both "
            "the debug bridge and A:\\FENESTRA card writes. The host cannot "
            "enable this permission remotely.")


def command_put(args):
    source = Path(args.file)
    if source.is_symlink() or not source.is_file():
        raise ValueError("input must be a regular, non-symlink file")
    payload = source.read_bytes()
    validate_card_name(args.name)
    with open_session(args) as (transport, client, bridge, hello):
        status = _status_document(bridge)
        _require_write(status)
        before = bridge.card_stat(args.name)
        written = bridge.card_write(args.name, payload)
        after = bridge.card_stat(args.name)
        expected = hashlib.sha256(payload).hexdigest()
        if (not after["exists"] or after["size"] != len(payload) or
                after["sha256"].lower() != expected):
            try:
                if before["exists"]:
                    bridge.card_rollback(args.name)
                else:
                    bridge.card_delete(args.name)
            except Exception:
                pass
            raise RuntimeError("post-write readback sha256 differs; automatic rollback attempted")
        return {
            "ok": True,
            "command": "put",
            "name": args.name,
            "before": before,
            "written": written,
            "after": after,
            "sha256": expected,
            "atomic_replace": True,
            # The WLM can replace a file without creating a backup.
            "backup_created": None if before["exists"] else False,
        }


def command_delete(args):
    validate_card_name(args.name)
    with open_session(args) as (transport, client, bridge, hello):
        _require_write(_status_document(bridge))
        return {"ok": True, "command": "delete",
                "result": bridge.card_delete(args.name)}


def command_rollback(args):
    validate_card_name(args.name)
    with open_session(args) as (transport, client, bridge, hello):
        _require_write(_status_document(bridge))
        return {"ok": True, "command": "rollback",
                "result": bridge.card_rollback(args.name)}


def command_list(args):
    with open_session(args) as (transport, client, bridge, hello):
        return {"ok": True, "command": "list",
                "result": bridge.card_list(args.dir or "")}


def command_backups(args):
    with open_session(args) as (transport, client, bridge, hello):
        return {"ok": True, "command": "backups",
                "result": bridge.card_backups(args.name)}


def command_audit(args):
    with open_session(args) as (transport, client, bridge, hello):
        return {"ok": True, "command": "audit", "result": bridge.card_audit()}


def _doctor_checks(bridge, *, require_write=False):
    checks = []
    status = _status_document(bridge)

    def add(name, passed, detail=None, hint=None):
        row = {"name": name, "pass": bool(passed)}
        if detail is not None:
            row["detail"] = detail
        if hint and not passed:
            row["hint"] = hint
        checks.append(row)

    add("protocol_v2", status.get("protocol") == 2, status.get("protocol"))
    add("preimage_ok", bool(status.get("preimage_ok")))
    add("debug_enabled", bool(status.get("enabled")))
    add("module_attached", bool(status.get("attached")),
        hint="ensure dbgbrdg.wlm (debug_bridge) is activated and the Fenestra master is on")
    add("write_permission", bool(status.get("write_enabled")),
        hint="Fenestra menu > System > Developer Mode (开发者模式); default off, host cannot enable")
    gate_master = _gate_or_none(bridge, 0xFFFFFFFF)
    gate_debug = _gate_or_none(bridge, BRIDGE_FEATURE_ID)
    gate_write = _gate_or_none(bridge, CARD_WRITE_FEATURE_ID)
    add("gate_master", bool(gate_master and gate_master.get("master_on")))
    add("gate_debug_bridge", bool(gate_debug and gate_debug.get("armed")))
    add("gate_card_write", bool(gate_write and gate_write.get("armed")),
        hint="turn on Developer Mode (开发者模式) in the camera Fenestra > System menu once")
    add("limits", True, {
        "per_file_bytes": FS_MAX_FILE_BYTES,
        "fenestra_total_bytes": FS_MAX_TOTAL_BYTES,
        "fs_chunk": FS_CHUNK,
    })
    optional = set() if require_write else {"write_permission", "gate_card_write"}
    ok = all(c["pass"] for c in checks if c["name"] not in optional)
    return {"ok": ok, "status": status, "checks": checks,
            "flash_write_enabled": False, "nvm_write_enabled": False,
            "firmware_write_enabled": False, "arbitrary_memory_write_enabled": False}


def command_doctor(args):
    with open_session(args) as (transport, client, bridge, hello):
        report = _doctor_checks(bridge, require_write=args.require_write)
        report["command"] = "doctor"
        report["hello"] = hello
        return report


def _diagnose_data(bridge):
    status = bridge.status()
    try:
        diag = bridge.diag_read(dump=False)
    except DebugBridgeError as exc:
        if exc.status != 12:  # No DIAG.TXT on this card.
            raise
        diag = {"available": False, "error": str(exc)}
    logs = bridge.logs(after=0, count=8, all_records=True)
    try:
        modules = bridge.modules()
    except DebugBridgeError as exc:
        if exc.status != 3:
            raise
        modules = {"total": status["modules"]["total"], "available": False, "error": str(exc)}
    audit = {"available": False}
    try:
        audit = bridge.card_audit()
        audit["available"] = True
    except Exception as exc:
        audit = {"available": False, "error": str(exc)}
    return {"status": status, "diag": diag, "logs": logs,
            "modules": modules, "audit": audit}


def command_ai_debug(args):
    from camera_diagnostics import live, snapshot
    if args.snapshot is not None:
        if args.samples != 1 or args.usbip:
            raise ValueError("snapshot mode accepts neither a live endpoint nor repeated samples")
        result = snapshot(args.snapshot)
    else:
        if args.detach_kernel_driver:
            raise ValueError("ai-debug does not detach drivers")
        result = live(open_session, args, args.samples)
    return dict(result, command="ai-debug", command_is_read_only=True)


def command_diagnose(args):
    with open_session(args) as (transport, client, bridge, hello):
        data = _diagnose_data(bridge)
        data.update({"ok": bool(data["status"].get("preimage_ok")),
                     "command": "diagnose"})
        return data


def _smoke_data(bridge, target="all", names=None):
    status = _status_document(bridge)
    tests = bridge.run_test(target)
    modules = bridge.modules()
    fingerprints = []
    for name in names or []:
        stat = bridge.card_stat(name)
        fingerprints.append({"name": name, **stat})
    logs = bridge.logs(after=0, count=8, all_records=True)
    logs_tail = [row["text"] for row in logs["records"][-8:]]
    faults = [row for row in modules["modules"]
              if row["phase"] in (4, 5) or row["phase_name"] in ("fault",)]
    failing = [row.get("file", row.get("module", "unknown"))
               for row in tests["checks"] if not row["pass"]]
    visible_log_errors = [
        line for line in logs_tail
        if any(word in line.lower() for word in ("fault", "panic", "integrity", "failed"))
        and "failed" not in line.lower().replace("0 failed", "")
    ]
    ok = (bool(status.get("preimage_ok")) and bool(status.get("enabled")) and
          bool(status.get("attached")) and tests["all_passed"] and
          not faults and not failing)
    return {
        "ok": ok,
        "command": "smoke",
        "status": status,
        "tests": tests,
        "modules": modules,
        "faults": faults,
        "card_files": fingerprints,
        "logs_tail": logs_tail,
        "log_errors": visible_log_errors,
    }


def command_smoke(args):
    with open_session(args) as (transport, client, bridge, hello):
        return _smoke_data(bridge, args.target or "all", args.name or [])


def _menu_plan(steps):
    if not 1 <= len(steps) <= 64:
        raise ValueError("menu-debug requires 1..64 steps")
    plan = []
    page = None
    for step in steps:
        parts = step.lower().split(":")
        action = parts[0]
        if action in ("goto", "expect") and len(parts) in (2, 3):
            page = parse_ui_page(parts[1])
            if page != 690 and not 0x7000 <= page <= 0x7019:
                raise ValueError(f"page outside menu navigation whitelist: {step}")
            row = int(parts[2]) if len(parts) == 3 else None
        elif action in ("up", "down") and len(parts) == 2 and page is not None:
            row = int(parts[1])
            if plan[-1]["selected_row"] == row:
                raise ValueError("key must target a different row")
        else:
            raise ValueError(f"invalid menu step: {step}")
        if row is not None and not 0 <= row <= 65535:
            raise ValueError(f"invalid menu row: {step}")
        plan.append({"action": action, "page_id": page, "selected_row": row})
    return plan


def _menu_snapshot(bridge, required):
    state = bridge.ui_state()
    for field in required:
        if not state[field]:
            raise RuntimeError(f"menu requires {field} (open a menu on a live UI_STATE Port)")
    return state


def command_menu_debug(args):
    usb_screen = bool(getattr(args, "usb_screen", False))
    source = args.scanout is not None or args.capture_device is not None or usb_screen
    external_source = args.scanout is not None or args.capture_device is not None
    direct = args.command == "menu-open"
    screen_only = not direct and args.steps == ["screen"]
    if direct:
        pages = [{"name": name, "title": title, "page_id": page}
                 for name, (page, title) in MENU_PAGES.items()]
        if args.list:
            if args.target or args.execute or source or args.shots or args.check:
                raise ValueError("use menu-open --list by itself")
            return {"ok": True, "command_is_read_only": True, "pages": pages}
        target = (args.target or "").strip().lower()
        match = next((p for p in pages if target in (p["name"], p["title"].lower())), None)
        if not match:
            raise ValueError("unknown menu target, see menu-open --list")
        plan = [{"action": "goto", **match, "selected_row": None}]
    else:
        plan = [{"action": "screen"}] if screen_only else _menu_plan(args.steps)
    if source != bool(args.shots) or ((screen_only or args.check) and not source):
        raise ValueError(
            "use --shots NEW_DIR with --usb-screen, --scanout FILE or --capture-device INDEX")
    if args.capture_device is not None and args.capture_device < 0:
        raise ValueError("capture device must be a non-negative index")
    for spec in args.check:
        number, _, condition = spec.partition(":")
        field, _, expected = condition.partition("=")
        expected = "".join(expected.split())
        if not 1 <= int(number) <= len(plan) or field not in ("title", "selected") or not expected:
            raise ValueError("--check requires STEP:title=TEXT or STEP:selected=TEXT")
        checks = plan[int(number) - 1].setdefault("checks", {})
        if field in checks:
            raise ValueError("duplicate screen check")
        checks[field] = expected
    actions = {step["action"] for step in plan}
    report = {"ok": False, "dry_run": not args.execute, "plan": plan, "steps": [],
              "command_is_read_only": not args.execute or screen_only or actions == {"expect"}}
    if source:
        report["screen_source"] = ("usb-screen" if usb_screen else
                                   "qemu-scanout" if args.scanout else "capture-device")
        report["shots"] = str(args.shots)
    if not args.execute:
        report["ok"] = True
        return report
    screen = None
    if external_source:
        from menu_screen import MenuScreen
        screen = MenuScreen(args)
    if screen_only:
        if usb_screen:
            with open_session(args) as (_, _, bridge, _):
                status = _status_document(bridge)
                for field in ("attached", "preimage_ok", "menu_snapshot_ready"):
                    if not status.get(field):
                        raise RuntimeError(f"menu requires bridge {field}")
                state = report["initial"] = _menu_snapshot(
                    bridge, ["live_page", "preimage_ok"])
                gate = bridge.gate_get(BRIDGE_FEATURE_ID)
                if not gate["master_on"] or not gate["armed"]:
                    raise RuntimeError(
                        "USB screenshot requires Developer Mode in Fenestra > System")
                from menu_screen import UsbMenuScreen
                screen = UsbMenuScreen(args, bridge, timeout=args.timeout or 60.0)
                result = {"step": 1, **plan[0], "ok": False, "actual": state}
                report["steps"].append(result)
                try:
                    screen.capture(result, result.get("checks", {}), expected={
                        "page_id": state["page_id"],
                        "selected_row": state["selected_row"],
                    })
                    result["ok"] = report["ok"] = True
                except (RuntimeError, ValueError, OSError, TimeoutError) as exc:
                    result["error"] = {"type": type(exc).__name__, "message": str(exc)}
            return report
        result = {"step": 1, **plan[0], "ok": False}
        report["steps"].append(result)
        try:
            screen.capture(result, result.get("checks", {}))
            result["ok"] = report["ok"] = True
        except (RuntimeError, ValueError, OSError) as exc:
            result["error"] = {"type": type(exc).__name__, "message": str(exc)}
        return report
    with open_session(args) as (_, _, bridge, _):
        status = _status_document(bridge)
        for field in ("attached", "preimage_ok", "menu_snapshot_ready"):
            if not status.get(field):
                raise RuntimeError(f"menu requires bridge {field}")
        if not direct and not status.get("enabled"):
            raise RuntimeError("menu-debug requires bridge enabled")
        required = ["live_page", "menu_installed", "preimage_ok", "master_on"]
        if "goto" in actions:
            required.append("ui_goto_confirmed")
        if actions & {"up", "down"}:
            required.append("ui_key_confirmed")
        state = report["initial"] = _menu_snapshot(bridge, required)
        if state["page_id"] == OBSERVED_USB_PAGE and (actions - {"expect"} or usb_screen):
            raise RuntimeError("USB display is not an interactive menu. No UI input sent.")
        already_there = direct and state["page_id"] == plan[0]["page_id"]
        if (direct and not already_there) or usb_screen:
            # The WLM's enabled flag is separate from the Port's live developer gate.
            gate = bridge.gate_get(BRIDGE_FEATURE_ID)
            if not gate["master_on"] or not gate["armed"]:
                label = "menu-open" if direct and not already_there else "USB screenshot"
                raise RuntimeError(f"{label} requires Developer Mode in Fenestra > System")
        if usb_screen:
            from menu_screen import UsbMenuScreen
            # Probes op 38 + FS_CAPS bulk-read before any menu action; unsupported
            # or legacy endpoints raise here and never send UI_GOTO / REMOTE_KEY.
            screen = UsbMenuScreen(args, bridge, timeout=args.timeout or 60.0)
            pre = screen.initial_meta
            if pre["page_id"] != state["page_id"] or pre["selected_row"] != state["selected_row"]:
                raise RuntimeError("USB screenshot page/row differs from live UI_STATE")
        for index, step in enumerate(plan, 1):
            action, page, row = step["action"], step["page_id"], step["selected_row"]
            result = {"step": index, **step, "ok": False}
            report["steps"].append(result)
            start = time.monotonic()
            try:
                previous = None
                # OCR can take seconds. Never send the next key to a different selection.
                if screen and (index > 1 or usb_screen) and action != "expect":
                    current = _menu_snapshot(bridge, required)
                    if any(current[k] != state[k] for k in ("page_id", "selected_row")):
                        result["actual"] = current
                        raise RuntimeError("menu changed during screen capture")
                if screen and args.scanout and (action in ("up", "down") or
                                               action == "goto" and state["page_id"] != page):
                    previous = screen.frame()[1]["sequence"]
                acted = not already_there and action != "expect"
                if acted and state["page_id"] == OBSERVED_USB_PAGE:
                    raise RuntimeError("Menu returned to USB display. No further input sent.")
                if screen and usb_screen and acted:
                    if (action in ("up", "down") or
                            state["page_id"] != page or
                            row is not None and state["selected_row"] != row):
                        previous = screen.last_pixel_sha256
                    # Always capture fresh pixels after an action, never reuse preflight.
                    screen.discard_pending()
                if already_there:
                    report["command_is_read_only"] = result["already_there"] = True
                    result["actual"] = state
                elif action == "goto":
                    ack = result["ack"] = bridge.ui_goto(page)
                    if not ack["accepted"] or not ack["preimage_ok"]:
                        raise RuntimeError("menu navigation rejected")
                elif action in ("up", "down"):
                    if state["selected_row"] == row:
                        raise ValueError("key must target a different row")
                    result["ack"] = bridge.ui_key(action)
                # An acknowledgement is not a UI transition. Retry reads only.
                deadline = time.monotonic() + 2.0
                while not already_there:
                    state = result["actual"] = _menu_snapshot(bridge, required)
                    if state["page_id"] == page and (row is None or state["selected_row"] == row):
                        break
                    if action != "goto" and state["page_id"] != page:
                        raise RuntimeError("unexpected menu page")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("menu did not reach expected page/row")
                    time.sleep(0.1)
                if usb_screen:
                    expected = {"page_id": state["page_id"],
                                "selected_row": state["selected_row"]}
                    screen.capture(result, step.get("checks", {}), previous, expected=expected)
                elif screen:
                    screen.capture(result, step.get("checks", {}), previous)
                result["ok"] = True
            except (RuntimeError, ValueError, OSError, TimeoutError) as exc:
                result["error"] = {"type": type(exc).__name__, "message": str(exc)}
                if screen and "screen" not in result:
                    try:
                        if usb_screen:
                            screen.discard_pending()
                            expected = {"page_id": state["page_id"],
                                        "selected_row": state["selected_row"]}
                            screen.capture(result, {}, expected=expected)
                        else:
                            screen.capture(result, {})
                    except (RuntimeError, ValueError, OSError) as capture_error:
                        result["screen_error"] = str(capture_error)
                return report
            finally:
                result["elapsed_ms"] = round((time.monotonic() - start) * 1000)
    report["ok"] = True
    return report


def _parse_items(args):
    items = []
    for spec in args.item or []:
        if "=" not in spec:
            raise ValueError("--item expects NAME=LOCAL_PATH")
        name, local = spec.split("=", 1)
        items.append((name.strip(), Path(local)))
    for local in args.file or []:
        path = Path(local)
        items.append((path.name, path))
    if not items:
        raise ValueError("deploy requires at least one --item NAME=LOCAL or --file LOCAL")
    normalized = []
    seen = set()
    total_bytes = 0
    for name, local in items:
        validate_card_name(name)
        if name.upper() in seen:
            raise ValueError(f"duplicate deploy target: {name}")
        seen.add(name.upper())
        if local.is_symlink() or not local.is_file():
            raise ValueError(f"deploy input must be a regular non-symlink file: {local}")
        payload = local.read_bytes()
        total_bytes += len(payload)
        normalized.append((name, local, payload))
    return normalized


def _auto_rollback(bridge, deployed):
    rolled = []
    for item in reversed(deployed):
        name = item["name"]
        action = "rollback" if item.get("existed_before") else "delete"
        try:
            current = bridge.card_stat(name)
            if (not current["exists"] or current["size"] != item["bytes"] or
                    current["sha256"].lower() != item["sha256"]):
                raise RuntimeError("deployed file changed, refusing automatic recovery")
            result = bridge.card_rollback(name) if action == "rollback" else bridge.card_delete(name)
            restored = bridge.card_stat(name)
            if (restored["exists"] != item["existed_before"] or (restored["exists"] and
                    (restored["size"] != item["size_before"] or
                     restored["sha256"].lower() != item["sha256_before"].lower()))):
                raise RuntimeError("recovery readback differs from original")
            rolled.append({"name": name, "action": action, "result": result})
        except Exception as exc:
            rolled.append({"name": name, "action": action, "error": str(exc)})
    return rolled


def _recovery_phase(rows):
    return "rollback_failed" if any("error" in row for row in rows) else "rolled_back"


def _deploy_upload(bridge, items, state_path):
    status = _status_document(bridge)
    _require_write(status)
    state = {
        "ok": True,
        "command": "deploy",
        "phase": "uploading",
        "reload": {
            "required": True,
            "mode": "manual_power_cycle",
            "hot_reload_safe": False,
            "reason": (
                "No preimage-verified safe WLM/config hot-reload API exists on Z6III C2.01. "
                "The card loader and Fenestra module loader run at boot; power-cycle the "
                "camera with the USB cable reconnected, then run conclude to verify or roll back."
            ),
        },
        "items": [],
        "status_before": status,
        "timestamp": int(time.time()),
    }
    deployed = state["items"]
    try:
        for name, _local, payload in items:
            before = bridge.card_stat(name)
            written = bridge.card_write(name, payload)
            expected = hashlib.sha256(payload).hexdigest()
            record = {
                "name": name,
                "bytes": len(payload),
                "sha256": expected,
                "existed_before": bool(before["exists"]),
                "sha256_before": before["sha256"] if before["exists"] else None,
                "size_before": before["size"] if before["exists"] else 0,
                "written": written,
            }
            deployed.append(record)
            after = bridge.card_stat(name)
            record["after"] = after
            if (not after["exists"] or after["size"] != len(payload) or
                    after["sha256"].lower() != expected):
                raise RuntimeError(f"readback mismatch after deploying {name}")
    except Exception as exc:
        rollback = _auto_rollback(bridge, deployed)
        state.update({"ok": False, "phase": _recovery_phase(rollback),
                      "error": str(exc), "rollback": rollback})
        _write_json(state_path, state)
        return state
    state["phase"] = "awaiting_manual_restart"
    state["restart_instruction"] = (
        "Power-cycle the camera (or safe soft restart via the body), reconnect USB, then run: "
        f"python -B host/fenestra_devtools.py conclude --state {state_path or '<state.json>'}"
    )
    _write_json(state_path, state)
    return state


def _evaluate_post_restart(bridge, state):
    names = [item["name"] for item in state["items"]]
    doctor = _doctor_checks(bridge, require_write=True)
    smoke = _smoke_data(bridge, "all", names)
    diagnose = _diagnose_data(bridge)
    fingerprint_ok = True
    for item, actual in zip(state["items"], smoke["card_files"]):
        if (not actual["exists"] or actual["size"] != item["bytes"] or
                actual["sha256"].lower() != item["sha256"]):
            fingerprint_ok = False
    ok = bool(doctor["ok"] and smoke["ok"] and fingerprint_ok)
    return {"ok": ok, "doctor": doctor, "smoke": smoke, "diagnose": diagnose,
            "fingerprint_ok": fingerprint_ok}


def _conclude_state(bridge, state):
    checked = _evaluate_post_restart(bridge, state)
    if checked["ok"]:
        state.update({"ok": True, "phase": "verified"})
        state["post_restart"] = checked
        return state
    rollback = _auto_rollback(bridge, state["items"])
    state.update({"ok": False, "phase": _recovery_phase(rollback),
                  "rollback": rollback, "post_restart": checked})
    return state


def command_deploy(args):
    items = _parse_items(args)
    state_path = Path(args.state) if args.state else None
    with open_session(args) as (transport, client, bridge, hello):
        state = _deploy_upload(bridge, items, state_path)
        if not state["ok"] or args.wait_reconnect <= 0:
            state["wait_reconnect"] = args.wait_reconnect
            return state
    # Camera must restart while the host waits for USB to come back.
    deadline = time.monotonic() + args.wait_reconnect
    last_error = "USB endpoint not reconnected"
    while time.monotonic() < deadline:
        time.sleep(1.0)
        try:
            with open_session(args) as (transport, client, bridge, hello):
                state = _conclude_state(bridge, state)
            _write_json(state_path, state)
            return state
        except Exception as exc:
            last_error = str(exc)
    state["phase"] = "awaiting_manual_restart"
    state["wait_reconnect_error"] = last_error
    _write_json(state_path, state)
    return state


def command_conclude(args):
    if not args.state:
        raise ValueError("conclude requires --state FILE from deploy")
    state = _read_json(args.state)
    if state.get("phase") != "awaiting_manual_restart":
        if state.get("phase") in ("rolled_back", "verified"):
            return {"ok": state.get("ok", False), "command": "conclude",
                    "phase": state["phase"], "already_concluded": True,
                    "state": state}
        raise ValueError(f"unexpected deploy state phase: {state.get('phase')!r}")
    with open_session(args) as (transport, client, bridge, hello):
        state = _conclude_state(bridge, state)
    _write_json(args.state, state)
    return state


def command_rollback_state(args):
    if args.state:
        state = _read_json(args.state)
        with open_session(args) as (transport, client, bridge, hello):
            _require_write(_status_document(bridge))
            result = _auto_rollback(bridge, state.get("items", []))
            phase = _recovery_phase(result)
            state.update({"ok": phase == "rolled_back", "phase": phase, "rollback": result})
        _write_json(args.state, state)
        return {"ok": state["ok"], "command": "rollback-state", "state": state}
    return command_rollback(args)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--usbip", help="QEMU/USB-IP server (host:port or unix:path)")
    parser.add_argument("--serial")
    parser.add_argument("--device-index", type=int)
    parser.add_argument("--detach-kernel-driver", action="store_true")
    parser.add_argument("--timeout", type=float,
                        help="seconds for FXP2 and USB transfers (WinUSB, PyUSB or USB/IP). "
                             "Default FXP2 and USB/IP 10, USB/IP enumeration and first command "
                             "share 180. Standard-only native reads wait for a camera up to 10 seconds by default.")
    parser.add_argument("--debug", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    ai = sub.add_parser("ai-debug", help="bounded, read-only camera diagnostics for AI clients")
    source = ai.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path, help="offline copy of the FENESTRA directory")
    source.add_argument("--usb", action="store_true", help="read this camera session")
    ai.add_argument("--samples", type=int, choices=range(1, 5), default=1)

    read_all = sub.add_parser("read-all", help="inventory and download every card file")
    read_all.add_argument("--output", type=Path, required=True)
    read_all.add_argument("--path", help="only objects whose relative path starts with PREFIX")
    read_all.add_argument("--force", action="store_true", help="re-download even if final exists")
    read_all.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK)
    source = read_all.add_mutually_exclusive_group()
    source.add_argument("--no-ptp", action="store_true")
    source.add_argument("--no-fenestra", action="store_true",
                        help="standard PTP only, without the FXP2 handshake")
    read_all.add_argument("--fail-fast", action="store_true")

    put = sub.add_parser("put", help="atomically write one file under A:\\FENESTRA\\")
    put.add_argument("--name", required=True)
    put.add_argument("--file", type=Path, required=True)

    delete = sub.add_parser("delete", help="backup and delete one Fenestra file")
    delete.add_argument("--name", required=True)

    rollback = sub.add_parser("rollback", help="restore the latest backup of one file")
    rollback.add_argument("--name")
    rollback.add_argument("--state")

    listing = sub.add_parser("list", help="list A:\\FENESTRA directory (read-only PTP-like)")
    listing.add_argument("--dir", default="")

    backups = sub.add_parser("backups", help="list Fenestra backups")
    backups.add_argument("--name")

    sub.add_parser("audit", help="read the card audit log")

    doctor = sub.add_parser("doctor", help="check bridge, gate, permissions and limits")
    doctor.add_argument("--require-write", action="store_true")

    sub.add_parser("diagnose", help="read existing DIAG.TXT, logs, modules and audit without writing")

    smoke = sub.add_parser("smoke", help="run module health smoke and card fingerprint check")
    smoke.add_argument("--target", default="all")
    smoke.add_argument("--name", action="append")

    menu = sub.add_parser("menu-debug", allow_abbrev=False,
                          help="preview or run controlled menu navigation with live assertions")
    menu.add_argument("steps", nargs="+", metavar="STEP",
                      help="goto:PAGE[:ROW], expect:PAGE[:ROW], up:ROW, down:ROW or standalone screen")
    direct = sub.add_parser("menu-open", allow_abbrev=False,
                            help="open a named menu directly and verify the live page without key presses")
    direct.add_argument("target", nargs="?", help="English name or Chinese title from --list")
    direct.add_argument("--list", action="store_true", help="list known targets offline")
    for command in (menu, direct):
        source = command.add_mutually_exclusive_group()
        source.add_argument("--scanout", type=Path, help="QEMU Z63LIVE1 LCD file")
        source.add_argument("--capture-device", type=int, help="explicit HDMI/USB video capture index")
        source.add_argument("--usb-screen", action="store_true",
                            help="capture menu frames over FDBG v2 op 38 (requires --shots and --execute)")
        command.add_argument("--shots", type=Path, help="new local folder for per-step PNGs and OCR")
        command.add_argument("--check", action="append", default=[], help="STEP:title=TEXT or STEP:selected=TEXT")
        command.add_argument("--execute", action="store_true", help="connect and run (default: offline preview)")

    deploy = sub.add_parser("deploy", help="guarded multi-file deploy with backup and rollback state")
    deploy.add_argument("--item", action="append", metavar="NAME=LOCAL")
    deploy.add_argument("--file", action="append", type=Path)
    deploy.add_argument("--state", type=Path)
    deploy.add_argument("--wait-reconnect", type=float, default=0.0,
                        help="seconds to wait for the camera to reconnect after manual restart")

    conclude = sub.add_parser("conclude", help="post-restart verify or automatic rollback")
    conclude.add_argument("--state", type=Path, required=True)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "read-all": command_read_all,
        "put": command_put,
        "delete": command_delete,
        "rollback": command_rollback_state,
        "list": command_list,
        "backups": command_backups,
        "audit": command_audit,
        "doctor": command_doctor,
        "diagnose": command_diagnose,
        "ai-debug": command_ai_debug,
        "smoke": command_smoke,
        "menu-debug": command_menu_debug,
        "menu-open": command_menu_debug,
        "deploy": command_deploy,
        "conclude": command_conclude,
    }
    try:
        document = handlers[args.command](args)
        if isinstance(document, dict):
            document.setdefault("command", args.command)
            document.setdefault("flash_write_enabled", False)
            document.setdefault("nvm_write_enabled", False)
            document.setdefault("firmware_write_enabled", False)
            document.setdefault("arbitrary_memory_write_enabled", False)
        code = 0 if not isinstance(document, dict) or document.get("ok", True) else 2
        if isinstance(document, dict) and document.get("phase") == "awaiting_manual_restart":
            code = 2
    except Exception as exc:
        error = {"type": type(exc).__name__, "message": str(exc)}
        if isinstance(exc, (DebugBridgeError, PtpError)):
            error["status"] = exc.status if hasattr(exc, "status") else exc.code
            if isinstance(exc, PtpError) and exc.code == 0x2005:
                error["hint"] = _connection_hint(exc)
        document = {"ok": False, "command": args.command, "error": error,
                    "flash_write_enabled": False, "nvm_write_enabled": False,
                    "firmware_write_enabled": False,
                    "arbitrary_memory_write_enabled": False}
        if args.debug:
            import traceback
            error["traceback"] = traceback.format_exc()
        code = 1
    print(json.dumps(document, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
