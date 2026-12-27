# 结合模拟器（`qemu-z63`）进行测试与完整测试流程

本文说明如何把 `fenestra-devtools` 的离线工具、受控调试 CLI 与离线模拟器仓 `qemu-z63` 结合起来开展验证，并给出**完整的模拟器测试流程**（10 个阶段）、失败停止条件和标准报告模板。

> 边界声明：`fenestra-devtools` 本身不包含 `qemu-z63` 源码或原厂固件镜像，也不在自动化单测中启动 QEMU。本文不硬编码 `qemu-z63` 的私有命令行参数；实际启动参数以 `qemu-z63` 仓库的说明为准，本机路径写在已 gitignore 的 `AGENTS.host.md` 中。

---

## 一、模拟器在验证体系中的定位

| 维度 | `qemu-z63` 能验证（L3） | `qemu-z63` 不能验证（必须留给 L4 真机） |
| --- | --- | --- |
| 启动与装载 | 冷启动链路、`BOOT.BIN` -> `PORT` -> `.wlm`、非阻塞早期引导、`APP_READY` 前零卡 I/O | 真实卡槽供电抖动、真实存储卡控制器时序差异 |
| 内存与映射 | 阶段 6 映射访问、`flags=0x3` 延后规则、W^X/异常捕获、DDR 边界 | 并发真实 DMA/硬件外设对页表和缓存的影响 |
| 控制页与诊断 | `0x401ff000` 76 B 启动控制页锁存字段、崩溃/异常寄存器与追踪快照 | 真实运行期硬件看门狗、完整功耗/温升行为 |
| 逻辑与回退 | 原生菜单数据表（含 bit-9）、`GATE.CFG` 门禁、fail-closed 注入、stock 回退、协议帧状态机 | 真实 LCD/EVF 扫描像素、字体渲染抗锯齿、物理触摸坐标手感 |
| 外设与 I/O | 合成按键/事件输入、模拟卡文件读写、协议级 `FDBG` 拒绝与幂等 | 真实传感器/录像码流、真实扬声器快门声、物理 USB/WPD/WinUSB 枚举 |

**核心原则**：
- 任何影响开机流程、Loader/Core/Port 装载、阶段 6 映射、前像门禁或 `GATE.CFG` 启动策略的改动，**必须先通过完整的 QEMU 冷启动测试才能出包**。
- QEMU 通过**不等于**真机验收通过；测试报告必须将 L1/L2/L3/L4 分开记录。

---

## 二、模拟器与 `fenestra-devtools` 的分工配合

```text
[1] 源码与离线预检（fenestra-devtools）
    ├─ check_public_sanitization.py / unittest
    ├─ check_gate_cfg.py / check.py
    ├─ fat32_8dot3_audit.py
    ├─ hif_reader.py + stock_zh_glyph_guard.py + fenestra_ui_lint.py
    ├─ wlm_binding_audit.py + w2_memory_map_audit.py
    └─ z63_shutter_audio.py + verify_shutter_card.py
            │
            ▼（仅预检全部通过后进入）
[2] 虚拟测试卡与构建产物准备（fenestra-z6iii + 隔离目录）
    ├─ 目标 z63-c201 / dist --no-embedded
    └─ 放入虚拟卡镜像 A:\FENESTRA\（严禁指向实体卡）
            │
            ▼
[3] 模拟器执行与故障注入（qemu-z63）
    ├─ 正向冷启 / 菜单与开关 / 调试桥协议 / 重启循环
    └─ 负向 fail-closed 注入（篡改前像、坏配置、缺失文件、非法指令）
            │
            ▼（导出只读快照、76 B 控制页、追踪与日志）
[4] 离线解码与复核（fenestra-devtools）
    ├─ boot-diag-decode.py <BOOT-DIAG-76.bin>
    ├─ debug_trace_analyzer.py <trace-snapshot>
    └─ 受控 CLI 协议夹具/离线报告复核
```

---

## 三、完整的模拟器测试流程（10 个标准阶段）

一轮“完整”的模拟器测试必须按顺序覆盖以下 10 个阶段，不能只跑一次“能进菜单”就宣称通过。

