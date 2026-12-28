---
name: z63-fenestra-debug-bridge
description: Operate the Z6III C2.01 controlled debug bridge CLI with JSON output, request-id replay safety, and an absolute no-Flash-write boundary.
---

# Z63 Fenestra Debug Bridge

先读 [debug bridge 指南](../../docs/z63-debug-bridge.md) 与
[DevTools 索引](../../docs/fenestra-dev/DEVTOOLS.md)。

## 使用顺序

1. 确认相机菜单已显式启用 `USB debug`；默认状态为 disabled。不要改卡文件
   或刷机来启用，不在本次任务中启动 QEMU。
2. 使用脱敏包装脚本，始终带 `--json` 便于审计：

   ```powershell
   .\scripts\z63_debug_cli.ps1 diagnose --json
   .\scripts\z63_debug_cli.ps1 doctor --json
   .\scripts\z63_debug_cli.ps1 smoke --json
   .\scripts\z63_debug_cli.ps1 status --json
   .\scripts\z63_debug_cli.ps1 modules --json
   .\scripts\z63_debug_cli.ps1 logs --all --json
   .\scripts\z63_debug_cli.ps1 read --address 0xa00000000 --length 256 --json
   .\scripts\z63_debug_cli.ps1 key --code ok --json
   .\scripts\z63_debug_cli.ps1 config-get --key 0 --json
   .\scripts\z63_debug_cli.ps1 probe-write --offset 0 --hex aabbccdd --json
   .\scripts\z63_debug_cli.ps1 pipeline --keys menu,right,ok,back --module cfgmenu --json
   .\scripts\z63_debug_cli.ps1 watch --cycles 5 --jsonl -
   .\scripts\z63_debug_cli.ps1 tail-log --after 0 --cycles 1 --jsonl -
   .\scripts\z63_debug_cli.ps1 dashboard --once --color never
   python -B tools\fenestra_smoke.py --report build\smoke.json
   python -B tools\fenestra_deploy.py --card <CARD_DIR> --src <SRC_DIR> --backup-dir <BACKUP_DIR> --dry-run
   ```

3. 客户端默认使用受控协议 `v2`；遇 `v1` 固件会自动协商回退为只读 `v1` 模式并在本地
   拒绝控制/写命令。`status` 出现 `attached=false` 或 `modules.total=0` 时按 JSON
   `hints` 逐项排查。
4. 只在允许范围操作：DDR 只读、256 B debug scratch、白名单按键/健康测试、
   已加载 WLM 的运行时暂停/恢复、`GATE.CFG` 卡文件读写回读。`gate_set` 可改
   `1..40` 内有效目录项，但严禁修改 `24`（开发者模式）、`31`（写卡）、`32`（格卡保护），
   这三项只能由人在相机菜单操作；`gate-set` 须先确认用户批准，不能靠它打开开发者模式。
5. 保持同一错误重试的 `request_id` 幂等；同号不同内容应得到 `integrity`，
   不要绕过协议直接重放副作用。遇到 USB/PTP 超时先按错误提示重连，绝不盲重发写请求。
6. Windows WPD 默认优先 comtypes，不可用或 COM 模式冲突时自动回退纯
   ctypes vtable 驱动，无 Nikon WPD 接口时自动回退纯 ctypes WinUSB；
   WPD 与 WinUSB 均可零外部依赖直连（严格只读、禁写 Flash）。
   `c98c21e` 下 USB 调试需先在相机菜单显式启用。
7. 如需更新测试卡，先用 `tools/fenestra_deploy.py --dry-run` 预演并核对
   `skipped_protected`；严禁覆盖 `GATE.CFG`、`S_236BBD.*`、`B_236BBD.FLG` 与卡根其他文件。

## 绝对红线

- 严禁 `flash-write`、`flash-erase`、`nor-write`、`nor-erase`、
  `nand-write`、`nand-erase`、`write-memory`；CLI 拒绝时退出码为 2，协议
  也必须返回 `denied`。不要用 `probe-write` 或其他工具绕过。
- 不写卡、不刷机、不写内部 NVM、不执行任意地址或任意函数。
- 分享输出前移除设备序列号、本机路径和私有输入引用；不要把固件或字体二进制
  写进文档、日志或提交。
- 报告必须区分宿主/离线通过、QEMU 和真机；未测项写“未测”。
