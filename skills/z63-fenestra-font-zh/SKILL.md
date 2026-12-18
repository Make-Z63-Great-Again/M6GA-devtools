---
name: z63-fenestra-font-zh
description: Audit MiSans Chinese font coverage for Z6III C2.01 menus and preserve a verified stock-font fallback without committing font files.
---

# Z63 Fenestra Chinese Font

先读 [插件指南](../../docs/fenestra-dev/PLUGIN-GUIDE.md) 的“MiSans 覆盖检查”。

## 检查流程

1. 把合法授权的 MiSans 作为离线输入，不把字体文件加入仓库或 Git 提交。
2. 解析真实字形覆盖：

   ```powershell
   python -B tools\hif_reader.py <FONT_INPUT> > build\misans-coverage.json
   ```

   检查其格式为该工具支持的 HIF writer subset，并确认 UI 不可用映射/空白
   映射已按工具规则排除。
3. 对菜单标签运行 stock/MiSans 对照：

   ```powershell
   python -B tools\stock_zh_glyph_guard.py `
     --labels <LABELS_JSON> --stock <STOCK_COVERAGE_JSON> `
     --misans build\misans-coverage.json
   ```

   `version:1` 的 stock 证据决定是否可选中；MiSans 只作对照，不能替代
   stock 证据。缺少证据或任一标签缺字时返回非零，不要生成回退头。
4. 卡上目标为 `A:\FENESTRA\FONTS\ZH_CN.HIF`；运行时通过
   `z63.c201.assets` 的 FONT APPLY/RESTORE 发布 fid=2，不直接写全局指针。
   文件缺失、尺寸超界、解析/校验/应用失败都保留 stock 字体。
5. 回归覆盖：字库成功解析、缺字失败、空白/UI 禁用码点过滤、stock 回退、
   多次 APPLY/RESTORE 与字体缓存不释放。

## 禁止

- 不把字体文件、子集缓存、GPU/字体转换中间件或私有覆盖清单提交到仓库。
- 不用 ASCII 猜测/估算替代精确字形覆盖，不把“能显示一两个字”当完整验收。
- 不声称合成测试或 QEMU 结果证明真实屏幕像素。
