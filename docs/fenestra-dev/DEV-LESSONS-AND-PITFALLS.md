# Z6III C2.01 Fenestra 开发经验、常见错误与避坑指南

本文汇总 `fenestra-devtools` 与 Z6III C2.01 开发过程中已核实的经验、真实踩过的坑和典型错误。**实现或修复任何功能前先通读对应章节**，避免重复引入已被拦截的问题。

> 说明：文中所有地址、前像、配置格式和工具行为均来自本仓库现有代码与文档（`host/`、`tools/`、`docs/`）。凡需与原厂固件交叉核对的地址，动手前仍需在目标固件版本上重新核实，不可凭记忆或其他机型照抄。

---

## 一、目标平台、地址与 ABI 错配

### 1.1 把 `z63-c202` 的地址或概念照抄到 `z63-c201`
- **现象**：构建前像门禁报不匹配，或运行时跳入错误函数/读错全局变量导致崩溃、死机。
- **根因**：`z63-c201` 是当前唯一目标平台；`src/platform/z63_c202` 仅作差异参考。两者存在部分地址和 ABI 差异（例如 `host/platform_profiles.py` 中维护的是多机型档案）。
- **正确做法**：
  - 所有 C2.01 地址只以 [C201-ADDRESS-TABLE.md](C201-ADDRESS-TABLE.md)、`host/z63_item51_preimages.py`、`host/z63_ptp_profile.py` 和 `host/z63_debug_preimages.py` 为准。
  - 不要把 C2.02 的 `*(void **)0xa03420cf8` 或 `0x403be714` 冒充为 C2.01 的 `current_page` / `navigate`（C2.01 分别是 `0x403ee214` / `0x403c0464`）。
- **验证**：构建前必须执行前像校验（如 `tools/verify_c201_ptp_preimages.py`）；未在表中核验的地址一律视为未核验。

### 1.2 混淆相似的 RTOS / 事件入口
- **典型错误**：
  - 把 `0x40185064` 当成 `task.create`（它在 C2.01 是 `rtos.mutex.create`，真正的 `task.create` 是 `0x4018afb8`）。
  - 把裸 setter `0x4017ffc4` 当成 handle-aware 的 `event_set`（GUI 事件句柄槽 `0xa03420da8` 必须走 `0x403edebc`）。
  - 把 UI 定时轮询 `0x403e9510` 当成事件消费入口（它只做 55 槽定时器 poll，不消费事件位图）。
  - 把安全唤醒位 `0x00200000`（bit 21）当成按键分发事件。
- **正确做法**：优先调用命名绑定与 Port 封装，不绕过 handle-aware 包装直接调用裸函数。

### 1.3 未按固件版本重新核对组织解析仓地址
- **经验**：开发前先查 `Make-Z63-Great-Again/Z-Firmware-Analysis` 的 `docs/` 获取背景与移植差异，但公开仓只引用文档名、不复制原文或解析产物；使用其中任何地址前仍必须针对目标固件版本重新核对并固定前像。

---

## 二、阶段 6 映射与前像门禁

### 2.1 把映射外地址当成可直接解引用
- **现象**：早期运行时直接读取未映射到阶段 6 初始页表的地址，触发数据中止或启动挂死。
- **根因**：阶段 6 初始映射只覆盖 EG `[0x40160000, 0x451f8fff]` 与 DDR `[0xa00000000, 0xa3fffffff]`；静态只读安全推荐窗口是 **`[0x41800000, 0x451f8fff]`**。
- **正确做法**：
  - 新增 hook/表/只读数据窗口优先落在 `[0x41800000, 0x451f8fff]` 内，并通过 `in_stage6_mapped()` 检查（完整半开区间 `[address, address + size)` 都在范围内，不可只检查起始地址）。
  - `window_flags()` 对映射内窗口返回 `0x0`；对映射外窗口返回 **`0x3`**（`FX_Z63_PREIMAGE_DEFERRED | FX_Z63_PREIMAGE_HOST_VERIFIED`）。

### 2.2 误解 `flags=0x3` 为“跳过前像检查”
- **错误认知**：“这个窗口不在阶段 6 映射里，打个 `flags=0x3` 就能绕过校验。”
- **实际语义**：`flags=0x3` 只适用于宿主构建阶段已对固定地址/长度完成字节或 SHA-256 核验并留有证据的窗口。运行时遇到只有 `DEFERRED` 没有 `HOST_VERIFIED`，或未标记的映射外地址，**必须 fail closed** 且不得解引用。
- **验证**：新增或修改窗口后，必须有对应单测覆盖映射边界、`flags=0x3` 标记和拒绝路径；可配合 `tools/w2_memory_map_audit.py` 检查内存区间边界、对齐与重叠。