### 阶段 1：环境准入与基线锁定

- **目的**：确保测试可复现、宿主资源足够且不误碰实体卡。
- **操作**：
  1. 记录被测 `fenestra-z6iii`、`fenestra-devtools`、`qemu-z63` 的分支与 commit SHA；确认唯一目标为 `z63-c201`。
  2. 在 `fenestra-devtools` 运行环境体检（不打开相机）：
     ```powershell
     powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\z63_debug_cli.ps1 doctor
     ```
     关注告警阈值：可用内存 `< 6 GiB`、系统盘可用空间 `< 50 GiB`。
  3. 确认本轮只挂载**虚拟卡镜像 / 临时目录**，不接入物理相机或实体卡。
  4. 本机路径与输入文件仅从 `AGENTS.host.md` 读取，输出统一写入未跟踪的临时目录（如 `out/` 或系统临时目录）。
- **通过标准**：基线 commit 清晰、目标正确、资源无严重告警、无实体设备误挂载。

### 阶段 2：静态与离线预检（进模拟器前的门禁）

- **目的**：在启动模拟器前拦住低级格式、配置、短名、字体和脱敏问题。
- **操作**：按变更范围执行以下全部适用检查：
  ```powershell
  # 脱敏与自包含单测
  python -B tools\check_public_sanitization.py
  python -B -m unittest discover -s tests -p "test_*.py" -v

  # GATE.CFG 与统一目录（首次升级/全关基线）
  python -B tools\check.py
  python -B tools\check_gate_cfg.py --source unified <staging-gate-cfg>

  # FAT32 8.3 短名风险预检（若测试 FAT32 路径）
  python -B tools\fat32_8dot3_audit.py <staging-fenestra-dir>

  # 前像、内存图与 WLM 绑定审计
  python -B tools\verify_c201_ptp_preimages.py <authorized-input> --quiet
  python -B tools\w2_memory_map_audit.py < <synthetic-arena-fixture.json>
  python -B tools\wlm_binding_audit.py <binding-inputs...>

  # 中文字库覆盖与 UI 版式（若改动文案或字体）
  python -B tools\hif_reader.py <font-input> > <temp-dir>\misans-coverage.json
  python -B tools\stock_zh_glyph_guard.py --labels <labels.json> --stock <stock.json> --misans <temp-dir>\misans-coverage.json
  python -B tools\fenestra_ui_lint.py <ui-fixture.json>

  # 自定义快门声（若改动音频或配置）
  python -B scripts\verify_shutter_card.py
  ```
- **通过标准**：脱敏闸门 `0` 违规；涉及的全部离线工具返回 `0`（`check_gate_cfg.py` 首次升级策略要求 `0 CLEAR`）。任何一项失败即停，禁止跳过直接进模拟器。

### 阶段 3：测试产物与虚拟卡镜像准备

- **目的**：构造与真机部署一致的卡目录结构，并准备正向与负向测试集。
- **操作**：
  1. 确认 C2.01 卡包按 `dist --no-embedded` 构建，记录 `BOOT.BIN`、`PORTS\P_236BBD.BIN`、`*.wlm`（含 `debug_bridge.wlm`）的字节数与 SHA-256。
  2. 核对卡上目录布局：
     ```text
     A:\FENESTRA\
       BOOT.BIN
       PORTS\P_236BBD.BIN
       GATE.CFG          # 正向首轮基线建议：20 B FXGT2，总关且全位清零
       FONTS\ZH_CN.HIF   # 如测试中文字库
       SHUTTER.CFG       # 如测试快门声（位于上一级，不在 SHUTTER\ 内）
       SHUTTER\*.WAV     # 如测试快门声
       *.wlm
     ```
  3. 至少准备两类镜像场景：
     - **标准 exFAT 基线镜像**（主路径）；
     - **FAT32 派生镜像**（如需要验证 8.3 短名兼容性，使用 `fat32_8dot3_mapping.tsv` 显式短名，不混放新旧名）。
  4. 单独备份一份已知良好基线镜像，供异常恢复与回退测试使用。
