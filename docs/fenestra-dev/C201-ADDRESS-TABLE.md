# Z63 C2.01 地址表（已核验）

适用范围：Nikon Z6III C2.01 stock EG，文件大小 88,830,365 B，SHA-256 `236bbd874e0942fd91fb54a99af456f4ebcc0fd966af930753c43efd1839fe87`，EG 虚拟基址 `0x40160000`。所有 EG 文件偏移按 `VA - 0x40160000` 计算。

本文只收录有明确源码或报告来源、且给出 SHA-256 或原始字节校验方法的地址。状态含义：**构建门禁**表示当前构建脚本会在生成 Port 前检查；**静态核准**表示报告已对 C2.01 EG 原字节/反汇编核验，但当前 Port 尚未启用；**运行态地址**表示值来自 EG 运行中的全局指针/对象，必须按初始化指令或 QEMU 读回核验。

静态分析依据来自本地 C2.01 专项分析报告（`menu-analysis`、`ipc-trampoline`、`mmu-route`、`nor-routes`、`z9-merge`），并在用户本地只读校验的 C2.01 原厂 `eg.bi` 上完成只读核对。

## 菜单与文本

| 项 | 地址 | 语义 | 来源 | 前像/核验方法 |
| --- | ---: | --- | --- | --- |
| 页面 getter | `0x403edb18` | `camera.menu.page.get` / Setup 页面取回入口 | `host/build_z63_card_port.py:28-32` | 52 B SHA-256 `00bc14103c5f91003185846a0eaaafa473b32de86fe2948b4707f8b833532204`；首 4 B `1f180071`。**构建门禁** |
| 文本 getter | `0x40339f30` | `camera.menu.text.get` / stock 文本取回 | `host/build_z63_card_port.py:28-32` | 108 B SHA-256 `366c1a304e32e745c6f2641d084d2c334960f26e895eb9b35d98a02f863af2ce`；首 4 B `08319fd2`。**构建门禁** |
| 导航入口 | `0x403c0464` | 页面导航；displaced window 续址 `0x403c0474` | `host/build_z63_card_port.py:28-32`, `analysis/ipc-trampoline.md:47-48` | 16 B SHA-256 `f6cefc70ffdb159bac2c5e629dd86637f8fb701a59dc51f827ffd429a3ba3d31`；续址首指令为 `bl 0x403ee214`。**构建门禁** |
| Setup 页对象 | `0xa02912e10` | page id `690`，页模板 `0x452ffe10` | `src/platform/z63_c201/menu.c:23`, `analysis/menu-analysis.md:91-95` | 模板首 8 B `0200b20200000000`（`0x0002b20002`）；运行态由 `page_roots[2] + 690*0x60` 推得。**运行态地址** |
| Setup descriptor | `0xa028d5590` | 50 行 Setup 描述符 | `src/platform/z63_c201/menu.c:24`, `src/platform/z63_c201/menu.c:113-118`, `analysis/menu-analysis.md:81-95` | 页模板 `0x452ffe10+0x50` 指向该 descriptor；运行态要求 `count=50`、header/rows/events 三指针严格等于下行值。**运行态地址** |
| Setup header | `0x43e2a5e0` | 描述符 header | `src/platform/z63_c201/menu.c:117-118`, `analysis/menu-analysis.md:83-88` | descriptor 模板 `0x452c2590+8` 为 `e0a5e24300000000`；`menu.c:117` 逐构建值比较 |
| Setup rows | `0x43e2a6f0` | 50 × 44 B 行表 | `src/platform/z63_c201/menu.c:117-123`, `analysis/menu-analysis.md:96-103` | 2200 B SHA-256 `af932d33669a7ee214cb269d24d02ba23339a5abceb542a1ed7c626fccd6f1fc`；`rows[0].word[0]=0x28b` |
| Setup events | `0x43e2af88` | 50 行的事件表 | `src/platform/z63_c201/menu.c:117-118`, `analysis/menu-analysis.md:81-96` | 400 B SHA-256 `3b2580a7edd0d9ac093221b8c2da053a28ac5398c5ac5fc056febde539a265e7`；首 4 B 原字节 `d884e443` |
| donor 行文本 ID | `0x43e2af04` | `rows[47].word[0] = 0x390 = 912` | `src/platform/z63_c201/menu.c:120-123`, `analysis/menu-analysis.md:96-102` | 4 B 原字节 `90030000` |
| 导航表 | `0x43e5c558` | 56 × 32 B 原生事件表 | `src/platform/z63_c201/menu.c:134-140`, `analysis/menu-analysis.md:121-130` | 1792 B SHA-256 `7fd517712d2fe3694cacb95e210dcf9e5d58a95e18ddcfdd042caf20629828b0`；index 0/5/6/9/11/55 的 event 为 `0x2ab/0x2b3/0x2b8/0x2cc/0x2db/0x3f2` |
| 文本池根 | `0xa0305f978` | 初始指向 `0x43a8a878`，29 个语言文本池指针表 | `analysis/menu-analysis.md:53-71` | 初始化序列 `0x40401ee8..0x40401fc4` 220 B SHA-256 `4f5886c2b4ea919fb5765214e6f8a4276e33cdfccb70bb1a3413622870bfe669`；文本 getter `0x40339f30` 读取该根；**运行态地址** |
| 字体映射根 | `0xa0305f980` | 初始指向 `0x43349235`，3285 B 字体样式图 | `src/platform/z63_c201/menu.c:25`, `src/platform/z63_c201/menu.c:117-126`, `analysis/menu-analysis.md:58-71` | 初始化序列 220 B 哈希同上；资产初始化 `0x40401f38..0x40401f48` 写该槽；**运行态地址** |
| 文本偏移根 | `0xa0305f988` | 初始指向 `0x433aa358`，29 个语言的偏移数组指针表 | `analysis/menu-analysis.md:59-70` | 初始化序列 220 B 哈希同上；`0x40339f30` 按其读取偏移；**运行态地址** |
| 文本属性根 | `0xa0305f990` | 初始指向 `0x43a8a960`，29 个属性图 | `src/platform/z63_c201/menu.c:26`, `src/platform/z63_c201/menu.c:117-126`, `analysis/menu-analysis.md:60-71` | 初始化序列 220 B 哈希同上；资产检查读取 `attributes[1]`；**运行态地址** |
| stock 文本计数 | `0xa02822854` | 运行态文本数 3285 | `analysis/menu-analysis.md:23`, `analysis/menu-analysis.md:64-70` | getter `0x40339f30` 读取该计数；静态文本表给出 3285 条字符串、29 个语言槽；**运行态地址** |
| 文本扩宽站点 | `0x402f6a34` → `0x402f6a48` | UTF-8 → UTF-16LE 扩宽；首指令原字 `0xAA0803EA` | `include/z63_fw_addrs.h:119-121` | 16 B SHA-256 `6145b4a446dfee969de49db24c7e8801d54d614543213925e13c0377414c2330`；续址 16 B `9e65cbd2d2bc30d815e5bb30d1da8ffc65238adc527b53c7265407448730b019`。**静态核准；当前 takeover Port 未路由** |
| 字体样式 fid 站点 | `0x404067bc` → `0x404067c8` | 样式到 fid 映射；首 8 B 原字 `0x52800248`、`0x7100001f` | `include/z63_fw_addrs.h:122-124` | 16 B SHA-256 `9b2616c96a76b6e7927cc2875e7de4f0a1399d3f94a2499f504db4a9f83dc0e6`；续址 16 B `8d1376176b498858a065bd984831b7af4c6c0dd16e44d81be5cb309f4c82e792`。**静态核准；当前 takeover Port 未路由** |

