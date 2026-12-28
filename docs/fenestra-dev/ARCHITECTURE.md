# Z63 Fenestra 架构（C2.01）

本文描述 Z6III C2.01 的 card-boot 开发路线。`z63-c201` 是唯一目标平台；
`src/platform/z63_c202` 只作差异参考，不能作为 C2.01 地址或 ABI 来源。

## 四层职责

| 层 | 卡上/构建产物 | 职责 | 关键契约 |
| --- | --- | --- | --- |
| Loader | `.zplugin` 安装载荷、`FENESTRA/BOOT.BIN` 引导链 | 早期挂卡、读取槽 0 `A:` 上的 Core、校验并重定位 PIE、设置 W^X | `FxCardPayloadBoot` v3、`loader_abi=3`，不修改原厂引导分区 |
| Core | `A:\FENESTRA\BOOT.BIN` | 模块格式与调度、资源账本、UI/绑定框架、统一原生适配器 | `FxCorePort` v2 与语义 `core_abi`；Core 更新不应要求无关联的 Port 重编 |
| Port | `A:\FENESTRA\PORTS\P_236BBD.BIN` | 持有 C2.01 地址、菜单/文本/启动/NVM/视频路由、`z63.*` provider | 每个站点先校验原前像，再安装路由；失败回滚 |
| EL0 `.wlm` | `A:\FENESTRA\*.wlm` | 功能策略、状态机、UI 页面和命名服务调用 | 入口可反复进入；外部调用受 owner/generation 和命名绑定约束 |

Loader 在 C2.01 上走非阻塞早期引导，后台完成 Core/Port 装载；Port 在卡片
挂载就绪后惰性绑定。卡上单次运行布局：

```text
A:\FENESTRA\
  BOOT.BIN
  PORTS\P_236BBD.BIN
  B_236BBD.FLG
  S_236BBD.0
  S_236BBD.1
  FONTS\ZH_CN.HIF
  *.wlm
```

模块在启动时激活；启用开关默认 Off，只决定下一次启动，不能在会话中热
激活。C2.01 当前启用持久化 NVM 写保护，但不提供 card-backed virtual
NVM；模块自有配置应写入自己的卡文件，而不是依赖内部非易失存储。

## 阶段 6 映射与前像规则

- C2.01 的静态只读安全窗口是 **`[0x41800000, 0x451f8fff]`**。
- 当前阶段 6 初始映射检查接受的 EG 区间是 `[0x40160000, 0x451f8fff]`，
  并接受 DDR `[0xa00000000, 0xa3fffffff]`；前者中的
  `[0x41800000, 0x451f8fff]` 是 recommended rodata/静态数据窗口。
- `window_flags()` 对落在阶段 6 初始映射内的窗口返回 `0`。落在映射外的
  窗口必须标记 **`flags=0x3`**：
  - bit 0 = `FX_Z63_PREIMAGE_DEFERRED`
  - bit 1 = `FX_Z63_PREIMAGE_HOST_VERIFIED`
- `0x3` 不是忽略检查的许可。它只适用于宿主构建阶段已按固定窗口 SHA-256/
  原字节完成核验的窗口；运行时遇到 `DEFERRED` 但没有
  `HOST_VERIFIED`，或未标记的映射外地址，必须 fail closed，且不得解引用。
- 新增 hook/site 优先放在已知映射范围；若确需映射外窗口，必须同时提供
  宿主静态证据、更新构建门禁和回归测试。

## 原生菜单与 bit-9 坑位

Fenestra 页面只承担总开关、状态、重置和 Back；功能参数放到 Nikon 原生
菜单。复制原生页面时不要修改 stock 表：固定 descriptor、rows、events、
导航表和终止事件，用 `fx_native_menu_build()`/`fx_native_menu_link()` 构造
副本并替换 enter 动作。

