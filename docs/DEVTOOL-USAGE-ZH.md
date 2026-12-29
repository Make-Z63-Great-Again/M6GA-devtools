# Fenestra Z6III DevTool 使用说明（电脑端）

本工具通过 USB/PTP（Windows 支持 WPD 与 WinUSB 双通道自动回退，Linux/macOS 支持 PyUSB/libusb）连接 Nikon Z6III（C 2.01），用于只读诊断、菜单自动调试及 `A:\FENESTRA\` 白名单范围内的受控文件操作。**不支持也不暴露 Flash/NOR/NAND/NVM 写入或刷固件命令。**

## 本地 AI 调试 R11.3

先读取卡的离线副本。这个命令只分析指定目录中的启动记录、配置和录像日志，不连接相机。

```sh
m6ga-devtools ai-debug --snapshot ./card-snapshot/FENESTRA
```

得到本次 USB 连接授权后，可按下文连接并执行 `m6ga-devtools ai-debug --usb --samples 2`。可采样 1 至 4 次。两种来源互斥。结果中的 `source` 区分离线与 USB。插件没有提供实时结果时，`last_boot_only` 仅表示上次启动记录。码率日志中的目标值不能当作视频平均码率。菜单状态正常也不能证明取景画面正在刷新。

### USB 连不通时

先看 `error`。macOS 与 Linux 还能在已知传输阶段报告 `error_stage` 和 `usb_direction`。`out` 表示电脑发往相机，`in` 表示等待相机回复。只读查询也会发送请求。此处的方向不表示读写了卡或机身存储。

| 结果 | 含义和下一步 |
| --- | --- |
| `no_usb_device` | 系统没有枚举到目标。先检查连接和机身 USB 模式。 |
| `ptp_session_already_open` | 相机报告已有会话。让正在操作相机的应用完成工作并正常退出。工具不会接管或关闭其他会话。 |
| `ptp_device_busy` | 设备忙。先确认录制、写卡和导入均已结束。 |
| `timeout` | 本次收发超时。在 `get_device_info` 或 `open_session` 超时时尚未进入调试桥。传输结果不确定时停止操作，不重发控制命令。 |
| `ptp_operation_unsupported` | 机身拒绝这项协议操作。若发生在 `hello`，请核对当前启动包和 FXP2 端点。 |

### 本机 MCP 服务

在使用本开发包的 Python 环境中安装可选的 MCP Python SDK（测试版本 1.30.0）。用客户端的标准输入输出方式启动服务，路径由本机管理员预先配置。以下命令只指定离线数据源。

```sh
python host/camera_mcp.py --archive ./card-snapshot/FENESTRA --clips ./clips
```

启动不会主动连接相机。可选的 `--runner` 必须是受信任的本机回归入口的绝对路径，接受一个预设的测试组名，输出包含检查结果与两个启动文件 SHA-256 的 JSON。未配置时离线回归会明确报告不可用。服务不接受模型提供的命令、存储路径或内存地址。

| 工具 | 使用范围 |
| --- | --- |
| `m6ga_diagnose`、`m6ga_motion` | 诊断默认使用快照。动作核查只接受形如 `DSC_1234` 的文件名，核对同一段的 GRAW、GCSV、GVR。缺少 GVR 时保留已经核对的前两项，同时报告不完整。后三通道为原始数值，不能据此判定物理单位。 |
| `m6ga_lab` | 执行已配置的启动、RAW、H.265、ProRes、陀螺仪、调试桥或全部离线回归。结果注明构建摘要。 |
| `m6ga_inspect`、`m6ga_trace`、`m6ga_screen` | 通过 USB 检查权限、读取有限状态或请求当前菜单画面。需要对应桥和机身端支持。 |
| `m6ga_menu`、`m6ga_feature`、`m6ga_debug_slot` | 默认仅预览。经授权才传入 `execute=true`。菜单按预期页和行逐步复核。开关范围限于五个测试功能，改动可能被相机保存。调试槽只涉及桥内的 8 个临时值。 |
| `m6ga_test` | 直接执行一次授权的自检、刷新请求或短数据回环。回环使用专用临时区并核对恢复。成功仅说明协议应答符合预期。 |

**录像、切换格式或排查预览黑屏期间请用 `m6ga_trace`，不要发起截图。** R11 的一次主动截图和传输缓冲合计可占用约 2.12 MiB 机身内存。只有操作者确认机身已经空闲、停在稳定的菜单页并允许本次截图后，才可调用 `m6ga_screen(idle_menu_confirmed=true)`。缺省时工具会在连接 USB 之前退出。这个确认不能代替机身的剩余内存检测。能打开菜单也不能证明已经停录。截图仅覆盖后屏菜单层。

R11 配合本版 AI 客户端时，菜单截图按会话申请传输缓冲。如果首次查询只收到完整的旧容量回复，工具仅释放当前已读完的容量查询，等待 150 毫秒，再检查一次传输容量。待机、权限变化、内存紧张或调度延迟都可能让本次截图不可用。此时先检查机身状态。工具不会重发按键，也不会把菜单截图当作传感器取景。

调试桥 0.3.3 对临时槽只返回编号和值，工具会将写权限显示为未知。AI 客户端可读取这 8 个值，遇到未知权限会停止写入。带权限标志的新版回复还需核对编号、可写标志和回读值。

前往相机的 H.265 菜单测试前，先确认画面与当前行。在 R10 或 R11 选择 45% 的情况下，预演步骤为 `["expect:video-root:10","right:choices:2","back:video-root:10"]`。行号从 0 开始。回到取景可在末尾加 `"menu:closed:0"`，其含义仅为菜单已退出。不要在录制中测试，也不要在断连、超时或回读不符后重发动作。先重新读取状态，再决定是否继续。

## 1. 怎么连接

1. 在 **扩展功能 > 系统** 检查 USB 调试桥，按需手动开启 **开发者模式**。开发者模式只在本次开机有效。R10 和 R11 的 13 项测试配置已选中调试桥，首次有效握手后才启动插件。其他配置请先确认桥的开关。
2. 如需通过 `card-put`、`card-delete`、`card-rollback` 写卡，须在相机端同步开启写卡开关（feature id `31`，默认关闭，电脑端无法远程开启）。
3. 用 USB 数据线直连电脑，一次只连接一台相机，并关闭会抢占 PTP 接口的软件（如相册导入、厂商联机工具）。
4. 先跑只读通道诊断，确认 `selected_backend` 为 Windows 的 `wpd`、`winusb` 或 Linux / macOS 的 `pyusb`。

```powershell
# PowerShell（默认输出 JSON）
python -B host\z63_debug_cli.py diagnose --json
python -B host\z63_debug_cli.py status --json
```

- Windows 若安装原厂/系统 MTP 驱动，优先走 **WPD** 通道；若绑定了 WinUSB 驱动（WPD 枚举不到 Nikon 接口），会自动回退到 **WinUSB** 通道，无需手动切换。
- Linux / macOS 安装系统库 libusb 和 Python 包 PyUSB。以下两个主机检查只枚举接口，不占用 PTP 会话。`ready=true` 说明检测到 PTP 接口，实际连接和调试权限分别用 `status`、`fenestra_devtools.py doctor` 核实。部分 Port 只提供模块总数，若 `modules` 返回不支持，可从 `status` 读取计数。

```sh
# macOS，以下 python3 使用同一个虚拟环境
brew install libusb
python3 -m pip install pyusb
python3 -B host/z63_debug_cli.py diagnose --json
python3 -B host/z63_debug_cli.py doctor --json
```

若 USB 诊断成功，但握手返回 `PTP response 0x2005`，相机不支持当前请求。先确认本次启动已加载 Fenestra 并提供 FXP2，再检查开发者模式。不要重放菜单动作。

## 2. 常用命令

所有命令均输出 JSON，成功信封包含 `command`、`protocol`、`command_is_read_only`、`result` 以及全为 `false` 的安全标志。

| 场景 | 命令 | 分类 | 说明 |
|---|---|---|---|
| 通道诊断 | `diagnose --json` | 只读 | 不打开相机，检查 WPD 与 WinUSB 可用性 |
| 桥状态 | `status --json` | 只读 | 查协议版本、`write_enabled`、`attached`、`preimage_ok` |
| 列根目录 | `card-list` | 只读 | 分页读取 `A:\FENESTRA\`（每页 8 条） |
| 列子目录 | `card-list --name PORTS` | 只读 | 仅支持单级目录名（`<= 12` ASCII 字符，不含 `/` 或 `\`） |
| 下载文件 | `card-get --name GATE.CFG --output .\GATE.CFG` | 只读 | 按 512 B 分块校验 CRC32；不覆盖已有本地文件 |
| 上传文件 | `card-put --name PORTS/NEW.BIN --input .\NEW.BIN` | 受控写 | 自动先备份旧文件，分块写入后提交并校验 SHA-256，失败自动回滚 |
| 删除文件 | `card-delete --name PORTS/NEW.BIN` | 受控写 | 删除前由相机端自动备份 |
| 查看备份 | `card-backups --name PORTS/NEW.BIN` | 只读 | 分页查询相机端备份列表 |
| 回滚文件 | `card-rollback --name PORTS/NEW.BIN` | 受控写 | 从备份恢复文件并返回校验信息 |
| 读诊断日志 | `diag-read` / `diag-read --dump` | 受控 | 不带 `--dump` 只读现有 `DIAG.TXT`；带 `--dump` 会先让相机写卡导出 |
| 插件启动结果 | `plugin-results --page-size 8` | 只读 | 分页查询各 `.wlm` 启动阶段、耗时与失败原因 |
| 审计日志 | `card-audit` | 只读 | 读取相机端操作审计日志 |

> 写入范围限制：`card-put` / `card-delete` 仅允许 `A:\FENESTRA\` 根目录及 `FONTS`、`PORTS`、`SND`、`PLUGINS` 子目录下的白名单扩展名（`.cfg/.txt/.log/.bin/.wlm/.hif/.jsn/.json/.nor/.0/.1/.wav`），ASCII 路径 `< 48` 字节；`BACKUP/`、`AUDIT.LOG`、`..`、盘符路径及保留设备名（`CON`/`NUL`/`COM1` 等）一律拒绝。

### 按名称直达菜单

先在相机上开启 USB 调试和开发者模式，停在普通菜单列表页，避开设置编辑和确认框。执行期间不要同时操作相机。

```powershell
# 离线查看可用名称和页号，省略 --execute 只预览
python -B host/fenestra_devtools.py menu-open --list
python -B host/fenestra_devtools.py menu-open video

