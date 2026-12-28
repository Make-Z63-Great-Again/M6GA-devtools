# Z6III C2.01 DevTools 索引

本目录与公开的 `Z63-Ultra/fenestra-devtools` 保持同一套使用习惯，并补入
C2.01 阶段 6、原生菜单、MiSans 与受控 debug bridge 的最新约束。

## 入口

| 入口 | 用途 |
| --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Loader/Core/Port/WLM 分层、阶段 6 与前像规则 |
| [C201-ADDRESS-TABLE.md](C201-ADDRESS-TABLE.md) | C2.01 已核验地址、bit-9 坑位 |
| [PLUGIN-GUIDE.md](PLUGIN-GUIDE.md) | `.wlm`、原生菜单、MiSans、构建与验证流程 |
| [DEV-LESSONS-AND-PITFALLS.md](DEV-LESSONS-AND-PITFALLS.md) | 开发经验、高频错误与避坑指南 |
| [DEV-REQUIREMENTS-AND-GATES.md](DEV-REQUIREMENTS-AND-GATES.md) | 开发要求、安全边界、四级验证与提交前闸门 |
| [EMULATOR-TESTING-GUIDE.md](EMULATOR-TESTING-GUIDE.md) | 结合 `qemu-z63` 模拟器的测试方法与 10 阶段完整流程 |
| [debug bridge 指南](../z63-debug-bridge.md) | 受控 USB/PTP 协议、CLI 与 `--json` 样例 |
| [DevTool 使用说明](../DEVTOOL-USAGE-ZH.md) | 卡读写、按名称直达菜单、`menu-debug` 自动调试与 `--usb-screen` USB 直连截图 |
| `skills/z63-fenestra-dev/SKILL.md` | 通用开发者 Agent 入口 |
| `skills/z63-fenestra-native-menu/SKILL.md` | 原生菜单注入与 bit-9 规避 |
| `skills/z63-fenestra-font-zh/SKILL.md` | MiSans 覆盖检查与 stock 回退 |
| `skills/z63-fenestra-debug-bridge/SKILL.md` | debug bridge 操作与安全红线 |

## 离线工具

| 工具 | 说明 |
| --- | --- |
| `tools/hif_reader.py` | 解析 HIF v1.0.2 writer subset，输出有效字形覆盖 JSON |
| `tools/stock_zh_glyph_guard.py` | 对照 stock/MiSans 覆盖清单检查标签并可选生成回退头 |
| `tools/fenestra_new_wlm.py` | 零外部依赖生成标准 WLM 脚手架、manifest、前像占位和宿主测试 |
| `host/ptp_wpd.py` | Windows WPD 传输；comtypes 不可用时自动回退纯 ctypes vtable 驱动 |
| `host/ptp_winusb.py` | Windows WinUSB 纯 ctypes 传输与双路 diagnose 回退 |
| `host/z63_debug_cli.py` | 受控诊断（含 FDBG v1 只读回退）、doctor、smoke、pipeline、watch、tail-log 与 dashboard |
| `tools/fenestra_deploy.py` | 安全卡部署：自动备份原卡 FENESTRA、保护关键配置/状态文件、逐文件 SHA-256 校验 |
| `tools/fenestra_smoke.py` | 只读真机冒烟入口：一键采集 status/modules/logs/menu/registers 并输出 JSON 报告 |
| `tools/fenestra_ui_lint.py` | 检查 UI 文本、宽度预算、编码和字形覆盖 |
| `tools/w2_memory_map_audit.py` | 静态检查内存区间边界、对齐和重叠 |
| `tools/zh_font_bench.py`, `tools/zh_layout_stress.py` | 字库查询和版式压力测试 |
| `tools/debug_trace_analyzer.py` | 离线 AArch64 调试追踪快照分析 |
| `tools/wlm_binding_audit.py` | `.wlm` 绑定、SDK 注册与能力一致性审计 |
| `tools/media_meta_validator.py` | 合成 HEIF/XMP 媒体夹具结构校验 |
| `tools/nef_xmp_sidecar_tool.py` | 照片裁切/反挤压 XMP 边车校验 |

这些工具只读本地合成输入，不连接相机，不加载原厂原像，也不写卡。

面向协作者的 C2.01 非 portable 扩展可使用 `core.hooks` 与
`FX_SDK_NATIVE`（`0x80000`）能力位；生成器默认仍保持 portable
`0x310000` 脚手架。Flash/NOR/NAND 写擦除、内部 NVM 写、刷机与任意地址写
始终禁止。公开包不内嵌原厂整机 SHA-256；需要整机绑定时在本地设置
`FENESTRA_C201_IMAGE_SHA256`，窗口前像仍逐字节校验。

## 快速命令

```powershell
python -B -m unittest tests.test_hif_reader tests.test_stock_zh_glyph_guard `
  tests.test_w5_zh tests.test_fenestra_ui_lint tests.test_w2_memory_map_audit -v
