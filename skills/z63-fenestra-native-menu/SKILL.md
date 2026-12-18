---
name: z63-fenestra-native-menu
description: Inject C2.01 native menu rows safely, including stage-6 preimage bounds and the FxNativeRow word[4] bit-9 text-type pitfall.
---

# Z63 Fenestra Native Menu

先读 [地址表](../../docs/fenestra-dev/C201-ADDRESS-TABLE.md) 和
[插件指南](../../docs/fenestra-dev/PLUGIN-GUIDE.md)。原生菜单只在 C2.01
已核验页面上做复制后挂接。

## 步骤

1. 固定目标页的 page id、descriptor、rows、header、events、导航表、终止
   事件和 enter/select 地址；不要从 C2.02 复制。
2. 用 `fx_native_menu_build()`/`fx_native_menu_link()` 复制页面并替换 enter
   动作；保留 Back、Menu、滚动和条件事件。绝不原地修改 stock 表。
3. 复制 donor 行时重置文本字段，避开 `word[4]` bit 9：

   ```c
   row->word[0] = text_id;
   row->word[2] = 0xffffu;
   row->word[4] = (donor->word[4] & ~UINT32_C(0x221d)) | UINT32_C(0x40);
   row->word[5] = 0xffffu;
   row->word[6] = control_id;
   ```

   `0x200`（bit 9）与 `0x10`/`0x2000` 会使该行走不到
   `fx_z63_menu_text` 的 type-2 路径；清除 `0x221d` 并保留 `0x40`。
4. 每个新增站点在构建器固定原字节或窗口 SHA-256。静态只读窗口为
   `[0x41800000, 0x451f8fff]`；阶段 6 映射外窗口仅可在宿主已核验时标记
   `flags=0x3`，无 `HOST_VERIFIED` 或未标记必须 fail closed。
5. 加回归：`(word[4] & 0x221d) == 0`、`(word[4] & 0x40) == 0x40`、
   `word[2] == 0xffff`、`word[5] == 0xffff`；验证启用/关闭后的
   descriptor 数量、文本 getter、page identity、select/back/scroll 回退。

## 禁止

- 不把功能参数塞回 Fenestra 管理页。
- 不跳过前像门禁，不用 `flags=0x3` 掩盖未核验地址。
- 不把菜单可见性当作真实像素或真机验收。
