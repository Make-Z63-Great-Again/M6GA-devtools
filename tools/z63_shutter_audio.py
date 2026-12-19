#!/usr/bin/env python3
"""Offline validator/converter for Z6III C2.01 custom shutter sounds.

Implements the WAV subset and 24-byte SHUTTER.CFG record from
J-X-C-Z/item51-audsv-persist @ 4d0eadbecccc using only the Python standard
library. It never accesses a camera, removable drive, emulator, or network.
"""

from __future__ import annotations

import argparse
from array import array
import binascii
from dataclasses import dataclass
from pathlib import Path
import struct
import sys
from typing import Optional, Sequence


MIN_RATE_HZ = 8000
MAX_RATE_HZ = 48000
MAX_PCM_BYTES = 524288
MAX_FILE_BYTES = 1048576
MAX_DURATION_MS = 3000
MAX_OUTPUT_FRAMES = 48000 * MAX_DURATION_MS // 1000
NORMALIZE_TARGET = 28672
SOFTCLIP_THRESHOLD = 24576
MAX_NORMALIZE_GAIN_Q16 = 4 << 16

CFG_MAGIC = b"FXWS1\0\0\0"
CFG_BYTES = 24
CFG_FLAG_SELECTED = 1
CFG_VOLUME_MAX = 2
_FAT_ILLEGAL = frozenset(b'\\/:*?"<>|')


