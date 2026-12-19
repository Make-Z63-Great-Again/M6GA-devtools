# Z6III C2.01 自定义快门声离线工具

本工具按 `J-X-C-Z/item51-audsv-persist @ 4d0eadbecccc` 的 `wav_shutter_core`
规格实现，只依赖 Python 标准库，不访问相机、E 盘、QEMU、Flash 或 NVM。

## 支持范围

- 仅接受精确长度的 RIFF/WAVE，不接受 RF64/RIFX。
- 一个 `fmt ` 必须在唯一一个 `data` 之前。`fmt ` 为 16 字节，或 18 字节且
  `cbSize=0`；格式标签必须为 PCM 1，位深 16 bit，单声道或双声道。
- 采样率 8–48 kHz；`blockAlign` 与 `byteRate` 必须和声道数、采样率一致。
- 未知块跳过，奇数长度块必须带一个值为 0 的填充字节。
- 文件最大 1 MiB，PCM 块最大 512 KiB。超过 3 秒但未超 PCM 上限时，校验视图
  截断到 3 秒；空 PCM、截断块和重复/缺失的必需块均拒绝。
- 转换使用 Q32.32 线性插值，输出双声道 PCM16，再做 Q16 峰值归一化
  （目标 28672、最大增益 4 倍）和阈值 24576 的软限幅。

C4 提交 `eff594b0eef0` 已把重采样步长改为 `uint64_t`，48 kHz 输入使用
`2^32` 步长时不再回绕为 0。随附三套样例均为双声道：两套 44.1 kHz 样例由
C4 重采样到 48 kHz，一套 `crisp48` 样例原生合成于 48 kHz 并走恒等采样率
路径。

## SHUTTER.CFG（固定 24 字节，小端）

| 偏移 | 长度 | 含义 |
| ---: | ---: | --- |
| `0x00` | 8 | `"FXWS1\0\0\0"` |
| `0x08` | 4 | 选中叶子文件名全小写后的 IEEE CRC32；未选中时为 0 |
| `0x0c` | 4 | 音量：0 低、1 中、2 高 |
| `0x10` | 4 | 标志位：仅 bit0 表示已选中，其余必须为 0 |
| `0x14` | 4 | 对前 20 字节计算的 IEEE CRC32 |

选中的文件名必须是可打印 ASCII 叶子名，以 `.wav` 结尾，长度 5–63 字节，
不得含路径分隔符或 FAT 非法字符。

## 命令

```powershell
$py = 'python'

# 只校验，不写文件
& $py -B tools\z63_shutter_audio.py inspect input.wav

# 转成归一化双声道 PCM16；当前 C4 建议 44100
& $py -B tools\z63_shutter_audio.py convert input.wav out\SHUT1.WAV --rate 44100

# 生成选中配置并复核
& $py -B tools\z63_shutter_audio.py cfg-make out\SHUTTER.CFG --name SHUT1.WAV --volume high
& $py -B tools\z63_shutter_audio.py cfg-check out\SHUTTER.CFG --directory out

# 重新生成或核对三套随附样例
& $py -B tools\build_shutter_samples.py
& $py -B scripts\verify_shutter_card.py

# 只读核对实际放卡布局（A: 可换成挂载到电脑的卡根目录）
& $py -B scripts\verify_shutter_card.py --card-root 'A:\'
```

`convert` 与 `cfg-make` 默认拒绝覆盖已有文件，明确确认后才加 `--force`。

## 三套样例与放卡步骤

- `samples/shutter/mechanical/`：`SHUT1.WAV`，清脆机械单反式三段敲击，配置音量高（2）。
- `samples/shutter/electronic/`：`SHUT2.WAV`，柔和双脉冲电子声，配置音量低（0）。
- `samples/shutter/crisp48/`：`SHUT3.WAV`，原生 48 kHz 的短促高亮多段清脆声，配置音量高（2）。

1. 运行 `scripts\verify_shutter_card.py`，确认三套均输出 `VALID` 与 `RESAMPLE=VALID`，
   覆盖 44.1 kHz 重采样和 48 kHz 恒等采样率两条到 48 kHz 双声道的路径。
2. 每次选一套，把 WAV 复制到存储卡 `A:\FENESTRA\SHUTTER\`，再把同一套的
   `SHUTTER.CFG` 复制到上一级 `A:\FENESTRA\SHUTTER.CFG`；不要把
   `SHUTTER.CFG` 放进 `SHUTTER\` 子目录。原有同名文件会被替换。
3. 相机开机进入 `Camera sounds` 的卡内 WAV 菜单，选中 `SHUTTER.CFG` 指向的
   `SHUT1.WAV`、`SHUT2.WAV` 或 `SHUT3.WAV`，再试听或拍摄。配置缺失、CRC/魔数
   错误或文件被删除时，C4 会清空选择并回退原厂快门声。

这只能验证离线字节格式、转换和放卡前一致性，不代表真机扬声器或拍摄时序已经验收。