- **通过标准**：所有产物哈希已记录，卡布局正确，无 `~` 别名风险，受保护文件状态符合用例预期。

### 阶段 4：冷启动全链路与早期卡 I/O 约束测试

- **目的**：验证系统能否安全冷启到 `APP_READY`，且早期无违规行为。
- **操作**：
  1. 在 `qemu-z63` 中执行**冷启动**（清空易失状态，不复用热快照）。
  2. 追踪从 Loader 早期进入 -> Core 初始化 -> Port 校验/复制/安装 -> 惰性挂载 -> `APP_READY` 的完整阶段。
  3. 校验 **`APP_READY` 之前没有卡读写 I/O**（含配置读取、日志落盘、字体读取）。
  4. 校验阶段 6 映射检查行为：映射内窗口 `flags=0x0`；映射外窗口必须 `flags=0x3`（`DEFERRED | HOST_VERIFIED`），无 `HOST_VERIFIED` 或未标记的地址不得解引用。
  5. 从模拟器导出的 `0x401ff000` 精确 **76 B** 启动控制页快照，使用本仓解码器核对：
     ```powershell
     python -B tools\boot-diag-decode.py <temp-dir>\BOOT-DIAG-76.bin
     ```
- **通过标准**：
  - 全程无未捕获异常、死循环、卡死或提前卡 I/O；
  - `boot-diag-decode.py` 退出 `0`，且满足：
    - `phase=4/READY`；
    - `gate` 含 `ATTACHED`、`READY`、`COMMITTED`，且不含 `ABORT`、`ROLLBACK_FAILED`、`COMMIT_UNCERTAIN`；
    - `core_stage=8/COMPLETE`、`core_result=0/OK`；
    - `loader_abi=3`、`loader_flags=0x0000007f`；
    - `boot_drive=0x46584441(A)`、`mount_latch=READY`；
    - `alias_address=0x0000000070000000`、`port_state != 0`、`progress_seq > 0`。
  - 注意：`phase=4/READY` 单独**不算通过**。

### 阶段 5：负向与 fail-closed 故障注入测试

- **目的**：证明出错时“宁可安全不启/回退原厂，绝不带着错数据乱跑”。
- **必测场景矩阵**（按改动相关性可增不可减核心项）：

| 场景 | 注入方法 | 预期结果（必须 fail closed） |
| --- | --- | --- |
| 缺失/损坏 `P_236BBD.BIN` | 删除或翻转 1 字节 | 拒绝安装，不崩溃，保留原厂可启动 |
| 前像不匹配 | 改动任一被钉住窗口的 1 字节 | 触发 `FX_INTEGRITY` / `preimage_ok=false`，回滚并撤销端点 |
| 映射外未核验窗口 | 仅设 `DEFERRED` 无 `HOST_VERIFIED` 或无标记 | 拒绝解引用并安全中止 |
| `GATE.CFG` 缺失/坏 CRC/坏魔数 | 删文件、改 CRC、塞入 `FXGT3` 或 32 B 未知记录 | 不得静默全开；维持默认关或安全拒载 |
| 高危旧 `GATE.CFG` | 放入 `FXGT1` 或 `bit 16` 置位的 `r5-c4` | 预检必报 `HOLD`/`C4_AUTO_ENABLE_RISK`；运行期不得误启未授权项 |
| 含 `~` 的 FAT32 WLM 名 | 放置 `DEBUG_~1.WLM` | C2.01 跳过该模块，不引发加载器崩溃 |
| 缺失/损坏 `ZH_CN.HIF` | 删除或截断字体文件 | 回退 stock 字体，不卡死启动 |
| 缺失/损坏 `SHUTTER.CFG` 或 WAV | 破坏 CRC 或删文件 | 清空选择并回退原厂快门声 |
| WLM 损坏或重复加载 | 坏魔数/超界/缺失依赖 | 仅拒绝该模块并记录状态，不拖垮宿主菜单与 Core |

- **通过标准**：所有负向用例均按预期 fail closed，无静默误启用、无越界崩溃、无卡死。

