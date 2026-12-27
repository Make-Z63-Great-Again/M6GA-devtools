# Fenestra（Z6III C2.01）开发要求与门禁清单

本文定义参与 `fenestra-devtools` 及关联仓协作开发时**必须遵守的工程要求、安全边界和发布门禁**。避坑案例见 [DEV-LESSONS-AND-PITFALLS.md](DEV-LESSONS-AND-PITFALLS.md)，模拟器验证流程见 [EMULATOR-TESTING-GUIDE.md](EMULATOR-TESTING-GUIDE.md)。

---

## 一、四仓职责与协作边界

| 仓库 | 职责范围 | 不要放进来 |
| --- | --- | --- |
| `fenestra-z6iii` | 源码、Port、Core、WLM 模块 | 宿主调试脚本、临时报告、原厂固件 |
| `fenestra-devtools` | 离线工具链、受控调试 CLI、开发文档与 Agent Skills | 相机固件镜像、字体二进制、真机日志 |
| `qemu-z63` | 离线模拟器与合成夹具 | 私有密钥、未脱敏真机数据 |
| `Z63-Ultra` | 公开项目门户与状态文档 | 本机绝对路径、未审核内部产物 |

分支与提交要求：

- 从当前 `main` 或明确注明的依赖分支拉取独立分支，命名 `<topic>-<yyyymmdd>`；一个 PR 只做一件事。
- 提交说明用英文，遵循 `<type>(<scope>): <imperative summary>`（例如 `docs(dev): add emulator test checklist`）；正文沟通与文档以简体中文为主。
- 通用 Fenestra 工具改动与 Z63 专有改动尽量拆成独立提交，方便提上游。
- **不自行 push `main`、不 force-push 他人分支、不自行合并 PR**；在本仓 worker 默认只做本地提交，推送由主管统筹。
- 本机专属路径与凭据只写入已 gitignore 的 `AGENTS.host.md`，严禁进入任何受跟踪文件。

---

## 二、安全红线与命令分级

### 2.1 绝对禁止（硬拒绝）

- **绝不写、擦除相机 Flash / NOR / NAND，不写机身内部 NVM，不刷固件。**
- `host/z63_debug_cli.py` 与线协议双重拒绝以下操作（CLI 在打开 USB/PTP 前退出码 `2`）：
  `flash-write`、`flash-erase`、`nor-write`、`nor-erase`、`nand-write`、`nand-erase`、`write-memory`（对应 opcode `9`、`17..22`）。
- 调试桥不暴露任意地址写、shell、模块上传、固件加载或通用 native-call。
- 禁止使用 `probe-write` 或新增参数绕过上述限制。
- worker **不要运行** `tools/fenestra_deploy.py` 写实体卡；实体卡仅由主管写入，开发验证只在离线目录和单元测试中进行。

### 2.2 受控写入与插件能力边界

- **调试桥受控写入**仅限：白名单按键（`up/down/left/right/ok/menu/back`）、模块运行态暂停/恢复（`runtime_enabled`）、256 B `FxZ63DebugState` scratch（`probe-write` 强制校验边界并回读）、卡文件 `A:\FENESTRA\GATE.CFG`（`config-set` 写入并回读，且需 `request_id` 幂等）。
- **插件能力授权**：面向协作者开放 `core.hooks` 与 `FX_SDK_NATIVE`（`0x80000`）能力位，仅用于非 `--portable` 的 C2.01 扩展或 Port 开发，且必须遵守前像门禁、owner/generation 租约、回滚与生命周期规则。该授权不放宽 Flash/NOR/NAND/NVM 红线，也不影响调试桥边界。

### 2.3 新增 CLI 子命令必须分类

任何新增到 `host/z63_debug_cli.py` 的子命令，必须明确归入以下三类之一，**不允许存在“未分类”命令**：

1. `READ_ONLY_COMMANDS`（只读：体检、诊断、冒烟、状态/寄存器/内存读/模块/日志/菜单/配置读/探针读/监视/尾随日志）
2. 受控写入（必须有白名单、范围校验、幂等 `request_id` 与回读校验，并在文档与测试中列出）
3. `FORBIDDEN_COMMANDS`（永久禁止，未打开 USB/PTP 前退出码 `2`）

---

## 三、开发与代码实现要求

### 3.1 “先读后写”强制要求

动手改代码前，必须先按 `AGENTS.md` 中的阅读路由通读对应文档和 Skill，并在方案/汇报里确认：
- 目标平台是否为 `z63-c201`；
- 是否涉及阶段 6 映射、`flags=0x3`、原生菜单 bit 9、`GATE.CFG`、`FAT32 8.3`、中文字库或开机流程；
- 对应功能在 `Make-Z63-Great-Again/Z-Firmware-Analysis` 的 `docs/` 中是否有参考文档（仅引用文档名，重新核对目标版本地址）。

### 3.2 必备工程契约