class ShutterAudioError(ValueError):
    """Validation failure with the same coarse reason classes as C4."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class WavInfo:
    pcm: bytes
    sample_rate_hz: int
    channels: int
    frame_count: int
    duration_ms_floor: int
    bytes_per_frame: int
    file_size: int
    data_chunk_bytes: int
    pcm_truncated: bool


@dataclass(frozen=True)
class ShutterCfg:
    name_hash: int
    volume: int
    flags: int
    crc32: int


def _error(code: str, message: str) -> None:
    raise ShutterAudioError(code, message)


def _le16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def _le32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def parse_wav_bytes(data: bytes) -> WavInfo:
    """Validate the exact C4 RIFF/WAVE PCM subset and return a 3 s-capped view."""

    if not isinstance(data, (bytes, bytearray, memoryview)):
        _error("invalid_argument", "WAV input must be bytes-like")
    raw = bytes(data)
    file_bytes = len(raw)
    if file_bytes > MAX_FILE_BYTES:
        _error("limit", f"file exceeds {MAX_FILE_BYTES} bytes")
    if file_bytes < 12:
        _error("truncated", "file is shorter than a RIFF header")
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        _error("bad_format", "expected exact RIFF/WAVE, not RF64/RIFX")

    riff_size = _le32(raw, 4)
    if riff_size < 4:
        _error("bad_format", "RIFF payload size is smaller than WAVE")
    if riff_size > file_bytes - 8:
        _error("truncated", "RIFF payload is truncated")
    if riff_size != file_bytes - 8:
        _error("bad_format", "RIFF payload size must exactly match the file")

    offset = 12
    format_info = None
    result_pcm = None
    data_chunk_bytes = 0
    pcm_truncated = False

    while offset < file_bytes:
        if file_bytes - offset < 8:
            _error("truncated", "truncated chunk header")
        chunk_id = raw[offset : offset + 4]
        chunk_size = _le32(raw, offset + 4)
        offset += 8
        if chunk_size > file_bytes - offset:
            _error("truncated", f"chunk {chunk_id!r} payload is truncated")
        payload = raw[offset : offset + chunk_size]
        offset += chunk_size

        if chunk_size & 1:
            if offset >= file_bytes:
                _error("truncated", f"odd chunk {chunk_id!r} is missing its pad byte")
            if raw[offset] != 0:
                _error("bad_format", f"odd chunk {chunk_id!r} pad byte must be zero")
            offset += 1

        if chunk_id == b"fmt ":
            if format_info is not None:
                _error("bad_format", "duplicate fmt chunk")
            format_info = _parse_fmt(payload)
        elif chunk_id == b"data":
            if format_info is None:
                _error("bad_format", "data chunk must follow fmt")
            if result_pcm is not None:
                _error("bad_format", "duplicate data chunk")
            channels, rate, bytes_per_frame = format_info
            if chunk_size > MAX_PCM_BYTES:
                _error("limit", f"PCM data exceeds {MAX_PCM_BYTES} bytes")
            if chunk_size % bytes_per_frame != 0:
                _error("bad_format", "PCM data is not a whole number of frames")

            source_frames = chunk_size // bytes_per_frame
            max_frames = rate * MAX_DURATION_MS // 1000
            frames = min(source_frames, max_frames)
            if frames != source_frames:
                pcm_truncated = True
            result_pcm = payload[: frames * bytes_per_frame]
            data_chunk_bytes = chunk_size

    if format_info is None or result_pcm is None:
        _error("bad_format", "both fmt and data chunks are required")
    if not result_pcm:
        _error("empty", "PCM data is empty")

    channels, rate, bytes_per_frame = format_info
    frames = len(result_pcm) // bytes_per_frame
    return WavInfo(
        pcm=result_pcm,
        sample_rate_hz=rate,
        channels=channels,
        frame_count=frames,
        duration_ms_floor=frames * 1000 // rate,
        bytes_per_frame=bytes_per_frame,
        file_size=file_bytes,
        data_chunk_bytes=data_chunk_bytes,
        pcm_truncated=pcm_truncated,
    )


def _parse_fmt(payload: bytes) -> tuple[int, int, int]:
    size = len(payload)
    if size not in (16, 18):
        _error("bad_format", "fmt chunk must be exactly 16 or 18 bytes")
    audio_format = _le16(payload, 0)
    channels = _le16(payload, 2)
    rate = _le32(payload, 4)
    byte_rate = _le32(payload, 8)
    block_align = _le16(payload, 12)
    bits = _le16(payload, 14)
    if audio_format != 1 or bits != 16:
        _error("unsupported", "only PCM tag 1 and 16-bit samples are accepted")
    if size == 18 and _le16(payload, 16) != 0:
        _error("bad_format", "18-byte fmt cbSize must be zero")
    if channels not in (1, 2):
        _error("unsupported", "only mono and stereo are accepted")
    if rate < MIN_RATE_HZ or rate > MAX_RATE_HZ:
        _error("limit", f"sample rate must be in {MIN_RATE_HZ}..{MAX_RATE_HZ} Hz")

    align = channels * 2
    if block_align != align:
        _error("bad_format", "fmt blockAlign does not match channel count")
    if byte_rate != rate * align:
        _error("bad_format", "fmt byteRate does not match rate and blockAlign")
    return channels, rate, align


def _pcm_array(pcm: bytes) -> array:
    values = array("h")
    values.frombytes(pcm)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def _array_bytes(values: array) -> bytes:
    result = array("h", values)
    if sys.byteorder != "little":
        result.byteswap()
    return result.tobytes()


def normalize_pcm16(pcm: bytes) -> bytes:
    """Apply C4's Q16 peak normalization (target 0.875 FS, gain capped at 4x)."""

    if len(pcm) < 2 or len(pcm) % 2:
        _error("bad_format", "PCM16 byte length must be positive and even")
    values = _pcm_array(pcm)
    peak = max(abs(sample) for sample in values)
    if peak == 0:
        return bytes(pcm)
    gain = (NORMALIZE_TARGET << 16) // peak
    gain = min(gain, MAX_NORMALIZE_GAIN_Q16)
    for index, sample in enumerate(values):
        value = (sample * gain) >> 16
        values[index] = max(-32768, min(32767, value))
    return _array_bytes(values)


def softclip_pcm16(pcm: bytes) -> bytes:
    """Apply C4's smooth knee above 24576 to avoid hard clipping."""

    if len(pcm) < 2 or len(pcm) % 2:
        _error("bad_format", "PCM16 byte length must be positive and even")
    values = _pcm_array(pcm)
    threshold = SOFTCLIP_THRESHOLD
    span = 32767 - threshold
    for index, sample in enumerate(values):
        sign = -1 if sample < 0 else 1
        magnitude = abs(sample)
        if magnitude > threshold:
            over = magnitude - threshold
            magnitude = threshold + (over * span) // (over + span)
        values[index] = max(-32768, min(32767, sign * magnitude))
    return _array_bytes(values)


