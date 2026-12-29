#!/usr/bin/env python3
"""Export the sanitized C2.01 devtools bundle and verify it in isolation."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]

FILES = (
    ".github/workflows/devtools-sanitized-ci.yml",
    "CHANGELOG.md",
    "docs/fenestra-dev/ARCHITECTURE.md",
    "docs/fenestra-dev/C201-ADDRESS-TABLE.md",
    "docs/fenestra-dev/PLUGIN-GUIDE.md",
    "docs/fenestra-dev/DEV-LESSONS-AND-PITFALLS.md",
    "docs/fenestra-dev/DEV-REQUIREMENTS-AND-GATES.md",
    "docs/fenestra-dev/EMULATOR-TESTING-GUIDE.md",
    "docs/fenestra-dev/DEVTOOLS.md",
    "docs/fenestra-dev/DEVTOOLS-PROVENANCE.md",
    "docs/DEBUG-CLI-QUICKSTART.md",
    "docs/DEVTOOL-USAGE-ZH.md",
    "docs/FAT32-8DOT3-AUDIT.md",
    "docs/GATE-CFG-SAFETY.md",
    "docs/fxgt2-unified-catalog.md",
    "docs/z63-debug-bridge.md",
    "docs/z63-shutter-card-quickref.md",
    "docs/z63-shutter-sound-tools.md",
    "host/camera_debug.py",
    "host/camera_diagnostics.py",
    "host/camera_menu_test.py",
    "host/camera_motion.py",
    "host/camera_mcp.py",
    "host/debug_terminal.py",
    "host/fenestra_card_ptp.py",
    "host/fenestra_devtools.py",
    "host/linux_debug.py",
    "host/menu_screen.py",
    "host/platform_profiles.py",
    "host/ptp_client.py",
    "host/ptp_contract.py",
    "host/ptp_identity.py",
    "host/ptp_pipe_protocol.py",
    "host/ptp_process.py",
    "host/ptp_rtos.py",
    "host/ptp_transport.py",
    "host/ptp_usb.py",
    "host/ptp_usbip.py",
    "host/ptp_wpd.py",
    "host/ptp_winusb.py",
    "host/z63_debug_cli.py",
    "host/z63_debug_preimages.py",
    "host/z63_item51_preimages.py",
    "host/z63_ptp_profile.py",
    "scripts/z63_debug_cli.ps1",
    "scripts/z63_debug_cli.sh",
    "scripts/fenestra_devtool_selfcheck.ps1",
    "scripts/verify_shutter_card.py",
    "skills/z63-fenestra-debug-bridge/SKILL.md",
    "skills/z63-fenestra-dev/SKILL.md",
    "skills/z63-fenestra-font-zh/SKILL.md",
    "skills/z63-fenestra-native-menu/SKILL.md",
    "tests/fixtures/glyph_manifest.json",
    "tests/fixtures/ui.json",
    "tests/fixtures/ui_with_findings.json",
    "tests/test_debug_cli_smoke.py",
    "tests/test_debug_trace_analyzer.py",
    "tests/test_devtool_fastio_compat.py",
    "tests/test_debug_cli_devtool_fixes.py",
    "tests/test_boot_diag_decode.py",
    "tests/test_camera_debug.py",
    "tests/test_camera_diagnostics.py",
    "tests/test_camera_menu_test.py",
    "tests/test_camera_motion.py",
    "tests/test_check.py",
    "tests/test_check_gate_cfg.py",
    "tests/test_fat32_8dot3_audit.py",
    "tests/test_fenestra_deploy.py",
    "tests/test_fenestra_devtools.py",
    "tests/test_fenestra_new_wlm.py",
    "tests/test_fenestra_ui_lint.py",
    "tests/test_hif_reader.py",
    "tests/test_media_meta_validator.py",
    "tests/test_nef_xmp_sidecar_tool.py",
    "tests/test_public_devtools.py",
    "tests/test_stock_zh_glyph_guard.py",
    "tests/test_ptp_client.py",
    "tests/test_ptp_winusb.py",
    "tests/test_usb_screenshot.py",
    "tests/test_w2_memory_map_audit.py",
    "tests/test_w5_zh.py",
    "tests/test_wlm_binding_audit.py",
    "tests/test_z63_debug_stream.py",
    "tests/test_verify_wide_crop_nef.py",
    "tests/test_z63_shutter_audio.py",
    "tools/check_public_sanitization.py",
    "tools/boot-diag-decode.py",
    "tools/build_shutter_samples.py",
    "tools/catalog.tsv",
    "tools/check.py",
    "tools/check_gate_cfg.py",
    "tools/debug_trace_analyzer.py",
    "tools/export_devtools_bundle.py",
    "tools/fenestra_deploy.py",
    "tools/fenestra_new_wlm.py",
    "tools/fenestra_smoke.py",
    "tools/fenestra_ui_lint.py",
    "tools/fat32_8dot3_audit.py",
    "tools/fat32_8dot3_mapping.tsv",
    "tools/hif_reader.py",
    "tools/media_meta_validator.py",
    "tools/nef_xmp_sidecar_tool.py",
    "tools/stock_zh_glyph_guard.py",
    "tools/verify_c201_ptp_preimages.py",
    "tools/verify_wide_crop_nef.py",
    "tools/w2_memory_map_audit.py",
    "tools/wlm_binding_audit.py",
    "tools/zh_font_bench.py",
    "tools/zh_layout_stress.py",
    "tools/z63_shutter_audio.py",
)

README = """# Z6III C2.01 Fenestra DevTools Export

