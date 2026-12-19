#!/usr/bin/env python3
"""Read-only SHUTTER.CFG + selected WAV checker for samples or an A: card root."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import List, Optional, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.z63_shutter_audio import (  # noqa: E402
    CFG_FLAG_SELECTED,
    ShutterAudioError,
    decode_shutter_cfg,
    encode_shutter_cfg,
    parse_wav_bytes,
    peak_pcm16,
    resample_info,
    shutter_name_hash,
    valid_shutter_leaf_name,
)


def verify_directory(directory: Path, cfg_path: Optional[Path] = None) -> List[str]:
    if not directory.is_dir():
        raise ShutterAudioError("io", f"not a directory: {directory}")

    if cfg_path is None:
        cfg_path = directory / "SHUTTER.CFG"
    try:
        raw_cfg = cfg_path.read_bytes()
    except OSError as exc:
        raise ShutterAudioError("io", f"cannot read {cfg_path}: {exc}") from exc
    cfg = decode_shutter_cfg(raw_cfg)
    if not cfg.flags & CFG_FLAG_SELECTED:
        raise ShutterAudioError("bad_format", f"{cfg_path} does not select a sample WAV")
    canonical = encode_shutter_cfg(cfg.name_hash, cfg.volume, cfg.flags)
    if raw_cfg != canonical:
        raise ShutterAudioError("bad_format", f"{cfg_path} is not in canonical encoded form")

    matches = []
    for candidate in sorted(directory.iterdir(), key=lambda item: item.name.lower()):
        if candidate.is_file() and valid_shutter_leaf_name(candidate.name):
            if shutter_name_hash(candidate.name) == cfg.name_hash:
                matches.append(candidate)
    if len(matches) != 1:
        raise ShutterAudioError(
            "bad_format",
            f"{cfg_path} hash matches {len(matches)} WAV files in {directory}",
        )

    wav_path = matches[0]
    try:
        raw_wav = wav_path.read_bytes()
    except OSError as exc:
        raise ShutterAudioError("io", f"cannot read {wav_path}: {exc}") from exc
    info = parse_wav_bytes(raw_wav)
    resampled = resample_info(info, 48000)
    if resampled.sample_rate_hz != 48000 or resampled.channels != 2:
        raise ShutterAudioError("bad_format", f"{wav_path} did not resample to 48 kHz stereo")
    if info.sample_rate_hz == 48000 and resampled.frame_count != info.frame_count:
        raise ShutterAudioError("bad_format", f"{wav_path} lost frames at the 48 kHz identity step")
    if info.sample_rate_hz == 48000:
        rate_note = "48 kHz identity resample with uint64_t step (C4 eff594b)"
    else:
        rate_note = "resamples to 48 kHz with uint64_t step (C4 eff594b)"

    return [
        f"{cfg_path}: VALID (WAV directory={directory})",
        f"  SHUTTER.CFG={len(raw_cfg)} bytes, selected={wav_path.name}, "
        f"volume={cfg.volume}, name_hash={cfg.name_hash:#010x}, crc32={cfg.crc32:#010x}",
        f"  WAV={len(raw_wav)} bytes, rate={info.sample_rate_hz} Hz, channels={info.channels}, "
        f"frames={info.frame_count}, duration={info.duration_ms_floor} ms, "
        f"peak={peak_pcm16(info.pcm)}, truncated={str(info.pcm_truncated).lower()}",
        f"  RESAMPLE=VALID, rate={resampled.sample_rate_hz} Hz, channels={resampled.channels}, "
        f"frames={resampled.frame_count}, peak={peak_pcm16(resampled.pcm)}",
        f"  note={rate_note}",
    ]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--card-root",
        type=Path,
        help=r"verify FENESTRA\SHUTTER.CFG with WAVs in FENESTRA\SHUTTER\ (for example A:\)",
    )
    parser.add_argument(
        "directories",
        nargs="*",
        type=Path,
        default=[
            REPO_ROOT / "samples" / "shutter" / "mechanical",
            REPO_ROOT / "samples" / "shutter" / "electronic",
            REPO_ROOT / "samples" / "shutter" / "crisp48",
        ],
    )
    args = parser.parse_args(argv)
    try:
        if args.card_root is not None:
            fenestra = args.card_root / "FENESTRA"
            checks = [(fenestra / "SHUTTER", fenestra / "SHUTTER.CFG")]
        else:
            checks = [(directory, None) for directory in args.directories]
        for directory, cfg_path in checks:
            for line in verify_directory(directory, cfg_path):
                print(line)
    except ShutterAudioError as exc:
        print(f"ERROR [{exc.code}]: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