def resample_info(info: WavInfo, target_rate_hz: int = 48000) -> WavInfo:
    """Resample to stereo PCM16 with C4's Q32.32 linear interpolation.

    C4 @ eff594b0eef0 stores the step in uint64_t, so the 48 kHz step 2^32 is
    preserved and 48 kHz input is an identity-rate resample.
    """

    if target_rate_hz < MIN_RATE_HZ or target_rate_hz > MAX_RATE_HZ:
        _error("limit", f"target rate must be in {MIN_RATE_HZ}..{MAX_RATE_HZ} Hz")
    if info.frame_count <= 0:
        _error("empty", "input has no PCM frames")

    out_frames = info.frame_count * target_rate_hz // info.sample_rate_hz
    out_frames = max(1, out_frames)
    out_frames = min(out_frames, target_rate_hz * MAX_DURATION_MS // 1000)

    source = _pcm_array(info.pcm)
    output = array("h", [0]) * (out_frames * 2)
    step = (info.sample_rate_hz << 32) // target_rate_hz
    last = info.frame_count - 1
    channels = info.channels

    for frame in range(out_frames):
        position = frame * step
        index = position >> 32
        fraction = position & 0xFFFFFFFF
        if index > last:
            index = last
        next_index = index + 1 if index < last else last
        left_a = source[index * channels]
        left_b = source[next_index * channels]
        left = left_a + (((left_b - left_a) * fraction) >> 32)
        if channels == 1:
            right = left
        else:
            right_a = source[index * channels + 1]
            right_b = source[next_index * channels + 1]
            right = right_a + (((right_b - right_a) * fraction) >> 32)
        output[frame * 2] = max(-32768, min(32767, left))
        output[frame * 2 + 1] = max(-32768, min(32767, right))

    processed = normalize_pcm16(_array_bytes(output))
    processed = softclip_pcm16(processed)
    pcm_bytes = len(processed)
    return WavInfo(
        pcm=processed,
        sample_rate_hz=target_rate_hz,
        channels=2,
        frame_count=out_frames,
        duration_ms_floor=out_frames * 1000 // target_rate_hz,
        bytes_per_frame=4,
        file_size=44 + pcm_bytes,
        data_chunk_bytes=pcm_bytes,
        pcm_truncated=False,
    )


def encode_wav_pcm16(pcm: bytes, sample_rate_hz: int, channels: int) -> bytes:
    """Wrap interleaved little-endian PCM16 in a canonical 44-byte WAV."""

    if channels not in (1, 2):
        _error("unsupported", "only mono and stereo are supported")
    if sample_rate_hz < MIN_RATE_HZ or sample_rate_hz > MAX_RATE_HZ:
        _error("limit", f"sample rate must be in {MIN_RATE_HZ}..{MAX_RATE_HZ} Hz")
    align = channels * 2
    if not pcm or len(pcm) % align:
        _error("bad_format", "PCM data must contain whole frames")
    if len(pcm) > MAX_PCM_BYTES:
        _error("limit", f"PCM data exceeds {MAX_PCM_BYTES} bytes")
    if len(pcm) // align > sample_rate_hz * MAX_DURATION_MS // 1000:
        _error("limit", "PCM data exceeds 3 seconds")

    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate_hz,
        sample_rate_hz * align,
        align,
        16,
        b"data",
        len(pcm),
    )
    return header + pcm


def convert_wav_bytes(data: bytes, target_rate_hz: int = 48000) -> tuple[bytes, WavInfo]:
    source = parse_wav_bytes(data)
    output = resample_info(source, target_rate_hz)
    return encode_wav_pcm16(output.pcm, output.sample_rate_hz, output.channels), output


def crc32_ieee(data: bytes) -> int:
    return binascii.crc32(data) & 0xFFFFFFFF


def valid_shutter_leaf_name(name: str) -> bool:
    try:
        raw = name.encode("ascii")
    except (AttributeError, UnicodeEncodeError):
        return False
    if len(raw) < 5 or len(raw) >= 64:
        return False
    if raw[0] == ord(".") or raw[-1] == ord(" "):
        return False
    if any(byte < 0x21 or byte > 0x7E or byte in _FAT_ILLEGAL for byte in raw):
        return False
    return raw[-4:].lower() == b".wav"


