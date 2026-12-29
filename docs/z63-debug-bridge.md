# Z6III C2.01 受控 debug bridge

`debug_bridge.wlm` 是可显式启用的 EL0 菜单模块。Port 持有 USB/PTP 端点和
受控探针；模块只提供 `Enable USB debug` / `Disable USB debug`、状态与
触发回执。每次启动默认 **disabled**。

## 安全边界

- **严禁写 Flash/NOR/NAND。** `WRITE_MEMORY(9)` 是协议里唯一保留的写
  opcode 编号，永久返回 `denied`，即使带 payload 或伪参数也一样。CLI 对
  `write-memory`、`flash-write/erase`、`nor-write/erase`、
  `nand-write/erase` 这 7 个命令名在打开 USB/PTP 前退出码 2（见
  `FORBIDDEN_COMMANDS`）。FDBG v2 没有为 Flash/NOR/NAND 定义 opcode：
  编号 `17..38` 已分配给下文的只读/受控扩展（含纯内存截图 `38`），主机侧不存在能发出此类
  写擦除请求的代码路径。
- 不提供任意地址写、native call、shell、模块上传、二进制加载或刷机入口。
- RAM 读取只允许 C2.01 DDR `[0xa00000000, 0xa3fffffff]`，单次 `1..512` 字节；
  每个触及的 4 KiB 页先做翻译检查。MMIO/设备区不在允许范围。
- 可控状态注入只落在 `FxZ63DebugState` 内 256 B 调试 scratch；
  `PROBE_WRITE` 校验边界与可写 RAM 翻译后复制，主机立即回读。调用方不能
  提供目标地址。
- 寄存器读取是固定只读列表：`CurrentEL`、`DAIF`、`TTBR0_EL1`、
  `TTBR1_EL1`、`TCR_EL1`、`MAIR_EL1`、`VBAR_EL1`、`TPIDRRO_EL0`、
  `CNTPCT_EL0`、`CNTFRQ_EL0`。
- 遥控按键只接受 `up/down/left/right/ok/menu/back` 七个白名单键，经 `0x403f903c`
  注入按下/释放两帧并向 GUI 事件组置位 `0x2`；Port 返回 16 B `<4I key_id, mask, 1, 0>`
  （掩码依次为 `0x20/0x10/0x40/0x80/0x1/0x8000/0x80`）。宿主触发
  只接受 `selftest` 和 `ui-refresh`；模块健康测试只读快照已加载 WLM。
- WLM 热开关只切换 worker 的 `runtime_enabled` 门，不卸载模块、不改卡文件、
  不加载固件、不按地址调用任意函数。
- `CONFIG_GET`/`CONFIG_SET` 只读写 `FxZ63DebugState.config[8]` 这 8 个
  **易失 RAM 调试槽**，不打开、不校验、不提交任何卡文件；`STATUS`/CLI 输出
  必须标为 `storage=volatile_ram`、`volatile=true`，不得称为 `GATE.CFG`。
  真正的持久门控走 `GATE_GET`/`GATE_SET`，由真实 Gate 服务写
  `A:\FENESTRA\GATE.CFG` 并读回；主机 `GATE_SET` 拒绝 feature id `24`、`31`、`32`，
  其余 `1..40` 中未映射到目录项的空洞 ID 由 Port 拒绝。
  两者都不是内部 NVM/Flash 写入。
- 同一个非零 `request_id` 携带完全相同的请求时，返回缓存回复，不重复按键、
  切换模块或写卡；同号但内容不同返回 `integrity`。
- 关闭模块绑定、菜单禁用、模块 panic、PTP 会话变化或关机都会撤销端点。

## 前像

构建器校验 C2.01 原厂 PTP hook、回调、调用点、会话字和运行时指令字；调试
遥控入口（`0x403f903c`、`0x403eddf0`、`0x403edebc`、`0x40d325a0`、`0x4017ffc4`、
`0x40180184`）与 24 个运行时字由 `host/z63_debug_preimages.py` 固定。
运行前像不符时记录错误、强制关闭 PTP，并让绑定 attach 返回 `FX_INTEGRITY`。

