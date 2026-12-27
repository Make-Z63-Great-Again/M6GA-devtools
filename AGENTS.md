# AGENTS.md — fenestra-devtools

本文件对本仓库所有目录生效。中文为主；提交说明用英文。

## 强制原则：先读 Docs 再实现

**任何开发、修复、评审或测试任务，在动手改代码或执行操作前，必须先读对应文档（Docs）和 Skill，禁止凭印象直接实现。**

标准工作流：**读 Docs / Skill → 查固件解析仓（如涉及相机功能）→ 确认安全边界与验证层级 → 小步实现 → 跑闸门与测试（必要时结合 `qemu-z63` 冷启验证）→ 按 L1/L2/L3/L4 汇报结果**。

### 必读文档路由（按任务先读）

| 你要做的事 | 动手前必须先读 | 对应 Skill |
| --- | --- | --- |
| **首次接入 / 任何开发任务** | [DEV-REQUIREMENTS-AND-GATES.md](docs/fenestra-dev/DEV-REQUIREMENTS-AND-GATES.md)、[DEV-LESSONS-AND-PITFALLS.md](docs/fenestra-dev/DEV-LESSONS-AND-PITFALLS.md)、[ARCHITECTURE.md](docs/fenestra-dev/ARCHITECTURE.md) | `skills/z63-fenestra-dev/SKILL.md` |
| **涉及地址、前像、阶段 6、`flags=0x3`** | [C201-ADDRESS-TABLE.md](docs/fenestra-dev/C201-ADDRESS-TABLE.md)、[DEV-LESSONS-AND-PITFALLS.md](docs/fenestra-dev/DEV-LESSONS-AND-PITFALLS.md) | `skills/z63-fenestra-dev/SKILL.md` |
| **新建/修改 `.wlm`、原生菜单注入（bit 9）** | [PLUGIN-GUIDE.md](docs/fenestra-dev/PLUGIN-GUIDE.md)、[C201-ADDRESS-TABLE.md](docs/fenestra-dev/C201-ADDRESS-TABLE.md) | `skills/z63-fenestra-native-menu/SKILL.md` |
| **中文字库 MiSans / UI 文案** | [PLUGIN-GUIDE.md](docs/fenestra-dev/PLUGIN-GUIDE.md)（MiSans 章节）、[DEV-LESSONS-AND-PITFALLS.md](docs/fenestra-dev/DEV-LESSONS-AND-PITFALLS.md) | `skills/z63-fenestra-font-zh/SKILL.md` |
| **调试 CLI / USB/PTP / `boot-diag` 解码** | [z63-debug-bridge.md](docs/z63-debug-bridge.md)、[DEBUG-CLI-QUICKSTART.md](docs/DEBUG-CLI-QUICKSTART.md) | `skills/z63-fenestra-debug-bridge/SKILL.md` |
| **`GATE.CFG` / 统一目录 / 升级迁移** | [GATE-CFG-SAFETY.md](docs/GATE-CFG-SAFETY.md)、[fxgt2-unified-catalog.md](docs/fxgt2-unified-catalog.md) | — |
| **FAT32 8.3 短名 / 卡布局检查** | [FAT32-8DOT3-AUDIT.md](docs/FAT32-8DOT3-AUDIT.md) | — |
| **自定义快门声 WAV / `SHUTTER.CFG`** | [z63-shutter-sound-tools.md](docs/z63-shutter-sound-tools.md)、[z63-shutter-card-quickref.md](docs/z63-shutter-card-quickref.md) | — |
| **结合模拟器测试 / 改动涉及开机流程** | [EMULATOR-TESTING-GUIDE.md](docs/fenestra-dev/EMULATOR-TESTING-GUIDE.md) | — |

文档总索引见 [DEVTOOLS.md](docs/fenestra-dev/DEVTOOLS.md)。

## 仓库用途

