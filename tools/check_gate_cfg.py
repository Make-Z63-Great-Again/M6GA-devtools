"""Read-only C2.01 first-upgrade check. Exit 0 clear, 1 hold, 2 invalid."""
import argparse
import hashlib
import struct
import zlib
from pathlib import Path

R4 = '''battery_guard cfgmenu compose false_color gyro_gcsv h265_quality
ai_model_switch nraw_tier paired_hdr photo_presets prores_ctrl r3d_ne raw_quality
video_color_lut zh_font raw_precapture wav_shutter item51.nlog_nr item51.log_type
item51.view_assist desqueeze debug_bridge af_subject_overlay pixel_shift_merge
photo_tools'''.split()
# Exact Z6III C2.01 v0.4.0-alpha.3 registration order (src/platform/z63_c201/z63_ext_gate.c).
V04_BITS = {
    0: 'battery_guard',
    1: 'cfgmenu',
    2: 'compose',
    3: 'false_color',
    4: 'gyro_gcsv',
    6: 'ai_model_switch',
    7: 'nraw_tier',
    8: 'paired_hdr',
    9: 'photo_presets',
    11: 'r3d_ne',
    12: 'raw_quality',
    13: 'video_color_lut',
    14: 'zh_font',
    16: 'wav_shutter',
    18: 'item51.log_type',
    19: 'item51.view_assist',
    21: 'debug_bridge',
    22: 'af_subject_overlay',
    23: 'pixel_shift_merge',
    24: 'photo_tools',
    25: 'item51.custom_lut',
    28: 'thermal_stop',
    29: 'photo_enhance',
    30: 'card_write',
    31: 'safe_format',
    32: 'dehaze',
    33: 'noiseflt',
    34: 'burst_c40',
    35: 'raw_precapture',
    36: 'nraw_opengate',
    37: 'item51.nlog_nr',
}
V04_VOLATILE_DEV_BITS = frozenset((21, 30))
V04_DEFAULT_BITS = frozenset((14, 31))
PROFILES = {'round4': R4, 'r5-c4': R4, 'photo': R4[:15] + ['desqueeze', 'debug_bridge', 'photo_enhance'],
            'unified': R4 + ['photo_enhance', 'item51.custom_lut', 'opengate', 'thermal_guard'],
            'v0.4': V04_BITS}
TARGETS = ('unified', 'r5-c4')
C4_BIT = R4.index('wav_shutter')
FORMATS = {b'FXGT1\0\0\0': 16, b'FXGT2\0\0\0': 20, b'FXGT3\0\0\0': 24, b'FXGT4\0\0\0': 24}


def bits(value):
    return [i for i in range(value.bit_length()) if value & (1 << i)]


def inspect(data, source='unknown'):
    magic = data[:8]
    size = FORMATS.get(magic)
    version = magic[4:5].decode('ascii') if size else 'unknown'
    lines = [f'bytes={len(data)} magic={magic!r} version={version} source={source}',
             'sha256=' + hashlib.sha256(data).hexdigest()]
    if size != len(data) or not size:
        lines.append('BAD_MAGIC_OR_LENGTH raw_set_bits=' + str(bits(int.from_bytes(data, 'little'))))
        if size and len(data) > size:
            # c05bdbc reads at most 20 bytes, so a valid prefix may still take effect.
            lines.append('UNTRUSTED_PREFIX')
            lines.extend(inspect(data[:size], source)[1][2:])
        return 2, lines
    valid = zlib.crc32(data[:-4]) == int.from_bytes(data[-4:], 'little')
    lines.append('crc32=OK' if valid else 'BAD_CRC untrusted fields')
    if size == 24:
        # Z63GateRecV4 (shared by FXGT3/FXGT4): magic[8], master_on u32, mask_lo u32, mask_hi u32, crc32 u32.
        master, mask_lo, mask_hi = struct.unpack_from('<III', data, 8)
        mask = mask_lo | (mask_hi << 32)
    else:
        master = struct.unpack_from('<I', data, 8)[0]
        mask = struct.unpack_from('<I', data, 12)[0] if size == 20 else None
    lines.append(f'master={master}')
    if master not in (0, 1):
        lines.append('INVALID_MASTER')
        valid = False
    if source == 'r5-c4' and size in (16, 20):
        lines.append(f'NEWLY_VISIBLE bit={C4_BIT} C4 wav_shutter')
        if mask is None or mask & (1 << C4_BIT):
            lines.append('C4_AUTO_ENABLE_RISK')
    if mask is None:
        lines.append('NO_MASK FXGT1_ALL_ON_RISK round4_effective_bits=0..24')
    else:
        lines.append(f'mask={mask:#x} set_bits={bits(mask)}')
        is_v04_target = source == 'v0.4' and size == 24
        layout = PROFILES.get(source) if (size == 20 or is_v04_target) else None
        if not layout:
            lines.append(f'UNSUPPORTED_FXGT{version}' if size == 24 else 'UNKNOWN_CATALOG')
        elif is_v04_target:
            if version == '3':
                lines.append('LEGACY_FXGT3_DECODED_AS_V4')
        elif source not in TARGETS:
            lines.append('LEGACY_CATALOG')
        if isinstance(layout, list) and mask & ((1 << len(layout)) - 1) == (1 << len(layout)) - 1:
            lines.append('ALL_REGISTERED_BITS_SET')
        for bit in bits(mask):
            if isinstance(layout, dict):
                name = layout.get(bit, 'RESERVED')
            elif isinstance(layout, list):
                name = layout[bit] if bit < len(layout) else 'RESERVED'
            elif size == 20:
                name = '/'.join(sorted({p[bit] if bit < len(p) else 'RESERVED'
                                        for p in PROFILES.values() if isinstance(p, list)}))
            else:
                name = 'UNKNOWN'
            tags = []
            if is_v04_target and bit in V04_VOLATILE_DEV_BITS:
                tags.append('VOLATILE_DEV_STRIPPED')
            elif is_v04_target and bit in V04_DEFAULT_BITS:
                tags.append('DEFAULT_ON')
            suffix = (' ' + ' '.join(tags)) if tags else ''
            lines.append(f'RISK bit={bit} {name}{suffix}')
    if not valid:
        return 2, lines
    if master:
        lines.append('MASTER_ON')
    elif mask:
        lines.append('LATENT_BITS')
    if source == 'v0.4':
        return int(size != 24 or master != 0 or mask != 0), lines
    return int(size != 20 or source not in TARGETS or master != 0 or mask != 0), lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', '-GateSource', choices=PROFILES, default='unknown')
    parser.add_argument('files', nargs='+', type=Path)
    args = parser.parse_args(argv)
    status = 0
    for path in args.files:
        try:
            with path.open('rb') as stream:
                data = stream.read(33)
            if len(data) > 32:
                raise ValueError('record exceeds 32 bytes')
            code, lines = inspect(data, args.source)
        except (OSError, ValueError) as exc:
            code, lines = 2, [str(exc)]
        print(('CLEAR', 'HOLD', 'INVALID')[code], path)
        print(*lines, sep='\n')
        status = max(status, code)
    if status == 0:
        print('PASS')
    return status


if __name__ == '__main__':
    raise SystemExit(main())
