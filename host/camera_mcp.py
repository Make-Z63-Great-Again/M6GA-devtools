"""Local stdio tools for a Nikon Z6III C2.01. Startup never opens the camera."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from threading import Lock
from typing import Literal

import camera_debug as debug
from camera_diagnostics import live, snapshot
from fenestra_devtools import open_session

SUITES = ("startup", "raw", "h265", "prores", "gyro", "bridge")


def request_menu_screen(usb, idle_menu_confirmed):
    """An active capture allocates camera RAM even though the pixels are read-only."""
    if idle_menu_confirmed is not True:
        return {"ok": False, "usb_opened": False,
                "error": "idle_menu_confirmation_required"}
    return usb("screen")


def offline_lab(runner, suite):
    """Invoke one locally configured executable, with no model-supplied path or command."""
    failure = {"source": "lab", "suite": suite, "ok": False}
    if suite not in (*SUITES, "all") or runner is None:
        return dict(failure, error="lab_not_configured_or_unknown_suite")
    try:
        executable = Path(runner)
        if not executable.is_absolute() or executable.is_symlink() or not executable.is_file():
            return dict(failure, error="lab_unavailable")
        completed = subprocess.run([str(executable), suite], cwd=executable.parent,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, timeout=120, check=False)
        if len(completed.stdout) > 16384:
            return dict(failure, error="oversized_lab_result")
        obj = json.loads(completed.stdout)
        checks = obj["checks"]
        expected = list(SUITES) if suite == "all" else [suite]
        if (completed.returncode or obj["schema"] != 1 or obj["ok"] is not True or
                obj["suite"] != suite or [x["name"] for x in checks] != expected or
                any(x["ok"] is not True for x in checks) or
                not all(re.fullmatch("[0-9a-f]{64}", obj[k]) for k in ("boot_sha256", "pkg_sha256"))):
            return dict(failure, error="lab_failed_or_busy")
        return {"source": "lab", "suite": suite, "ok": True, "boot_sha256": obj["boot_sha256"],
                "pkg_sha256": obj["pkg_sha256"], "passed": expected,
                "scope": "offline_only_source_or_package_as_configured_no_hardware"}
    except subprocess.TimeoutExpired:
        return dict(failure, error="lab_timeout")
    except (KeyError, TypeError, ValueError, OSError):
        return dict(failure, error="invalid_lab_result")


def create_server(archive=None, runner=None, clips=None):
    from mcp.server.fastmcp import FastMCP, Image
    from mcp.types import ToolAnnotations
    from pydantic import StrictBool, StrictInt

    server = FastMCP("M6GA Z6III " + debug.DEBUG_VERSION, log_level="WARNING", instructions=(
        "Inspect a Z6III C2.01 only when requested. Start with m6ga_diagnose. "
        "Distinguish the archive, physical USB session and offline regression. "
        "Use m6ga_inspect before an authorized hardware action and verify each result. "
        "A file may be absent. Never replay an action after an ambiguous reply or timeout."))
    lock = Lock()
    lab_lock = Lock()
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    change = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

    def usb(operation, **opts):
        if not lock.acquire(blocking=False):
            return {"source": "usb", "ok": False, "error": "session_busy"}
        try:
            if operation == "diagnose":
                return live(open_session, debug.connection_args(), **opts)
            return debug.execute(open_session, operation, **opts)
        finally:
            lock.release()

    @server.tool(annotations=read)
    def m6ga_diagnose(source: Literal["archive", "usb"] = "archive",
                      samples: Literal[1, 2, 3, 4] = 1) -> dict:
        """Start here. Read last boot, video targets, plugin outcomes and menu status.
        Archive = fixed historical card snapshot. USB = one authorized live session.
        Distinguish last boot, saved config, current UI and unavailable values.
        Static UI alone cannot diagnose a freeze. Never retry an ambiguous action.
        """
        if source == "archive":
            if samples != 1 or archive is None:
                return {"source": "archive", "ok": False, "error": "select_one_configured_snapshot"}
            return snapshot(archive)
        return usb("diagnose", samples=samples)

    @server.tool(annotations=read)
    def m6ga_lab(suite: Literal["startup", "raw", "h265", "prores", "gyro", "bridge", "all"] = "all") -> dict:
        """Offline regression of the configured build. No camera. Never report as live verification."""
        if not lab_lock.acquire(blocking=False):
            return {"source": "lab", "ok": False, "error": "lab_busy"}
        try:
            return offline_lab(runner, suite)
        finally:
            lab_lock.release()

    @server.tool(annotations=read)
    def m6ga_motion(stem: str) -> dict:
        """Check one offline clip's GCSV/GRAW/GVR. Use only its stem e.g. DSC_3831.
        Report missing streams, sample rate and continuity. No physical calibration is implied.
        """
        if clips is None:
            return {"source": "clips", "ok": False, "error": "no_clips_configured"}
        from camera_motion import inspect_motion
        try:
            return inspect_motion(clips, stem)
        except (ValueError, OSError):
            return {"source": "clips", "ok": False, "error": "invalid_clip_or_data"}

    @server.tool(annotations=read)
    def m6ga_inspect(detail: Literal["permissions", "features", "files", "ram", "all"] = "permissions") -> dict:
        """USB read. Check live developer mode, menu and permissions before controls.
        Features = gate bits. Files = fixed diagnostic metadata. RAM = 8 debug slots only.
        """
        return usb("inspect", detail=detail)

    @server.tool(annotations=read)
    def m6ga_trace(count: StrictInt = 8, interval_ms: StrictInt = 350) -> dict:
        """USB read. Watch menu, module counts and log drops. 2..24 samples, 150..1000 ms,
        up to 10 s of requested delay. A live menu does not prove live view is rendering.
        """
        return usb("trace", count=count, interval_ms=interval_ms)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                            idempotentHint=False, openWorldHint=False),
                 structured_output=False)
    def m6ga_screen(idle_menu_confirmed: StrictBool = False):
        """One rear menu PNG via USB. Requires developer mode and explicit permission.
        Set idle_menu_confirmed only after the operator confirms the camera is idle
        on a stable menu for this capture. Do not use during recording, mode changes
        or live-view troubleshooting. R11 can allocate over 2 MiB of camera RAM.
        Never infer idle from menu visibility. This cannot verify live view.
        """
        result = request_menu_screen(usb, idle_menu_confirmed)
        data = result.pop("png", None)
        if data is None:
            return result
        return [json.dumps(result), Image(data=data, format="png")]

    @server.tool(annotations=change)
    def m6ga_menu(steps: list[str], execute: StrictBool = False) -> dict:
        """Plan a verified USB menu walk. Defaults to dry run. Only execute user-authorized
        actions. Up to 12 action:expected-page:expected-row steps, zero-based.
        Start with expect or goto. Then up/down/left/right/ok/menu/back. Example:
        expect:video-root:10, right:choices:2, back:video-root:10 (H.265 45% on R10).
        Direct goto supports setup, fenestra, apps, photo, video, assist, focus, other,
        system, about and debug. Also observe quality, file-type, tone and plugin-page.
        Use menu:closed:0 or back:closed:0 only as a final step to verify menu exit.
        Stop on mismatches. OK/right may change saved choices.
        """
        try:
            checked = debug.plan(steps)
        except debug.Stop as exc:
            return {"ok": False, "error": str(exc)}
        if not execute:
            return {"ok": True, "dry_run": True, "plan": checked, "requires_camera": False}
        return usb("menu", steps=steps)

    @server.tool(annotations=change)
    def m6ga_test(action: Literal["selftest", "ui-refresh", "loopback"] = "selftest") -> dict:
        """USB bridge self-test or UI refresh acknowledgement, or a checked 16-byte
        loopback with restore in the dedicated debug scratchpad. No camera RAM access.
        These are protocol tests. They cannot verify a physical live-view frame.
        """
        return usb("test", action=action)

    @server.tool(annotations=change)
    def m6ga_feature(feature: Literal["gyroside", "nrawtier", "phottool", "rawprec", "nlog_nr"],
                     expected: StrictBool, enabled: StrictBool, execute: StrictBool = False) -> dict:
        """Isolate one named plugin for a user-approved A/B test. Default is offline preview.
        Check before, change and verify by readback. Camera may persist state. Restore using
        the observed prior value. Never disable master, bridge, format protection or safety gates.
        """
        if not execute:
            return {"ok": True, "dry_run": True, "feature": feature, "expected": expected,
                    "enabled": enabled, "camera_may_persist": True}
        return usb("feature", feature=feature, expected=expected, enabled=enabled)

    @server.tool(annotations=change)
    def m6ga_debug_slot(slot: StrictInt, expected: StrictInt, value: StrictInt, execute: StrictBool = False) -> dict:
        """Preview or change one volatile bridge test slot (0..7, uint32) with readback.
        No addresses. Use only for authorized debug instrumentation. Restore after the test.
        """
        if not 0 <= slot < 8 or not 0 <= expected < 1 << 32 or not 0 <= value < 1 << 32:
            return {"ok": False, "error": "invalid_debug_slot"}
        if not execute:
            return {"ok": True, "dry_run": True, "slot": slot, "expected": expected, "value": value}
        return usb("config", slot=slot, expected=expected, value=value)

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="fixed offline FENESTRA directory")
    parser.add_argument("--runner", type=Path, help="trusted local regression launcher")
    parser.add_argument("--clips", type=Path, help="fixed offline motion sidecar directory")
    create_server(**vars(parser.parse_args())).run(transport="stdio")