# 直接进入视频功能，英文名 video 也可用
python -B host/fenestra_devtools.py menu-open 视频功能 --execute
```

清单列出 DevTool 认识的独立页面，实际支持取决于 Port 版本。新版调试项在 `system`（系统设置）中，部分旧版不支持 `other`（其他功能）。带空格的名称请加引号，如 `"关于 Fenestra"`。需要父菜单上下文的插件子页和编辑框不支持直达。

`menu-open` 先检查 FDBG v2、桥绑定、前像和 40 字节实时 `UI_STATE`。已在目标页时返回 `already_there=true`，保留当前光标。切页前通过 `GATE_GET(24)` 确认总开关和开发者模式，插件自己的 `status.enabled` 不能证明这项权限。只发一次 `UI_GOTO`，随后只读回查，页号匹配才成功。拒绝、超时或断连后停止，不补发按键或触控。要核对屏幕文字，可配合下文截图参数和 `--check 1:title=视频功能`。

### 菜单自动调试

`menu-debug` 用于多步调试，执行前同样要停在普通菜单列表页，另需调试桥插件已启用。

```powershell
# 默认只检查整条路径，不打开 USB
python -B host/fenestra_devtools.py menu-debug goto:fenestra goto:video goto:fenestra

# 只读检查当前是否在扩展功能第 0 行
python -B host/fenestra_devtools.py menu-debug expect:fenestra:0 --execute

