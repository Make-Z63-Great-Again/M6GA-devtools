# Z63 Fenestra 插件开发指南（C2.01）

开发前先读 [ARCHITECTURE.md](ARCHITECTURE.md) 和 [C201-ADDRESS-TABLE.md](C201-ADDRESS-TABLE.md)。本指南的目标是交付可复现的 `.wlm` 包、原生菜单入口、默认中文交付和可审计的验证记录。

## 三条硬规则

1. **Fenestra 菜单只做开关和管理。** 启用/禁用、状态、重置、Back 和模块管理可以放在 Fenestra 页面；具体拍摄/视频/画质参数挂到 Nikon 原生菜单的对应位置。当前 `src/platform/z63_c201/menu.c:145-151` 的 Open Gate/N-RAW 行是占位示例，不是把参数塞进 Fenestra 的理由。原生菜单扩展的可复用构造见 `include/fenestra_native_menu.h:37-52`、`src/native_menu.c:33-97` 和 `src/platform/z63_c201/menu.c:109-208`。
2. **中文默认开启，但不要在仓库提交字体。** 交付约定使用 MiSans 生成的 `ZH_CN.HIF`，卡上路径是 `A:\FENESTRA\FONTS\ZH_CN.HIF`，通过 C2.01 fid=2 的字体表启用（`include/zh_font_loader.h:11-29`, `include/z63_assets.h:95-99`）。`include/z63_fw_addrs.h:12-14` 的 `Z63_UI_ZH` 默认值为 1。当前 Port 提供 `z63.c201.assets` 的 `FONT APPLY/RESTORE`（`src/platform/z63_c201/resources.c:578-593`），`adapters/fenestra/assets_module.c:116-133` 提供界面按钮；当前分支没有在启动阶段自动调用 APPLY 的代码，所以“默认开启”必须由你的组合启动逻辑/首启配置实现并验收，失败时回退 stock fid=2，不要卡住菜单。字体文件不在 `docs/z63-c201-assets.md:35` 的可提交资源内。
3. **所有固件地址都必须先验前像。** 不从 `z63_c202` 复制地址，不从报告里只抄数字；按 [C201-ADDRESS-TABLE.md](C201-ADDRESS-TABLE.md) 要求核对完整 C2.01 EG SHA-256、窗口 SHA-256 或原字节。

## 1. 新建 `.wlm`

从 `examples/hello/module.c` 开始；它展示 `fenestra_module_entry()`、`FxSdkClient`、PAGE/ACTION 和输入事件（`examples/hello/module.c:1-36`）。模块入口会被反复调用，禁止把状态放在栈上并在返回后保留指针；用静态状态、卡文件或显式分配，并按 `FX_BUSY`/`FX_EMPTY` 重试（`docs/module-development.md:19-43`）。

纯 EL0、使用命名服务的插件在当前树用 `--portable` 编译。`host/build_sdk_module.py:83` 的 `--target` 列表不包含 `z63-c201`，不要伪造 `z63-c202` 身份；目标锁定包需要先给 C2.01 注册 profile，或在独立构建流程中用 C2.01 SHA-256 `236bbd...` 作为 `module_identity`。可复用的 C2.01 provider 绑定在 `src/platform/z63_c201/sdk.c:173-196`，例如 `z63.video.controls`、`z63.nraw.tier`、`z63.c201.assets`、`z63.photo.color`、`z63.record.session`。

```powershell
$py = 'python'  # Python 3.12+
$env:PATH = '<MSYS2_MINGW64_BIN>;<PYTHON312_DIR>;' + $env:PATH

& $py -B fenestra.py module .\examples\hello\module.c `
  --id hello --portable --output-dir build\hello-z63 --overwrite
```

模块 ID 最长 15 个字符，只允许小写字母、数字、`_`、`-`；FAT32 卡主文件名保持 `<= 8` 字符更稳妥。`module.json` 记录源码和预检结果，不是运行时目录。把生成的 `<id>.wlm` 放到卡上 `A:\FENESTRA\`（`src/platform/z63_c201/storage_paths.h:7-10`）。

## 2. 挂到 Nikon 原生菜单

当功能需要用户修改参数时，先在对应 Nikon 原生页面确定落点，再新增 Port 侧原生菜单路由。流程如下：

1. 记录目标页面的 `page id`、descriptor、rows、events、导航表、终止事件和 enter/select 事件；用 C2.01 EG 的原始字节/哈希核对，参考 `src/platform/z63_c201/menu.c:109-140` 和 `analysis/menu-analysis.md:81-130`。C2.01 既有页面/文本/导航门禁是 `0x403edb18`、`0x40339f30`、`0x403c0464`（见地址表与 `host/build_z63_card_port.py:28-32`）。
2. 用 `fx_native_menu_build()` 构造复制页，用 `fx_native_menu_link()` 把新行接入现有导航；保留 Back、Menu、滚动和条件事件，只替换四个 enter 动作（`include/fenestra_native_menu.h:37-52`，`src/native_menu.c:5-97`）。不要原地改 stock 数组，也不要把子页已经改写的 handlers 再当源表。
3. 在 Port 中为页面 getter、文本 getter、导航或动作回调增加路由；每个新增 site 都要在 `host/build_z63_card_port.py` 或 C2.01 profile 中固定 `address + length + SHA-256/原字节`，构建时 fail closed。新增参数的控制 ID、父子关系、revision 和回调所有权要稳定，避免误触旧控件。
4. Fenestra 页面只保留管理入口（状态、Enable/禁用、Reset/Back）。参数行调用你的 provider，并由你的模块保存/恢复 stock 值；不要创建第二个重复的参数菜单。

改完菜单后至少验证：Fenestra 行数/顺序、进入目标原生菜单的 page identity、select/back/scroll 事件、控制值和复现性；QEMU 没有扫描输出像素，菜单可见性用已发布 descriptor 的 count/row/control 数量和 UI 事件回执证明（`qemu-acceptance-board:16-19`）。

## 3. 中文字库与文案

把合法来源的 MiSans 用 Nikon HIF 结构打包为 `ZH_CN.HIF`，放到 `A:\FENESTRA\FONTS\ZH_CN.HIF`。字体加载器只接受 52 B–4 MiB 的有效 HIF，发布 fid=2 的指针/大小并复用缓存；恢复时不得释放仍被 stock 字体缓存持有的缓冲（`include/zh_font_loader.h:11-29`, `include/zh_font_loader.h:135-154`, `src/platform/z63_c201/assets/font_loader.c:222-398`）。通过 `z63.c201.assets` 的 FONT APPLY/RESTORE 操作，不要直接写固件全局指针。

交付组合默认开启中文：首次进入插件/启动流程时检查 `ZH_CN.HIF` 和状态，已安装则 APPLY；文件缺失或校验失败时记录状态并保留 stock 字体，不阻塞启动。多个插件不要重复抢占字体服务；至少提供一个可见的管理入口提示“Chinese font / Restore stock font”。这项默认开启是产品约定，不是当前通用 Port 自动具备的行为（见上节第 2 条）。

## 4. 编译 Core、Loader、Port 与检查包

```powershell
$eg = '<path\to\stock-c201-eg.bi>'