def shutter_name_hash(name: str) -> int:
    if not valid_shutter_leaf_name(name):
        _error("invalid_argument", f"invalid shutter leaf filename: {name!r}")
    return crc32_ieee(name.encode("ascii").lower())


def encode_shutter_cfg(name_hash: int, volume: int, flags: int) -> bytes:
    if flags & ~CFG_FLAG_SELECTED:
        _error("bad_format", "SHUTTER.CFG reserved flag bits must be zero")
    if volume < 0 or volume > CFG_VOLUME_MAX:
        _error("bad_format", "SHUTTER.CFG volume must be 0, 1, or 2")
    if not 0 <= name_hash <= 0xFFFFFFFF:
        _error("invalid_argument", "name hash must fit uint32")
    stored_hash = name_hash if flags & CFG_FLAG_SELECTED else 0
    prefix = CFG_MAGIC + struct.pack("<III", stored_hash, volume, flags)
    return prefix + struct.pack("<I", crc32_ieee(prefix))


def make_shutter_cfg(name: Optional[str], volume: int, selected: bool = True) -> bytes:
    if selected:
        if name is None:
            _error("invalid_argument", "a selected config needs a WAV leaf filename")
        name_hash = shutter_name_hash(name)
        flags = CFG_FLAG_SELECTED
    else:
        name_hash = 0
        flags = 0
    return encode_shutter_cfg(name_hash, volume, flags)


def decode_shutter_cfg(data: bytes) -> ShutterCfg:
    raw = bytes(data)
    if len(raw) != CFG_BYTES:
        _error("bad_format", f"SHUTTER.CFG must be exactly {CFG_BYTES} bytes")
    if raw[:8] != CFG_MAGIC:
        _error("bad_format", "SHUTTER.CFG magic must be FXWS1 with three NULs")
    stored_crc = _le32(raw, 20)
    if stored_crc != crc32_ieee(raw[:20]):
        _error("bad_format", "SHUTTER.CFG CRC32 mismatch")
    name_hash, volume, flags = struct.unpack_from("<III", raw, 8)
    if volume > CFG_VOLUME_MAX:
        _error("bad_format", "SHUTTER.CFG volume must be 0, 1, or 2")
    if flags & ~CFG_FLAG_SELECTED:
        _error("bad_format", "SHUTTER.CFG reserved flag bits must be zero")
    if not flags & CFG_FLAG_SELECTED:
        name_hash = 0
    return ShutterCfg(name_hash=name_hash, volume=volume, flags=flags, crc32=stored_crc)


def peak_pcm16(pcm: bytes) -> int:
    if not pcm or len(pcm) % 2:
        _error("bad_format", "PCM16 byte length must be positive and even")
    return max(abs(sample) for sample in _pcm_array(pcm))


def _read_limited(path: Path) -> bytes:
    try:
        size = path.stat().st_size
    except OSError as exc:
        _error("io", f"cannot stat {path}: {exc}")
    if size > MAX_FILE_BYTES:
        _error("limit", f"file exceeds {MAX_FILE_BYTES} bytes: {path}")
    try:
        return path.read_bytes()
    except OSError as exc:
        _error("io", f"cannot read {path}: {exc}")


