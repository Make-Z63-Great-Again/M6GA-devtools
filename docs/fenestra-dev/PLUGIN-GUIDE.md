# Z63 Fenestra 插件开发指南（C2.01）

先读 [ARCHITECTURE.md](ARCHITECTURE.md) 与
[C201-ADDRESS-TABLE.md](C201-ADDRESS-TABLE.md)。目标是用可复现的离线流程
产出 `.wlm`、Port 变更、中文菜单和可审计证据，不触碰真实卡或内部刷写路径。

## 硬规则

1. **Fenestra 页面只做管理。** 总开关、状态、重置、Back 和模块管理可以放
   Fenestra；具体拍摄/视频/画质参数挂到 Nikon 原生菜单，不创建重复参数页。
2. **所有地址先过前像门禁。** 不从 C2.02 复制；新增 hook/table/leaf 必须在
   构建文件中固定地址、长度、原字节或窗口 SHA-256。
3. **阶段 6 映射外不能假装可读。** 静态只读窗口是
   `[0x41800000, 0x451f8fff]`；落在阶段 6 映射外的窗口只能在已有宿主
   静态核验证据时标记 `flags=0x3`（`DEFERRED | HOST_VERIFIED`），否则
   fail closed。`0x3` 不是绕过检查的开关。
4. **中文默认可用但可回退。** 合法 MiSans 转成 `ZH_CN.HIF`；字体缺失或
   校验失败时保留 stock 字体。字体文件不提交到源码仓库。
5. **插件能力与调试接口分离。** 面向协作者开放 `core.hooks` 与
   `FX_SDK_NATIVE`（`0x80000`）能力位；非 portable 的 C2.01 扩展或 Port
   可声明 hook 与 native resident entry，但仍须保留前像、owner/generation
   租约、回滚和生命周期门禁。调试接口仍只做受控 RAM/卡配置操作，严禁
   Flash/NOR/NAND 写入或擦除、内部 NVM 写入、任意地址写内存和刷机。
   自动化检查不触摸测试卡。

## 1. 新建 `.wlm`

从 `examples/hello/module.c` 的反复进入状态机开始。模块入口 `fenestra_module_entry()`
不会只调用一次；状态必须放在静态存储、卡文件或显式分配，不能返回栈指针。
网络/文件服务的 `FX_BUSY`、`FX_EMPTY` 和陈旧 revision 都要重试或拒绝。

纯 EL0 命名服务模块使用 `--portable`：

```powershell
python -B fenestra.py module .\examples\hello\module.c `
  --id hello --portable --output-dir build\hello-z63 --overwrite
```

模块 ID 最长 15 个字符，只允许小写字母、数字、`_`、`-`；FAT32 卡主名
保持 `<= 8` 个字符更稳妥。卡上目录是 `A:\FENESTRA\`，模块文件为 `.wlm`，
不是 `.zplugin`、不是刷机包。

## 2. 原生菜单注入

在对应 Nikon 原生页面先固定：page id、descriptor、rows、header、events、
导航表、终止事件、enter/select 事件和原始字节。当前 C2.01 的页面/文本/
导航门禁入口为 `0x403edb18`、`0x40339f30`、`0x403c0464`。

流程：

1. 复制整个页面与事件表；保留 Back、Menu、滚动和条件事件，只替换四个
   enter 动作。使用 `fx_native_menu_build()` / `fx_native_menu_link()`，不要
   原地修改 stock 表，也不要把已改写的副本继续当 donor。
2. **规避 bit-9 坑位。** 不要整行照搬 donor。`FxNativeRow.word[4]` 的
   `0x10`/`0x200`/`0x2000` 会把文本路由离 `fx_z63_menu_text` 的 type-2
   路径；其中 bit 9 是 `0x200`。新行必须：

   ```c
   row->word[0] = text_id;
   row->word[2] = 0xffffu;
   row->word[4] = (donor->word[4] & ~UINT32_C(0x221d)) | UINT32_C(0x40);
   row->word[5] = 0xffffu;
   row->word[6] = control_id;
   ```

   测试至少检查 `(word[4] & 0x221d) == 0`、`(word[4] & 0x40) == 0x40`、
   `word[2] == 0xffff`、`word[5] == 0xffff`。
3. 在 Port 注册页面 getter、文本 getter、导航/动作回调路由；每个新增站点
   都加前像门禁。菜单关闭时必须恢复 stock 页面、文本和事件入口。
4. 宿主测试覆盖：启用前后 row 数量、顺序、page identity、文本/字体 ID、
   select/back/scroll 事件和控制值回退。模拟注入不能替代真实屏幕像素验收。

## 3. MiSans 覆盖检查

目标卡上文件为 `A:\FENESTRA\FONTS\ZH_CN.HIF`。先使用离线工具检查字体和
菜单文案，再提交代码：

```powershell
python -B tools\hif_reader.py <FONT_INPUT> > build\misans-coverage.json
python -B tools\stock_zh_glyph_guard.py `
  --labels <LABELS_JSON> `
  --stock <STOCK_COVERAGE_JSON> `
  --misans <MISANS_COVERAGE_JSON>
```

- `hif_reader.py` 校验 HIF v1.0.2 writer subset，输出字库实际可用 code point，
  会过滤 UI 不可用映射和空白非空格字形。
- `stock_zh_glyph_guard.py` 只在有明确 stock/MiSans `version:1` 覆盖清单时
  放行；MiSans 只是对照字体，不能替代 stock 证据。
- 可选的 `--header` 只在全部标签通过 stock 检查时生成。
- 运行时通过 `z63.c201.assets` 的 FONT APPLY/RESTORE 发布 fid=2，不直接写
  全局指针；文件缺失、尺寸超界、解析失败或应用失败必须回退 stock 字体。

## 4. 构建与离线验证

构建器需要维护者提供的授权只读输入时，只通过构建命令参数传入；命令输出、
提交说明和文档中不要写入该输入的真实路径、文件名或内容。C2.01 卡包必须
使用 `dist --no-embedded`。通用步骤：

```powershell
python -B fenestra.py card-core --output build\core-z63 --overwrite
python -B fenestra.py card-port --target z63-c201 --core build\core-z63 `
  --output build\port-z63 --overwrite
python -B -m unittest tests.test_z63_item51 tests.test_z63_debug_bridge `
  tests.test_z63_fenestra_gate -v
```

若命令需要 `--firmware`/`--original` 之类的授权输入，由本地维护者按构建器
`--help` 提供，不在仓库文档中保存任何私有输入引用。

## 5. 受控 debug bridge

`debug_bridge.wlm` 需在菜单中显式启用；默认关闭。主机侧统一使用
`scripts/z63_debug_cli.ps1` 或 `scripts/z63_debug_cli.sh`，输出 JSON；命令、
`--json` 样例及拒绝矩阵见 [debug bridge 指南](../z63-debug-bridge.md)。
debug bridge 仍不暴露通用 native-call；上文 native 授权仅针对插件和 Port
开发能力位。

## 6. 完成检查

- 新增/修改文件已脱敏：没有本机绝对路径、密钥、序列号、私有输入/字体引用。
- `.wlm` 通过打包预检；Port 构建器所有新增前像门禁实际执行，未跳过。
- 阶段 6 映射、`flags=0x3`、bit-9 清位和 stock 回退都有对应单测。
- MiSans/stock 字库覆盖检查有明确输入与结果；无证据时标记“未测”。
- 报告区分离线构建、宿主测试、QEMU 和真机；未实际运行的项不写成已通过。