1. **新功能默认关闭**：所有开关、门控、调试入口的默认状态必须是“不做 / 关闭”。
2. **fail closed**：前像不匹配、映射外未核验、`GATE.CFG` 来源不明或校验失败、字体覆盖证据缺失、输入越界时，必须明确失败退出并保持原厂安全状态，不得“尽力跳过”。
3. **`APP_READY` 前禁止卡 I/O**：任何可能影响开机流程的改动，必须先通过 QEMU 冷启动验证才能出包。
4. **前像与回滚**：新增任何 hook、table、leaf 或路由，必须在构建器中固定地址、长度、原字节或窗口 SHA-256；安装失败必须回滚。
5. **原生菜单隔离**：参数挂 Nikon 原生页；副本操作不改 stock 表；清 `word[4]` 的 `0x221d` 并设 `0x40`（规避 bit 9 `0x200`）；关闭后完全回退。
6. **离线工具原则**：`tools/` 下的检查与审计工具尽量保持零外部依赖（Python 标准库），只读合成/本地指定输入，不连相机、不写卡、不默认覆盖已有输出文件。
7. **无副作用 import**：主机 CLI 与传输模块在 `import` 时不得连接相机、枚举写操作或打开设备。

### 3.3 公开仓库脱敏要求

以下内容一律禁止提交到仓库（提交前由 `tools/check_public_sanitization.py` 强制校验，必须 **0 违规**）：

- 本机绝对路径（除卡盘符 `A:\`/`B:\` 外的 Windows 盘符路径、POSIX 家目录前缀、MSYS 挂载前缀等）；
- 原厂固件镜像、字体文件（`.hif`）、模块产物（`.wlm`、`.zplugin`）、二进制文件（`.bin`/`.rom`/`.img`/`.raw`/`.dll`/`.so` 等）；
- 原厂固件私有环境变量、文件名、已知整机哈希前缀或备份目录名；
- 密钥、Token、序列号、本机回环/私网域名与私有 IPv4 网段；
- `out/` 报告、运行日志、模型/会话标识。

---

## 四、四级验证分级与汇报要求

汇报和 PR 描述必须把下列四个层级**严格分开标注**，禁止用低层级结果替代高层级结论；未实际执行的层级统一写 **“未测”**。

| 层级 | 证明范围 | 不能证明 |
| --- | --- | --- |
| **L1 离线工具 / 单元测试** | 工具逻辑、协议帧编解码、合成夹具、门禁拒绝路径、脱敏合规 | 真实固件字节一致、开机时序、真实硬件 |
| **L2 宿主构建与前像门禁** | 编译链接、阶段 6 映射检查、`flags=0x3` 证据、前像 SHA-256 与指令字匹配 | 运行期动态页表、真实菜单渲染、卡控制器时序 |
| **L3 QEMU 模拟器（`qemu-z63`）** | 冷启动链路、`APP_READY` 前零卡 I/O、76 B 控制页锁存、故障注入与 fail-closed、回退逻辑 | 真实 LCD/EVF 像素、光学/传感器输入、物理扬声器、真实 USB/WPD 时序、功耗与发热 |
| **L4 真机验收（Z6III C2.01）** | 实体卡装载、真实 USB/PTP 连接、屏幕菜单显示、快门/录像/按键与完整断电重启 | 仅对实际测过的包哈希与场景有效，不自动外推到新改动 |

PR 描述至少包含 4 节：

1. **背景（Background）**：解决什么问题、引用哪些 Docs / 固件分析文档名。
2. **变更与行为（Changed files & behavior）**：改了哪些文件、默认行为是什么、是否影响现有契约。
3. **验证（Validation）**：按 L1 / L2 / L3 / L4 逐项列出命令、结果数字和证据边界（含 commit SHA）。
4. **已知限制（Known limitations）**：未测项、未覆盖场景、需要真机确认的风险点。

---

## 五、提交前必过闸门清单

在本仓库根目录执行，全部通过后再提交（并清理残留目录）：

```powershell
# 1. 公开脱敏闸门（必须 0 违规）
python -B tools\check_public_sanitization.py

# 2. 全量单元测试（不需要相机或原厂输入）
python -B -m unittest discover -s tests -p "test_*.py" -v

# 3. 语法编译检查（与 CI 对齐）
python -B -c "from pathlib import Path; import py_compile; paths=sorted(p for r in ('host','scripts','tools','tests') for p in Path(r).rglob('*.py')); [py_compile.compile(str(p), doraise=True) for p in paths]; print('py_compile passed:', len(paths))"

# 4. 独立导出包校验（新增或修改文档/工具/测试且更新了 export_devtools_bundle.py 后必跑）
python -B tools\export_devtools_bundle.py
```

提交前额外核对：

- [ ] 新增的文档/工具/测试如属于公开包内容，已同步加入 `tools/export_devtools_bundle.py` 的 `FILES` 列表。
- [ ] 修改 `docs/fenestra-dev/` 索引后，已核对链接有效且不破坏 `tests/test_public_devtools.py`。
- [ ] 清理测试产生的 gitignore 残留目录（如 `build/`、`samples/`、`tools\__pycache__\`），再检查 `git status` 与 `git diff`。
- [ ] 汇报中写明：commit、脱敏闸门结果、测试集与通过/跳过数字、未测层级。
