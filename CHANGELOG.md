# DevTool 更新记录

## 本地实验版 R11.3

- 只读诊断和 AI 工具区分已有 PTP 会话、设备忙、操作不受支持、未找到设备和超时。
- 在 macOS 与 Linux 上，USB 传输失败时报告可确认的协议阶段与方向。保留已有会话，不会为排查而自动重发。

## 本地实验版 R11.2

- AI 菜单截图需单独确认机身空闲，默认不会为截图打开 USB。常规诊断和状态追踪无需截图。
- 明确 R11 机身截图的临时内存开销。录像、切换格式和排查取景黑屏期间请使用状态追踪。

## 本地实验版 R11.1

- 调试桥 0.3.3 的 8 字节调试槽结果可读。未报告写权限时停止自动写入，16 字节格式继续核对写入应答。
- 在 R11 上按需申请菜单截图缓冲，保留机身开发者模式检查。只释放本次已完成的容量查询，遇到异常不重发操作。

## 本地实验版 R10.1

- 新增只读的 `ai-debug`，区分卡快照、USB 实时状态和上次启动信息。
- 提供本机标准输入输出 MCP 入口，可预演菜单操作、逐步核对页号与行号、检查调试桥以及运行指定离线回归。
- 增加 GRAW、GCSV、GVR 跨文件检查，报告丢样、重复、后三通道范围与实际变化频率。没有物理标定或传感器位置证明时保留未验证状态。

## v1.0.0

- 支持按名称打开菜单、按步骤移动光标，并校验回读的页号和选中行。
- 支持 QEMU 画面、HDMI 采集和 USB 菜单截图。可逐步保存 PNG，并用 Windows OCR 或 macOS Apple Vision 校验菜单标题和选中项。
- 提供 Windows WPD / WinUSB、macOS / Linux PyUSB 连接，以及用于 QEMU 的 USB/IP 连接。

### USB 截图

下载独立 ZIP，解压后参照 [DevTool 使用说明](docs/DEVTOOL-USAGE-ZH.md) 安装对应的 Python 依赖。USB 截图需要支持 FDBG v2 截图操作 38 的 Z6III C2.01 Port 和调试桥插件，并在相机上启用 USB 调试及开发者模式。ZIP 仅包含电脑端工具和文档。

```sh
python3 -B host/fenestra_devtools.py menu-debug screen --usb-screen --shots out/usb-screen-01 --execute
```

### 验证范围

USB 截图已通过宿主机协议、像素解码和菜单流程测试。Mac 使用模拟 USB 回包和 Apple Vision 验证了实际中文识别。QEMU 确认了后屏菜单布局，USB/IP 在首个 PTP 数据传输超时。真机 USB 截图待验收。
