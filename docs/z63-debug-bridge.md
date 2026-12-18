# Z6III C2.01 read-only debug bridge

`debug_bridge.wlm` is a portable EL0 menu module. The C2.01 Port owns the
USB/PTP endpoint and the privileged probes; the module only presents an
explicit `Enable USB debug` / `Disable USB debug` switch and polls the bound
`z63.debug.bridge` provider. Default state after every boot is **disabled**.

## Safety boundary

- No operation writes memory, Flash, NOR, NAND, NVM, firmware or native code.
- No arbitrary native-call, shell, module upload, binary loader or Flash
  install path exists through this protocol. `WRITE_MEMORY` is a deliberately
  rejected wire opcode for fail-closed testing.
- Memory reads are restricted to the C2.01 DDR window
  `0xa00000000..0xa40000000`, length `1..512`, and every touched 4 KiB page is
  translation-probed before a volatile byte read. Device/MMIO is outside the
  accepted range.
- Registers are a fixed read-only list: `CurrentEL`, `DAIF`, `TTBR0_EL1`,
  `TTBR1_EL1`, `TCR_EL1`, `MAIR_EL1`, `VBAR_EL1`, `TPIDRRO_EL0`, `CNTPCT_EL0`,
  `CNTFRQ_EL0`.
- Host triggers are a fixed whitelist: `selftest` and `ui-refresh`. They are
  delivered to `debug_bridge.wlm`, acknowledged back to the Port and exposed
  as status readback. They do not navigate the stock menu, synthesize inputs
  or call firmware functions by address.
- Closing the module binding, disabling the menu switch, a module panic,
  PTP session change or shutdown revokes the endpoint.

## C2.01 stock preimages

The exact 88,830,365-byte C2.01 EG (`SHA-256 236bbd87...`) is checked by
`host/z63_ptp_profile.py`; mismatches abort Port generation before output.

| Item | Address | Length | SHA-256 |
| --- | ---: | ---: | --- |
| PTP lookup hook | `0x40830ce4` | 16 | `e7a0eaaf88320d5ef968d15c8dc951f897a1eb0710b84ff341da5f9a633c8e7c` |
| PTP session hook | `0x4082f8dc` | 16 | `16af5555c915553621fbc027032c6a295e86d76ea60ee7aa3c15122e251e6d20` |
| PTP operations hook | `0x40363bb4` | 16 | `0b5edb347f954483ab00f9ef40d860b249ac4f7ec3aaa1c23a169c9fbfb513e6` |
| PTP payload | `0x40831300` | 16 | `4bf0d5929cf7585759315d760e9cc2ffdcecd4d286cd895946c6ea790b8be892` |
| PTP capacity | `0x4083133c` | 8 | `e7faac6675aa155fee654b059e50adb7f4436b1f67906ac00edd187decebb138` |
| PTP incoming | `0x408313e4` | 8 | `c97468c646b68f998803e298ac602e1ab354727f5b2a5208b55f1780dcc807a7` |
| PTP response | `0x408313f0` | 16 | `55eca13144a775733578609eb8c07992a8179dff19321fafb2bb0c2253e42b1d` |
| PTP send | `0x408316c0` | 16 | `b06d974d4768a724878aab443d55dd8893191c505357142cc14b4bd94fd3b90b` |

The build also verifies call sites, the session word `0xa04afda4c`, the
operations array `0xa04afe2f0` with capacity `0x200`, and exact original
instruction words. At runtime `fx_z63_ptp_probe()` rechecks the unmodified
callback/continuation words before the endpoint can be enabled. Failure logs
`PTP stock preimage mismatch; bridge disabled`, forces PTP off, and makes the
binding attach fail with `FX_INTEGRITY`.

## Wire protocol

USB uses the existing Fenestra `FXP2` vendor operations `0x95e0..0x95e3` on
Windows WPD or Linux/macOS PyUSB. The debug backend operation is `10`.
Requests are 32 bytes: `FDBG`, version `1`, operation, nonzero request id,
arg0, address/u64, arg1 and reserved zero. Replies are `FDBR` with status,
length, read-only flag bit 0 set, completed trigger sequence and reserved zero.
Payloads are bounded to 768 bytes.

Operations: `STATUS(1)`, `REGISTERS(2)`, `READ_MEMORY(3)`, `MODULES(4)`,
`LOGS(5)`, `MENU(6)`, `TRIGGER(7)` and explicitly denied `WRITE_MEMORY(9)`.
Each call is an independent `FXP2` query; memory and log/module pagination are
host-side loops. Logs are the bridge's 16-record in-memory lifecycle/trigger
ring, not a full firmware log export. Module records describe active C2.01
workers.

## Build and test

```powershell
$env:PATH = '<MSYS2_MINGW64_BIN>;<PYTHON312_DIR>;' + $env:PATH
python -B fenestra.py module modules\debug_bridge\module.c --id debug_bridge --portable --required 0x310000 --output-dir build\debug_bridge --overwrite
$env:Z63_STOCK_EG_201 = '<path\to\stock-c201-eg.bi>'
python -B tools\verify_c201_ptp_preimages.py $env:Z63_STOCK_EG_201
python -B -m unittest tests.test_z63_debug_bridge tests.test_z63_boot -v
```

Copy `debug_bridge.wlm` to `A:\FENESTRA\` through the normal authorized card
workflow; this repository's build and tests never write a card, run QEMU or
claim physical-camera acceptance.

CLI (explicit invocation opens USB; import does not):

```powershell
python -B host\z63_debug_cli.py status
python -B host\z63_debug_cli.py registers
python -B host\z63_debug_cli.py modules
python -B host\z63_debug_cli.py logs --all
python -B host\z63_debug_cli.py menu
python -B host\z63_debug_cli.py read --address 0xa00000000 --length 256
python -B host\z63_debug_cli.py trigger --action selftest
```

All commands emit JSON with `read_only: true`. There is no write command.

## Verification boundary

Host tests compile and run the protocol fixture, the module state-machine
fixture, a fake FXP2/WPD-style transport and the real portable `.wlm` compiler
path. Static preimage verification uses the pinned stock EG when
`Z63_STOCK_EG_201` is set. QEMU, card writes, physical USB/PTP enumeration,
real menu rendering and runtime acceptance are intentionally unverified here.
Concurrent page unmapping while a memory read is in progress is not an atomic
snapshot; reads are best-effort and report `atomic_snapshot: false`.
