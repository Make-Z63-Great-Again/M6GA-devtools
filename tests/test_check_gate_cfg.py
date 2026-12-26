import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import io
import struct
import unittest
import zlib
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

import check as legacy
import check_gate_cfg as gate


def signed(body):
    return body + struct.pack('<I', zlib.crc32(body))


class SafetyTests(unittest.TestCase):
    def expect(self, data, source, status, *markers):
        code, lines = gate.inspect(data, source)
        self.assertEqual(code, status)
        for marker in markers:
            self.assertIn(marker, '\n'.join(lines))

    def test_bundles(self):
        self.assertEqual({k: v for k, v in gate.PROFILES.items() if k != 'v0.4'},
                         {**legacy.LAYOUTS, 'r5-c4': legacy.R4})
        self.assertEqual(gate.PROFILES['v0.4'][21], 'debug_bridge')
        self.assertEqual(gate.PROFILES['v0.4'][30], 'card_write')
        self.assertEqual(gate.PROFILES['v0.4'][31], 'safe_format')
        self.assertEqual(gate.PROFILES['v0.4'][32], 'dehaze')
        self.assertEqual(gate.PROFILES['v0.4'][33], 'noiseflt')
        self.assertEqual(gate.PROFILES['v0.4'][34], 'burst_c40')
        self.expect(legacy.V1, 'unknown', 1, 'NO_MASK', 'FXGT1_ALL_ON_RISK')
        self.expect(legacy.V2, 'round4', 1, 'ALL_REGISTERED_BITS_SET', 'bit=24 photo_tools')

    def test_unified_and_legacy_policy(self):
        data = legacy.encode(0, 0)
        self.expect(data, 'unified', 0, 'crc32=OK', 'set_bits=[]')
        self.expect(data, 'unknown', 1, 'UNKNOWN_CATALOG')
        self.expect(data, 'round4', 1, 'LEGACY_CATALOG')
        self.expect(legacy.encode(1, 0), 'unified', 1, 'MASTER_ON')
        for i in range(32):
            self.expect(legacy.encode(0, 1 << i), 'unified', 1, 'LATENT_BITS',
                        f'bit={i} ' + (legacy.KEYS[i] if i < 29 else 'RESERVED'))

    def test_r5_c4_old_masks(self):
        for master, marker in [(0, 'LATENT_BITS'), (1, 'MASTER_ON')]:
            self.expect(legacy.encode(master, 1 << 16), 'r5-c4', 1, marker,
                        'C4_AUTO_ENABLE_RISK', 'RISK bit=16 wav_shutter')
        self.expect(legacy.V2, 'r5-c4', 1, 'ALL_REGISTERED_BITS_SET', 'C4_AUTO_ENABLE_RISK')
        self.expect(legacy.V1, 'r5-c4', 1, 'FXGT1_ALL_ON_RISK', 'C4_AUTO_ENABLE_RISK')
        self.expect(legacy.V2[:-4] + bytes(4), 'r5-c4', 2, 'BAD_CRC')

    def test_r5_c4_no_false_alerts(self):
        for bit in (15, 17, 25):
            code, lines = gate.inspect(legacy.encode(0, 1 << bit), 'r5-c4')
            self.assertEqual(code, 1)
            self.assertNotIn('C4_AUTO_ENABLE_RISK', lines)
        self.expect(legacy.encode(0, 1 << 25), 'r5-c4', 1, 'bit=25 RESERVED')
        self.expect(legacy.encode(1, 0), 'r5-c4', 1, 'MASTER_ON')
        self.expect(legacy.encode(0, 1 << 16), 'photo', 1, 'bit=16 debug_bridge')

    def test_r5_c4_cli(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'GATE.CFG'
            path.write_bytes(legacy.encode(0, 0))
            for option in ('-GateSource', '--source'):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(gate.main([option, 'r5-c4', str(path)]), 0)
                result = output.getvalue()
                self.assertIn('NEWLY_VISIBLE bit=16 C4 wav_shutter', result)
                self.assertNotIn('C4_AUTO_ENABLE_RISK', result)
                self.assertIn('PASS', result.splitlines())

    def test_same_mask_different_layouts(self):
        data = legacy.encode(1, 1 << 17)
        self.expect(data, 'round4', 1, 'bit=17 item51.nlog_nr')
        self.expect(data, 'photo', 1, 'bit=17 photo_enhance')
        self.expect(data, 'unknown', 1, 'item51.nlog_nr/photo_enhance')

    def test_unknown_and_padded_32_bytes(self):
        self.expect(bytes(31) + bytes([128]), 'unified', 2, 'version=unknown', 'raw_set_bits=[255]')
        self.expect(legacy.V2 + bytes(12), 'round4', 2, 'UNTRUSTED_PREFIX', 'bit=24 photo_tools')
        self.expect(legacy.encode(0, 0) + bytes(12), 'unified', 2, 'BAD_MAGIC_OR_LENGTH')

    def test_corruption(self):
        self.expect(legacy.V1[:-4] + bytes(4), 'unknown', 2, 'BAD_CRC')
        self.expect(legacy.encode(2, 0), 'unified', 2, 'INVALID_MASTER')
        for data in (b'', bytes(16), legacy.V2[:16], legacy.V1 + bytes(4)):
            self.expect(data, 'unified', 2, 'BAD_MAGIC_OR_LENGTH')

    def test_v3_64_bit_mask(self):
        # Z63GateRecV4 layout shared by FXGT3/FXGT4: magic[8], master_on u32, mask_lo u32, mask_hi u32, crc32 u32.
        data = signed(struct.pack('<8sIII', b'FXGT3', 1, 0, 1 << 31))
        self.expect(data, 'unified', 1, 'UNSUPPORTED_FXGT3', 'master=1', 'bit=63 UNKNOWN')
        # Old buggy <8sQI ordering puts mask_lo into master_on and must be rejected as INVALID_MASTER.
        legacy_wrong = signed(struct.pack('<8sQI', b'FXGT3', (1 << 63) | 2, 1))
        self.expect(legacy_wrong, 'v0.4', 2, 'INVALID_MASTER')

    def test_v4_fxgt4_and_volatile_dev_mode(self):
        clear = signed(struct.pack('<8sIII', b'FXGT4', 0, 0, 0))
        self.expect(clear, 'v0.4', 0, 'version=4', 'crc32=OK', 'master=0', 'set_bits=[]')
        self.expect(clear, 'unified', 1, 'UNSUPPORTED_FXGT4')

        defaults = signed(struct.pack('<8sIII', b'FXGT4', 1, (1 << 14) | (1 << 31), 0))
        self.expect(defaults, 'v0.4', 1, 'MASTER_ON',
                    'bit=14 zh_font DEFAULT_ON', 'bit=31 safe_format DEFAULT_ON')

        dev_and_hi = signed(struct.pack('<8sIII', b'FXGT4', 0, (1 << 21) | (1 << 30), 0x3f))
        self.expect(dev_and_hi, 'v0.4', 1, 'LATENT_BITS',
                    'bit=21 debug_bridge VOLATILE_DEV_STRIPPED',
                    'bit=30 card_write VOLATILE_DEV_STRIPPED',
                    'bit=32 dehaze', 'bit=33 noiseflt', 'bit=34 burst_c40',
                    'bit=35 raw_precapture', 'bit=36 nraw_opengate', 'bit=37 item51.nlog_nr')

        v3_as_v4 = signed(struct.pack('<8sIII', b'FXGT3', 0, 1 << 21, 0))
        self.expect(v3_as_v4, 'v0.4', 1, 'LEGACY_FXGT3_DECODED_AS_V4',
                    'bit=21 debug_bridge VOLATILE_DEV_STRIPPED')

        # FXGT2 passed to --source v0.4 holds (cannot clear).
        self.expect(legacy.encode(0, 0), 'v0.4', 1, 'LEGACY_CATALOG')

    def test_default_template(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'GATE.CFG'
            path.write_bytes(legacy.encode(0, 0))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(gate.main(['--source', 'unified', str(path)]), 0)
            self.assertIn('PASS', output.getvalue().splitlines())

    def test_cli_read_only(self):
        with TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
            p = Path(folder) / 'GATE.CFG'
            args = ['--source', 'unified', str(p)]
            self.assertEqual(gate.main(args), 2)
            self.assertFalse(p.exists())
            for data, status in [(legacy.encode(0, 0), 0), (legacy.V1, 1), (bytes(33), 2)]:
                p.write_bytes(data)
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(gate.main(args), status)
                self.assertEqual('PASS' in output.getvalue().splitlines(), status == 0)
                self.assertEqual(p.read_bytes(), data)
                self.assertEqual(list(p.parent.iterdir()), [p])


if __name__ == '__main__':
    unittest.main()