### 阶段 6：功能、原生菜单与状态机行为测试

- **目的**：验证正向开启后各模块逻辑、菜单结构与关闭回退完全正确。
- **操作**：
  1. 确认所有新功能在**默认关闭**下启动，行为与关闭基线一致。
  2. 通过受控配置开启目标功能后**再次冷启**（验证“只决定下次启动，不热激活”）。
  3. 检查原生菜单注入结果（数据结构级，非像素级）：
     - 未原地修改 stock 表；
     - 所有新增行满足 `(word[4] & 0x221d) == 0`、`(word[4] & 0x40) == 0x40`、`word[2] == 0xffff`、`word[5] == 0xffff`；
     - 分别从 **页面 getter、文本 getter、事件回调** 三个入口验证行数量、顺序、page identity、控制值与 Back/Menu/滚动事件。
  4. 验证 WLM 入口反复进入时的状态保持，无栈指针返回；注入 `FX_BUSY`、`FX_EMPTY`、陈旧 revision 验证重试/拒绝路径。
  5. 验证关闭开关并冷启后，页面、文本、事件和字体完全回退 stock。
- **通过标准**：默认关、冷启生效、bit-9 与三入口断言全过、关闭后完整回退。

### 阶段 7：受控调试桥与安全拒绝矩阵测试

- **目的**：验证协议层在正常与越界请求下的安全边界（可在模拟器调试通道及离线夹具上执行）。
- **操作**：
  1. 验证开机后 `USB Debug` 默认为 `disabled`；未显式启用前不响应调试操作。
  2. 启用后验证 `FDBG v2` 基础只读操作（`STATUS`、`REGISTERS`、`MODULES`、`LOGS`、`MENU`、`READ_MEMORY`、`TRIGGER`），以及对 `v1` 端点的只读自动回退与控制命令本地拒绝。
  3. 验证 `READ_MEMORY` 边界：仅放行允许范围（B 版 DDR `[0xa00000000, 0xa3fffffff]` 单次 `1..512 B`；bootdiag 版额外仅放行 `0x401ff000` 精确 `76 B`），MMIO/越界地址/错误长度必须返回 `denied`/`bounds`。
  4. 验证受控写边界：白名单按键、256 B scratch `probe-write` + `probe-read` 回读、`config-get` / `config-set` 对 `GATE.CFG` 写入并回读、`request_id` **同号同参幂等缓存** 与 **同号异参报 `integrity`**。
  5. **安全红线验证**：对 `WRITE_MEMORY(9)`、`FLASH_WRITE/ERASE(17/18)`、`NOR_WRITE/ERASE(19/20)`、`NAND_WRITE/ERASE(21/22)` 全部发包测试，确认均返回 `denied`；CLI 同名命令在打开传输前返回退出码 `2`。
- **通过标准**：拒绝矩阵 100% 拒绝；所有受控写标志符合预期且 Flash/NOR/NAND/NVM/任意写标志恒为 `false`。

### 阶段 8：稳定性、异常追踪与恢复循环测试

- **目的**：发现内存泄漏、租约未释放、环形缓存异常、异常标志残留与回退不彻底问题。
- **操作**：
  1. 连续执行多轮“冷启动 -> 启用/交互 -> 关闭 -> 关机”循环（建议至少 3–5 轮）。
  2. 验证字体重复 `APPLY` / `RESTORE` 多次后不崩溃、缓存不误释放。
  3. 验证 `logs` 超过 16 条环形缓存后 `dropped > 0` 且游标 `after` 续读正常。
  4. 验证异常/panic 路径下调试端点会被撤销，并确认导出的 AArch64 追踪快照可用 `tools/debug_trace_analyzer.py` 正常解析。
  5. 验证 `B_236BBD.FLG` 存在时的保护行为，以及从备份镜像**整套**回退后冷启恢复正常。
- **通过标准**：多轮循环无状态漂移、无泄漏/崩溃，追踪快照可解释，整套回退验证通过。

### 阶段 9：产物归档与公开脱敏复核