### 2.3 运行期前像不匹配仍继续运行
- **经验**：运行期前像检查（`preimage_ok=false`）一旦失败，必须立即 fail closed、拒绝受控写入并撤销相关端点（如 PTP 调试端点），严禁静默忽略或强行重试。

---

## 三、原生菜单注入与 bit-9（`0x200`）坑位

### 3.1 直接修改 stock 表或把副本再当 donor
- **现象**：关闭功能后无法完整恢复原厂菜单，或菜单项顺序/事件错乱。
- **正确做法**：固定 descriptor、rows、events、导航表和终止事件，用 `fx_native_menu_build()` / `fx_native_menu_link()` 构造副本，只替换 enter 动作；保留 Back、Menu、滚动和条件事件。绝不原地修改 stock 表，也绝不把已改写副本继续当 donor。

### 3.2 整行复制 donor 导致新菜单项空白或落到旧槽位（bit-9 坑位）
- **现象**：新加的原生菜单行标题空白、显示异常，或路由到旧槽位。
- **根因**：`FxNativeRow.word[4]` 的 bit 9（`0x200`）与 `0x10`、`0x2000` 一起属于文本类型覆盖位，会把该行路由离 `fx_z63_menu_text` 的 type-2 文本路径。
- **正确做法**：复制 donor 行后必须显式重置相关字段：
  ```c
  row->word[0] = text_id;
  row->word[2] = 0xffffu;
  row->word[4] = (donor->word[4] & ~UINT32_C(0x221d)) | UINT32_C(0x40);
  row->word[5] = 0xffffu;
  row->word[6] = control_id;
  ```
- **验证**：回归测试至少断言：
  - `(word[4] & 0x221d) == 0`
  - `(word[4] & 0x40) == 0x40`
  - `word[2] == 0xffff`、`word[5] == 0xffff`
  - 从**页面 getter、文本 getter、事件回调**三个入口分别验证启用与关闭后的 stock 回退。

### 3.3 把具体业务参数塞回 Fenestra 管理页
- **经验**：Fenestra 页面只负责总开关、状态、重置、Back 与模块管理；具体拍摄/视频/画质参数挂到 Nikon 原生菜单，避免制造重复参数页和状态不一致。

---

## 四、开机早期、卡 I/O 与模块生命周期

### 4.1 `APP_READY` 之前做卡读写
- **风险**：早期引导阶段卡控制器与挂载状态未稳定，卡 I/O 会拖死启动或破坏状态。
- **正确做法**：`APP_READY` 之前严禁卡 I/O；C2.01 走非阻塞早期引导，Port 在卡片挂载就绪后惰性绑定。任何可能影响开机流程的改动必须先在 QEMU 冷启通过。

### 4.2 误认为 `fenestra_module_entry()` 只执行一次
- **错误写法**：假设入口只调用一次，或返回栈上局部对象指针，或忽略 `FX_BUSY` / `FX_EMPTY` / 陈旧 revision。
- **正确做法**：入口可反复进入；状态放到静态存储、显式分配或模块自己的卡文件中；对 `FX_BUSY`、`FX_EMPTY`、陈旧 revision 做重试或安全拒绝。

### 4.3 误以为开关能热激活或 C2.01 支持虚拟 NVM
- **事实边界**：
  - 模块启用开关默认 **Off**，只决定**下一次启动**，不支持会话中热激活。
  - C2.01 当前启用持久化 NVM 写保护，但不提供 card-backed virtual NVM；模块配置应写到模块自己的卡文件，不依赖机身内部 NVM。

### 4.4 只看 `phase=READY` 就误判 Port 已安装成功
- **经验**：解码 76 B 启动控制页（`0x401ff000`）时，这些字段是**早期启动锁存结果**，不是运行中心跳。不能只看 `phase=4/READY` 就放行，必须同时确认：
  - `gate` 含 `ATTACHED` + `READY` + `COMMITTED`，且不含 `ABORT` / `ROLLBACK_FAILED` / `COMMIT_UNCERTAIN`
  - `core_stage=8/COMPLETE`、`core_result=0/OK`
  - `loader_abi=3`、`loader_flags=0x0000007f`
  - `boot_drive=0x46584441(A)`、`mount_latch=READY`
  - `alias_address=0x0000000070000000`、`port_state != 0`、`progress_seq > 0`

---

## 五、`GATE.CFG` 与 FXGT 目录迁移陷阱

### 5.1 误以为“删掉/缺失 `GATE.CFG` 就是关闭”
- **坑点**：已知基线 `c05bdbc` 在注册和复位时会把已注册位全部置满；文件缺失、打开失败甚至可能回退到默认开启值。
- **正确做法**：升级首测必须明确验证**总开关关闭且全部位清零**的 20 B `FXGT2`（用 `tools/check_gate_cfg.py --source unified` 得到退出码 `0 CLEAR`），并确认目标固件对缺省、复位、读失败和旧配置都 fail closed。

