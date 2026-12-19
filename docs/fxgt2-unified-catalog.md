# Z6III C2.01 · FXGT2 统一目录提案

**保留 Round 4 的 25 行，复用 4 项，追加 4 项，共 29 位。** FXGT2 只有 32 位，全部独立追加会占 33 位。下表列齐八项，复用项沿用现有开关。如果八项都需要独立于旧功能的开关，需另定新版配置格式。

[完整注册表](../tools/catalog.tsv) 的第 1–25 条取自 c05bdbc 的 core/extension_gate/z63_feature_catalog.h 和 .c。id_code 为枚举值，feature_id 为功能字符串。bit 从 0 起，按注册顺序分配。旧位列的短横线表示原目录没有该功能。隐藏项同样占位。

|整合项|feature_id|统一 ID / bit|来源与迁移规则|
|---|---|---|---|
|C3 预拍|raw_precapture|16 / 15|复用。旧 C3 ID 16，FXGT1 无单项位。|
|C4 快门|wav_shutter|17 / 16|复用。旧 C4 ID 16 改绑 17，避免与 C3 冲突。|
|照片增强|photo_enhance|26 / 25|追加。旧 photo 分支 ID 25、bit 17，避免覆盖像素位移和 NLOG_NR。|
|自定义 LUT|item51.custom_lut|27 / 26|追加。旧 ID 19 改绑 27，LOG_TYPE 保留 19。FXGT1 无单项位。|
|OpenGate|opengate|28 / 27|追加。原分支无独立槽，FXGT3 预设不套用。|
|温控停录|thermal_guard|29 / 28|追加。旧温控策略无独立槽，只控制附加停录策略，保留原厂热保护。|
|反挤压 HUD|desqueeze|23 / 20|复用。photo 分支旧 bit 15 移至 20。|
|宽画幅与 RAW 不裁切|photo_tools|21 / 24|复用。25848a4 与主线同序。|

## 配置兼容范围

- **round4** 适用于 Round 3、4 的 FXGT2。保留低 25 位，清除未定义高位。旧程序读取统一版时只解释低 25 位，旧程序重新保存会丢失新增开关。统一版自行读取用 **unified**，保留低 29 位。
- **photo** 专用于 f3f067e 照片增强版 FXGT2。低 15 位不变，15、16、17 分别迁到 20、21、25。FXGT2 没有目录指纹，同一 bit 17 在主线表示 NLOG_NR。来源须由包版本确认。
- **FXGT1** 仅保存总开关。按 c05bdbc 的读取语义保留总开关并置低 25 位，新增位关闭。Round 1、2 原版仅默认保留中文字体，跨版本沿用总开配置可能启用更多业务功能。此结果只供兼容性分析，无法恢复未保存的单项状态。
- **格式** 使用小端序。8 字节魔数以零补齐，后接 32 位总开关。FXGT2 再接 32 位掩码，末尾为此前所有字节的 CRC32。FXGT1 共 16 字节，FXGT2 共 20 字节。脚本拒绝 FXGT3、坏长度、坏魔数和坏 CRC。

**移植注意**　c05bdbc 的 z63_extension_gate.c 会在注册、复位时开启全部已注册位。后续接入时还要覆盖缺省、复位、旧配置高位和 FXGT1 读取路径，确保新增位默认关闭。此交付仅含离线规范与校验，未改固件或原包。

## 复查

在本目录使用 Python 3 标准库运行。脚本只读文件，输出内存中的迁移结果。目录漂移和格式错误返回非零。

~~~powershell
python -B tools/check.py
python -B -m unittest tests.test_check tests.test_check_gate_cfg -v
python -B tools/check.py --source round4 <path-to-old-gate-cfg>
~~~
