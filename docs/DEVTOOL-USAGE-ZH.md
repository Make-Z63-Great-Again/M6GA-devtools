# Fenestra Z6III DevTool 使用说明（电脑端）

本工具通过 USB/PTP（Windows 支持 WPD 与 WinUSB 双通道自动回退，Linux/macOS 支持 PyUSB/libusb）连接 Nikon Z6III（C 2.01），用于只读诊断、菜单自动调试及 `A:\FENESTRA\` 白名单范围内的受控文件操作。**不支持也不暴露 Flash/NOR/NAND/NVM 写入或刷固件命令。**

## 1. 怎么连接

1. 相机开机并进入 **扩展功能 > 系统**，手动开启 **开发者模式 / USB Debug**（每次重启默认关闭）。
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

真机画面需要独立的视频源。连接输出菜单画面的 HDMI 采集卡，安装 `opencv-python-headless`，将 `--scanout live.bin` 换成 `--capture-device N`（已确认的采集卡编号），使用本机 USB 时去掉 `--usbip HOST:PORT`。先用 `screen` 核对来源。FDBG 不传整屏图像，工具不会自动选摄像头。采集卡须输出完整菜单，黑边、缩放、非黄色主题或其他语言可能影响识别。

每步在电脑上保存完整 PNG，JSON 的 `screen` 字段记录文件名、SHA-256、分辨率、OCR 文本、标题、黄色高亮区和选中项。识别在本机进行。`--check` 步号从 1 开始，`title` 和 `selected` 忽略空白后精确匹配。未指定文字断言时只记录识别结果。屏幕未匹配时最多轮询约 3 秒，保留最后一帧并停止，退出码 2。控制步骤需要画面变化时也会校验 QEMU 帧序号。独立 `screen` 只读文件最后一帧，不能证明模拟器仍在运行。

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