### 5.2 混用不同来源的 `FXGT2` 位图或沿用 `FXGT1`
- **高频错误**：
  - **Round 1/2 的 16 B `FXGT1`**：只有总开关没有位图，`c05bdbc` 会把低 25 位扩为全 1，跨版本沿用会意外开启大量功能。
  - **R5 C4**：原隐藏的 `bit 16` 现为可见的 C4 快门声 `wav_shutter`；该位置位或沿用 FXGT1 会触发 `C4_AUTO_ENABLE_RISK`，即使总关也必须 `HOLD`。
  - **照片增强分支与主线撞位**：`FXGT2` 魔数和 CRC 无法区分目录来源！同一 `bit 17` 在 photo 分支是 `photo_enhance`（统一目录 `bit 25`），在主线是 `NLOG_NR`。
  - **`FXGT3`（24 B）或 32 B 未知记录**：禁止截断、补零或臆测功能含义；保留原件并停测。
- **正确做法**：用原包清单确认 `--source`（`round4` / `r5-c4` / `photo` / `unified`）再跑 `tools/check_gate_cfg.py` 与 `tools/check.py`；退出码 `1 (HOLD)` 或 `2 (INVALID)` 一律停测。

### 5.3 异常后只单独回填旧 `GATE.CFG` 或清除 `B_236BBD.FLG`
- **正确做法**：发现异常时保留原件与证据；完全断电后回退上一轮已验证的**整套** `FENESTRA` 目录并核对 SHA-256，不要单独回填旧配置或擅自删除异常标记。

---

## 六、FAT32 8.3 短名、卡部署与文件保护

### 6.1 Windows 复制到 FAT32 导致 `DEBUG_~1.WLM` 被跳过
- **现象**：明明把 `debug_bridge.wlm` 放进了卡，相机却找不到调试桥或部分 WLM。
- **根因**：Windows 在 FAT32 上可能为长文件名生成含 `~` 的 8.3 短名别名，而 C2.01 模块加载会跳过含 `~` 的名称。
- **正确做法**：
  - 优先使用 **exFAT** 并保留原包和长名。
  - 若必须使用 FAT32，先用 `tools/fat32_8dot3_audit.py` 只读审计待拷目录，在独立派生目录按 `tools/fat32_8dot3_mapping.tsv` 使用显式短名并同步更新宿主清单，严禁同目录混放新旧名。
  - 模块 ID 最长 15 字符（小写字母、数字、`_`、`-`），主名建议 `<= 8` 字符，且避开 `CON`/`NUL`/`COM1` 等 Windows 保留名与大小写碰撞。

