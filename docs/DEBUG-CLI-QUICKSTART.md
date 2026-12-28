# Z6III C2.01 真机调试 CLI 速查（B · workerfix / bootdiag）

**alpha.4 调试桥** 需要带模块查询和受控替换接口的 Z6III C2.01 Port，配合 `debug_bridge.wlm` 0.3.3。发布包文件名为 `dbgbrdg.wlm`，AF 叠加插件为 `afoverly.wlm`。默认只允许 `status`。机身菜单启用后，可读 `modules`、`plugin-results` 和 `run-test --target all`。只有 `af_overlay` 支持运行时切换。`diag-read` 默认只读，显式 `--dump` 才写入诊断。覆盖和删除会备份原件，回滚只接受可校验的备份。旧版的固定菜单行数和插件清单不适用于这套组合。

**先认包。** 本仓库 `FDBG v2` 命令面向带 `op 10`（`z63.debug.bridge`）的旧版 Port（例如 `v0.3` / workerfix / bootdiag）；`M6GA-Fenestra` `v0.4.0-alpha.3`（`99d60bb3`）当前只暴露核心 `FXP2` 能力（`STATUS`/`ECHO`/`IDENTITY`/`RTOS_MONITOR`/`LINUX_BRIDGE`），连接该版本时请用 `host/ptp_client.py hello|identity|status` 或 `host/fenestra_devtools.py read-all --no-fenestra`。B 版是 `fenestra-c201-menuonly-fdbg-v2-workerfix`：`P_236BBD.BIN` 148,752 B，SHA-256 `53efdcf81fbfc5753e6f92c9f4a68e5f1a112a66306a1e0483d700e5f61ab35a`；bootdiag 版是 `fenestra-c201-menuonly-fdbg-v2-bootdiag`：`P_236BBD.BIN` 148,752 B，SHA-256 `a47ee8ec10998f511e6ad46b6301e2a9d3021fea48f666c02ed2080e2f338e19`。两版的 `debug_bridge.wlm` 均为 `92248096b986db097ac3fa237407b5ee9bf10094ae8cd733fe14d1f0c8b9b8a1`，`BOOT.BIN` 均为 `ecbb80263149f634dbf0208bfc44d7164d825737828386fabc68f0e4190f3541`；包仍是 `runtime_verified=false`。首轮只跑只读命令；`gate-set`、`diag-read --dump`、`flag-clear`、`card-put`、`ui-goto` 必须另有明确批准。不要写固件、Flash/NVM，不要清异常标记。

