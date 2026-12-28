# Z6III C2.01 Fenestra DevTools Export

This directory is a self-contained, sanitized devtools bundle aligned with the
public `Z63-Ultra/fenestra-devtools` layout.

See [the v1.0.0 release notes](CHANGELOG.md) for setup and compatibility.

## Contents

- `AGENTS.md`: agent onboarding rules requiring docs-first development,
  safety boundaries, tool routing, simulator gating and verification levels.
- `docs/fenestra-dev/`: C2.01 architecture, address/preimage rules, plugin and
  devtools guides, including stage-6 `[0x41800000, 0x451f8fff]`, `flags=0x3`,
  native-menu bit 9 and MiSans coverage rules, plus:
  - `DEV-LESSONS-AND-PITFALLS.md`: verified lessons, pitfalls and common errors.
  - `DEV-REQUIREMENTS-AND-GATES.md`: engineering requirements, security policy
    and pre-commit/PR gates.
  - `EMULATOR-TESTING-GUIDE.md`: integrating offline checks with `qemu-z63` and
    the full 10-stage emulator test workflow.
- `docs/z63-debug-bridge.md`: controlled debug bridge manual and `--json`
  examples, including `diagnose`, `doctor`, `smoke`, `pipeline`, `watch`,
  `tail-log`, `dashboard` and FDBG v1 read-only auto-negotiation fallback.
- `docs/DEBUG-CLI-QUICKSTART.md` + `tools/boot-diag-decode.py`: controlled
  debug CLI quick reference and offline 76-byte boot control-page decoder.
- `docs/DEVTOOL-USAGE-ZH.md`: one-page Simplified Chinese host DevTool guide
  (connection, common commands, measured speeds, troubleshooting).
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
.\scripts\z63_debug_cli.ps1 status --json
.\scripts\z63_debug_cli.ps1 diagnose --json
.\scripts\z63_debug_cli.ps1 doctor --json
.\scripts\z63_debug_cli.ps1 smoke --json
.\scripts\z63_debug_cli.ps1 dashboard --once --color never
```

## Windows WPD and WinUSB transport

Windows 下无论走 WPD 还是 WinUSB 驱动均可零外部依赖直连（严格只读、禁写
Flash）；需先在相机菜单显式开启 **「开发者模式」**（默认关，同时允许 USB 读写）。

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
  `A:\FENESTRA\GATE.CFG` and, via `host/fenestra_devtools.py`, allow-listed
  files under `A:\FENESTRA\`. They are gated by attachment, preimage checks,
  whitelist and idempotent request IDs.
- Card writes are controlled by the merged camera-side Developer Mode switch
  (default off; arms debug bridge feature id `24` and card write feature id `31`). Host
  `gate_set` hard-rejects feature ids `24`, `31`, and `32`, so developer mode,
  card write, and format protection cannot be enabled remotely. Other catalog
  features `1..40` are allowed only for non-hole entries.