## 线协议

USB 复用 Fenestra `FXP2` 厂商操作 `0x95e0..0x95e3`，调试后端操作为 `10`。
请求固定 32 B 头：`FDBG`、版本 `2`、opcode、非零 request id、arg0、
address/u64、arg1、reserved=0；`PROBE_WRITE` 可附加最多 64 B payload，
v2 扩展 `FS_*` 可附加最多 512 B，且 `arg1` 必须等于 payload 长度。
回复为 `FDBR` v2，含 status、length、controlled flag bit 0、trigger 完成序号，
data 最多 768 B。

基础 opcode：`STATUS(1)`、`REGISTERS(2)`、`READ_MEMORY(3)`、`MODULES(4)`、
`LOGS(5)`、`MENU(6)`、`TRIGGER(7)`、`REMOTE_KEY(10)`、
`REMOTE_TOGGLE(11)`、`REMOTE_TEST(12)`、`CONFIG_GET(13)`、
`CONFIG_SET(14)`、`PROBE_WRITE(15)`、`PROBE_READ(16)`。
拒绝 opcode：`WRITE_MEMORY(9)`。

FDBG v2 扩展 opcode（`17..38`，仅 `protocol=2`）：

| opcode | 名称 | 性质 | 主机侧边界 |
|---|---|---|---|
| `17` | `GATE_GET` | 只读 | `feature_id` 为 `master` 或 `1..40`（`0/6/11/16/18` 等目录空洞返回参数错误） |
| `18` | `GATE_SET` | 受控写 | 允许 `master` 或 `1..40` 内的有效目录项；**硬拒 `24`、`31`、`32` 和空洞 ID** |
| `19` / `20` | `DIAG_DUMP` / `DIAG_READ` | 写卡 / 只读 | `DUMP` 在卡上生成 `DIAG.TXT`，需单独批准 |
| `21` | `FLAG_CLEAR` | 受控写 | 删除异常标记，`flag_clear(backup=True)` 先留 `.BAK` |
| `22` / `23` | `FS_STAT` / `FS_READ_CHUNK` | 只读 | `A:\FENESTRA\` 整个子树；路径穿越/绝对路径/控制字符/保留名拒绝 |
| `24`–`27` | `FS_WRITE_BEGIN/CHUNK/COMMIT/ABORT` | **写卡** | 需相机菜单 **「开发者模式」**（合并控制 feature id `24` 与 feature id `31`）已开；仅 `A:\FENESTRA\` 子树，必须 SHA-256 校验 + 原子替换；禁写 `BACKUP/` 与 `AUDIT.LOG` |
| `28`–`30` | `UI_TAP` / `UI_GOTO` / `UI_STATE` | 注入 / 只读 | `TAP`、`GOTO` 只走白名单页面与按键 |
| `31`–`35` | `FS_LIST` / `FS_DELETE` / `FS_BACKUPS` / `FS_ROLLBACK` / `FS_AUDIT` | 只读 / 受控写 | `FS_LIST` 支持 `<48` 字节的 `A:\FENESTRA\` 内相对子目录路径（禁 `..`/绝对路径/反斜杠）；`DELETE`、`ROLLBACK` 为受控写，其余只读 |
| `36` / `37` | `PLUGIN_RESULTS` / `FS_CAPS` | 只读 | `FS_CAPS` 协商大块传输能力（`READ_BULK` flag=1） |
| `38` | `SCREENSHOT` | 只读（内存） | 抓取全屏菜单叠加层；要求开发者模式、后置 LCD 与受支持布局；无卡 I/O |

### `SCREENSHOT(38)` 线协议

`SCREENSHOT` 直接复用当前 FDBG v2 会话（`DebugBridgeClient.screenshot()`），
全程只读写相机内存，不打开或读取存储卡，不触发菜单动作。使用前必须已经通过
`negotiate_fs_chunk(32768)`（`FS_CAPS(37)`）确认对端支持 `READ_BULK`
（`flags & 1`）且 FXP2 `payload_limit` 足以容纳 `32768 + 16` 字节数据及协议头；
不满足时主机按 `unsupported(3)` 失败，不回退到 512 B 小块盲抓。
Port 会在 10 秒空闲（包括主机 OCR 或菜单导航耗时）后释放协商的大块缓冲区租约，
因此主机**每抓一帧**（而非每个分块，也不跨帧缓存协商结果）都在帧首重新执行一次
`FS_CAPS(32768)` 刷新租约。

1. **申请帧**：空 payload，`arg0=0`、`arg1=0`、`address=0`。回复 data 必须为
   精确 24 B `<6I>`：`frame_token`（非零）、`width`（必须为 `1024`）、`height`
   （必须为 `682`）、`total`（必须为 `width*height*3 = 2095104`）、`page_id`、
   `selected_row`。
2. **读取分块**：空 payload，`arg0=byte_offset`、`arg1=length`（`1..32768`）、
   `address=frame_token`。回复 data 为 `<4I>`（`offset`、`length`、`total`、
   该分块 `CRC32`）紧接 `length` 字节数据。主机逐字段核对回显偏移、长度、总长度
   与 CRC32（Port 始终按请求长度提交，故 `length` 必须精确等于请求的 `arg1`），
   任一分块不符立即 fail closed，不拼接残缺帧。
3. **像素布局**：body 前 `width*height*2` 字节为颜色平面，每 4 字节一组
   `Y0 Y1 U V`（`U`/`V` 分别对应 Cb/Cr，相邻两个横向像素共用一组色度）；随后
   `width*height` 字节为全尺寸 A8 alpha 平面。主机用 Pillow `YCbCr` 做全范围
   BT.601 转 RGB，再将 alpha 叠加到纯黑背景上，输出不透明 RGB PNG。

Port 侧在显式开发者模式、后置 LCD 且当前菜单已挂载（含通过遥控按键进入的原厂子页，
要求实时页 ID 非零）时抓取稳定的全屏菜单叠加层。
旧版桥对 op 38 或 bulk `FS_CAPS` 返回 `unsupported` 或其他不支持错误时，
`menu-debug` / `menu-open` 的 `--usb-screen` 会在发送任何 `UI_GOTO` / `REMOTE_KEY`
菜单动作之前停止。

USB 调试读与卡写已合并为单一菜单开关 **「开发者模式」（默认关）**；内部仍分别对应
feature id `24`（调试桥）与 feature id `31`（卡写权限）。主机 `gate_set` 硬性拒绝
`24`、`31`、`32`，所以只能在相机 Fenestra 菜单由人开启或修改，主机无法远程启用。`fenestra_devtools.py
doctor` 用 `gate_get` 读这两项，未开时 `gate_debug_bridge` /
`gate_card_write` 判为不通过。扩展 opcode 在 `protocol=1` 回退模式下一律
由主机以 `unsupported(3)` 拒绝，不会发送到相机。

客户端默认请求受控协议 `v2`；若远端返回 `FDBR v1` 的完整性拒绝且当前请求为只读
基础操作（`STATUS`、`REGISTERS`、`READ_MEMORY`、`MODULES`、`LOGS`、`MENU`、
`TRIGGER`），会自动协商回退为只读 `v1` 模式并保留 `protocol=1`、`read_only=true`。
处于 `v1` 模式时，写/控制类命令（如 `key`、`config-set`、`probe-write`）在主机侧
直接拒绝并返回 `unsupported`，不会发送到相机。

`STATUS` 中 `read_only=0` 只表示存在受控写/注入 opcode；Flash/NOR/NAND/NVM/
固件/任意内存写标志始终为 false。日志是 16 条内存 ring，不是完整固件日志。

## CLI

统一使用脱敏包装脚本；显式执行才打开 USB，`import` 不会连接相机。

Windows 下无论走 WPD 还是 WinUSB 驱动均可零外部依赖直连（严格只读、禁写
Flash）；`r5e` 及整合版需先在相机菜单显式开启 **「开发者模式」**（默认关，同时允许 USB 读写）。

`host/ptp_wpd.py` 优先尝试 `comtypes`，不可用或当前线程 COM 模式不兼容时
自动回退到纯 `ctypes` 的 WPD COM vtable 驱动（`PortableDeviceApi.dll` /
`PortableDeviceTypes.dll` + `CfgMgr32` 枚举）。若没有 Nikon WPD 接口，
`host/ptp_winusb.py` 以纯 `ctypes` WinUSB 驱动直连并自动回退；存在 Nikon WPD
但无法唯一选择时不会误切到 WinUSB。可用 `FENESTRA_WPD_BACKEND=ctypes` 或
`comtypes` 固定 WPD 路径。`diagnose` 同时探测两条路径，报告
`selected_backend`（`wpd`/`winusb`/null）、`winusb` 详情和提示，不打开相机。

```powershell
.\scripts\z63_debug_cli.ps1 diagnose --json
.\scripts\z63_debug_cli.ps1 doctor --json
.\scripts\z63_debug_cli.ps1 smoke --report build\smoke.json --json
.\scripts\z63_debug_cli.ps1 status --json
.\scripts\z63_debug_cli.ps1 registers --json
.\scripts\z63_debug_cli.ps1 modules --json
.\scripts\z63_debug_cli.ps1 logs --all --json
.\scripts\z63_debug_cli.ps1 menu --json
.\scripts\z63_debug_cli.ps1 read --address 0xa00000000 --length 256 --json
.\scripts\z63_debug_cli.ps1 trigger --action selftest --json
.\scripts\z63_debug_cli.ps1 key --code ok --json
.\scripts\z63_debug_cli.ps1 toggle --module nraw_tier --state off --json
.\scripts\z63_debug_cli.ps1 run-test --target all --json
.\scripts\z63_debug_cli.ps1 config-get --key 0 --json
.\scripts\z63_debug_cli.ps1 config-set --key 0 --value 1 --json
.\scripts\z63_debug_cli.ps1 probe-write --offset 0 --hex aabbccdd --json
.\scripts\z63_debug_cli.ps1 probe-read --offset 0 --length 4 --json
.\scripts\z63_debug_cli.ps1 pipeline --keys menu,right,ok,back `
  --module af_overlay --key-delay 0.2 --report build\pipeline.json --json
.\scripts\z63_debug_cli.ps1 watch --interval 1 --cycles 5 `
  --color auto --jsonl build\watch.jsonl