当前 C2.01 `menu.c` 的新文本 ID 从 3285 开始，29 个语言槽，字体/属性根替换采用 CAS 发布（`src/platform/z63_c201/menu.c:137-207`）。

## PTP

| 项 | 入口 → continuation | 语义 | 来源 | 前像/核验方法 |
| --- | --- | --- | --- | --- |
| PTP lookup | `0x40830ce4` → `0x40830cf4` | PTP lookup trampoline | `analysis/ipc-trampoline.md:45-52` | 16 B SHA-256 `e7a0eaaf88320d5ef968d15c8dc951f897a1eb0710b84ff341da5f9a633c8e7c`；前 3 指令为 `mov x9,#0xdab8; movk ...; movk ...` |
| PTP session | `0x4082f8dc` → `0x4082f8ec` | PTP session trampoline | `analysis/ipc-trampoline.md:45-52` | 16 B SHA-256 `16af5555c915553621fbc027032c6a295e86d76ea60ee7aa3c15122e251e6d20`；continuation 首指令 `ldr w9,[x8]` |
| PTP operations | `0x40363bb4` → `0x40363bc4` | PTP operations trampoline | `analysis/ipc-trampoline.md:45-52` | 16 B SHA-256 `0b5edb347f954483ab00f9ef40d860b249ac4f7ec3aaa1c23a169c9fbfb513e6`；continuation 首指令 `mov x21,x0` |
| PTP payload | `0x40831300` | `camera.ptp.payload` | `analysis/z9-merge.md:69-97` | 首 4 B `088d9bd2`；16 B SHA-256 `4bf0d5929cf7585759315d760e9cc2ffdcecd4d286cd895946c6ea790b8be892` |
| PTP capacity | `0x4083133c` | `camera.ptp.capacity` | `analysis/z9-merge.md:69-97` | 首 4 B `e0471d32`；16 B SHA-256 `68dd45377045086a34894923f23d85e39af35c922a086f8f3992fdbc274b8809` |
| PTP incoming | `0x408313e4` | `camera.ptp.incoming` | `analysis/z9-merge.md:69-97` | 首 4 B `089aec17`；16 B SHA-256 `a590ec38325304bf5e616530bf9ddf64a84c66f3a9c344cc270034ead64b0271` |
| PTP response | `0x408313f0` | `camera.ptp.response` | `analysis/z9-merge.md:69-97` | 首 4 B `fe0f1bf8`；16 B SHA-256 `55eca13144a775733578609eb8c07992a8179dff19321fafb2bb0c2253e42b1d` |
| PTP send | `0x408316c0` | `camera.ptp.send` | `analysis/z9-merge.md:69-97` | 首 4 B `fe0f1df8`；16 B SHA-256 `b06d974d4768a724878aab443d55dd8893191c505357142cc14b4bd94fd3b90b` |