复制 donor 行时不要整行照搬。`FxNativeRow.word[4]` 的 bit 9（`0x200`）
与 `0x10`/`0x2000` 一起会把该行路由离 `fx_z63_menu_text` 的 type-2 文本
路径，导致新菜单项显示为空白或落到旧槽位。安全做法是清除 `0x221d`，保留/
设置 `0x40` right-value 槽，并设置：

```c
row->word[2] = 0xffffu;
row->word[4] = (donor->word[4] & ~0x221du) | 0x40u;
row->word[5] = 0xffffu;
row->word[6] = control_id;
```

回归至少断言 `(word[4] & 0x221d) == 0`、`(word[4] & 0x40) == 0x40`、
`word[5] == 0xffff`，并从页面 getter、文本 getter 和事件回调三个入口分别
验证启用/关闭后的回退。

## MiSans 字库

卡上字体路径是 `A:\FENESTRA\FONTS\ZH_CN.HIF`。交付前必须确认：

1. 字体来自合法授权的 MiSans，经离线转换后满足 HIF v1.0.2 writer subset；
2. `tools/hif_reader.py` 能解析覆盖清单，所有菜单文案的 code point 都在
   目标字库内，且不是空白/UI 禁用映射；
3. `tools/stock_zh_glyph_guard.py` 以明确的 stock/MiSans 覆盖清单对比标签，
   缺少证据时 fail closed；
4. 运行时只通过 `z63.c201.assets` 的 FONT APPLY/RESTORE 发布 fid=2 指针，
   字体缺失、校验失败或应用失败时保留 stock 字体，不能卡住启动。

字体文件、字体解析缓存和任何原厂资源都不应提交到仓库。

## 受控 debug bridge

`debug_bridge.wlm` 是显式启用的 EL0 调试模块；Port 持有 USB/PTP 端点和
RAM 探针。协议 v2 支持白名单按键、模块健康测试、256 B 调试状态 scratch、
模块运行时暂停/恢复、`GATE.CFG` 读改写回读和 `request_id` 重放幂等。

**红线：严禁写 Flash/NOR/NAND，严禁任意地址写内存，严禁刷机或写内部 NVM。**
协作者可以运行 QEMU、正常提交或推送代码，并可在自己的测试卡上部署
`A:\FENESTRA\` 卡文件（先做 dry-run）；本仓库的自动化检查不触摸任何卡。
CLI 层按命令名硬拒 `FORBIDDEN_COMMANDS` 的 7 项（`write-memory`、
`flash-write/erase`、`nor-write/erase`、`nand-write/erase`，打开 USB 前退出
2）；线协议层 `WRITE_MEMORY(9)` 永久 `denied`，且 FDBG v2 没有为
Flash/NOR/NAND 定义 opcode——编号 `17..38` 已是 `GATE_*`、`DIAG_*`、
`FLAG_CLEAR`、`FS_*`、`UI_*`、`SCREENSHOT` 扩展（`38` 仅读内存画面，不做卡 I/O）。详细命令与 `--json` 样例见
[debug bridge 指南](../z63-debug-bridge.md)。

## 目录地图

| 路径 | 用途 |
| --- | --- |
| `fenestra.py` | 统一构建入口：module、card-loader、card-core、card-port、dist、zplugin-inspect |
| `host/build_z63_card_port.py` | C2.01 Port 路由、前像门禁和卡侧产物 |
| `host/z63_item51_preimages.py` | 阶段 6 边界、窗口 flags 和 Item 51 前像表 |
| `host/z63_debug_cli.py` | 受控 debug bridge 主机 CLI |
| `tools/` | 离线字库/UI/绑定/内存图审核工具 |
| `docs/fenestra-dev/` | C2.01 开发者入口、地址表与插件指南 |
| `skills/` | 可直接交给 Agent 的任务型 Skill |

## 验证边界

本仓库的测试只证明离线协议、宿主构建和合成夹具结果。QEMU 通过不等于
真实扫描像素；模拟触摸、传感器或录像输入不等于真机硬件验收。没有实际
证据的项目必须标记“未测”。