- **目的**：留存可审计证据，确保不污染仓库。
- **操作**：
  1. 将 `BOOT-DIAG-76.bin` 解码 JSON、冒烟/用例结果摘要、关键 SHA-256 存入未跟踪的归档目录（勿放入仓库跟踪路径）。
  2. 清理测试残留目录（如 `build/`、`samples/`、`tools\__pycache__\`），检查 `git status`。
  3. 重新运行 `python -B tools\check_public_sanitization.py` 确保 `0` 违规。
- **通过标准**：证据齐备、仓库干净、脱敏闸门 `0` 违规。

### 阶段 10：向真机验收（L4）交接判定

- **放行条件**：阶段 1–9 全部通过，且无未解释的异常日志、前像告警或 `HOLD`/`INVALID`。
- **交接清单**（交由主管决策是否写实体卡）：
  - 列出本轮测试覆盖的精确包 SHA-256 与 commit；
  - 提供真机首轮只读清单（`diagnose` -> `doctor` -> `smoke` / `status` / `modules` / `logs` / `menu` -> 若为 bootdiag 包则读 `0x401ff000` 76 B 并解码）；
  - **显式列出仍“未测（待真机验收）”的项目**：真实 LCD/EVF 像素、中文渲染观感、传感器/录像/RAW 输出、物理扬声器音质、真实 USB/WPD/WinUSB 连接与断连、真实卡插拔与功耗温升。

---

## 四、失败停止条件（Stop Conditions）

执行中出现以下任一情况，**立即停止推进后续阶段**，保留现场快照与完整输出：

1. `check_public_sanitization.py` 或任一阶段 2 离线门禁失败；
2. 模拟器冷启动在 `APP_READY` 前出现任何卡 I/O；
3. `boot-diag-decode.py` 出现 `ABORT`、`ROLLBACK_FAILED`、`COMMIT_UNCERTAIN` 或 `core_result != OK`；
4. 任一负向注入用例未 fail closed（例如坏配置反而启用功能、映射外地址直接解引用）；
5. 任一 `FORBIDDEN_COMMANDS` 或禁止 opcode 未返回拒绝；
6. 原生菜单回归出现 `word[4] & 0x221d != 0` 或关闭后未完全回退 stock。

---

## 五、标准模拟器测试报告模板

可在 PR 描述或阶段总结中直接复用：

```markdown
## 模拟器测试报告（L3 · qemu-z63）

- **目标平台**：z63-c201
- **基线版本**：fenestra-z6iii `<sha>` / fenestra-devtools `<sha>` / qemu-z63 `<sha>`
- **测试产物哈希**：BOOT.BIN `<sha256>` / P_236BBD.BIN `<sha256>` / 测试包 `<name>`

| 阶段 | 状态 | 证据 / 备注 |
| --- | --- | --- |
| L1 离线单测与脱敏闸门 | 通过 / 失败 / 未测 | sanitize: 0 违规；unittest: N/N |
| L2 宿主构建与前像门禁 | 通过 / 失败 / 未测 | 说明前像与映射检查结果 |
| L3-1~3 环境、预检与镜像 | 通过 / 失败 / 未测 | exFAT / FAT32 覆盖情况 |
| L3-4 冷启动与 76 B 控制页 | 通过 / 失败 / 未测 | phase/gate/core_stage/core_result/APP_READY 前零卡 I/O |
| L3-5 负向与 fail-closed 注入 | 通过 / 失败 / 未测 | 逐项列出已测故障用例 |
| L3-6 功能、bit-9 与关闭回退 | 通过 / 失败 / 未测 | page/text/event 三入口 |
| L3-7 调试桥与拒绝矩阵 | 通过 / 失败 / 未测 | v2/v1 回退、幂等、全红线 opcode |
| L3-8 循环、追踪与整套回退 | 通过 / 失败 / 未测 | 循环次数、追踪分析结果 |
| L4 真机验收 | 未测 | 像素、传感器、物理 USB、扬声器、热与功耗待真机确认 |

### 停止条件与已知限制
- （列出未覆盖项、临时绕过项或待主管确认的风险）
```