.\scripts\z63_debug_cli.ps1 tail-log --after 0 --interval 0.5 `
  --reconnect-delay 2 --jsonl -
.\scripts\z63_debug_cli.ps1 dashboard --once --color never --log-lines 6
.\scripts\z63_debug_cli.ps1 dashboard --interval 1 --reconnect-delay 2 --color auto
python -B tools\fenestra_smoke.py --report build\smoke.json
python -B tools\fenestra_deploy.py --card <CARD_DIR> --src <SRC_DIR> --backup-dir <BACKUP_DIR> --dry-run
```

Linux/macOS：

```sh
scripts/z63_debug_cli.sh status --json
```

### `--json` 输出样例

`config-get --key 0 --json` 的代表性结果（设备身份字段可省略）：

```json
{
  "command": "config-get",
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
    "key": 0,
    "value": 1,
    "name": "debug.config[0]",
    "storage": "volatile_ram",
    "present": true,
    "writable": true,
    "volatile": true
  }
}
```

`probe-write --offset 0 --hex aabbccdd --json`：

```json
{
  "command": "probe-write",
  "read_only": false,
  "command_is_read_only": false,
  "flash_write": false,
  "nvm_write": false,
  "firmware_write": false,
  "nor_write": false,
  "nor_erase": false,
  "nand_write": false,
  "nand_erase": false,
  "arbitrary_memory_write": false,
  "result": {
    "offset": 0,
    "bytes": 4,
    "sha256": "5c1c4d3c7c3c4b0d4c4e6c6f2b7e5d3a3b6e1d7f8f0a0b0c0d0e0f1011121314",
    "readback_verified": true
  }
}
```

