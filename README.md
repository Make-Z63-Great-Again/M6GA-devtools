# Z6III C2.01 Fenestra DevTools Export

This directory is a self-contained, sanitized devtools bundle aligned with the
public `Z63-Ultra/fenestra-devtools` layout.

## Contents

- `docs/fenestra-dev/`: C2.01 architecture, address/preimage rules, plugin and
  devtools guides, including stage-6 `[0x41800000, 0x451f8fff]`, `flags=0x3`,
  native-menu bit 9 and MiSans coverage rules.
- `docs/z63-debug-bridge.md`: controlled debug bridge manual and `--json`
  examples, including `diagnose`, `pipeline`, `watch` and `tail-log`.
- `host/`: read-only PTP client, controlled debug CLI and C2.01 preimage
  profiles.
- `host/ptp_wpd.py`: comtypes WPD client with pure-ctypes COM vtable fallback.
- `scripts/`: sanitized PowerShell and shell wrappers for the debug CLI.
- `skills/`: four reusable Agent `SKILL.md` workflows.
- `tools/`: offline HIF/UI/memory-map/preimage checks.
- `tools/fenestra_new_wlm.py`: zero-dependency WLM scaffold generator.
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

## Controlled CLI

```powershell
.\scripts\z63_debug_cli.ps1 status --json
```

The wrapper never grants arbitrary memory writes or Flash/NOR/NAND writes.