# 跳到扩展功能，要求起始光标在第 0 行，下移到第 1 行再返回第 0 行
python -B host/fenestra_devtools.py menu-debug goto:fenestra:0 down:1 up:0 --execute
```

每次 1 到 64 步。`goto:页[:行]` 跳页，`expect:页[:行]` 只检查当前状态。`up:行` 和 `down:行` 各按一次，数字是预期的零基行号，页面须保持不变。可用 `menu-open --list` 的名称或页号（690、0x7000 至 0x7019）。旧版 `debug` 页在新版会重定向到 `system`，请直接使用 `goto:system` 以匹配实际页号。

执行要求 FDBG v2 桥已启用并绑定、前像检查通过、菜单已安装且支持 40 字节实时 `UI_STATE`。旧版 32 字节状态可能只回显上次目标页，自动调试会在发出动作前拒绝。每步只发一次动作，随后每 100 ms 回读，轮询窗口 2 秒，单次 USB 传输另计。只发导航和状态请求，不发确认键、触控、配置或卡写入命令。

JSON 中 `dry_run=true` 仅表示预览。`steps` 记录目标、回执、实际状态和耗时。首个失败步骤会中止后续动作并返回退出码 2，参数或连接预检失败返回 1，成功返回 0。断连后先人工核对当前页面，勿直接重放。页面与行号匹配只证明桥的回读结果，屏幕显示仍需另行检查。

### 自动截图和中文识别

只在指定画面来源、全新的 `--shots` 目录和 `--execute` 时采集。普通菜单调试无需 OCR 依赖。
画面来源三选一：`--usb-screen`（真机 USB 直连截图）、`--scanout FILE`（QEMU 文件）或
`--capture-device N`（采集卡）。

macOS 使用本机 Apple Vision。安装 `python3 -m pip install Pillow pyobjc-framework-Vision` 后即可使用下方截图命令。终端中用 `python3` 并将多行命令合成一行。使用 HDMI 采集卡时还需授予运行终端摄像头权限。

Windows 安装简体中文 OCR 语言包，并给运行 DevTool 的 Python 安装以下可选依赖。

```powershell
python -m pip install Pillow winrt-Windows.Media.Ocr winrt-Windows.Globalization winrt-Windows.Graphics.Imaging winrt-Windows.Storage.Streams

