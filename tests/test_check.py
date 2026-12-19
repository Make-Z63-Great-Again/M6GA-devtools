from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import struct
import unittest
import zlib

import check as gate


class CatalogTests(unittest.TestCase):
    def test_frozen_directory(self):
        gate.validate(gate.read_catalog())
        gate.check_compatibility()

    def test_duplicates_and_drift(self):
        for column in ('bit', 'id_code', 'symbol', 'feature_id', 'round4_bit', 'photo_fxgt2_bit'):
            rows = gate.read_catalog()
            rows[0][column] = rows[1][column]
            with self.subTest(column=column), self.assertRaises(ValueError):
                gate.validate(rows)
        rows = gate.read_catalog()
        rows[20], rows[24] = rows[24], rows[20]
        with self.assertRaises(ValueError):
            gate.validate(rows)
        with self.assertRaises(ValueError):
            gate.validate(rows[:24])

    def test_legacy_profiles(self):
        for old, new in enumerate([*range(15), 20, 21, 25]):
            data = gate.encode(1, 1 << old)
            self.assertEqual(gate.migrate(data, 'photo'), gate.encode(1, 1 << new))
            self.assertEqual(gate.migrate(data, 'round4'), data)

    def test_high_bits_and_downgrade(self):
        for master in (0, 1):
            for mask in (0, 0xffffffff, 0x55555555, 0xaaaaaaaa):
                old = gate.encode(master, mask)
                unified = gate.migrate(old, 'unified')
                self.assertEqual(unified, gate.encode(master, mask & 0x1fffffff))
                self.assertEqual(gate.migrate(unified, 'round4'), gate.encode(master, mask & 0x1ffffff))

    def test_v1_master_off(self):
        body = struct.pack('<8sI', b'FXGT1', 0)
        off = body + struct.pack('<I', zlib.crc32(body))
        self.assertEqual(gate.migrate(off, 'round4'), gate.encode(0, 0x1ffffff))

    def test_bad_inputs(self):
        bad = b'FXGT3' + gate.V2[5:-4]
        for data in (bad + struct.pack('<I', zlib.crc32(bad)), gate.V2[:-1],
                     gate.V2 + b'x', gate.V2[:-4] + bytes(4), bytes(24)):
            with self.assertRaises(ValueError):
                gate.migrate(data, 'round4')
        with self.assertRaises(ValueError):
            gate.migrate(gate.V2, 'unknown')


if __name__ == '__main__':
    unittest.main()