`flash-write --json` 在主机侧拒绝，退出码 2，不会打开 USB/PTP：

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

`FORBIDDEN_COMMANDS` 共 7 项：`write-memory`、`flash-write`、`flash-erase`、
`nor-write`、`nor-erase`、`nand-write`、`nand-erase`。它们在 `main()` 解析
参数后立即返回 `accepted=false` 与退出码 2，**不会打开 USB/PTP**。其余
21 个子命令全部分类：13 个只读（`READ_ONLY_COMMANDS`：`status`、
`registers`、`read`、`modules`、`logs`、`menu`、`probe-read`、`config-get`、
`diagnose`、`doctor`、`smoke`、`watch`、`tail-log`），8 个受控写/注入
（`trigger`、`key`、`toggle`、`run-test`、`config-set`、`probe-write`、
`pipeline`、`dashboard`）。没有未分类命令。不要尝试用 `probe-write` 或
任何参数绕过此边界。

### `host/fenestra_devtools.py`（安全卡 IO）

`fenestra_devtools.py` 是独立的卡级工具，复用 `z63_debug_cli.DebugBridgeClient`
的 FDBG v2 扩展 opcode，以及 `fenestra_card_ptp.StandardCardReader` 的标准
PTP 只读操作。它要求 `protocol=2`，所有写卡命令先过 `_require_write()`：
相机未开 **「开发者模式」**（`status.write_enabled=false`）时抛 `PermissionError`，
主机无法远程打开。它同样不暴露 Flash/NOR/NAND/NVM 写入、固件加载或任意
地址写；每份输出都带 `flash_write_enabled=false` 等标志。