以上均为**静态核准**。当前 C2.01 `src/platform/z63_c201/port.c:85-88` 把 `fx_native_ptp_profile` 设为全零，尚未把 PTP 路由接入当前 takeover Port；不能把这些表项写成“当前运行时已启用”。

## RTOS、UI/事件与 MMU

| 项 | 地址 | 语义 | 来源 | 前像/核验方法 |
| --- | ---: | --- | --- | --- |
| RTOS printf | `0x40c05344` → `0x40c05354` | `fx_z63_rtos_printf` 的 displaced window | `analysis/ipc-trampoline.md:45-52` | 16 B SHA-256 `fab4a3f15b86861f5a3d1f97f228693930a3fc79a1a61db5981b779870bee9bf`；continuation 首指令 `stp x3,x4,[sp,#0x98]` |
| task.create | `0x4018afb8` | C2.01 `rtos.task.create` | `host/z63_loader_profile.py:10-23`, `analysis/z9-merge.md:79-90` | 首 4 B `ff0303d1`；16 B SHA-256 `78f4ec92762f90fc966720bcd32e4e164600c72a131907ffb91b3f88f056e6a7` |
| task.resume | `0x4018b53c` | C2.01 `rtos.task.resume` | 同上 | 首 4 B `fe57bea9`；16 B SHA-256 `da969b7f3c08bbbd6f0e811dd5341b0e0f11df67f3316abbd32504cc33f7ee24` |
| task.delay | `0x4018ddc8` | C2.01 `rtos.task.delay` | 同上 | 首 4 B `fe5fbda9`；16 B SHA-256 `1b4a3dc75fa8beeea6c72900e0eb66b715bf3fa9d9fa408ab2177f6ceb4d9a4a` |
| memory.allocate | `0x40d32d00` | C2.01 `rtos.memory.allocate` | `host/z63_loader_profile.py:14-15`, `analysis/z9-merge.md:88-92` | 首 4 B `fe4fbfa9`；16 B SHA-256 `bdd70345dc684bc0989c35a53945caa1c08d0db7049afc21786fbd230bfa743f` |
| memory.release | `0x40d32d40` | C2.01 `rtos.memory.release` | 同上 | 首 4 B `087d9dd2`；16 B SHA-256 `f048b4751b993a1142d4a0a61c69229da02ad613825ce7b02af5480f78ffe8ba` |
| spinlock.try-lock | `0x40176c18` | `rtos.spinlock.try-lock` | `analysis/z9-merge.md:81-90` | 首 4 B `e00100b4`；16 B SHA-256 `8857ace4276fafcf2608b99c2e1aa6b76902b5a9289bf3ee83fb0ca244609858` |
| spinlock.unlock | `0x40176cc0` | `rtos.spinlock.unlock` | 同上 | 首 4 B `a00200b4`；16 B SHA-256 `7f7b63cb30e9f97e690d18d772b0cc2690f9de8e344ef07350946b8af4af40ee` |
| MMU unmap（context） | `0x401744c0` | 真正 `FxNativeMmuContext` unmap 入口 | `analysis/mmu-route.md:18-22`, `analysis/mmu-route.md:63-67` | 首 4 B `ffc301d1`（`sub sp,sp,#0x70`）；16 B SHA-256 `ecaa6b1802c4884a95f53e1230562a366ffc42be0a614a9483927e0f3374fe21` |
| MMU map（context） | `0x40174ccc` | 真正 context map 入口 | 同上 | 首 4 B `ff8302d1`（`sub sp,sp,#0xa0`）；16 B SHA-256 `0665a38b42f9729d19105e935872f5da709742763f4aa265b4bf6bca5c13bc01` |
| MMU protect（context） | `0x401752f4` | 真正 context protect 入口 | 同上 | 首 4 B `ff0302d1`（`sub sp,sp,#0x80`）；16 B SHA-256 `77a423bb71fcf91ca9e725bdc6dced8cbde82525fb8ca69993eef60371befdb3` |
| MMU attributes | `0x40175248` | `rtos.mmu.context.attributes` | `analysis/z9-merge.md:81-90` | 首 4 B `ff8300d1`；16 B SHA-256 `750bde00ba240391a7d7b06a285d3578045c055db7af8685ac36f6c1611e9a94` |
| MMU invalidate-all | `0x401707c8` | `rtos.mmu.invalidate-all` | `host/z63_loader_profile.py:19-23`, `analysis/z9-merge.md:81-90` | 首 4 B `9f3f03d5`；16 B SHA-256 `54e84b8e617164d8d6877ff3209ec06f31f2e045d8f919949cdd25dc04bac564` |
| public MMU map | `0x40170194` | Loader 使用的 public wrapper（不是 context route 入口） | `host/z63_loader_profile.py:19-23`, `analysis/mmu-route.md:44-49` | 首 4 B `090996d2`；16 B SHA-256 `33bcd8194c84ff2fad06328c3e55868b76f800d92dd6370af0c9a33ad96c032c` |
| public MMU unmap | `0x401701c8` | Loader 使用的 public wrapper | 同上 | 首 4 B `080996d2`；16 B SHA-256 `639d755e679556ef39e803aec82029ab053ce6c3de0bec6b8466c12409fc8fc1` |
| public MMU protect | `0x40170138` | Loader 使用的 public wrapper | 同上 | 首 4 B `e80301aa`；16 B SHA-256 `a53038150f5022f8d190178ec258e5158e20a2a478587d52d51609a84c40ae7f` |
| current_page | `0x403ee214` | C2.01 无参当前页访问器 | `analysis/ipc-trampoline.md:18-20`, `analysis/ipc-trampoline.md:56-72` | 首 4 B `fe0f1ff8`；16 B SHA-256 `56c24848ef8badb3535e68e83fe018f6d94c26fb73da9b18bab1da3bc50f90aa` |
| UI poll | `0x403e9510` | 55 槽定时器 poll，不消费事件位图 | `analysis/ipc-trampoline.md:12-14`, `analysis/ipc-trampoline.md:56-65` | 首 4 B `ffc301d1`；16 B SHA-256 `cda65eef72ede3175e4f7e1d8d8fa690821f7f4878b14dd1482f9f272cc31e43` |
| UI next_wait | `0x403e9688` | 返回最近到期时间 | 同上 | 首 4 B `ff0301d1`；16 B SHA-256 `5c51c1cab9a1141e6ec3f57963551164fc5ad9e72cd7127111fb7347e8dcf6f3` |
| event_group | `0x403eddf0` | 返回 GUI 事件句柄槽 `0xa03420da8` | `analysis/ipc-trampoline.md:62-72` | 首 4 B `00b581d2`；16 B SHA-256 `0a9ee1b23cfd2f4eefbcff0483001ac1eb021c24e811f08b0477eaa50a4b8584` |
| event_set（handle-aware） | `0x403edebc` | 解引用句柄槽后选择 IRQ/non-IRQ 裸 setter；**必须用于事件置位** | `analysis/ipc-trampoline.md:16-16`, `analysis/ipc-trampoline.md:63-68` | 首 4 B `000040f9`（`ldr x0,[x0]`）；16 B SHA-256 `c16dbca81a33999541c86ab6fbfcaf9d02ff146fbac57b8ffca628a3ea09f7ea` |
| event_clear | `0x403edecc` | 解引用句柄槽并清位 | 同上 | 首 4 B `000040f9`；16 B SHA-256 `59d6f4e2e9e1a887e03a42f64b02ec78c9bf3b3361507901657c4a5057159cbb` |
| event_wait | `0x403ededc` | mode=1 返回匹配位、不消费 | 同上 | 首 4 B `fe0f1ff8`；16 B SHA-256 `a707e27c8a8877889b3412171a47d41c3ba3a058258d05a8ad756ed487cac79d` |
| 安全唤醒位 | `0x00200000` | bit 21，仅唤醒，不当按键分发 | `analysis/ipc-trampoline.md:18-18`, `analysis/ipc-trampoline.md:66-67` | 五条主循环等待掩码为 `0xffbbffff`，且无法分发 bit21；这是常量，不是 EG 文件地址 |