### 6.2 误覆盖受保护卡文件或无备份部署
- **保护清单**：`GATE.CFG`、`S_236BBD.*`、`B_236BBD.FLG` 以及 `FENESTRA\` 之外的卡根文件。
- **正确做法**：仅主管可操作实体卡；部署工具 `tools/fenestra_deploy.py` 必须显式传 `--card`（无默认物理盘符），先跑 `--dry-run` 核对 `skipped_protected`，部署前后校验 SHA-256。

---

## 七、中文字库 MiSans 与 UI 文本

### 7.1 用 MiSans 覆盖清单替代 stock 证据
- **坑点**：`tools/stock_zh_glyph_guard.py` 以 `version:1` 的 **stock** 覆盖清单为准，MiSans 只作对照字体。缺证据或任一标签缺字必须非零退出，禁止用“肉眼看到一两个字正常”替代精确覆盖检查。

### 7.2 忽略 HIF 过滤规则与 UI 文本上限
- **常见错误**：
  - 提交字体文件、转换缓存或私有覆盖清单进仓库（违反公开脱敏规则）。
  - 忘记过滤空白非空格字形或 UI 禁用码点（需用 `tools/hif_reader.py` 校验 HIF v1.0.2 writer subset）。
  - 文案 UTF-8 长度超过 `47` 字节（参见 `tools/fenestra_new_wlm.py` 的 `LABEL_BYTES`）或混入控制字符/乱码。
  - 运行时直接写全局字体指针，而不是走 `z63.c201.assets` 的 FONT APPLY/RESTORE；应用失败未回退 stock 导致卡死启动。

---

## 八、调试桥、USB/PTP 传输与诊断误判

### 8.1 混淆 B 版与 bootdiag 版的 `0x401ff000` 读取权限
- **现象**：调用 `read --address 0x401ff000 --length 76` 返回 `denied(5)`。
- **根因**：B 版（`53efdcf8`）`READ_MEMORY` 只允许 `0xa00000000..0xa40000000`，拒绝 `0x401ff000` 是预期行为；只有 bootdiag 版（`a47ee8ec`）专门放行 `0x401ff000` 起**精确 76 字节**，其他地址或长度仍拒绝。不要尝试绕过。

### 8.2 误读 `read_only`、`accepted` 或日志缓冲
- **常见误判**：
  - 看到 `status` 返回 `read_only=false` 就以为能写 Flash：它只表示存在受控写/注入 opcode（如白名单按键、`GATE.CFG`、256 B scratch）；Flash/NOR/NAND/NVM/固件/任意内存写标志始终为 `false`。
  - 个别无写命令（如不带 `--dump` 的 `diag-read`）在 B 版 CLI 分类中 `read_only` 仍可能显示 `false`，要以命令语义和参数为准。
  - 看到 `ui-goto` 返回 `accepted=true` 就当成功：必须以 `ui_goto_confirmed=true` 且画面真实变化为准。
  - 以为 `logs` 是完整固件日志：它只是 **16 条内存环形缓存**，`dropped>0` 表示旧日志已被覆盖；`--count` 范围是 `1..8`（想看全部用 `--all`）。
  - 把 `request_id` 重试当成普通重复发包：同号且内容相同会返回缓存回复保证幂等；**同号但内容不同会返回 `integrity`**。

### 8.3 WPD / WinUSB 驱动与协议协商坑点
- `FDBG` 客户端默认走受控 `v2`；遇 `v1` 固件会自动回退只读 `v1` 并在主机侧拒绝控制/写命令（不会发往相机）。
- `host/ptp_wpd.py` 优先 `comtypes`，不可用或线程 COM 模式冲突时回退纯 `ctypes` COM vtable；仅在**零 Nikon WPD 接口**时才回退到 `host/ptp_winusb.py`（存在 Nikon WPD 但无法唯一选择时**不会**误切 WinUSB）。
- USB Debug 每次重启默认关闭，必须先在相机菜单显式启用；同时关闭其他占用相机的软件，避免多客户端抢占接口。
- 并发页表变化时 `READ_MEMORY` 不是原子快照（结果标记 `atomic_snapshot: false`），且只覆盖 DDR，禁止触及 MMIO/设备区。

### 8.4 `card-get` / `smoke --report` 拒覆盖已有文件
- **经验**：只读采集命令（如 `card-get --output`、`smoke --report`、`pipeline --report`）默认拒绝覆盖已有文件，报错时换新路径，不要硬改工具加覆盖。

---

## 九、自定义快门声 WAV / `SHUTTER.CFG` 坑位

- **48 kHz 步长回绕**：历史版本重采样步长在 48 kHz 下曾回绕为 0；C4 已改为 `uint64_t`（`2^32` 步长走恒等路径），用 `tools/z63_shutter_audio.py` 和 `scripts/verify_shutter_card.py` 同时覆盖 44.1 kHz 与 48 kHz 样例。
- **WAV 格式严格**：只收精确长度 RIFF/WAVE（拒 RF64/RIFX）、唯一 `fmt ` 在唯一 `data` 之前、PCM 1 / 16 bit / 1–2 ch / 8–48 kHz、奇数长度块末尾必须带 `0` 填充字节；文件 `<= 1 MiB`，PCM `<= 512 KiB`。
- **目录层级放错**：`SHUTTER.CFG` 必须放在 **`A:\FENESTRA\SHUTTER.CFG`**，WAV 放在 **`A:\FENESTRA\SHUTTER\`**；不要把 `SHUTTER.CFG` 放进 `SHUTTER\` 子目录。

---

## 十、工程卫生、脱敏与测试残留

- **测试残留污染状态**：跑完 `unittest` 可能留下 gitignore 的 `build/`、`samples/`、`tools\__pycache__\` 等目录，提交前清理后再看 `git status`。
- **公开脱敏正则容易误触发**：`tools/check_public_sanitization.py` 会拦截本机盘符路径（除卡盘符 `A:\`/`B:\` 外）、POSIX 用户与家目录前缀、本机回环主机名与 `.local` 等私网域名、内网 IPv4、原厂固件文件名与哈希前缀、备份目录名、私钥/Token 及二进制文件。示例路径请用占位符（如 `<CARD_DIR>`、`<local-bundle>`）。
- **把离线/宿主/QEMU 当成真机验收**：这是最常见也最危险的汇报错误。任何报告都必须严格区分四个验证层级，未测项必须写“未测”。
- **相关规范**：完整的准入要求与门禁见 [DEV-REQUIREMENTS-AND-GATES.md](DEV-REQUIREMENTS-AND-GATES.md)，模拟器联测流程见 [EMULATOR-TESTING-GUIDE.md](EMULATOR-TESTING-GUIDE.md)。
