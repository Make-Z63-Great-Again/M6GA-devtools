from __future__ import annotations

from array import array
import contextlib
import io
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_shutter_samples
from tools.z63_shutter_audio import (
    CFG_BYTES,
    CFG_FLAG_SELECTED,
    CFG_MAGIC,
    MAX_FILE_BYTES,
    MAX_PCM_BYTES,
    ShutterAudioError,
    convert_wav_bytes,
    crc32_ieee,
    decode_shutter_cfg,
    encode_shutter_cfg,
    encode_wav_pcm16,
    main,
    make_shutter_cfg,
    parse_wav_bytes,
    peak_pcm16,
    resample_info,
    shutter_name_hash,
    valid_shutter_leaf_name,
)


def _pcm16(samples) -> bytes:
    values = array("h", samples)
    if sys.byteorder != "little":
        values.byteswap()
    return values.tobytes()


def _wav_bytes(
    pcm: bytes,
    *,
    channels: int = 1,
    rate: int = 8000,
    tag: int = 1,
    bits: int = 16,
    block_align: int | None = None,
    byte_rate: int | None = None,
    fmt_size: int = 16,
    cb_size: int = 0,
    chunks_before_data=(),
    chunks_after_data=(),
    riff_size: int | None = None,
) -> bytes:
    align = channels * 2
    if block_align is None:
        block_align = align
    if byte_rate is None:
        byte_rate = rate * align
    fmt = struct.pack(
        "<HHIIHH",
        tag,
        channels,
        rate,
        byte_rate,
        block_align,
        bits,
    )
    if fmt_size == 18:
        fmt += struct.pack("<H", cb_size)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt

    def add_chunk(chunk_id: bytes, payload: bytes) -> bytes:
        chunk = chunk_id + struct.pack("<I", len(payload)) + payload
        if len(payload) & 1:
            chunk += b"\0"
        return chunk

    for chunk_id, payload in chunks_before_data:
        body += add_chunk(chunk_id, payload)
    body += add_chunk(b"data", pcm)
    for chunk_id, payload in chunks_after_data:
        body += add_chunk(chunk_id, payload)
    size = len(body) if riff_size is None else riff_size
    return b"RIFF" + struct.pack("<I", size) + body