& $py -B fenestra.py card-loader --target z63-c201 --firmware $eg --output build\loader-z63 --overwrite
& $py -B fenestra.py card-core --output build\core-z63 --overwrite
& $py -B fenestra.py card-port --target z63-c201 --firmware $eg --core build\core-z63 --output build\port-z63 --overwrite
& $py -B fenestra.py zplugin-inspect build\loader-z63\z63-fenestra-c201-loader-candidate.zplugin --target z63-c201 --original $eg
```

一次性组装卡包（C2.01 必须加 `--no-embedded`，见 `host/build_dist.py:108-112`）：

```powershell
& $py -B fenestra.py dist --firmware "z63-c201=$eg" --no-embedded --output build\dist-z63 --overwrite
```

`card-loader` 只生成 loader `.zplugin`；`card-core` 生成共享 `BOOT.BIN`；`card-port` 生成 `BOOT.BIN` 的卡侧副本和 `P_236BBD.BIN`。loader 的 `.zplugin` 是 NOR 安装包，`.wlm` 不是 `.zplugin`。不要运行 `ZFlash*` 或任何刷写命令；本流程只验证本地产物和可审计 diff。

## 5. 宿主测试

最少先跑 C2.01 专用回归和构建门禁；`Z63_STOCK_EG_201` 未设置时构建测试会跳过（`tests/test_z63_boot.py:32-56`）：

```powershell
$env:Z63_STOCK_EG_201 = $eg
& $py -B -m unittest discover -s tests -p "test_z63_*.py" -v
& $py -B -m unittest discover -s tests -p "test_z63_services.py" -v
& $py -B verify_source.py
```

新插件至少应有一个宿主状态机/边界 fixture，参考 `tests/test_z63_services.py:17-53` 的编译运行方式；覆盖首次 `FX_BUSY`、陈旧 revision、provider 失败回退、恢复 stock 和退出路径。不要用 mock 通过代替 QEMU 或真机输出证据。

## 6. QEMU 验证流程

本轮文档任务不启动 QEMU；需要运行时，每次只允许一个 QEMU 实例，并在启动前确认没有遗留实例。**不要使用 QEMU gdbstub**（`-s`/`-gdb`）；C2.01 交接记录说明 TCG 多核下 gdbstub 不可靠，使用 QMP 的 `x/` 内存读取，单次读并按返回格式复核（`local-handoff-notes:97-99`）。

建议按以下顺序收集一份可复现证据：

1. 固定并记录 `BOOT.BIN`、`P_236BBD.BIN`、`.wlm`、字体文件和卡配置的 SHA-256。
2. 启动后从控制页读取 `phase=4`、`gate READY`、`core_stage=8`、`core_result=0`；再确认 worker 入口、UI descriptor/control 数量、provider 读回和事件注入结果。
3. 若涉及持久配置，做 Boot 1 注入 + Boot 2 冷启动；C2.01 本分支没有 virtual NVM，持久化必须来自插件卡文件或明确的启动配置路径。
4. 把 QEMU 注入、模拟输入和硬件结果分开记录。QEMU 无扫描像素，不能证明真实显示/字体像素；模拟 NV12、EVR 或 gyro 输入不能证明真实传感器、录像或机身硬件行为（`qemu-acceptance-board:48-62`）。

## 7. 真机安全红线

- 禁止访问未授权的私有备份目录或实体存储卡，开发构建仅在本地隔离目录执行。
- 禁止刷卡、写卡、刷机、运行 `ZFlash*`/AnyZCam 安装命令或任何 NOR/NAND 写入；只生成本地产物与可审阅 diff。
- 禁止在文档、提交、日志或提交信息中放入相机序列号、密钥、私有完整固件或私有字体包。
- 单 QEMU、无 gdbstub；真机运行和 USB/卡/PTP/硬件验收必须由负责人在明确授权下单独完成，助手不得自我认证。

完成后把“已验证（构建/宿主/QEMU/真机）”和“未验证”分开汇报；没有实际证据的项目写“未测”，不要用菜单标签或静态可解析代替输出验收。