def _write_new(path: Path, data: bytes, force: bool) -> None:
    if path.exists() and not force:
        _error("io", f"refusing to overwrite {path}; pass --force to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _print_wav_info(path: Path, info: WavInfo) -> None:
    peak = peak_pcm16(info.pcm)
    print(f"{path}: VALID")
    print(f"  pcm={len(info.pcm)} bytes, "
          f"rate={info.sample_rate_hz} Hz, channels={info.channels}, "
          f"frames={info.frame_count}, duration={info.duration_ms_floor} ms, "
          f"peak={peak}")
    print(f"  file={info.file_size} bytes, data_chunk={info.data_chunk_bytes} bytes, "
          f"truncated_to_3s={str(info.pcm_truncated).lower()}")


def _parse_volume(value: str) -> int:
    names = {"low": 0, "mid": 1, "high": 2}
    if value in names:
        return names[value]
    try:
        number = int(value)
    except ValueError:
        _error("invalid_argument", "volume must be low, mid, high, 0, 1, or 2")
    if number not in (0, 1, 2):
        _error("invalid_argument", "volume must be low, mid, high, 0, 1, or 2")
    return number


def _cmd_inspect(args: argparse.Namespace) -> int:
    path = Path(args.wav)
    info = parse_wav_bytes(_read_limited(path))
    _print_wav_info(path, info)
    return 0


def _cmd_convert(args: argparse.Namespace) -> int:
    source_path = Path(args.input)
    output_path = Path(args.output)
    raw = _read_limited(source_path)
    source = parse_wav_bytes(raw)
    converted = resample_info(source, args.rate)
    encoded = encode_wav_pcm16(converted.pcm, converted.sample_rate_hz, converted.channels)
    _write_new(output_path, encoded, args.force)
    _print_wav_info(output_path, parse_wav_bytes(encoded))
    return 0


def _cmd_cfg_make(args: argparse.Namespace) -> int:
    volume = _parse_volume(args.volume)
    raw = make_shutter_cfg(args.name, volume, selected=not args.unselected)
    output_path = Path(args.output)
    _write_new(output_path, raw, args.force)
    cfg = decode_shutter_cfg(raw)
    print(f"{output_path}: wrote {len(raw)} bytes, flags={cfg.flags}, "
          f"volume={cfg.volume}, name_hash={cfg.name_hash:#010x}, crc32={cfg.crc32:#010x}")
    return 0


def _cmd_cfg_check(args: argparse.Namespace) -> int:
    cfg_path = Path(args.cfg)
    raw = _read_limited(cfg_path)
    cfg = decode_shutter_cfg(raw)
    print(f"{cfg_path}: VALID 24-byte SHUTTER.CFG, flags={cfg.flags}, "
          f"volume={cfg.volume}, name_hash={cfg.name_hash:#010x}, crc32={cfg.crc32:#010x}")
    if args.directory:
        directory = Path(args.directory)
        matches = []
        if directory.is_dir():
            for candidate in sorted(directory.iterdir(), key=lambda item: item.name.lower()):
                if candidate.is_file() and valid_shutter_leaf_name(candidate.name):
                    if shutter_name_hash(candidate.name) == cfg.name_hash:
                        matches.append(candidate)
        if not cfg.flags & CFG_FLAG_SELECTED:
            print("  selected=0 (valid; camera will use stock shutter sound)")
        elif len(matches) != 1:
            _error("bad_format", f"expected one matching WAV in {directory}, found {len(matches)}")
        else:
            wav_path = matches[0]
            info = parse_wav_bytes(_read_limited(wav_path))
            print(f"  selected={wav_path.name}")
            _print_wav_info(wav_path, info)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline Z6III C2.01 custom shutter WAV + SHUTTER.CFG utility"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect = subparsers.add_parser("inspect", help="validate a WAV using C4 limits")
    inspect.add_argument("wav")
    inspect.set_defaults(func=_cmd_inspect)

    convert = subparsers.add_parser("convert", help="normalize and resample to stereo PCM16")
    convert.add_argument("input")
    convert.add_argument("output")
    convert.add_argument(
        "--rate",
        type=int,
        choices=(44100, 48000),
        default=48000,
        help="output rate (default 48000 per C4 core)",
    )
    convert.add_argument("--force", action="store_true")
    convert.set_defaults(func=_cmd_convert)

    cfg_make = subparsers.add_parser("cfg-make", help="write a 24-byte SHUTTER.CFG")
    cfg_make.add_argument("output")
    cfg_make.add_argument("--name", help="selected WAV leaf filename")
    cfg_make.add_argument("--volume", default="mid", help="low/mid/high or 0/1/2")
    cfg_make.add_argument("--unselected", action="store_true")
    cfg_make.add_argument("--force", action="store_true")
    cfg_make.set_defaults(func=_cmd_cfg_make)

    cfg_check = subparsers.add_parser("cfg-check", help="validate SHUTTER.CFG and optional WAV")
    cfg_check.add_argument("cfg")
    cfg_check.add_argument("--directory", help="directory containing the selected WAV")
    cfg_check.set_defaults(func=_cmd_cfg_check)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ShutterAudioError as exc:
        print(f"ERROR [{exc.code}]: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