class ShutterCfgTests(unittest.TestCase):
    def test_crc_known_vector_and_name_hash_case_folding(self):
        self.assertEqual(crc32_ieee(b"123456789"), 0xCBF43926)
        self.assertEqual(shutter_name_hash("SHUT1.WAV"), shutter_name_hash("shut1.wav"))
        self.assertEqual(shutter_name_hash("MeChAnIcal.WaV"), crc32_ieee(b"mechanical.wav"))

    def test_cfg_layout_roundtrip_and_unselected_canonical_zero_hash(self):
        name_hash = shutter_name_hash("SHUT2.WAV")
        raw = encode_shutter_cfg(name_hash, 2, CFG_FLAG_SELECTED)
        self.assertEqual(len(raw), CFG_BYTES)
        self.assertEqual(raw[:8], CFG_MAGIC)
        self.assertEqual(struct.unpack_from("<III", raw, 8), (name_hash, 2, 1))
        self.assertEqual(struct.unpack_from("<I", raw, 20)[0], crc32_ieee(raw[:20]))
        decoded = decode_shutter_cfg(raw)
        self.assertEqual((decoded.name_hash, decoded.volume, decoded.flags), (name_hash, 2, 1))

        unselected = make_shutter_cfg(None, 1, selected=False)
        self.assertEqual(struct.unpack_from("<I", unselected, 8)[0], 0)
        self.assertEqual(decode_shutter_cfg(unselected).flags, 0)

        noncanonical = bytearray(unselected)
        struct.pack_into("<I", noncanonical, 8, 0x12345678)
        struct.pack_into("<I", noncanonical, 20, crc32_ieee(noncanonical[:20]))
        self.assertEqual(decode_shutter_cfg(bytes(noncanonical)).name_hash, 0)

    def test_cfg_fail_closed_validation(self):
        good = make_shutter_cfg("SHUT1.WAV", 1)
        cases = [
            ("short", good[:-1]),
            ("long", good + b"\0"),
        ]
        for label, raw in cases:
            with self.subTest(label=label), self.assertRaises(ShutterAudioError):
                decode_shutter_cfg(raw)

        bad_magic = bytearray(good)
        bad_magic[0] ^= 1
        struct.pack_into("<I", bad_magic, 20, crc32_ieee(bad_magic[:20]))
        with self.assertRaises(ShutterAudioError):
            decode_shutter_cfg(bytes(bad_magic))

        bad_crc = bytearray(good)
        bad_crc[20] ^= 1
        with self.assertRaises(ShutterAudioError):
            decode_shutter_cfg(bytes(bad_crc))

        for volume, flags in ((3, 1), (1, 2), (1, 0x80000000)):
            prefix = CFG_MAGIC + struct.pack("<III", 1, volume, flags)
            raw = prefix + struct.pack("<I", crc32_ieee(prefix))
            with self.subTest(volume=volume, flags=flags), self.assertRaises(ShutterAudioError):
                decode_shutter_cfg(raw)

    def test_shutter_leaf_name_rules(self):
        for name in ("a.wav", "SHUT1.WAV", "custom-shutter_01.WaV", "A" * 59 + ".wav"):
            with self.subTest(valid=name):
                self.assertTrue(valid_shutter_leaf_name(name))
        for name in (
            ".wav",
            "../x.wav",
            "a/b.wav",
            "a b.wav",
            "A?.wav",
            "x.wav ",
            "工具.wav",
            "A" * 60 + ".wav",
            "sound.flac",
        ):
            with self.subTest(invalid=name):
                self.assertFalse(valid_shutter_leaf_name(name))
                with self.assertRaises(ShutterAudioError):
                    shutter_name_hash(name)