This directory is a self-contained, sanitized devtools bundle aligned with the
public `Z63-Ultra/fenestra-devtools` layout.

See [the v1.0.0 release notes](CHANGELOG.md) for setup and compatibility.

## Contents

- `docs/fenestra-dev/`: C2.01 architecture, address/preimage rules, plugin and
  devtools guides, including stage-6 `[0x41800000, 0x451f8fff]`, `flags=0x3`,
  native-menu bit 9 and MiSans coverage rules, plus lessons/pitfalls,
  requirements/gates and the 10-stage `qemu-z63` emulator testing guide.
- `docs/z63-debug-bridge.md`: controlled debug bridge manual and `--json`
  examples, including `diagnose`, `doctor`, `smoke`, `pipeline`, `watch`,
  `tail-log`, `dashboard` and FDBG v1 read-only auto-negotiation fallback.
- `docs/DEBUG-CLI-QUICKSTART.md` + `tools/boot-diag-decode.py`: controlled
  debug CLI quick reference and offline 76-byte boot control-page decoder.
- `docs/fxgt2-unified-catalog.md`, `docs/GATE-CFG-SAFETY.md` +
  `tools/check_gate_cfg.py`: read-only FXGT2 unified-catalog / `GATE.CFG`
  compatibility checks with fail-closed upgrade guidance.
- `docs/z63-shutter-card-quickref.md`, `docs/z63-shutter-sound-tools.md` +
  `scripts/verify_shutter_card.py`: offline/read-only shutter-sound WAV/CFG
  tools, card layout checks and quick reference.
- `docs/FAT32-8DOT3-AUDIT.md` + `tools/fat32_8dot3_audit.py`: read-only FAT32
  8.3 short-name audit and explicit WLM short-name mapping.
- `host/`: read-only PTP client, controlled debug CLI and C2.01 preimage
  profiles.
- `host/ptp_wpd.py`, `host/ptp_winusb.py`: Windows WPD (comtypes or pure
  ctypes COM vtable) and pure-ctypes WinUSB transports with automatic fallback.
- `scripts/`: sanitized PowerShell and shell wrappers for the debug CLI.
- `skills/`: four reusable Agent `SKILL.md` workflows.
- `tools/`: offline HIF/UI/memory-map/preimage checks.
- `tools/fenestra_new_wlm.py`: zero-dependency WLM scaffold generator.
- `tools/fenestra_deploy.py`: safe card deployment with automatic backup,
  protected file preservation and SHA-256 verification.
- `tools/fenestra_smoke.py`: read-only one-shot smoke collector emitting JSON.
- `tools/verify_wide_crop_nef.py`: offline, read-only wide-crop NEF metadata
  verifier.
- `tools/build_shutter_samples.py`: deterministic generator for the three
  synthetic shutter-sound sample sets (samples are not committed).
- `tools/export_devtools_bundle.py`: re-export this sanitized bundle into a new
  temporary directory and verify it again.
- `.github/workflows/devtools-sanitized-ci.yml`: sanitized CI template for
  py_compile, devtools tests and bundle export verification.
- `tests/`: self-contained unit tests; no device or original input is needed.

## Verify

```sh
python -B tools/check_public_sanitization.py
python -B -m unittest discover -s tests -p "test_*.py" -v
```

## 协作者能力边界

面向协作者开放 `core.hooks` 与 `FX_SDK_NATIVE`（`0x80000`）插件能力位。
协作者可在非 `--portable` 的 C2.01 扩展或 Port 开发中声明并实现 hook 与
native resident entry，但仍须满足前像门禁、owner/generation 租约、回滚和
生命周期规则。

该授权不包含 Flash/NOR/NAND 写入或擦除、内部 NVM 写入、固件刷机或任意
地址写内存。`debug_bridge` 仍不提供通用 native-call、shell 或固件加载命令。

## Controlled CLI

