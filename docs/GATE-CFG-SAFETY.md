# Z6III C2.01｜升级到统一目录前检查 GATE.CFG

**首次升级建议总开关关闭、全部位清零。** 缺文件、删文件或菜单复位都不能保证关闭。c05bdbc 在注册和复位时置满已注册位，文件打不开还可能使用默认开启值。先确认目标固件对缺省、复位、读取失败和旧版配置都能保持关闭。未确认前暂停升级。

## 备份与识别

1. 保留上一轮完整可回退版本。在电脑另存原始 FENESTRA 目录和包清单，记录轮次、Port 与 GATE.CFG 的 SHA-256，逐文件核对备份。启动槽和异常标记单独留证，避免与新包混用。
2. 用原包清单确认来源。检查器只读电脑副本，不迁移、不补文件。以下命令在本目录执行，路径按备份位置替换。

~~~powershell
python -B tools/check_gate_cfg.py --source round4 <path-to-old-gate-cfg>
python -B tools/check_gate_cfg.py -GateSource r5-c4 <path-to-gate-cfg>
~~~

|来源|风险与处理|
|---|---|
|Round 1 / 2，FXGT1，16 B|只有总开关。c05bdbc 会把掩码扩为全 1，低 25 位均置位。即使总关，重新开启也有风险。隔离旧文件，勿原样沿用或直接套用 tools/check.py 的兼容结果。|
|Round 3 / 4，FXGT2，20 B|用 `round4` 检查。实包为总开、0x01FFFFFF。原位 0–24 仅供逐项核对，升级首测不继承全开。|
|R5 C4，FXGT2，20 B|用 Python 检查器的 `-GateSource r5-c4` 或 `--source r5-c4`。沿用 Round 4 的 25 位，原隐藏的 bit 16 现为可见的 C4 快门声。该位置位或沿用 FXGT1 会报 `C4_AUTO_ENABLE_RISK`，即使总关也 HOLD。放行条件与统一目录相同。|
|照片增强版，FXGT2，20 B|指定 `photo`。其位 15、16、17 映射到统一位 20、21、25。旧位 17 在主线是 NLOG_NR。魔数和 CRC 无法区分目录来源。|
|FXGT3，24 B 或 32 B 未知记录|24 B（`<8sIII`：`master_on`、`mask_lo`、`mask_hi`、`crc32`）在 `v0.4.0-alpha.3` 中与 `FXGT4` 共用解码器。未查到正式的 32 B 布局，检查器列出全文件原始置位和可识别的前缀。禁止截断、补零或据此推定功能。|
|FXGT4，24 B（`v0.4.0-alpha.3`）|`M6GA-Fenestra` `v0.4.0-alpha.3`（`99d60bb3`）写入格式：`<8sIII` 24 B（`master_on`、`mask_lo`、`mask_hi`、`crc32`）。使用 `--source v0.4` 检查；默认位为 `bit 14 (zh_font)` 与 `bit 31 (safe_format)`，开发者模式 `bit 21 (debug_bridge)` 与 `bit 30 (card_write)` 为易失位，编码/解码/启动时强制剥离（标记 `VOLATILE_DEV_STRIPPED`）。新增高位 `32=dehaze`、`33=noiseflt`、`34=burst_c40`。|

## 放行与回退

目标副本用 `--source unified` 检查。仅退出码 0（CLEAR）满足本页首次升级策略，要求精确 20 B、FXGT2、CRC32 正确、总关且掩码为零。位 25–28 为新增，29–31 保留。总关但掩码非零仍有潜在启用风险。

退出码 1（HOLD）表示旧版、来源未确认或开关有风险。2（INVALID）表示读取或结构校验失败。两者均停测，保留原件与检查输出。若升级后发现异常，完全断电后换回上轮已验证的整套版本，核对备份哈希再复查启动与关机。不要单独回填旧配置或清除异常标记。
