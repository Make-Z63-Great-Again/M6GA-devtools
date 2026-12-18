# DevTools 工具来源

以下离线工具按公开仓 `Z63-Ultra/fenestra-devtools` 的初始提交
`2123bf5906570fd4dcb0ee5aa5e8cd656f5752bb` 原样引入，便于本分支复用同一套
已通过的单测；没有加入新的本机路径、密钥、原厂固件或字体资源：

- `tools/hif_reader.py`
- `tools/stock_zh_glyph_guard.py`
- `tools/zh_font_bench.py`
- `tools/zh_layout_stress.py`
- `tools/fenestra_ui_lint.py`
- `tools/w2_memory_map_audit.py`
- `tests/test_hif_reader.py`
- `tests/test_stock_zh_glyph_guard.py`
- `tests/test_w5_zh.py`
- `tests/test_fenestra_ui_lint.py`
- `tests/test_w2_memory_map_audit.py`
- `tests/fixtures/glyph_manifest.json`
- `tests/fixtures/ui.json`
- `tests/fixtures/ui_with_findings.json`

许可证和开源边界沿用主仓与上游 Fenestra 的声明；原样引入的文件不修改其
许可头。新增的文档、Skills、CLI 包装和脱敏检查由本分支编写。