上述 PTP、RTOS、MMU、UI 地址均为**静态核准**。当前 Port 的 `fx_native_rtos_profile` 和 `fx_native_ui_dispatch_profile` 仍为零（`src/platform/z63_c201/port.c:85-94`）；接线路由时必须先按 `host/build_z63_card_port.py` 的门禁方式固定 16 B 原像并重新运行构建/QEMU。

## NVM DataService guard

| 项 | 地址 | 语义 | 来源 | 前像/核验方法 |
| --- | ---: | --- | --- | --- |
| write_schema | `0x40d72e14` | C2.01 NVM schema 写入入口 | `host/inspect_nvm_guard.py:23-35`, `host/build_z63_card_port.py:182-199` | 16 B 原字节 `ff8302d1fe3b00f9f65708a9f44f09a9`；`inspect_nvm_guard('z63-c201')` 逐字节比较，构建门禁强制匹配 |
| write_block | `0x40d7294c` | C2.01 NVM block 写入入口 | `host/inspect_nvm_guard.py:23-35`, `host/build_z63_card_port.py:182-199` | 16 B 原字节 `ff4302d1fe3300f9f65707a9f44f08a9`；`inspect_nvm_guard('z63-c201')` 逐字节比较，构建门禁强制匹配 |
| erase_block | `0x40d72ee4` | C2.01 NVM block 擦除入口 | `host/inspect_nvm_guard.py:23-35`, `host/build_z63_card_port.py:182-199` | 16 B 原字节 `ff0301d1fe1300f9f44f03a908040051`；`inspect_nvm_guard('z63-c201')` 逐字节比较，构建门禁强制匹配 |
| NVM block table | `0x440be158` | 0x85 × 0x20 B 表；有效 block ID 11 个：`0x07, 0x0d, 0x0e, 0x0f, 0x10, 0x11, 0x4c, 0x4f, 0x54, 0x56, 0x58` | `host/inspect_nvm_guard.py:24-35`, `host/inspect_nvm_guard.py:132-158` | 4256 B 表 SHA-256 `3b11e02c9648f0e8d22b0c6ae1d163c9a56f3ebc61974262cf192cfb9d4e1bbc`；`inspect_nvm_guard` 逐项检查每个 entry 的 `bid/ram/size` |