相机接 USB/PTP，只保留这一台并关闭占用相机的软件；在相机 Fenestra 菜单开启 **「开发者模式」**（单个合并开关，默认关闭；开启后同时允许 USB 读取与 `A:\FENESTRA\` 受控写入，内部对应 feature id `24` 与 feature id `31`）。

```powershell
$py  = 'python'
$cli = '<local-B-bundle>\host\z63_debug_cli.py'
$cli_bootdiag = '<local-bootdiag-bundle>\host\z63_debug_cli.py'
function z63dbg { & $py -B $cli @args }
function z63dbg_bootdiag { & $py -B $cli_bootdiag @args }
z63dbg status
```

所有成功输出共用信封：`{"command","read_only","firmware":"C 2.01","payload_limit","result"}`；带身份信息时可能多 `model`。B 版没有顶层 `ok`，异常直接为非零退出和 Python 报错。`read_only` 是 CLI 分类，个别无写命令（如不带 `--dump` 的 `diag-read`）仍显示 `false`。

**入口映射。** `host/z63_debug_cli.py` 提供 `ui-state`、`ui-goto`、`ui-key` 等单步命令。
在普通菜单页运行 `python -B host/fenestra_devtools.py menu-open 视频功能 --execute` 可[按名称直达并核对页号](DEVTOOL-USAGE-ZH.md#按名称直达菜单)，用 `menu-open --list` 离线查看目标。
`host/fenestra_devtools.py menu-debug` 支持[按路径自动调试菜单](DEVTOOL-USAGE-ZH.md#菜单自动调试)，默认仅离线预览。
两个入口共用 `DebugBridgeClient`。在 `host/fenestra_devtools.py` 中，`doctor` 读 gate（master、`24`、`31`），
`diagnose` 调 `diag_read(dump=False)`，`list`/`backups`/`audit` 只读，
`put`/`delete`/`rollback`/`deploy` 写卡且需相机已开 **「开发者模式」**
（单个合并开关，默认关；开启后同时放开 feature id `24` 与 feature id `31`）。协议细节见 `docs/z63-debug-bridge.md`。

| 命令（接在 `z63dbg` 后） | 必填 / 范围 | `result` 结构 | 预期与边界 |
|---|---|---|---|
| `status` | — | `protocol,read_only,write_enabled,enabled,attached,modules{total,active},logs{cached,dropped},trigger{issue_count,completed_sequence,completed_result},menu_snapshot_ready,preimage_ok` | `protocol=1`、`read_only=true`、`write_enabled=false`、`enabled/attached/menu_snapshot_ready/preimage_ok=true` |
| `modules [--page-size N]` | `N=1..8`，默认 8 | `total,modules[]`；项含 `index,file,sha256,phase,phase_name,entered,ui_puts,bytes` | 找 `debug_bridge.wlm`（FAT32 包为 `debug_br.wlm`）；正常为 `phase_name=active`,`entered=true` |
| `logs [--after N] [--count N] [--all]` | `count=1..8`，默认 8；`after` 是排他游标 | `after,last_sequence,dropped,records[]`；项含 `sequence,time_ms,level,text` | `--all` 读 16 条环形缓存；`dropped>0` 表示旧记录已覆盖 |
| `menu` | — | `installed,rows,catalog_state,page_identity,descriptor` | B 包 `installed=true,rows=51` |
| `gate_get(F)` → `doctor` | `F=master` (default) or `1..40` | `feature_id,master_on,armed,visible,persisted` | Card write uses feature ID 31. The host cannot enable it remotely. |
| `gate_set(F, on/off, persist)` | **write**, method only. `F=master` or `1..40` 有效目录项；硬拒 `24/31/32` 与空洞 ID | same fields | Without `persist` the change is volatile. With `persist`, writes `A:\FENESTRA\GATE.CFG` synchronously and reports failure if disk write fails (`persisted` reflects the on-card bit). |
| `diag_read(dump, N)` → `diagnose` | 默认 65,536，最大 16 MiB | `dumped,total_bytes,bytes,crc32,sha256,text` | 默认只读已有 DIAG.TXT。旧版显式 dump 会写卡，插件 0.3.2 拒绝导出 |
| `flag_clear(backup)` | **写操作**，method only | `existed,backed_up,cleared` | 删除 `B_236BBD.FLG`；`backup=True` 先写 `.BAK`；首轮禁止 |
| `card_stat(NAME)` → `put`/`deploy` 内部 | 必填 | `name,path,exists,size,flags,crc32,sha256` | 只查 `A:\FENESTRA\` |
| `card_read(NAME)` → `read-all --output DIR` | 输出目录必须不存在或为空 | `name,path,total_bytes,bytes,crc32,sha256` | 读卡；不覆盖已有本地文件 |
| `card_write(NAME, bytes)` → `put --name NAME --file LOCAL` | **写卡**；本地文件必须存在 | `name,path,session_id,exists,size,crc32,sha256` | 仅 `A:\FENESTRA\` 整棵子树；禁穿越/绝对路径/控制字符/保留名/`BACKUP/`/`AUDIT.LOG`，路径受 FDBG v2 名称字段 `<48` 限制；需 SHA-256 校验并原子替换 |
| `ui-goto --page PAGE` | **受控导航**，别名或正整数 ID | `page_id,page_hex,accepted,preimage_ok` | `setup/690`、`fenestra/0x7000`、`video/0x7011` 等。`accepted` 只表示已受理 |
| `ui-state` | 只读 | `live_page,page_id,page_hex,selected_row,rows,master_on,armed_mask,menu_installed,ui_tap_confirmed,ui_goto_confirmed,ui_key_confirmed,preimage_ok` | 仅 `live_page=true` 时用于实时断言。新版 `rows` 是设置菜单总行数，不能作为当前子页行号上限 |

**成功样例（计数/日志/trigger 随运行变化）：**

```json
{
  "command": "status", "read_only": true, "firmware": "C 2.01", "payload_limit": 1024,
  "result": {
    "protocol": 1, "read_only": true, "write_enabled": false,
    "enabled": true, "attached": true,
    "modules": {"total": 1, "active": 1},
    "logs": {"cached": 6, "dropped": 0},
    "trigger": {"issue_count": 0, "completed_sequence": 0, "completed_result": 0},
    "menu_snapshot_ready": true, "preimage_ok": true
  }
}
```

## 只读 boot-diag（76 B，控制页 `0x401ff000`）

**B 版（`53efdcf8`）不支持读 `0x401ff000`。** B 版 `READ_MEMORY` 只允许 `0xa00000000..0xa40000000`，所以 `read --address 0x401ff000 --length 76` 会被拒绝（denied/5），不要绕过。**bootdiag 版（`a47ee8ec`）支持**，且只放行 `0x401ff000` 起精确 76 字节；其他地址或长度仍拒绝。

bootdiag 版一行读取、保存为原始 76 B 并解码（`--output` 目标必须尚不存在）：

```powershell
& $py -B '<local-bootdiag-bundle>\host\z63_debug_cli.py' read --address 0x401ff000 --length 76 --output '.\BOOT-DIAG-76.bin'; & $py -B 'tools\boot-diag-decode.py' '.\BOOT-DIAG-76.bin'
```

解码覆盖 `+0 phase`、`+4 gate` 位、`+8 port_state`、`+16 boot_drive`、`+20 core_stage`、`+24 core_result`、`+28 loader_abi`、`+32 loader_flags`、`+36 progress_seq`、`+40 alias_address`、`+48 mount_latch`、`+60 open_trace`、`+64/+68/+72 diag_words`，并给出原始 `hex` 和文件 SHA-256。正常样例应含：

```text
phase=4/READY; gate 含 ATTACHED+READY+COMMITTED 且不含 ABORT/ROLLBACK_FAILED/COMMIT_UNCERTAIN;
core_stage=8/COMPLETE; core_result=0/OK; loader_abi=3; loader_flags=0x0000007f;
boot_drive=0x46584441(A); mount_latch=READY; alias_address=0x0000000070000000;
port_state!=0; progress_seq>0
```

这些字段是**早期启动锁存结果**，不是运行中心跳；`phase=READY` 单独不能证明 Port 已安装成功。

## 排障速查

| 现象 | 处理 |
|---|---|
| `operation not advertised`、`endpoint does not advertise`、`unsupported(3)` | 不是 B 包/调试 WLM 未加载/「开发者模式」未开启；停测，复核三个哈希后冷启 |
| `not_ready(8)` / `denied(5)`（非 `read 0x401ff000`） | 卡未挂载、启动未就绪、桥被关闭或 PTP 被撤销；查 `status`，不要循环重试写操作 |
| B 版（`53efdcf8`）在 `read 0x401ff000` 返回 `denied(5)` | 预期；B 不支持控制页，改用 bootdiag（`a47ee8ec`），不要绕过 |
| bootdiag（`a47ee8ec`）在 `read 0x401ff000` 返回 `denied(5)` | 核对地址、长度是否为精确 76 B，并查 `status`；控制页未就绪或仍拒绝时停测 |
| `integrity(4)` / `bounds(6)` / `stale(7)` | 文件/协议/范围不匹配或请求过期；断开重连并停写，绝不盲重试非幂等命令 |
| `menu.rows!=51`、`installed=false`、黑屏/取景异常/菜单消失 | 停测，保留画面与完整输出；能正常关机时关机，完全断电后移除测试卡 |
| `card-get --output` 报已存在 | 换一个新的输出路径；工具不会覆盖旧文件 |
| `--feature` range errors | `gate_get` accepts `master` or `1..40`. `gate_set` accepts `master` or valid catalog IDs in `1..40`, and rejects `24` (developer mode), `31` (card write), and `32` (format protection) plus retired hole IDs. |
| `diag-read` 无内容/`not_ready` | 卡未挂载或 `DIAG.TXT` 不存在；`--dump` 会写卡，仅在批准后 |
| `ui-goto.accepted=false` 或画面未变 | 页面不可用/被门控；必须以 `ui_goto_confirmed=true` 且相机画面确实变化为准 |
| `preimage_ok=false` | fail-closed；停止所有操作，不得继续绕过 |

**批准后才可用的写操作示例（首轮勿跑）：**

本仓库中经 CLI 可达的写操作只有 `fenestra_devtools.py` 的子命令（其余仅为
Python 方法，需自行写脚本调用）：

```powershell
python -B host\fenestra_devtools.py doctor --require-write
python -B host\fenestra_devtools.py diagnose            # 只读已有诊断文件、日志及可用的模块信息
python -B host\fenestra_devtools.py put --name TEST.BIN --file .\TEST.BIN
```

离线验证范围：B 包 CLI 的 13 个命令帮助均退出 0；18 个调用经内存 transport 验证了信封与 `result` 字段；76 B 解码器用合成快照自检。未连接真机、未执行真实 USB/PTP、未写卡。
