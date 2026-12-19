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

## C2.01 离线工具补充

以下工具和文档来自已经过宿主测试的 C2.01 基线，引入时仅做仓库布局与
脱敏适配（移除本机绝对路径、把二进制模板改为测试内生成），不改变判定逻辑：

- `tools/boot-diag-decode.py`、`docs/DEBUG-CLI-QUICKSTART.md`：76 B 启动
  控制页离线解码器与调试 CLI 速查。
- `tools/check.py`、`tools/check_gate_cfg.py`、`tools/catalog.tsv`、
  `tests/test_check.py`、`tests/test_check_gate_cfg.py`、
  `docs/fxgt2-unified-catalog.md`、`docs/GATE-CFG-SAFETY.md`：来自
  `out/fxgt2-unified-catalog`（`d883a71`），离线检查 FXGT2 统一目录与
  `GATE.CFG` 首次升级风险。
- `tools/verify_wide_crop_nef.py`、`tests/test_verify_wide_crop_nef.py`：
  来自 `30df377`，离线只读校验宽画幅 NEF 元数据。
- `scripts/verify_shutter_card.py`、`tools/z63_shutter_audio.py`、
  `tools/build_shutter_samples.py`、`tests/test_z63_shutter_audio.py`、
  `docs/z63-shutter-card-quickref.md`、`docs/z63-shutter-sound-tools.md`：
  来自 `90cecb8a`，离线/只读校验自定义快门声 WAV/CFG 与放卡布局；
  WAV 样例由脚本在测试时确定性生成，不提交二进制产物。
- `tools/fat32_8dot3_audit.py`、`tools/fat32_8dot3_mapping.tsv`、
  `tests/test_fat32_8dot3_audit.py`、`docs/FAT32-8DOT3-AUDIT.md`：
  来自 `14d22dd`，只读扫描 FAT32 8.3 短名风险并给出显式短名映射。
