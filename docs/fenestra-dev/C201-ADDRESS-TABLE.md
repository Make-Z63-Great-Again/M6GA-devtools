# Z63 C2.01 地址与前像规则

适用范围：Nikon Z6III C2.01。这里只记录已在离线构建门禁或独立静态核验中
确认的地址语义；未列入的项目均为未核验，不能从 C2.02 或其他机型直接照抄。

## 阶段 6 边界与 flags

| 项 | 值 | 规则 |
| --- | --- | --- |
| 静态只读安全窗口 | `[0x41800000, 0x451f8fff]` | 推荐的新只读/静态数据落点，窗口必须完整落在区间内 |
| 阶段 6 EG 初始映射 | `[0x40160000, 0x451f8fff]` | `in_stage6_mapped()` 接受完整窗口；映射外不允许直接解引用 |
| 阶段 6 DDR 映射 | `[0xa00000000, 0xa3fffffff]` | 仅限已核验的 DDR 数据窗口 |
| 正常窗口 flags | `0x0` | 位于阶段 6 初始映射内，运行时仍执行前像检查 |
| 延后 + 宿主核验 flags | `0x3` | bit 0 `DEFERRED` + bit 1 `HOST_VERIFIED`；仅用于宿主构建已核验的映射外窗口 |

`flags=0x3` 的使用条件不是“地址找不到就跳过”：宿主构建必须先对固定地址/
长度窗口做字节或 SHA-256 校验并保留证据；运行时若只看到 `DEFERRED` 而没有
`HOST_VERIFIED`，或窗口未被标记却落在阶段 6 映射外，必须 fail closed。

## 菜单与文本

| 项 | 地址 | 语义 | 状态 |
| --- | ---: | --- | --- |
| 页面 getter | `0x403edb18` | `camera.menu.page.get` | 构建门禁 |
| 文本 getter | `0x40339f30` | `camera.menu.text.get` | 构建门禁 |
| 导航入口 | `0x403c0464` | 页面导航；displaced continuation 为 `0x403c0474` | 构建门禁 |
| Setup 页对象 | `0xa02912e10` | page id `690`，模板 `0x452ffe10` | 运行态地址 |
| Setup descriptor | `0xa028d5590` | 50 行 Setup 描述符 | 运行态地址 |
| 导航表 | `0x43e5c558` | 56 × 32 B 原生事件表 | 静态核准 |
| 文本池根 | `0xa0305f978` | 语言文本池指针表 | 运行态地址 |
| 字体映射根 | `0xa0305f980` | 字体样式图 | 运行态地址 |
| 文本属性根 | `0xa0305f990` | 属性图 | 运行态地址 |

### 原生菜单 bit-9 规则

`FxNativeRow.word[4]` 的 bit 9（`0x200`）与 `0x10`、`0x2000` 一起属于
文本类型覆盖位；命中后会绕过 `fx_z63_menu_text` 的 type-2 路径。复制 donor
行时必须清除 `0x221d`，保留/设置 `0x40`，并设置 `word[2]=0xffff`、
`word[5]=0xffff`、`word[6]=control_id`。对应测试必须断言
`(word[4] & 0x221d)==0`、`(word[4] & 0x40)==0x40`。

## PTP 与事件

| 项 | 入口 → continuation | 语义 | 状态 |
| --- | --- | --- | --- |
| PTP lookup | `0x40830ce4` → `0x40830cf4` | PTP lookup trampoline | 构建门禁 |
| PTP session | `0x4082f8dc` → `0x4082f8ec` | PTP session trampoline | 构建门禁 |
| PTP operations | `0x40363bb4` → `0x40363bc4` | PTP operations trampoline | 构建门禁 |
| PTP payload | `0x40831300` | `camera.ptp.payload` | 静态核准 |
| PTP capacity | `0x4083133c` | `camera.ptp.capacity` | 静态核准 |
| PTP incoming | `0x408313e4` | `camera.ptp.incoming` | 静态核准 |
| PTP response | `0x408313f0` | `camera.ptp.response` | 静态核准 |
| PTP send | `0x408316c0` | `camera.ptp.send` | 静态核准 |
| UI poll | `0x403e9510` | 55 槽定时器 poll，不消费事件位图 | 静态核准 |
| event_group | `0x403eddf0` | 返回 GUI 事件句柄槽 `0xa03420da8` | 构建门禁 |
| event_set | `0x403edebc` | handle-aware setter；事件置位必须走此入口 | 构建门禁 |
| key_input_enqueue | `0x403f903c` | 按键输入状态合成并入队（按下+释放两帧）；arg0=按下掩码 4 字、arg1=释放掩码 4 字（不可为 NULL） | 构建门禁 |
| current_page | `0x403ee214` | 无参当前页访问器 | 静态核准 |
| 安全唤醒位 | `0x00200000` | bit 21，仅唤醒，不当按键分发 | 常量 |

`0x4017ffc4` 是裸 event setter，不是 handle-aware 入口；句柄槽必须经
`0x403edebc`。不要将 C2.02 的 `*(void **)0xa03420cf8` 或
`0x403be714` 冒充 C2.01 的 current_page/navigate。
遥控按键走 `0x403f903c(press, release, NULL, NULL, 0)` 入队输入帧后，仅对
`0x403eddf0()` 返回的 GUI 事件组置位 `0x2`（bit 1，与硬件 IRQ 一致）；**严禁**把按键掩码
直接发给事件组或置 bit 0/`0x11`（会导致退出菜单）。已核准掩码：`up=0x20`、`down=0x10`、
`left=0x40`、`right=0x80`（均在 word0），`ok=0x1`、`menu=0x8000`、`back=0x80`（均在 word1，
`back` 返回上级菜单而非关闭整个菜单）。

## RTOS 与 MMU

| 项 | 地址 | 语义 |
| --- | ---: | --- |
| task.create | `0x4018afb8` | `rtos.task.create` |
| task.resume | `0x4018b53c` | `rtos.task.resume` |
| task.delay | `0x4018ddc8` | `rtos.task.delay` |
| memory.allocate | `0x40d32d00` | `rtos.memory.allocate` |
| memory.release | `0x40d32d40` | `rtos.memory.release` |
| MMU unmap（context） | `0x401744c0` | `FxNativeMmuContext` unmap |
| MMU map（context） | `0x40174ccc` | `FxNativeMmuContext` map |
| MMU protect（context） | `0x401752f4` | `FxNativeMmuContext` protect |
| public MMU map | `0x40170194` | Loader public wrapper |
| public MMU unmap | `0x401701c8` | Loader public wrapper |
| public MMU protect | `0x40170138` | Loader public wrapper |

`0x40185064` 是 C2.01 的 `mutex.create`，不能当 `task.create` 使用。

## NVM DataService guard

| 项 | 地址 | 语义 |
| --- | ---: | --- |
| write_schema | `0x40d72e14` | schema 写入入口 |
| write_block | `0x40d7294c` | block 写入入口 |
| erase_block | `0x40d72ee4` | block 擦除入口 |
| NVM block table | `0x440be158` | `0x85 × 0x20 B` 表；仅 11 个有效 block ID 通过 guard |

构建时必须按 C2.01 profile 逐字节校验三个写入/擦除入口和 block table；
不能按 `z63-c202` 的站点别名互换。测试证据应区分“离线门禁通过”与
“真实相机持久化验收”，二者不能互相替代。