python -B -m unittest tests.test_ptp_client tests.test_z63_debug_stream -v
python -B -m unittest tests.test_z63_item51 tests.test_z63_debug_bridge `
  tests.test_z63_fenestra_gate -v
```

## 一键导出独立包

```powershell
python -B tools\export_devtools_bundle.py
```

默认在系统临时目录创建独立导出目录，复制公开结构、4 个 Skill、C2.01 文档、
CLI 包装、检查工具与测试，并在该目录重新执行全量单测和脱敏审计；也可用
`--output <输出目录>` 指定一个空目录。脚本不会写入仓库构建目录，导出完成后
保留临时路径供审阅。

## WLM 脚手架

`tools/fenestra_new_wlm.py` 只依赖 Python 标准库，`--category` 必须是
`extension_gate` 目录里的 feature ID。生成器自动写入一致的
`feature_id`/provider 绑定、MiSans UI 文本校验和 fail-closed 前像占位：

```powershell
python -B tools\fenestra_new_wlm.py demo_nraw `
  --category nraw_tier --menu-text "N-RAW 画质" `
  --output-dir build\demo_nraw
```

如需在实际应用中发布中文，再追加 `--glyph-manifest <coverage-json>`；
生成器会校验菜单文本及固定 UI 文案是否都在 `fenestra-hif-coverage/v1`
清单中。生成目录包含 `<id>.c`、`<id>.h`、`<id>.manifest.json`、
`<id>.preimages.json` 和 `tests/test_<id>.py`。

公开仓的 CI 模板为 `.github/workflows/devtools-sanitized-ci.yml`，自动执行
脱敏扫描、Python 语法编译、单元测试与独立导出包校验。

字体覆盖示例：

```powershell
python -B tools\hif_reader.py <FONT_INPUT> > build\misans-coverage.json
python -B tools\stock_zh_glyph_guard.py `
  --labels <LABELS_JSON> --stock <STOCK_COVERAGE_JSON> `
  --misans <MISANS_COVERAGE_JSON>
```

## 受控 CLI 与 `--json`

统一入口：

```powershell
.\scripts\z63_debug_cli.ps1 status --json
.\scripts\z63_debug_cli.ps1 doctor --json
.\scripts\z63_debug_cli.ps1 smoke --json
.\scripts\z63_debug_cli.ps1 config-get --key 0 --json
.\scripts\z63_debug_cli.ps1 flash-write --json
.\scripts\z63_debug_cli.ps1 diagnose --json
.\scripts\z63_debug_cli.ps1 pipeline --keys menu,right,ok,back --module cfgmenu --json
.\scripts\z63_debug_cli.ps1 watch --cycles 5 --jsonl -
.\scripts\z63_debug_cli.ps1 tail-log --after 0 --cycles 1 --jsonl -
.\scripts\z63_debug_cli.ps1 dashboard --once --color never
python -B tools\fenestra_deploy.py --card <CARD_DIR> --src <SRC_DIR> --dry-run
python -B tools\fenestra_smoke.py --report build\smoke.json
```

Linux/macOS shell 入口为 `scripts/z63_debug_cli.sh`。包装脚本只定位仓库根
并调用 `host/z63_debug_cli.py --json`，不包含机器绝对路径。

`status --json` 的代表性输出（设备身份字段可省略）：

```json
{
  "command": "status",
  "read_only": false,
  "command_is_read_only": true,
  "flash_write": false,
  "nvm_write": false,
  "firmware_write": false,
  "nor_write": false,
  "nor_erase": false,
  "nand_write": false,
  "nand_erase": false,
  "arbitrary_memory_write": false,
  "payload_limit": 1024,
  "result": {
    "protocol": 2,
    "read_only": false,
    "write_enabled": true,
    "scope": "controlled_ram_and_volatile_debug_config",
    "volatile_debug_config": "RAM config[8] via CONFIG_GET/CONFIG_SET (not GATE.CFG)",
    "persistent_gate_config": "A:\\FENESTRA\\GATE.CFG via GATE_GET/GATE_SET only",
    "modules": {"total": 15, "active": 14},
    "preimage_ok": true
  }
}
```

写入 Flash 的请求在主机侧直接拒绝（退出码 2），不会打开 USB/PTP：

```json
{
  "command": "flash-write",
  "accepted": false,
  "reason": "Flash/NOR/NAND write and erase operations are prohibited; only controlled RAM and volatile debug config are available; GATE.CFG changes require GATE_SET",
  "flash_write": false,
  "nvm_write": false,
  "nor_write": false,
  "nor_erase": false,
  "nand_write": false,
  "nand_erase": false,
  "arbitrary_memory_write": false
}
```

**红线：`flash-write`、`flash-erase`、`nor-write`、`nor-erase`、
`nand-write`、`nand-erase`、`write-memory` 永远不是可用命令。** 即使直连
线协议，`FLASH/NOR/NAND` 写擦除和任意内存写 opcode 也必须返回 `denied`。