| 子命令 | 性质 | 使用的扩展 opcode |
|---|---|---|
| `read-all [--no-fenestra]` | 只读 | 标准 PTP 读 + `FS_STAT` / `FS_READ_CHUNK` |
| `list` / `backups` / `audit` | 只读 | `FS_LIST` / `FS_BACKUPS` / `FS_AUDIT` |
| `doctor [--require-write]` | 只读 | `GATE_GET`（master、`24`、`31`） |
| `diagnose` | 只读已有 DIAG.TXT | `DIAG_READ` |
| `smoke` | 受控（相机侧模块健康自检） | `REMOTE_TEST(12)` |
| `put` / `deploy` | **写卡** | `FS_WRITE_BEGIN/CHUNK/COMMIT`，失败自动 `FS_ROLLBACK` |
| `delete` / `rollback` / `conclude` | **写卡** | `FS_DELETE` / `FS_ROLLBACK` |

写卡范围由机身 Port 与桥共同限制。C2.01 的 0.3.3 和 0.3.4 桥支持在已授权的
`FENESTRA` 目录更新 `BOOTPKG.BIN` 和 `BOOT.BIN`。按此顺序更新时，先将两份原件
完整读到电脑核验，逐份检查写入结果，最后另起只读会话做逐字节比对。保留卡上的用户配置。
`GATE.CFG`、`GATE.NEW` 和 `S_236BBD.*` 受保护。两个文件分开提交，更新期间请勿断电。