# QEMU 启动时在 nikon-z63 的 -machine 参数中添加 scanout-live=live.bin
# 独立读取 LCD，不开 PTP，不按键。即使没有 FDBG 也能检查画面
python -B host/fenestra_devtools.py menu-debug screen --scanout live.bin --shots out/screen-01 --check 1:title=扩展功能 --execute

# 支持实时菜单回读的 FDBG 设备可在每步检查画面。USB/IP 和 live.bin 必须来自同一台虚拟机
python -B host/fenestra_devtools.py --usbip HOST:PORT menu-debug expect:fenestra:0 down:1 up:0 --scanout live.bin --shots out/menu-01 `
  --check 1:title=扩展功能 --check 1:selected=照片功能 --check 2:selected=视频功能 --check 3:selected=照片功能 --execute
```

使用 HDMI 时，连接能输出完整菜单画面的采集卡并安装 `opencv-python-headless`。将 `--scanout live.bin` 换成 `--capture-device N`，其中 N 是已确认的采集卡编号。若菜单操控走本机 USB，请去掉 `--usbip HOST:PORT`。先用 `screen` 核对画面来源。黑边、缩放、非黄色主题或其他语言可能影响识别。

每步在电脑上保存完整 PNG，JSON 的 `screen` 字段记录文件名、SHA-256、分辨率、OCR 文本、标题、黄色高亮区和选中项。识别在本机进行。`--check` 步号从 1 开始，`title` 和 `selected` 忽略空白后精确匹配。未指定文字断言时只记录识别结果。屏幕未匹配时最多轮询约 3 秒，保留最后一帧并停止，退出码 2。控制步骤需要画面变化时也会校验 QEMU 帧序号。独立 `screen` 只读文件最后一帧，不能证明模拟器仍在运行。

### USB 直连截图（`--usb-screen`）

`--usb-screen` 通过 FDBG v2 `SCREENSHOT(38)` 读取后置 LCD 的 1024×682 菜单图层。
透明区域在电脑端叠到黑底上，取景视频层不参与合成。只接 USB 数据线即可采集，
截图路径不读写存储卡。请按上文安装 Pillow 和本机 OCR 依赖。

前提条件：

- 相机已启用 USB 调试桥及 **开发者模式**（`GATE_GET(24)` 的 `master_on` 与 `armed` 均为真），且 Port 和调试桥插件均支持截图操作。
- 当前为后置 LCD 显示且处于 Port 支持的普通菜单布局。执行前退出编辑框或确认框。
- 显式传 `--usb-screen --shots NEW_DIR --execute`，缺任一项只做离线预览或直接拒绝，绝不打开相机。
- `--usb-screen` 与 `--scanout` / `--capture-device` 互斥。

```powershell
# 只截当前菜单画面并核对标题与选中项（全程只读，不发按键）
python -B host/fenestra_devtools.py menu-debug screen --usb-screen --shots out/usb-screen-01 `
  --check 1:title=扩展功能 --check 1:selected=照片功能 --execute

# 单会话完成菜单动作并在每步抓取 USB 截图（与动作共用同一个 bridge / PTP 会话）
python -B host/fenestra_devtools.py menu-debug goto:fenestra:0 down:1 up:0 `
  --usb-screen --shots out/usb-menu-01 --check 1:selected=照片功能 --check 2:selected=视频功能 --execute

# menu-open 同样支持：直达目标页后保存 PNG 并做 OCR / 页号 / 行号核对
python -B host/fenestra_devtools.py menu-open video --usb-screen --shots out/usb-open-01 `
  --check 1:title=视频功能 --execute
