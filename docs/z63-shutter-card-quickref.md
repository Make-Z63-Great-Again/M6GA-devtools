1. 仅操作 slot 0：把 `samples\shutter\crisp48\SHUT3.WAV`（可选再放 `SHUT1.WAV`、`SHUT2.WAV`）复制到 `A:\FENESTRA\SHUTTER\`，不要覆盖卡内本套之外的必要文件。
2. 把 `samples\shutter\crisp48\SHUTTER.CFG` 复制到上一级 `A:\FENESTRA\SHUTTER.CFG`，不要放进 `SHUTTER\` 子目录；放好后可用 `python -B scripts\verify_shutter_card.py --card-root 'A:\'` 只读核对。
3. 装卡冷启动，进入 `Camera sounds` → `卡内 WAV` 选中 `SHUT3.WAV` 试听并实拍；不碰 `<external-drive>`、不运行 QEMU、不刷 Flash 或 NVM。
