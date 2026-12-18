---
name: z63-fenestra-dev
description: Develop, attach, localize, build, and verify Z6III C2.01 Fenestra EL0 WLM plugins without touching physical cards, private firmware dumps, or QEMU gdbstub.
---

# Z63 Fenestra Developer

先读这三份文档，再开始写代码：

1. [架构与目录地图](../../docs/fenestra-dev/ARCHITECTURE.md)
2. [C2.01 地址与前像校验](../../docs/fenestra-dev/C201-ADDRESS-TABLE.md)
3. [插件开发与验证流程](../../docs/fenestra-dev/PLUGIN-GUIDE.md)

## 操作顺序

1. **确认边界。** 仅在独立工作分支修改源码与文档；不访问未授权的私有备份目录，不直接刷卡或刷机，不泄露序列号、密钥或完整原厂固件。
2. **建 `.wlm`。** 从 `examples/hello/module.c` 的反复进入状态机开始；纯 EL0 插件在当前树先走 `--portable`，不要伪造 `z63-c202` 目标。把模块放入 `A:\FENESTRA\` 包计划，并保留 provider 失败/恢复路径。
3. **接原生菜单。** Fenestra 菜单只放开关/状态/重置/Back；具体参数挂 Nikon 原生菜单。先固定目标页面 descriptor、rows、events、导航事件和原始字节，再用 `fx_native_menu_build()`/`fx_native_menu_link()` 复制并挂接；不要原地改 stock 表，也不要把参数塞回 Fenestra。
4. **中文化。** 合法 MiSans 转为 `ZH_CN.HIF` 放 `A:\FENESTRA\FONTS\ZH_CN.HIF`，通过 `z63.c201.assets` 的 FONT APPLY/RESTORE 或插件启动配置实现默认开启；校验失败回退 stock 字体，不提交字体文件。
5. **构建与验包。** 按指南用 PowerShell 设置 PATH 后运行 `fenestra.py module`、`card-loader`、`card-core`、`card-port`、`dist --no-embedded` 和 `zplugin-inspect`。每个新增固件 site 必须在构建器中固定原字节或窗口 SHA-256。
6. **宿主验证。** 运行 `python -B -m unittest discover -s tests -p "test_z63_*.py" -v`、相关单项 fixture；设置 `Z63_STOCK_EG_201` 才能启用真实 EG 构建测试。
7. **QEMU 验证。** 单实例、无 gdbstub；用 QMP `x/` 读回控制页、UI descriptor/control 数量、provider 状态和事件结果。菜单可见性不能替代真实扫描像素，QEMU 注入不能替代物理传感器/录像/硬件验收。

## 完成检查

- 变更和生成物有明确 SHA-256；引用的本地文件都存在。
- `.wlm` 能通过打包预检，Core/Port 构建没有跳过的前像门禁，`.zplugin` 回放校验通过。
- 菜单参数在 Nikon 原生页，Fenestra 仅管理；中文默认开启有明确回退。
- 报告区分构建通过、宿主通过、QEMU 通过和真机未测；未测项不报完成。
