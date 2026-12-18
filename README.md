# Fenestra DevTools（Z6III C2.01）

面向 **Nikon Z6III（固件 C2.01）Fenestra** 生态的开发文档、AI 技能规范、PC 只读 USB/PTP 调试客户端与 Python 离线静态审计工具集。

> **重要声明**：本仓库仅提供公开开发文档与离线宿主/只读工具，**不含**原厂固件镜像、密钥/Token、字体文件、已编译二进制（`.bin` / `.wlm` / `.zplugin`）或任何刷机/写内存功能。

---

## 组织仓库导航

| 仓库 | 定位 |
|---|---|
| **[Z63-Ultra/Z63-Ultra](https://github.com/Z63-Ultra/Z63-Ultra)** | 项目总门户、安装说明、参考仓库索引与四档功能状态源 |
| **[Z63-Ultra/fenestra-z6iii](https://github.com/Z63-Ultra/fenestra-z6iii)** | Nikon Z6III（C2.01）Fenestra Port 与功能模块源码 |
| **[Z63-Ultra/fenestra-devtools](https://github.com/Z63-Ultra/fenestra-devtools)**（本仓库） | 开发指南、地址与前像表、只读调试 CLI 与离线静态审计工具 |
| **[Z63-Ultra/qemu-z63](https://github.com/Z63-Ultra/qemu-z63)** | Z6III 离线模拟环境与启动配置参考 |

---

## 目录结构

### 1. 开发文档与技能规范
- **[docs/fenestra-dev/ARCHITECTURE.md](docs/fenestra-dev/ARCHITECTURE.md)**：Z6III C2.01 Fenestra 四层卡启动架构（Loader / Core / Port / EL0 `.wlm`）、运行链路与目录地图。
- **[docs/fenestra-dev/C201-ADDRESS-TABLE.md](docs/fenestra-dev/C201-ADDRESS-TABLE.md)**：已静态核验的 C2.01 菜单、PTP、RTOS/UI/MMU 与 NVM DataService guard 地址及 SHA-256 前像校验方法。
- **[docs/fenestra-dev/PLUGIN-GUIDE.md](docs/fenestra-dev/PLUGIN-GUIDE.md)**：Z6III C2.01 `.wlm` 插件开发、原生菜单挂载、默认 MiSans 字库适配与验证规范。
- **[docs/z63-debug-bridge.md](docs/z63-debug-bridge.md)**：只读 USB/PTP 调试桥协议、安全内存边界（`0xa00000000..0xa40000000`）与命令行用法。
- **[skills/z63-fenestra-dev/SKILL.md](skills/z63-fenestra-dev/SKILL.md)**：面向开发与 AI 辅助编程的操作规范与安全红线。

### 2. PC 只读 USB/PTP 调试工具（`host/` & `tools/`）
- **`host/z63_debug_cli.py`**：只读 USB/PTP 调试客户端（支持 `status`、`registers`、`read`、`modules`、`logs`、`menu`、`trigger`），禁止写内存、写 Flash 或刷机。
- **`host/z63_ptp_profile.py`** & **`tools/verify_c201_ptp_preimages.py`**：C2.01 原厂 PTP hook/回调前像校验器（针对用户本地合法自备的 C2.01 `eg.bi` 执行 SHA-256 只读核验）。
- **`host/ptp_*.py`**：Fenestra `FXP2` 协议与跨平台传输层（Windows WPD / Linux & macOS PyUSB / 子进程管道）。

### 3. Python 离线静态审计工具（`tools/`）
所有静态审计工具均为纯 Python 实现，不连接相机、不读取私有固件、不写入卡文件：

| 工具 | 用途 |
|---|---|
| `tools/fenestra_ui_lint.py` | 中文 UI 文本规范、长度/宽度预算、编码规范与字符集覆盖静态检查 |
| `tools/hif_reader.py` | Nikon `.HIF` 字库覆盖范围只读解析与 Unicode 列表导出 |
| `tools/stock_zh_glyph_guard.py` | 中文菜单标签与原厂/MiSans 字库字符集守卫校验与回退表生成 |
| `tools/zh_font_bench.py` | 中文字库码点查找性能基准测试 |
| `tools/zh_layout_stress.py` | 中文菜单文案在限定像素框宽下的截断与排版压力检查 |
| `tools/debug_trace_analyzer.py` | AArch64 离线调试追踪快照（JSON/JSONL）分析与异常分类摘要 |
| `tools/wlm_binding_audit.py` | `.wlm` 模块调用、SDK 绑定注册与能力声明一致性审计 |
| `tools/w2_memory_map_audit.py` | 合成内存分配区间边界、对齐与重叠静态检查 |
| `tools/media_meta_validator.py` | HEIF / XMP 合成媒体夹具离线结构与元数据校验 |
| `tools/nef_xmp_sidecar_tool.py` | 照片裁切 / 反挤压 XMP 边车生成与校验工具 |

---

## 快速开始

### 运行离线审计工具单元测试

```sh
python -B -m unittest discover -s tests -p "test_*.py" -v
```

### 校验本地 C2.01 PTP 前像（需用户本地自备原厂 `eg.bi`）

```sh
python -B tools/verify_c201_ptp_preimages.py <path/to/stock-c201-eg.bi>
```

### 使用只读 PC 调试 CLI（需相机端启用只读 `debug_bridge`）

```sh
python -B host/z63_debug_cli.py status
python -B host/z63_debug_cli.py registers
python -B host/z63_debug_cli.py modules
python -B host/z63_debug_cli.py logs --all
python -B host/z63_debug_cli.py menu
```

---

## 安全与许可边界

- 本仓库工具仅用于**离线静态审计**与**受限只读诊断**；不提供绕过签名、修改固件或写入相机存储的功能。
- 请勿向本仓库提交任何原厂固件二进制、`.bin` / `.bi` / `.hif` / `.wlm` / `.zplugin` 文件、密钥、序列号或本机私有路径。
- 许可条款与开源边界以 [Z63-Ultra/Z63-Ultra](https://github.com/Z63-Ultra/Z63-Ultra) 及上游 [WonderLantern/Fenestra](https://github.com/WonderLantern/Fenestra)（CC BY-NC-SA 4.0 附商业摄影例外）为准。