路径总长受 FDBG v2 名称字段 `<48` 限制，最多 8 段、每段 1..31 字符，拒绝
穿越、绝对路径、盘符/冒号、控制/非 ASCII、DOS 保留名以及 `BACKUP/`
和 `AUDIT.LOG` 写入。`FS_WRITE_BEGIN` 必须携带 SHA-256 描述符，按 512 B
分块上传后 `FS_WRITE_COMMIT` 由相机校验并原子替换，任何异常都会
`FS_WRITE_ABORT`；主机随后回读 `FS_STAT` 比对 SHA-256，不一致时自动
`FS_ROLLBACK` 或 `FS_DELETE`。单文件上限 16 MiB，`FENESTRA\` 总量上限
64 MiB。

`pipeline` 是一次性受控测试流：状态/门禁检查、白名单按键序列、目标模块
关闭/开启并恢复初始状态、8 个易失 RAM 调试配置槽读写回读与恢复、256 B probe
写入/回读/恢复、全模块健康 smoke、最终状态检查。独立步骤失败会保留在 JSON
报告中并继续其余步骤；`--report` 只能写新文件。

`watch` 和 `tail-log` 默认输出人类可读行，在终端可高亮变化；`--jsonl <新文件>`
额外写逐行 flush 的 JSONL，`--jsonl -` 让标准输出只含 JSONL。每行包含
`stream`、`event`（connected/disconnected/sample/log/stopped）以及明确的
Flash/NOR/NAND/NVM/firmware/arbitrary-write false 标志；连接断开会自动重连，
`--cycles N` 用于脚本化有限采样，Ctrl+C 输出 `stopped/interrupted` 并以 130
退出。`watch` 仅读取状态/模块/菜单快照，`tail-log` 仅续读日志 cursor。

`dashboard` 是零第三方依赖的终端看板（仅 Python 标准库：Windows 用
`msvcrt`，POSIX 用 `termios`/`select`）。每帧显示连接/门禁状态、15 个
canonical WLM 的 5×3 健康格（`OK`/`HOLD`/`FAIL`/`WAIT`/`MISS`，断线时
为 `DOWN`）、最近日志和最后动作。`--once` 输出静态帧且退出 0/2；实时模式
进入备用屏并按 `--interval` 重绘，断线自动重连。快捷键为
`w/a/s/d` 方向、`o`/Enter=OK、`m`=菜单、`b`/Backspace=返回、`r`=刷新、
`q`=退出；POSIX 终端也接受方向键转义序列。看板不显示会话 token、模块
摘要或 WPD 枚举路径，并转义不可打印日志字符，避免终端控制序列注入。

### 环境体检、安全部署与只读冒烟

- `doctor` 是零依赖轻量宿主环境体检命令（不打开相机）：检查可用内存（`< 6 GiB` 告警）、
  系统盘可用空间（`< 50 GiB` 告警）、`~/.config/magpie/usage.jsonl` 体积（`> 50 MiB`
  告警）以及 WPD/WinUSB 后端就绪状态；输出结构化 JSON，不会修改任何文件或硬件。
- `smoke` / `tools/fenestra_smoke.py` 是严格只读的一键真机冒烟采集器，依次读取
  `status`、`modules`、`logs`、`menu`、`registers`（兼容 `v2` 与只读 `v1` 自动回退），
  单项失败时仍保留完整 JSON 报告并以退出码 2 返回；`--report` 仅允许写入新文件。
- `status` 返回 `enabled=false`、`attached=false`、`modules.total=0` 或
  `preimage_ok=false` 时，JSON 顶层会附带 `hints` 排查建议。`logs --count` 超出
  `1..8` 时会提示有效范围及 `--all` 用法。
- `tools/fenestra_deploy.py` 支持 `--card`、`--src`、`--backup-dir`、`--only` 与
  `--dry-run`：从不默认指向物理盘符，部署前自动将原卡 `FENESTRA` 完整备份并校验
  SHA-256；仅原子更新指定产物，严格跳过并保护 `GATE.CFG`、`S_236BBD.*`、`B_236BBD.FLG`
  与卡根其他文件，结束后逐文件回读校验 SHA-256。

## 构建与验证

```powershell
.\scripts\build_debug_bridge.ps1
python -B -m unittest tests.test_z63_debug_bridge tests.test_z63_fenestra_gate -v
python -B tools\verify_c201_ptp_preimages.py <AUTHORIZED_INPUT> --quiet
```

构建器需要的授权原厂输入由维护者本地提供；命令示例不保存其路径或文件名。
本仓库构建和测试不写卡、不运行 QEMU、不声明物理相机验收。

## 与 M6GA-Fenestra v0.4.0-alpha.3 和 alpha.4 的兼容边界

- `M6GA-Fenestra` `main`（`v0.4.0-alpha.3`，`99d60bb3`）的 `z63-c201` Port 暴露核心
  `FXP2` 能力（`STATUS`、`ECHO`、`IDENTITY`、`RTOS_MONITOR`、`LINUX_BRIDGE`），
  支持最大 `262144` B 的可选扩展载荷协商与 `64 MiB / 128 MiB` 区域描述符上限
  （`host/ptp_client.py` 已对齐）。
- 该基线当前**未接线** `FDBG v2` 调试桥后端（`op 10` / `z63.debug.bridge`）。
  本仓库的 `FDBG v2` 命令保留对旧版 v0.3 Port 及 Plan A `camera.debug.control`
  扩展 Port 分支（`feat/z63-debug-control-20261226` + `M6GA-Plugins` `debug_bridge.wlm`）
  的兼容；连接未接线 `op 10` 的版本时，核心探针与直控入口可用
  `host/ptp_client.py hello|identity|status`、`host/ptp_rtos.py`（`op 7`）、
  `host/linux_debug.py`（`op 6`）。
- 只读标准 PTP 时用 `host/fenestra_devtools.py read-all --no-fenestra --output <dir>`。此模式不发送 FXP2 HELLO，保留空卡槽信息并跳过空槽查询。需要调试桥的命令仍要通过握手和权限检查。
- 直连时，仅 `read-all --no-fenestra` 在未发现尼康设备时等待枚举，默认最多 10 秒，间隔 250 毫秒。检测到多台设备而未指定目标、目标不匹配或传输失败时立即报错。Windows 每轮先检查 WPD 接口，无需为探测创建 COM 对象。WPD 的传输超时由系统管理。
- 使用 `--usbip` 时，可在模拟器开始监听后启动客户端。USB 枚举到首条 GetDeviceInfo 的 bulk OUT 确认共用 180 秒窗口，后续常规传输仍为 10 秒。显式 `--timeout` 按秒指定，跳过 USB/IP 枚举轮询并覆盖首包等待，也用于直连标准读取的枚举等待及 WinUSB 和 PyUSB 的传输。超时后不重发已提交的命令。
- `v0.4.0-alpha.4` 的 `z63-c201` Port 通过 `camera.debug.control` v2 提供 `op 10`
  异步邮箱与零拷贝批量 FD 桥；业务协议在 `debug_bridge.wlm` 中。宿主 CLI 已对齐
  `READ_MEMORY`/`LOGS` 的 `arg0` 字段、`CONFIG_*` 16 B 记录、`REMOTE_KEY`、
  `UI_TAP`（请求 `arg0=norm_x`、`arg1=norm_y`、`address=action(0..2)`，回复 20 B
  `<5I x,y,action,1,1>`）与 `GOTO/STATE` 输出格式以及批量写请求帧，日志游标为 uint32。
  旧 v2 端点明确返回参数错误时，仅读内存和日志按旧字段重试一次。`STATUS.modules` 在 Thin Port
  下 `active` 字段表示当前模块总数而非独立活跃统计，应以 `modules()` 或 `PLUGIN_RESULTS` 为准。
  非幂等写/注入请求若发生 PTP `fetch` 超时，主机**绝不重发**：若任务已完成（`state=3`）则取回原结果，
  仍在运行则取消并等待终态；端点不支持 job control 时保留 `pending` 并报错要求重连 USB。
- 配套插件 0.3.3 使用短文件名 `dbgbrdg.wlm`，默认关闭，仅允许查询状态。需同时使用含 `FS_INSTALL` 和模块查询扩展的 Port。旧版 0.3.2 仅返回模块总数时，宿主报告不支持明细。版本号和宿主命令列表无法证明设备支持所有扩展。
- `MODULES` 和 `PLUGIN_RESULTS` 每页至多 8 项。启动结果取自当前阶段和锁存的错误，未采集的耗时、资源和 UI 计数以 `UINT32_MAX` 表示，宿主显示 `null`。`REMOTE_TEST` 全量模式按 `arg1` 游标每页至多 24 项，宿主核对每项和本页统计。`pipeline` 默认验证 `af_overlay`，只切换已有绑定的内存开关并恢复原状态。其他模块拒绝切换。触控注入缺少已验证入口时保持关闭。
- 上传必须带 SHA-256。不同桥版本的卡上备份行为有差异。0.3.3 可直接替换目标，`put` 对覆盖操作返回 `backup_created: null`，表示未核实设备端备份。请保留独立的电脑端回退副本。使用 Python 接口 `card_write(..., stop_on_error=True)` 时，发生传输异常或提交摘要不一致后不自动中止或回滚。先只读核对已提交文件，切勿重发结果不明的操作。老桥返回空中止回执时，`active` 与 `cleaned` 均为未知。
- 普通卡每次启动默认关闭开发者模式。专用测试包可在机身完成正常启动后恢复本地选择。机身菜单关闭时，后续重启仍保持关闭。USB 端无权替机主打开该开关。

- `diag-read` 默认只读。显式 `--dump` 在写入门控通过后生成当次 `DIAG.TXT`，完整读回核对长度和 CRC32。带备份清标记遇到已有备份或改名失败时拒绝操作。
- `v0.4.0-alpha.3` 的 `GATE.CFG` 为 24 B `FXGT4`（`<8sIII`），且支持 `B:` 或 `A:`
  活动启动盘；`tools/check_gate_cfg.py --source v0.4` 与 `tools/boot-diag-decode.py`
  已覆盖该格式。机身内部 `z63.gate` v1 IPC 目录扩展到 `35`（`safe_format=32`、
  `dehaze=33`、`noiseflt=34`、`burst_c40=35`），部分旧版 `FDBG v2` 端点的 `gate_get` 仅支持到 `1..31`（带新目录项会返回参数错误）。当前统一目录服务 ID 覆盖 `1..40`（含 `raw_precapture=39`、`nraw_opengate=30`、`item51.nlog_nr=40`），Port 侧 `gate_set` 接受有效目录项及 `master`，硬拒 `24`、`31`、`32` 与空洞 ID。`GATE_SET` 的 `persist=True` 会同步 `next_mask` 并等待后台保存锁释放后真实写卡，只有磁盘记录校验通过才报告成功，`persisted` 字段反映磁盘位而非内存目标值。
- 卡目录在 `v0.4.0-alpha.3` 中新增 `FENESTRA/PLUGINS/`（插件 `.wlm`）与
  `FENESTRA/SHUTTER_SOUND/`（快门音 WAV，默认 `HAJIMI.WAV`），`tools/fenestra_deploy.py`
  与 `host/fenestra_devtools.py read-all` 均按子树递归处理。

## 验证边界

宿主测试覆盖真实协议实现、模块状态机、伪 `FXP2/WPD` 传输、C2.01 Port
集成夹具和 `.wlm` 编译路径；设置授权原像后才执行完整静态前像核验。QEMU、
卡写入、物理 USB/PTP 枚举、真实菜单渲染和真机运行均未在此声明通过。
并发页表变化时 RAM 读取不是原子快照，结果标记 `atomic_snapshot: false`。