Fenestra（Nikon Z6III，固件 C2.01）的开发文档、离线工具链与受控调试 CLI。这里是**只读为主**的仓库：读卡、读调试桥、解码启动诊断、审计配置、校验前置条件；唯一带写入能力的是卡部署工具，且只写卡上 `FENESTRA\` 目录。

## 目录结构

| 目录 | 内容 |
|---|---|
| `host/` | 调试 CLI（`z63_debug_cli.py`）、PTP 客户端与传输层（WPD、WinUSB）、C2.01 前像与设备档案 |
| `tools/` | 离线工具：启动诊断解码、`GATE.CFG` 检查、FAT32 8.3 审计、HIF/UI 检查、WLM 脚手架、卡部署、冒烟采集、公开闸门 |
| `scripts/` | 调试 CLI 的 PowerShell/shell 包装 |
| `docs/` | 架构、开发经验与要求、模拟器测试指南、调试桥手册、CLI 快速上手、各类审计与安全说明 |
| `skills/` | 四个 Agent `SKILL.md` 工作流（调试桥、开发、中文字体、原生菜单） |
| `tests/` | 自包含单元测试，不需要相机或原厂输入 |

## 如何使用本仓库开发（快速流程）

1. **先确认问题与范围**：在上方路由表打开对应 Docs / Skill，确认唯一目标平台是 `z63-c201`（不照抄 `z63-c202`）。涉及相机功能先查 `Make-Z63-Great-Again/Z-Firmware-Analysis` 的 `docs/`。
2. **先做离线预检，再动手实现**：
   - 新建 `.wlm` 用 `tools/fenestra_new_wlm.py` 生成脚手架（默认 portable `0x310000`；非 portable `core.hooks`/`FX_SDK_NATIVE` 仍须遵守租约、前像与回滚规则）。
   - 改配置/卡布局先用 `tools/check_gate_cfg.py`、`tools/check.py`、`tools/fat32_8dot3_audit.py` 预检。
   - 改中文/UI 先用 `tools/hif_reader.py`、`tools/stock_zh_glyph_guard.py`、`tools/fenestra_ui_lint.py` 校验。
   - 改地址/映射/绑定先核对 `host/z63_item51_preimages.py`、`host/z63_ptp_profile.py`、`host/z63_debug_preimages.py`，并用 `tools/w2_memory_map_audit.py`、`tools/wlm_binding_audit.py` 审计。
3. **小步实现并保持契约**：新功能默认关、遇错 fail closed、不改 stock 表、`APP_READY` 前禁卡 I/O、新增 CLI 命令必须归入 `READ_ONLY_COMMANDS` / 受控写 / `FORBIDDEN_COMMANDS`、新增公开包文件同步加入 `tools/export_devtools_bundle.py`。
4. **结合模拟器（`qemu-z63`）做测试**：
   - 改动影响开机流程、Loader/Core/Port、阶段 6 映射、前像门禁、`GATE.CFG` 启动行为或原生菜单表时，**必须按 [EMULATOR-TESTING-GUIDE.md](docs/fenestra-dev/EMULATOR-TESTING-GUIDE.md) 完成 10 阶段测试**（含冷启、`APP_READY` 前零卡 I/O、76 B 控制页 `boot-diag-decode.py` 解码、负向 fail-closed 注入、调试桥拒绝矩阵与回退循环）。
   - 不要把 `fenestra-devtools` 的离线单测（L1）或模拟器通过（L3）宣称为真机验收（L4）。
5. **过闸门并汇报**：跑完脱敏闸门、语法编译、全量单测与（如有需要）独立导出包校验，清理残留目录，按 L1/L2/L3/L4 明确标注“通过 / 失败 / 未测”。

## 本机工具

本机路径不写进仓库，实际取值在 `AGENTS.host.md`（已 gitignore）。

| 变量 | 含义 |
|---|---|
| `PYTHON` | 调试 CLI 包装脚本使用的 Python 可执行文件，未设则用 `python` |
| `FENESTRA_LLVM_BIN` | 可选。工具链 bin 目录，仅在本机运行需要 LLVM 的离线工具时设置 |

## 调试 CLI 用法

所有子命令都输出 JSON（包装脚本自动加 `--json`）：

```powershell
# 只读子命令：诊断、体检、冒烟、状态、寄存器、读内存、模块、日志、菜单、配置读、探针读、监视、尾随日志
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\z63_debug_cli.ps1 doctor
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\z63_debug_cli.ps1 diagnose
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\z63_debug_cli.ps1 smoke --report <new-report.json>
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\z63_debug_cli.ps1 read --address 0x401ff000 --length 76 --output <BOOT-DIAG-76.bin>
python -B tools\boot-diag-decode.py <BOOT-DIAG-76.bin>
```

`FORBIDDEN_COMMANDS` 里的命令（Flash/NOR/NAND 写、NVM 写、固件加载、任意地址写）在 CLI 里被硬性拒绝，不要尝试绕过。详细说明见 `docs/z63-debug-bridge.md`、`docs/DEBUG-CLI-QUICKSTART.md`。

## 常用命令

```powershell
# 公开闸门：每次提交前必须 0 违规
python -B tools\check_public_sanitization.py