class ShutterWavTests(unittest.TestCase):
    def test_canonical_wav_and_extended_unknown_chunk(self):
        pcm = _pcm16([0, 1000, -1000, 32767, -32768, 1234])
        canonical = encode_wav_pcm16(pcm, 8000, 1)
        info = parse_wav_bytes(canonical)
        self.assertEqual(
            (info.sample_rate_hz, info.channels, info.frame_count, info.bytes_per_frame),
            (8000, 1, 6, 2),
        )
        self.assertEqual(info.duration_ms_floor, 0)
        self.assertFalse(info.pcm_truncated)

        extended = _wav_bytes(
            pcm,
            fmt_size=18,
            cb_size=0,
            chunks_before_data=((b"JUNK", b"x"),),
            chunks_after_data=((b"LIST", b"odd"),),
        )
        parsed = parse_wav_bytes(extended)
        self.assertEqual(parsed.pcm, pcm)

        bad_pad = bytearray(_wav_bytes(pcm, chunks_before_data=((b"JUNK", b"x"),)))
        junk_payload = bad_pad.index(b"JUNK") + 8
        bad_pad[junk_payload + 1] = 1
        with self.assertRaises(ShutterAudioError) as raised:
            parse_wav_bytes(bytes(bad_pad))
        self.assertEqual(raised.exception.code, "bad_format")

    def test_three_second_truncation_is_view_only(self):
        pcm = _pcm16([1000]) * 32000
        raw = _wav_bytes(pcm, channels=1, rate=8000)
        info = parse_wav_bytes(raw)
        self.assertTrue(info.pcm_truncated)
        self.assertEqual(info.frame_count, 24000)
        self.assertEqual(info.duration_ms_floor, 3000)
        self.assertEqual(len(info.pcm), 48000)
        self.assertEqual(info.data_chunk_bytes, 64000)

    def test_parser_limits_and_structural_failures(self):
        valid = encode_wav_pcm16(_pcm16([1, 2]), 8000, 1)
        bad_cases = [
            ("file_limit", b"\0" * (MAX_FILE_BYTES + 1), "limit"),
            ("short", b"RIFF", "truncated"),
            ("rf64", b"RF64" + valid[4:], "bad_format"),
            ("riff_zero", valid[:4] + b"\0\0\0\0" + valid[8:], "bad_format"),
            ("riff_short", valid[:4] + struct.pack("<I", 4) + valid[8:], "bad_format"),
            ("riff_long", _wav_bytes(_pcm16([1]), riff_size=10000), "truncated"),
            ("riff_extra", valid + b"\0", "bad_format"),
            ("pcm_limit", _wav_bytes(b"\0" * (MAX_PCM_BYTES + 2)), "limit"),
            ("empty", _wav_bytes(b""), "empty"),
            ("data_before_fmt", b"RIFF" + struct.pack("<I", 12) + b"WAVEdata\0\0\0\0", "bad_format"),
            ("missing_data", b"RIFF" + struct.pack("<I", 4) + b"WAVE", "bad_format"),
            ("tag3", _wav_bytes(_pcm16([1]), tag=3), "unsupported"),
            ("bits8", _wav_bytes(b"\0\0", bits=8), "unsupported"),
            ("channels3", _wav_bytes(b"\0" * 6, channels=3), "unsupported"),
            ("rate_low", _wav_bytes(_pcm16([1]), rate=7999), "limit"),
            ("rate_high", _wav_bytes(_pcm16([1]), rate=48001), "limit"),
            ("align", _wav_bytes(_pcm16([1]), block_align=4), "bad_format"),
            ("byte_rate", _wav_bytes(_pcm16([1]), byte_rate=1), "bad_format"),
            ("cb_size", _wav_bytes(_pcm16([1]), fmt_size=18, cb_size=1), "bad_format"),
            ("unaligned_data", _wav_bytes(b"\0\0\0", channels=2), "bad_format"),
            (
                "duplicate_fmt",
                _wav_bytes(_pcm16([1]), chunks_before_data=((b"fmt ", b"\0" * 16),)),
                "bad_format",
            ),
        ]
        for label, raw, code in bad_cases:
            with self.subTest(label=label), self.assertRaises(ShutterAudioError) as raised:
                parse_wav_bytes(raw)
            self.assertEqual(raised.exception.code, code, label)

    def test_odd_chunk_without_pad_is_truncated(self):
        raw = _wav_bytes(_pcm16([1]), chunks_after_data=((b"JUNK", b"x"),))
        no_pad = raw[:-1]
        no_pad = no_pad[:4] + struct.pack("<I", len(no_pad) - 8) + no_pad[8:]
        with self.assertRaises(ShutterAudioError) as raised:
            parse_wav_bytes(no_pad)
        self.assertEqual(raised.exception.code, "truncated")

    def test_48k_identity_resample_and_four_x_gain_cap(self):
        pcm = _pcm16([1000, 1000] * 12)
        info = parse_wav_bytes(encode_wav_pcm16(pcm, 48000, 2))
        output = resample_info(info, 48000)
        self.assertEqual(output.frame_count, 12)
        self.assertEqual(output.sample_rate_hz, 48000)
        self.assertEqual(output.channels, 2)
        self.assertEqual(peak_pcm16(output.pcm), 4000)
        self.assertEqual(output.pcm, _pcm16([4000] * 24))

    def test_8k_mono_reference_linear_resample_normalize_softclip(self):
        pcm = _pcm16([0, 5000, 10000, 5000, 0, -5000])
        info = parse_wav_bytes(encode_wav_pcm16(pcm, 8000, 1))
        output = resample_info(info, 48000)
        self.assertEqual(output.frame_count, 36)
        self.assertEqual(output.channels, 2)

        source = [0, 5000, 10000, 5000, 0, -5000]
        step = (8000 << 32) // 48000
        rendered = []
        for frame in range(36):
            position = frame * step
            index = min(position >> 32, 5)
            next_index = min(index + 1, 5)
            fraction = position & 0xFFFFFFFF
            value = source[index] + (((source[next_index] - source[index]) * fraction) >> 32)
            rendered.extend((value, value))
        peak = max(abs(value) for value in rendered)
        gain = min((28672 << 16) // peak, 4 << 16)
        normalized = [max(-32768, min(32767, (value * gain) >> 16)) for value in rendered]
        clipped = []
        span = 32767 - 24576
        for value in normalized:
            sign = -1 if value < 0 else 1
            magnitude = abs(value)
            if magnitude > 24576:
                over = magnitude - 24576
                magnitude = 24576 + (over * span) // (over + span)
            clipped.append(sign * magnitude)
        self.assertEqual(output.pcm, _pcm16(clipped))

    def test_convert_wav_bytes_outputs_canonical_resampled_file(self):
        source = encode_wav_pcm16(_pcm16([1000, 2000] * 8), 8000, 2)
        converted, info = convert_wav_bytes(source, 48000)
        reparsed = parse_wav_bytes(converted)
        self.assertEqual(reparsed.pcm, info.pcm)
        self.assertEqual((reparsed.sample_rate_hz, reparsed.channels), (48000, 2))
        self.assertLessEqual(len(converted), MAX_FILE_BYTES)


class BundledSampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        samples_root = ROOT / "samples" / "shutter"
        if not (samples_root / "crisp48" / "SHUT3.WAV").is_file():
            build_shutter_samples.write_samples(samples_root)

    def test_three_synthetic_sample_sets_and_dual_rate_end_to_end(self):
        expected = {
            "mechanical": ("SHUT1.WAV", 2, 44100),
            "electronic": ("SHUT2.WAV", 0, 44100),
            "crisp48": ("SHUT3.WAV", 2, 48000),
        }
        for folder, (filename, volume, rate) in expected.items():
            directory = ROOT / "samples" / "shutter" / folder
            wav_path = directory / filename
            cfg_path = directory / "SHUTTER.CFG"
            with self.subTest(folder=folder):
                raw_wav = wav_path.read_bytes()
                info = parse_wav_bytes(raw_wav)
                cfg = decode_shutter_cfg(cfg_path.read_bytes())
                self.assertEqual(info.sample_rate_hz, rate)
                self.assertEqual(info.channels, 2)
                self.assertFalse(info.pcm_truncated)
                self.assertLessEqual(info.duration_ms_floor, 3000)
                self.assertGreater(peak_pcm16(info.pcm), 24576)
                self.assertLessEqual(peak_pcm16(info.pcm), 27306)
                self.assertEqual(cfg.name_hash, shutter_name_hash(filename))
                self.assertEqual(cfg.volume, volume)
                self.assertEqual(cfg.flags, CFG_FLAG_SELECTED)
                self.assertEqual(cfg_path.read_bytes(), make_shutter_cfg(filename, volume))

                converted_wav, resampled = convert_wav_bytes(raw_wav, 48000)
                roundtrip = parse_wav_bytes(converted_wav)
                self.assertEqual(roundtrip.sample_rate_hz, 48000)
                self.assertEqual(roundtrip.channels, 2)
                self.assertEqual(roundtrip.frame_count, info.frame_count * 48000 // rate)
                self.assertEqual(roundtrip.pcm, resampled.pcm)
                self.assertGreater(peak_pcm16(roundtrip.pcm), 0)
                if rate == 48000:
                    self.assertEqual(roundtrip.frame_count, info.frame_count)

        pcm = synthesize_samples_are_deterministic()
        self.assertEqual(pcm[0], build_shutter_samples.synthesize_mechanical())
        self.assertEqual(pcm[1], build_shutter_samples.synthesize_electronic())
        self.assertEqual(pcm[2], build_shutter_samples.synthesize_crisp_48k())
        self.assertNotEqual(pcm[0], pcm[1])
        self.assertNotEqual(pcm[0], pcm[2])
        self.assertNotEqual(pcm[1], pcm[2])

    def test_verify_script_accepts_all_bundled_sets(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "verify_shutter_card.py")],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count(": VALID"), 3)
        self.assertEqual(result.stdout.count("RESAMPLE=VALID"), 3)
        self.assertIn("mechanical", result.stdout)
        self.assertIn("electronic", result.stdout)
        self.assertIn("crisp48", result.stdout)
        self.assertIn("rate=44100 Hz", result.stdout)
        self.assertIn("rate=48000 Hz", result.stdout)

    def test_verify_script_rejects_corrupted_cfg(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "mechanical"
            shutil.copytree(ROOT / "samples" / "shutter" / "mechanical", directory)
            cfg_path = directory / "SHUTTER.CFG"
            raw = bytearray(cfg_path.read_bytes())
            raw[12] ^= 1
            cfg_path.write_bytes(raw)
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "verify_shutter_card.py"),
                    str(directory),
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("CRC32 mismatch", result.stderr)

    def test_verify_script_accepts_card_layout_with_cfg_above_wav_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            card_root = Path(temp)
            fenestra = card_root / "FENESTRA"
            wav_directory = fenestra / "SHUTTER"
            wav_directory.mkdir(parents=True)
            for folder, filename in (
                ("crisp48", "SHUT3.WAV"),
                ("mechanical", "SHUT1.WAV"),
                ("electronic", "SHUT2.WAV"),
            ):
                source = ROOT / "samples" / "shutter" / folder / filename
                shutil.copy2(source, wav_directory / filename)
            cfg_path = fenestra / "SHUTTER.CFG"
            shutil.copy2(ROOT / "samples" / "shutter" / "crisp48" / "SHUTTER.CFG", cfg_path)

            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "verify_shutter_card.py"),
                    "--card-root",
                    str(card_root),
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(str(cfg_path), result.stdout)
            self.assertIn("selected=SHUT3.WAV", result.stdout)
            self.assertIn("RESAMPLE=VALID", result.stdout)

    def test_verify_script_rejects_cfg_inside_wav_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            card_root = Path(temp)
            fenestra = card_root / "FENESTRA"
            wav_directory = fenestra / "SHUTTER"
            wav_directory.mkdir(parents=True)
            shutil.copy2(
                ROOT / "samples" / "shutter" / "crisp48" / "SHUT3.WAV",
                wav_directory / "SHUT3.WAV",
            )
            shutil.copy2(
                ROOT / "samples" / "shutter" / "crisp48" / "SHUTTER.CFG",
                wav_directory / "SHUTTER.CFG",
            )

            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "verify_shutter_card.py"),
                    "--card-root",
                    str(card_root),
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn(str(fenestra / "SHUTTER.CFG"), result.stderr)

    def test_cli_convert_guard_and_cfg_make_check(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            source = directory / "in.wav"
            output = directory / "out.wav"
            cfg = directory / "SHUTTER.CFG"
            source.write_bytes(encode_wav_pcm16(_pcm16([1000, 1000] * 10), 8000, 2))

            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(main(["convert", str(source), str(output), "--rate", "44100"]), 0)
            converted = parse_wav_bytes(output.read_bytes())
            self.assertEqual((converted.sample_rate_hz, converted.channels), (44100, 2))

            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["convert", str(source), str(output)]), 1)

            output.unlink()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["convert", str(source), str(output), "--rate", "48000"]), 0)
            converted = parse_wav_bytes(output.read_bytes())
            self.assertEqual((converted.sample_rate_hz, converted.channels), (48000, 2))

            output.unlink()
            selected = directory / "SHUT1.WAV"
            source.rename(selected)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(
                    main(["cfg-make", str(cfg), "--name", "SHUT1.WAV", "--volume", "high"]),
                    0,
                )
                self.assertEqual(main(["cfg-check", str(cfg), "--directory", str(directory)]), 0)
            self.assertEqual(decode_shutter_cfg(cfg.read_bytes()).volume, 2)


def synthesize_samples_are_deterministic():
    return (
        build_shutter_samples.synthesize_mechanical(),
        build_shutter_samples.synthesize_electronic(),
        build_shutter_samples.synthesize_crisp_48k(),
    )


if __name__ == "__main__":
    unittest.main()
