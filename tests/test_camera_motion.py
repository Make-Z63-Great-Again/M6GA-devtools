"""Offline wire-format fixtures only. No camera, sensor capture or other repo."""
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import camera_motion as cm


STEM = "DSC_1234"
START = (1 << 54) + 37  # Detect accidental conversion of absolute ticks to float.
HZ = 24_000_000
FIRST = (-1, 2, 0, 0, -32768, 32767)
SECOND = (1, -2, 3, 4, -5, 6)
VALUES = (FIRST, SECOND, SECOND)


def packet(index, flags, stamp, previous=0):
    history = (0,) * 12 + VALUES[index][3:] if flags & (2 | 128) else (0,) * 15
    return struct.pack("<3Q2I6h15h2h2B4I", START + 240000 * index, stamp, previous, index,
                       flags, *VALUES[index], *history, 0, 0, 0, int(bool(flags & 2)), 0, 0, 0, 0)


def result(tick, observed, kind=1, flags=0, context=b""):
    return struct.pack("<QI2BH6h16s132s", tick, observed, kind, flags, 0, *([0] * 6), context, b"")


def fixture(version=2, packets=None, lost=0, dropped=0, results=(), result_lost=0, calibrated=False):
    # Three deliberately artificial ABI rows, with one repeated history endpoint.
    scale = 6 if calibrated else 2
    header = struct.pack("<3Q16I", START, 480000, 41666667, 1, 11, HZ, 3, dropped, 100,
                         30000, 1001, 3, 1000000, 0, 0, 2, 3, scale, 0)
    header += struct.pack("<4Q4I", START+1, START, START+480000, START+500000, 1, 11, HZ, 7)
    raw = b"M6GAGRY1" + header + b"".join(struct.pack("<Q6hI", START+i*240000, *row, 0)
                                          for i, row in enumerate(VALUES))
    if packets is None:
        packets = [packet(0, 7, 8000), packet(1, 7, 16000, 8000), packet(2, 33, 16000)]
    motion = (b"M6GAVR02" if version == 2 else b"M6GAVR01") + header
    motion += struct.pack("<4I", version, 96, len(packets), lost)
    if version == 2:
        motion += struct.pack("<4I", 1, 176, len(results), result_lost)
    csv = ("GYROFLOW IMU LOG\nversion,1.3\nid,Nikon_Z6III_Fenestra\norientation,XYZ\n"
           "gscale,0.001\ntscale,0.000000041666667\n# fps,30000/1001\n# sample_rate_hz,100\n"
           f"# scale_flags,{scale:#x},{'calibrated' if calibrated else 'uncalibrated'}\n")
    if dropped:
        csv += f"# dropped_samples,{dropped}\n"
    csv += "t,gx,gy,gz\n0,-1,2,0\n240000,1,-2,3\n480000,1,-2,3\n"
    return {"graw": raw, "gvr": motion + b"".join(packets) + b"".join(results), "gcsv": csv.encode()}


def changed(blob, offset, fmt, *values):
    out = bytearray(blob)
    struct.pack_into("<" + fmt, out, offset, *values)
    return bytes(out)


class MotionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def store(self, data):
        for ext, blob in data.items():
            (self.root / (STEM + "." + ext)).write_bytes(blob)

    def inspect(self):
        data = cm.inspect_motion(self.root, STEM)
        public = json.dumps(data, allow_nan=False)
        for private in (str(self.root), STEM, str(START), "DO_NOT_ECHO", "Nikon_Z6III_Fenestra"):
            self.assertNotIn(private, public)
        self.assertTrue(data["read_only"])
        return data

    def test_both_versions_and_channel_counters(self):
        for version in (1, 2):
            self.store(fixture(version, calibrated=True))
            out = self.inspect()
            self.assertTrue(out["ok"] and out["complete"])
            r = out["report"]
            self.assertTrue(r["file_calibration_flag"])
            self.assertFalse(r["physical_calibration_verified"])
            self.assertFalse(r["actuator_telemetry_verified"])
            self.assertEqual(r["adjacent_equal"]["all_six"], 1)
            self.assertEqual(r["channels_4_to_6"]["c4"]["nonzero"], 2)
            self.assertEqual(r["channels_4_to_6"]["c5"]["int16_min_hits"], 1)
            self.assertEqual(r["channels_4_to_6"]["c6"]["int16_max_hits"], 1)
            for name, lo, hi in (("c4", 0, 4), ("c5", -32768, -5), ("c6", 6, 32767)):
                axis = r["channels_4_to_6"][name]
                self.assertEqual((axis["minimum"], axis["maximum"]), (lo, hi))
                self.assertEqual(axis["changes_per_second"], 50)
            self.assertEqual(r["sampling"]["effective_hz"], 100)
            self.assertEqual(r["motion"]["packets"]["valid_history_points"], 2)
            self.assertEqual(r["motion"]["packets"]["repeats"], 1)
            self.assertIs(r["motion"]["results"] is None, version == 1)

    def test_missing_motion_retains_only_pair_statistics(self):
        data = fixture()
        data.pop("gvr")
        self.store({key.upper(): blob for key, blob in data.items()})
        (self.root / "DSC_9999.GVR").write_bytes(fixture()["gvr"])
        (self.root / "DSC_1234.MOV").write_bytes(b"DO_NOT_ECHO")
        out = self.inspect()
        self.assertFalse(out["ok"] or out["complete"])
        self.assertEqual(out["missing"], ["gvr"])
        self.assertTrue(out["report"]["raw_csv_match"])
        self.assertNotIn("motion", out["report"])

    def test_no_borrowed_sample_or_path_in_errors(self):
        self.assertEqual(self.inspect()["missing"], ["gcsv", "graw", "gvr"])
        self.store({"graw": fixture()["graw"]})
        self.assertNotIn("report", self.inspect())
        for folder in (None, "", 5, self.root / "..", self.root / (STEM + ".graw")):
            self.assertEqual(cm.inspect_motion(folder, STEM)["error"], "invalid_directory")
        for stem in ("", None, 123, "DSC_1234.MOV", "DSC_1234\n", "DSC_１２３４",
                     "../DSC_1234", "prefix/DSC_1234", "DSC_1234\\x", "*", "DSC_123", "DSC_12345"):
            self.assertEqual(cm.inspect_motion(self.root, stem)["error"], "invalid_stem")
        with patch("camera_motion.os.stat", side_effect=OSError("DO_NOT_ECHO")):
            self.assertEqual(self.inspect()["error"], "input_unavailable")

    def test_wrong_csv_header_values_columns_rows_and_trailing_bytes(self):
        for old, new in ((b"LOG", b"DO_NOT_ECHO"), (b"0.001", b"0.002"),
                         (b"30000/1001", b"unknown"), (b"uncalibrated", b"calibrated"),
                         (b"t,gx,gy,gz", b"gx,gy,gz"), (b"240000,1", b"240001,1"),
                         (b"-2,3", b"-2,4"), (b"0,-1", b"x" * 500), (b"480000,1,-2,3\n", b"")):
            data = fixture()
            data["gcsv"] = data["gcsv"].replace(old, new)
            self.store(data)
            self.assertFalse(self.inspect()["ok"], old)
        data = fixture()
        data["gcsv"] += b"DO_NOT_ECHO\n"
        self.store(data)
        self.assertEqual(self.inspect()["error"], "gcsv_extra_rows")

    def test_raw_clock_padding_pairing_and_lengths(self):
        for ext, offset, fmt, value in (
                ("graw", 0, "B", 0), ("gvr", 0, "B", 0), ("gvr", 36, "I", 12),
                ("graw", 144+24, "Q", START), ("graw", 144+20, "I", 1),
                ("gvr", 144+4, "I", 95), ("gvr", 160+4, "I", 175),
                ("gvr", 160+8, "I", 16384), ("gvr", 176+24, "I", 3),
                ("gvr", 176, "Q", START+1), ("gvr", 176+32+10, "h", 17),
                ("gvr", 176+28, "I", 0), ("gvr", 176+44+24, "h", 11)):
            data = fixture()
            data[ext] = changed(data[ext], offset, fmt, value)
            self.store(data)
            self.assertFalse(self.inspect()["ok"], (ext, offset))
        for ext in ("graw", "gvr"):
            for tail in (-1, 1):
                data = fixture()
                data[ext] = data[ext][:-1] if tail < 0 else data[ext] + b"x"
                self.store(data)
                self.assertFalse(self.inspect()["ok"])

    def test_invalid_dimensions_and_stop_before_last(self):
        for offset, fmt, val in ((44, "I", 65536), (40, "I", 0), (120, "Q", START),
                                 (140, "I", 8), (24, "Q", 23)):
            data = fixture()
            for name in ("graw", "gvr"):
                data[name] = changed(data[name], offset, fmt, val)
            self.store(data)
            self.assertFalse(self.inspect()["ok"])

    def test_declared_loss_and_bad_groups(self):
        groups = [packet(0, 7, 8000), packet(2, 145, 0)]
        self.store(fixture(packets=groups, lost=1, dropped=2, result_lost=4))
        out = self.inspect()
        self.assertTrue(out["ok"])
        self.assertFalse(out["complete"])
        report = out["report"]
        self.assertEqual(report["dropped_samples"], 2)
        self.assertEqual(report["motion"]["packets"]["missing_primary"], 1)
        self.assertEqual(report["motion"]["packets"]["snapshots"], 1)
        self.assertEqual(report["motion"]["results"]["lost"], 4)
        for rows in (groups, [packet(1, 7, 8000), packet(0, 7, 16000), packet(2, 7, 24000)],
                     [packet(0, 7, 8000), packet(1, 7, 16000, 8000), packet(2, 2, 24000, 16000)]):
            self.store(fixture(packets=rows))
            self.assertFalse(self.inspect()["ok"])

    def test_asynchronous_results(self):
        ctx = struct.pack("<8BI2H", 0, 0, 0, 0, 0, 0, 0, 1, 2, 0, 0)
        self.store(fixture(results=[result(START-1, 0), result(START+1, 1, 2, 6, ctx),
                                    result(START+480001, 3, 3)]))
        r = self.inspect()["report"]["motion"]["results"]
        self.assertEqual((r["mix"], r["eis_processed"], r["eis_unknown"]), (1, 1, 1))
        for bad in (result(START+1, 0), result(START-1, 1), result(START, 4), result(START, 0, 4),
                    result(START, 0, 2, 4, ctx), result(START, 0, 1, 8)):
            self.store(fixture(results=[bad]))
            self.assertFalse(self.inspect()["ok"])

    def test_size_limit_and_nonregular_file(self):
        path = self.root / (STEM + ".graw")
        with path.open("wb") as stream:
            stream.truncate(cm._LIMITS["graw"] + 1)
        self.assertEqual(self.inspect()["error"], "file_too_large")
        path.unlink()
        path.mkdir()
        self.assertEqual(self.inspect()["error"], "not_regular_file")

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_refuses_links(self):
        self.store(fixture())
        path = self.root / (STEM + ".gvr")
        path.unlink()
        try:
            path.symlink_to(self.root / "DO_NOT_ECHO")
        except OSError:
            self.skipTest("symlink privilege unavailable")
        self.assertEqual(self.inspect()["error"], "symlink_refused")
        alias = self.root / "link"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assertEqual(cm.inspect_motion(alias, STEM)["error"], "symlink_refused")


if __name__ == "__main__":
    unittest.main()