当前 C2.01 构建确实调用 `inspect_nvm_guard(TARGET, original)` 并生成 `z63_nvm_profile.h`（`host/build_z63_card_port.py:182-199`）。注意：C2.01 的 `write_block` 与 `erase_block` 站点分配与 `z63-c202` 不一样，禁止按别名互换。

## 禁止照抄或当前未启用的项

| 地址/值 | 结论 | 依据 |
| --- | --- | --- |
| `0x40185064` 作为 `rtos.task.create` | 错误；C2.01 该地址实际是 `mutex.create`，`task.create` 是 `0x4018afb8` | `analysis/z9-merge.md:85` |
| `*(void **)0xa03420cf8` 作为 current_page | C2.02 交接值，不用于 C2.01；C2.01 用 `0x403ee214` | `analysis/ipc-trampoline.md:20` |
| `0x403be714` 作为页面导航 | 反汇编证明其不读取传入 page，不能当 C2.01 navigate；用 `0x403c0464` | `analysis/ipc-trampoline.md:24` |
| `0x4017ffc4` 作为 handle-aware `event_set` | 这是裸 setter，期望数值 event ID；句柄槽必须经 `0x403edebc` | `analysis/ipc-trampoline.md:16`, `analysis/ipc-trampoline.md:68` |
| `fx_native_ptp_profile`, `fx_native_rtos_profile`, `fx_native_ui_dispatch_profile` | 当前 takeover Port 仍为全零，不得把静态核准写成“已启用” | `src/platform/z63_c201/port.c:85-94` |

本表未列出的地址均视为**未核验**；新增前必须在本地 C2.01 EG 上补原字节/哈希和语义证据，并更新 `host/build_z63_card_port.py` 的门禁。
