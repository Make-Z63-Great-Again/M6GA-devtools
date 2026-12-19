"""Read-only FXGT2 catalog and GATE.CFG checks. Standard library only."""
import argparse
import csv
import struct
import zlib
from pathlib import Path

# Frozen registration order from c05bdbc, independent of catalog.tsv.
R4 = '''battery_guard cfgmenu compose false_color gyro_gcsv h265_quality
ai_model_switch nraw_tier paired_hdr photo_presets prores_ctrl r3d_ne raw_quality
video_color_lut zh_font raw_precapture wav_shutter item51.nlog_nr item51.log_type
item51.view_assist desqueeze debug_bridge af_subject_overlay pixel_shift_merge
photo_tools'''.split()
KEYS = R4 + ['photo_enhance', 'item51.custom_lut', 'opengate', 'thermal_guard']
IDS = list(range(1, 21)) + [23, 24, 22, 25, 21, 26, 27, 28, 29]
PHOTO = R4[:15] + ['desqueeze', 'debug_bridge', 'photo_enhance']
LAYOUTS = {'round4': R4, 'photo': PHOTO, 'unified': KEYS}
CFG = Path(__file__).with_name('catalog.tsv')
V1 = bytes.fromhex('4658475431000000010000003bd0f5c4')
V2 = bytes.fromhex('465847543200000001000000ffffff01d5ab058d')


def read_catalog(path=CFG):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream, delimiter='\t'))


def validate(rows):
    if len(rows) != len(KEYS) or len(rows) > 32:
        raise ValueError('expected 29 registered slots within 32 bits')
    for field in ('bit', 'id_code', 'feature_id', 'symbol'):
        if len({row[field] for row in rows}) != len(rows):
            raise ValueError('duplicate ' + field)
    for bit, row in enumerate(rows):
        if (int(row['bit']), int(row['id_code']), row['feature_id']) != (bit, IDS[bit], KEYS[bit]):
            raise ValueError(f'catalog drift at bit {bit}')
        for field, layout in [('round4_bit', R4), ('photo_fxgt2_bit', PHOTO)]:
            expected = str(layout.index(KEYS[bit])) if KEYS[bit] in layout else '-'
            if row[field] != expected:
                raise ValueError(f'{field} drift at bit {bit}')


def encode(master, mask):
    body = struct.pack('<8sII', b'FXGT2', int(master), mask)
    return body + struct.pack('<I', zlib.crc32(body))


def migrate(data, source):
    # FXGT2 has no catalog identifier. The caller supplies the source layout.
    if source not in LAYOUTS or len(data) not in (16, 20):
        raise ValueError('unknown source or invalid size')
    if zlib.crc32(data[:-4]) != int.from_bytes(data[-4:], 'little'):
        raise ValueError('CRC mismatch')
    magic, master = struct.unpack_from('<8sI', data)
    if len(data) == 16 and magic == b'FXGT1\0\0\0':
        # Reproduce the c05bdbc V1 fallback, bounded to the original 25 bits.
        return encode(bool(master), (1 << len(R4)) - 1)
    if len(data) != 20 or magic != b'FXGT2\0\0\0':
        raise ValueError('bad magic or version/size mismatch')
    mask = struct.unpack_from('<I', data, 12)[0]
    mapped = sum(1 << KEYS.index(key) for bit, key in enumerate(LAYOUTS[source])
                 if mask & (1 << bit))
    return encode(bool(master), mapped)


def check_compatibility():
    if migrate(V1, 'round4') != V2 or migrate(V2, 'round4') != V2:
        raise ValueError('bundle fixture mismatch')
    for bit in range(25):
        for master in (0, 1):
            old = encode(master, 1 << bit)
            if migrate(old, 'round4') != old:
                raise ValueError(f'round4 bit {bit} changed')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, default=CFG)
    parser.add_argument('--source', choices=LAYOUTS)
    parser.add_argument('files', type=Path, nargs='*')
    args = parser.parse_args()
    if args.files and not args.source:
        parser.error('--source required for GATE.CFG input')
    try:
        validate(read_catalog(args.catalog))
        check_compatibility()
        for path in args.files:
            result = migrate(path.read_bytes(), args.source)
            _, master, mask, _ = struct.unpack('<8sIII', result)
            print(f'{path} master={master} mapped=0x{mask:08x}')
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        parser.error(str(exc))
    print('PASS: 25 frozen + 4 appended, 3 spare, FXGT1/2 fixtures and 50 one-hot cases')


if __name__ == '__main__':
    main()
