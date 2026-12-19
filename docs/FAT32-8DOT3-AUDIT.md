# Z6III C2.01 FAT32 短名审计

**优先保留原包和长名，使用 exFAT。** FAT32 上 Windows 可能把长文件名映射为 `DEBUG_~1.WLM` 等 8.3 别名，而 C2.01 模块加载会跳过含 `~` 的名称，导致调试桥或其它 WLM 失联。实际别名受复制顺序和同目录已有文件影响，因此本工具只给出名称风险预检结果，不推算具体别名编号。

## 只读审计脚本

- `tools/fat32_8dot3_audit.py`：递归检查待复制目录中的文件名与目录名，只读，不修改文件，不连接相机或卡片。
- `tools/fat32_8dot3_mapping.tsv`：15 个 WLM 的显式 8.3 兼容短名映射（`short_wlm` / `optional_archive_only`）。

检查项：

- `SFN_RISK`：名称不符合保守的 ASCII 8.3 规则，FAT32 下可能需要别名或长名。
- `TILDE`：名称已含 `~`，C2.01 会跳过对应 WLM。
- `C201_INVALID`：WLM 主名超出运行时边界（仅小写字母、数字、下划线和连字符，最多 27 B）。
- `WIN_RESERVED`：Windows 保留设备名（如 `CON`、`COM1`）。
- `WIN_COLLISION`：忽略大小写与结尾点/空格后重名。

## 使用

在仓库根目录用 Python 3.12+ 运行。参数是待复制内容的父目录；若要连顶层目录名一起检查，传它的上一级目录。支持一次传多个路径。

```powershell
python -B tools/fat32_8dot3_audit.py <FENESTRA_DIR>
python -B -m unittest tests.test_fat32_8dot3_audit -v
```

退出码：`0` 名称检查通过，`1` 存在风险项，`2` 输入为空、不可读或包含未扫描的符号链接/目录联接。输出中的 `HOST` 表示宿主清单，`WLM` 表示模块，`DIR` 表示目录。

## 修复边界

保留原包及其校验表。仅在必须支持 FAT32 时另建派生目录，按 `tools/fat32_8dot3_mapping.tsv` 的 `short_wlm` 明确命名；保留原 WLM 字节和 `feature_id`，避免同目录混放新旧名。同步修改派生宿主清单的 `package_id`、`file`、文件名及依赖引用，并重算清单。表中 `.jsn` 仅用于 8.3 归档，宿主目录扫描不会将其识别为模块清单。

脚本不验证文件内容、哈希或真实装载结果；真机仍需核对模块身份、加载顺序与调试桥连通性。