# 全部测试（不需要相机）
python -B -m unittest discover -s tests
```

跑完测试会留下 gitignore 的残留目录（`build/`、`samples/`、`tools\__pycache__\`），清理后再看 `git status`。

## 硬约束

1. **绝不写相机 Flash/NOR/NAND/NVM，不刷固件。** 本仓库所有工具都不该有这类能力；新增代码如果碰机身内部存储，直接不做。
2. **不写卡。** 实体卡只由主管写。`tools/fenestra_deploy.py` 是给主管用的卡部署工具，worker 不要运行它；开发/验证只在离线目录和单元测试里做。
3. **新功能默认关。** 涉及开关、门控的工具改动，默认行为必须是"不做"。
4. **开机早期禁止卡 I/O。** 如果改到会影响相机端开机流程的东西（极少见），`APP_READY` 之前不得有卡读写；且改开机流程必须 QEMU 冷启通过才能出包。
5. **不自行 push。** 本地提交可以，推送由主管统筹。
6. **提交前过 `tools/check_public_sanitization.py`。** 本机路径、固件文件名/哈希、`out/` 报告、日志、二进制、模型/会话标识一律不进仓库。

## 提交规范

- 提交小而独立；通用 Fenestra 工具改动与 Z63 专有改动分开，方便提上游。
- 新增 CLI 子命令必须同时进 `READ_ONLY_COMMANDS` 或明确归入受控写入，不能有"未分类"的命令。
- 汇报写明：commit、验证结果（跑了哪个闸门、哪个测试集、结果数字）。没验证的不要写成已验证。


## 固件解析参考

开发或修复任何相机功能前，先查组织私有仓 `Make-Z63-Great-Again/Z-Firmware-Analysis` 的 `docs/`，其中收录 ZR、Z6III 等 EXPEED 7 固件解析成果。公开仓只引用文档名，不复制解析产物、密钥、固件镜像或文档原文。

入口文档按用途使用：

- `README`：解析仓总览、范围和证据边界。
- `FEATURE_MAP`、`FUNCTION_CATALOG`：功能与函数索引。
- `DIFF_Z63_ZR`：Z63 与 ZR 的差异。
- `PORTING_ZR_TO_Z63`、`PORTING_PLAN`、`PORTING_GAPS`：移植路径、计划和缺口。
- `MENU_ENABLE`、`MENU_PORTING`：菜单启用与移植参考。

按主题查阅：

- 色彩：`LOG3G10_CURVE`、`COLOR_LUT_PORT`、`LUT_CONSUMERS`、`DSP_PIPELINE`。
- 视频格式/R3D：`R3D_PAYLOAD`、`FORMAT_WRITER`、`FORMAT_RECORD_FILL`、`MOVIE_CONTAINERS`、`CODEC_MATRIX`。
- 照片：`EG_PHOTO_PIPELINE`、`HEVC_STILL_*`、`STILL_CODEC_TASKS`。
- 陀螺仪：`VR_*`、`EG_VR_VIDEO_METADATA`。
- 系统：`EG_SYSTEM_RUNTIME`、`STORAGE_PLAYBACK`。

使用文档中已核实的地址前，仍需对目标固件版本重新核对。解析产物、密钥、固件镜像和文档原文不得复制进公开仓，公开仓只引用文档名。

## Collaboration rules

- Use a branch named `<topic>-<yyyymmdd>` from the current `main` or the explicitly documented dependency branch. Keep one theme per pull request.
- PR descriptions must include background, changed files and behavior, validation (QEMU and/or real camera), and known limitations.
- Run `tools/check_public_export.py` or this repository's documented public sanitization check before pushing, and require zero findings. Never include `out/`, logs, local absolute paths, private keys, or factory images.
- Never push `main`, force-push another developer's branch, or merge a pull request. Maintainers decide review and merge.
- Commit messages use `<type>(<scope>): <imperative summary>`, for example `fix(port): bound APP_READY retry`.
- Safety rules are mandatory: never write camera Flash, NOR, NAND, or NVM. No card I/O before APP_READY. New features default off. QEMU and host evidence must be labeled separately from real-camera acceptance.
- Repository roles are separate. `fenestra-z6iii` contains source, Port, Core, and WLM modules. `fenestra-devtools` contains the host debug bridge and deployment tooling. `qemu-z63` contains the offline emulator and fixtures. `Z63-Ultra` contains the public project portal and status documents.
- Machine-specific paths and credentials belong in the gitignored `AGENTS.host.md`, never in tracked files.
