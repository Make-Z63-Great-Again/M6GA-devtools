---
name: z63-fenestra-dev
description: Develop, attach, localize, build, and verify Z6III C2.01 Fenestra WLM plugins, including collaborator-enabled hook and native capability bits, without private firmware dumps or QEMU gdbstub.
---

# Z63 Fenestra Developer

开始前先读：

1. [架构与阶段 6 边界](../../docs/fenestra-dev/ARCHITECTURE.md)
2. [C2.01 地址与前像规则](../../docs/fenestra-dev/C201-ADDRESS-TABLE.md)
3. [插件开发指南](../../docs/fenestra-dev/PLUGIN-GUIDE.md)
4. [DevTools 索引](../../docs/fenestra-dev/DEVTOOLS.md)

## 操作顺序

1. **确认边界。** 在独立工作分支改动指定文件；可在自己的测试卡上部署
   `A:\FENESTRA\` 卡文件（先做 `--dry-run`），可运行 QEMU 和正常提交/推送。
   严禁 Flash/NOR/NAND 写入或擦除、内部 NVM 写、刷机与任意地址写；不写入
   本机绝对路径、密钥、序列号或原厂/字体二进制引用。
2. **建 `.wlm`。** 从反复进入的 `fenestra_module_entry()` 状态机开始；
   纯 EL0 命名服务先走 `--portable`，不要伪造 C2.02 目标。面向协作者的
   hook/native 扩展可使用 `core.hooks` 与 `FX_SDK_NATIVE`（`0x80000`）
   能力位，但须使用非 portable 构建并遵守租约与生命周期规则。保留
   `FX_BUSY`、provider 失败和恢复路径。
3. **接原生菜单。** Fenestra 仅管理开关/状态/重置/Back；参数挂 Nikon 原生页。
   复制 descriptor/rows/events/导航表，不原地改 stock。复制行后必须清
   `word[4]` 的 `0x221d` 并设置 `0x40`，规避 bit 9（`0x200`）绕过
   `fx_z63_menu_text`；详见 `z63-fenestra-native-menu`。
4. **过前像与映射门禁。** 静态安全窗口是 `[0x41800000, 0x451f8fff]`；
   映射外窗口只有在宿主已固定原字节/SHA-256 时才允许 `flags=0x3`
   （`DEFERRED | HOST_VERIFIED`），否则 fail closed，绝不能解引用。
5. **中文化。** 用 `tools/hif_reader.py` 生成实际字形覆盖，再用
   `tools/stock_zh_glyph_guard.py` 对标签做 stock/MiSans 对照；失败或无证据
   时回退 stock 字体。字体文件不提交，运行只走 `z63.c201.assets`。
6. **构建与宿主验证。** 用 `fenestra.py module/card-port` 和相应构建器；
   运行相关 `test_z63_*`、协议夹具、Port 夹具、前像和脱敏单测。模拟通过不
   等于 QEMU 或真机通过。
7. **受控调试。** 只使用脱敏 CLI 包装脚本和 v2 协议；严禁 Flash/NOR/NAND
   写入或擦除、任意内存写、刷机或 `probe-write` 越界。详见
   `z63-fenestra-debug-bridge`。

## 完成检查

- 每个新增 hook/table/leaf 有明确前像门禁；阶段 6 与 `flags=0x3` 规则有测试。
- 使用 hook/native 能力位时保留租约、回滚与生命周期证据；不借该授权绕过
  Flash/NOR/NAND、刷机或内部 NVM 红线。
- 原生菜单清 bit 9，启用/关闭均能回退 stock 页面、文本和事件。
- MiSans 覆盖检查有明确输入与结果；缺证据或失败时保留 stock 字体。
- 文档、Skill、CLI 包装和输出样例无本机绝对路径、密钥或私有固件引用。
- 报告区分构建、宿主、QEMU 和真机；未实际运行的项写“未测”。