```

行为与 fail-closed 约定：

1. **动作前预检**：先检查 FDBG v2、`STATUS`、40 字节实时 `UI_STATE` 与开发者模式 gate，再在同一会话执行
   `FS_CAPS` 协商（必须有 `READ_BULK` 能力和足够大的 `payload_limit`）并试抓一帧 op 38。
   旧桥返回 `unsupported`（或不支持 bulk read）时直接退出（退出码 1，JSON 中 `status=3`），
   **不会发出任何 `UI_GOTO` 或按键**。
2. **预检帧复用**：预检抓到的首帧同时用于 OCR 自检和首步只读画面（如独立 `screen`、第 1 步 `expect` 或
   `already_there=true`），不会为同一步重复抓两次。真正执行切页或按键前会先核对当前页面/行号未在
   OCR 期间被改动，动作并回读到目标 `page_id`/`selected_row` 后再抓一次新帧。
3. **三重核对**：
   - 每张 op 38 帧的 `page_id`、`selected_row` 必须与该步 `UI_STATE` 回读一致，防止抓到过期缓存帧；
   - 真正改变位置的动作要求新帧解码后 RGB 像素 SHA-256 与动作前基线不同（**比较像素摘要，不比 token**，
     因为相机端可能复用同一 token），像素未变判为失败并停止后续步骤；
   - 指定 `--check STEP:title=...` 或 `STEP:selected=...` 时按 OCR 文本精确核对，失败即停止后续按键。
4. **租约刷新与超时边界**：Port 在 10 秒空闲（含主机 OCR / 导航耗时）后释放 bulk 缓冲区，所以每次抓帧
   开始都会重新发一次 `FS_CAPS`（同一帧的 64 个分块之间不重复发），旧租约过期也不影响跨步骤截图。
   单次截图传输受 `--timeout`（`--usb-screen` 默认 60 秒预算）与 USB 会话超时约束；Port 对分块始终返回请求长度，
   主机严格核对回显偏移、精确长度、`total` 与 CRC32，任一不符立即报错并保留已抓到的证据（若有），
   绝不无限重试或补发按键。

## 3. 已知速度（真机实测参考）

受限于 FDBG v2 单帧块大小（512 B）与逐块往返校验，当前真机参考耗时如下：

- **列目录（`card-list`）**：约 **1.8 秒**
- **读文件（`card-get`，66 KB）**：约 **14 秒**
- **写文件（`card-put`，20 KB）**：约 **9 秒**

建议单次操作适当留足 `--timeout`（默认 5 秒，最大 300 秒）。大文件读写期间不要拔线或操作相机菜单。

## 4. 出错怎么办

| 现象 / 错误码 | 原因与处理 |
|---|---|
| `selected_backend: null` | 未检测到可用的 WPD 或 WinUSB Nikon 接口；检查数据线、相机开机状态、是否被其他软件占用 |
| `not_ready(8)` | 卡未挂载或启动未就绪；查 `status`，等待就绪后再试，不要循环重试写操作 |
| `denied(5)` | USB Debug 未开启、写卡开关（feature id `31`）未开或路径越界；在相机菜单手动开启后再试 |
| `integrity(4)` | 数据/协议校验失败或旧版客户端与新插件帧号不兼容；请确认使用本仓库 `host/z63_debug_cli.py`（已兼容 FXP2 job id 回显） |
| `bounds(6)` | 偏移或长度超出协议范围；检查文件名与大小（单文件上限 16 MiB） |
| `stale(7)` / `reply identity differs` | 响应与本次请求编号不匹配或会话过期；断开重连，不要盲目重试非幂等写命令 |
| `no_space(9)` | 存储空间不足；清理空间或换卡后再写 |
| `low_power(10)` | 相机电量过低，禁止写入；充电或换满电电池 |
| `rollback_failed(11)` | 回滚失败；立即停止写入，保留输出并断电取卡检查 |
| `not_found(12)` | 目标文件或目录不存在；先用 `card-list` 确认路径 |
| `timeout(13)` | 等待相机响应超时；适当加大 `--timeout`，若写入途中超时请先用 `card-stat` / `card-audit` 核对状态 |
| 传一半断开（`USB disconnected`） | 若相机端在分块/提交时返回协议错误，`card-put` 会自动发 `FS_WRITE_ABORT` 清理会话；若 USB 传输中断，客户端保留未决任务不盲重试，半残内容不会提交；`card-get` 不会留下半残 `--output` 文件；重连后再核对状态并重跑 |
| `--output must not already exist` | 工具拒绝覆盖已有本地文件；请换一个新文件名 |
| `preimage_ok: false` | 安全门禁失败（fail-closed）；立即停止所有操作并保留完整输出 |
| 退出码 `2` 且 `accepted: false` | 触发禁用命令保护（`flash-write`/`nor-erase`/`nand-write`/`write-memory`），打开 USB 前已直接拒绝 |