```powershell
.\\scripts\\z63_debug_cli.ps1 status --json
.\\scripts\\z63_debug_cli.ps1 diagnose --json
.\\scripts\\z63_debug_cli.ps1 doctor --json
.\\scripts\\z63_debug_cli.ps1 smoke --json
.\\scripts\\z63_debug_cli.ps1 dashboard --once --color never
```

## Windows WPD and WinUSB transport

Windows 下无论走 WPD 还是 WinUSB 驱动均可零外部依赖直连（严格只读、禁写
Flash）；`c98c21e` 下 USB 调试需先在相机菜单显式启用。

`host/ptp_wpd.py` uses `comtypes` when available and falls back to a pure
standard-library `ctypes` COM vtable driver over Windows Portable Device
interfaces and `CfgMgr32` enumeration. When no Nikon WPD interface exists,
`host/ptp_winusb.py` provides a pure-ctypes WinUSB transport and automatic
WPD-to-WinUSB fallback. `diagnose` probes both paths without opening the
camera and reports `selected_backend` (`wpd`, `winusb` or null),
`winusb` details and JSON hints. Force the WPD implementation with
`FENESTRA_WPD_BACKEND=ctypes` or `FENESTRA_WPD_BACKEND=comtypes`.

## Safety boundary

- No Flash, NOR or NAND write/erase is implemented. FDBG v2 defines no such
  opcode: `WRITE_MEMORY(9)` is the only reserved write opcode and is always
  denied, while opcodes `17..38` are the read-only/controlled FDBG v2
  extensions (`GATE_*`, `DIAG_*`, `FLAG_CLEAR`, `FS_*`, `UI_*`, `SCREENSHOT`).
  The 7 CLI
  command names in `FORBIDDEN_COMMANDS` (`write-memory`, `flash-write/erase`,
  `nor-write/erase`, `nand-write/erase`) return exit code 2 before opening
  USB/PTP; every other subcommand is classified as read-only or controlled.
- The debug bridge exposes no arbitrary memory write, internal NVM write,
  firmware loading, shell or generic native-call command; plugin and Port
  capability policy is defined separately above.
- Automated checks never touch a card. `tools/fenestra_deploy.py` only copies
  files under a user-chosen card's `FENESTRA/` directory after optional
  `--dry-run` review; it never writes Flash, NOR, NAND or internal NVM.
- Diagnostics and streaming (`status`, `registers`, `read`, `modules`, `logs`,
  `menu`, `diagnose`, `watch`, `tail-log`, `dashboard`) are read-only. RAM reads
  are bounded to the C2.01 DDR window and probe each touched 4 KiB page.
- Controlled mutations are limited to whitelisted remote keys, module runtime
  pause/resume/health smoke, a 256-byte debug scratch buffer, the card file
  `A:\\FENESTRA\\GATE.CFG` and, via `host/fenestra_devtools.py`, allow-listed
  files under `A:\\FENESTRA\\`. They are gated by attachment, preimage checks,
  whitelist and idempotent request IDs.
- Card writes need the camera-side Developer Mode switch (default off, arms
  feature id `24` and feature id `31`). Host `gate_set` hard-rejects feature ids `24`, `31`,
  and `32`, so developer mode, card write, and format protection can only be
  changed in the camera menu. Other catalog features `1..40` are accepted only
  when mapped to a non-hole catalog entry.
"""


def verify_bundle(bundle: Path):
    audit = subprocess.run(
        [sys.executable, "-B", "tools/check_public_sanitization.py"],
        cwd=bundle,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if audit.returncode != 0:
        raise RuntimeError("sanitization audit failed:\n" + audit.stdout + audit.stderr)
    tests = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover",
         "-s", "tests", "-p", "test_*.py", "-v"],
        cwd=bundle,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if tests.returncode != 0:
        raise RuntimeError("bundle tests failed:\n" + tests.stdout + tests.stderr)
    return audit.stdout.strip(), tests.stderr.strip()


def export_bundle(destination: Path | None = None) -> Path:
    for relative in FILES:
        source = ROOT / relative
        if not source.is_file():
            raise FileNotFoundError(f"missing export source: {relative}")
    if destination is None:
        destination = Path(tempfile.mkdtemp(prefix="z63-devtools-export-"))
    else:
        destination = destination.resolve()
        if destination.exists():
            if not destination.is_dir() or any(destination.iterdir()):
                raise ValueError(f"output must be a new or empty directory: {destination}")
        else:
            destination.mkdir(parents=True)
    for relative in FILES:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)
    (destination / "README.md").write_text(README, encoding="utf-8")
    verify_bundle(destination)
    return destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        help="new/empty output directory; default uses a unique temp directory")
    args = parser.parse_args(argv)
    try:
        bundle = export_bundle(args.output)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"export_devtools_bundle: {error}", file=sys.stderr)
        return 1
    print(f"exported {len(FILES)} files to {bundle}")
    print("sanitization audit passed")
    print("bundle unit tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
