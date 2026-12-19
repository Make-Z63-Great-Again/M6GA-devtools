#!/usr/bin/env python3
"""Build the three deterministic synthetic Z6III shutter-sound sample sets."""

from __future__ import annotations

import argparse
from array import array
import math
from pathlib import Path
import random
import sys
from typing import List, Optional, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.z63_shutter_audio import (  # noqa: E402
    encode_shutter_cfg,
    encode_wav_pcm16,
    normalize_pcm16,
    peak_pcm16,
    shutter_name_hash,
    softclip_pcm16,
)


SAMPLE_RATE_44K = 44100
SAMPLE_RATE_48K = 48000
SAMPLE_RATE = SAMPLE_RATE_44K


def _add_decayed_sine(
    target: List[float],
    start_s: float,
    frequency_hz: float,
    amplitude: float,
    decay_s: float,
    duration_s: float,
    attack_s: float = 0.00025,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    start = int(round(start_s * sample_rate))
    count = int(round(duration_s * sample_rate))
    for offset in range(count):
        index = start + offset
        if index >= len(target):
            break
        elapsed = offset / sample_rate
        attack = min(1.0, elapsed / attack_s) if attack_s > 0 else 1.0
        envelope = attack * math.exp(-elapsed / decay_s)
        target[index] += amplitude * envelope * math.sin(2.0 * math.pi * frequency_hz * elapsed)


def _add_decayed_noise(
    target: List[float],
    start_s: float,
    amplitude: float,
    decay_s: float,
    duration_s: float,
    seed: int,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    rng = random.Random(seed)
    start = int(round(start_s * sample_rate))
    count = int(round(duration_s * sample_rate))
    previous = 0.0
    for offset in range(count):
        index = start + offset
        if index >= len(target):
            break
        elapsed = offset / sample_rate
        white = rng.uniform(-1.0, 1.0)
        high = white - 0.68 * previous
        previous = white
        attack = min(1.0, elapsed / 0.00012)
        envelope = attack * math.exp(-elapsed / decay_s)
        target[index] += amplitude * envelope * high


def _add_smooth_tone(
    target: List[float],
    start_s: float,
    frequency_hz: float,
    amplitude: float,
    duration_s: float,
    sample_rate: int = SAMPLE_RATE,
) -> None:
    start = int(round(start_s * sample_rate))
    count = int(round(duration_s * sample_rate))
    for offset in range(count):
        index = start + offset
        if index >= len(target):
            break
        elapsed = offset / sample_rate
        phase = offset / count
        envelope = math.sin(math.pi * phase) ** 2
        target[index] += amplitude * envelope * math.sin(
            2.0 * math.pi * frequency_hz * elapsed
        )


def _to_stereo_pcm16(mono: List[float], top_percent: float, side_scale: float) -> bytes:
    peak = max(abs(value) for value in mono)
    scale = (32767.0 * top_percent) / peak
    samples = array("h")
    previous = 0.0
    for value in mono:
        side = (value - previous) * side_scale
        previous = value
        left = int(round((value + side) * scale))
        right = int(round((value - side) * scale))
        samples.append(max(-32768, min(32767, left)))
        samples.append(max(-32768, min(32767, right)))
    if sys.byteorder != "little":
        samples.byteswap()
    processed = softclip_pcm16(normalize_pcm16(samples.tobytes()))
    return processed


def synthesize_mechanical() -> bytes:
    """Crisp SLR-style mirror/clack sequence at 44.1 kHz stereo."""

    frames = int(0.42 * SAMPLE_RATE)
    mono = [0.0] * frames

    _add_decayed_sine(mono, 0.025, 148.0, 0.78, 0.018, 0.105)
    _add_decayed_sine(mono, 0.025, 610.0, 0.34, 0.010, 0.050)
    _add_decayed_sine(mono, 0.025, 2350.0, 0.52, 0.0040, 0.024)
    _add_decayed_noise(mono, 0.025, 0.50, 0.0035, 0.020, 101)

    _add_decayed_sine(mono, 0.126, 205.0, 0.24, 0.009, 0.040)
    _add_decayed_sine(mono, 0.126, 3280.0, 0.76, 0.0019, 0.012)
    _add_decayed_sine(mono, 0.126, 5650.0, 0.34, 0.0013, 0.009)
    _add_decayed_noise(mono, 0.126, 0.58, 0.0018, 0.012, 102)

    _add_decayed_sine(mono, 0.181, 2750.0, 0.55, 0.0023, 0.014)
    _add_decayed_sine(mono, 0.181, 4550.0, 0.26, 0.0016, 0.010)
    _add_decayed_noise(mono, 0.181, 0.42, 0.0022, 0.013, 103)

    _add_decayed_sine(mono, 0.292, 132.0, 0.88, 0.022, 0.120)
    _add_decayed_sine(mono, 0.292, 820.0, 0.31, 0.009, 0.055)
    _add_decayed_noise(mono, 0.292, 0.34, 0.0045, 0.024, 104)

    return _to_stereo_pcm16(mono, top_percent=0.80, side_scale=0.075)


def synthesize_electronic() -> bytes:
    """Soft two-pulse electronic shutter with smooth zero-ended envelopes."""

    frames = int(0.31 * SAMPLE_RATE)
    mono = [0.0] * frames

    _add_smooth_tone(mono, 0.028, 1280.0, 0.58, 0.052)
    _add_smooth_tone(mono, 0.028, 2560.0, 0.12, 0.052)
    _add_smooth_tone(mono, 0.028, 420.0, 0.10, 0.060)

    _add_smooth_tone(mono, 0.149, 1060.0, 0.44, 0.064)
    _add_smooth_tone(mono, 0.149, 2120.0, 0.09, 0.064)
    _add_smooth_tone(mono, 0.149, 350.0, 0.07, 0.070)

    return _to_stereo_pcm16(mono, top_percent=0.56, side_scale=0.035)


def synthesize_crisp_48k() -> bytes:
    """Tight, bright triple snap synthesized natively at 48 kHz stereo."""

    rate = SAMPLE_RATE_48K
    frames = int(0.24 * rate)
    mono = [0.0] * frames

    _add_decayed_sine(
        mono, 0.018, 360.0, 0.46, 0.010, 0.060, sample_rate=rate
    )
    _add_decayed_sine(
        mono, 0.018, 4200.0, 0.78, 0.0018, 0.012, sample_rate=rate
    )
    _add_decayed_sine(
        mono, 0.018, 7600.0, 0.38, 0.0010, 0.007, sample_rate=rate
    )
    _add_decayed_noise(
        mono, 0.018, 0.62, 0.0014, 0.010, 201, sample_rate=rate
    )

    _add_decayed_sine(
        mono, 0.071, 160.0, 0.52, 0.012, 0.075, sample_rate=rate
    )
    _add_decayed_sine(
        mono, 0.071, 3100.0, 0.70, 0.0021, 0.014, sample_rate=rate
    )
    _add_decayed_sine(
        mono, 0.071, 6100.0, 0.42, 0.0012, 0.009, sample_rate=rate
    )
    _add_decayed_noise(
        mono, 0.071, 0.56, 0.0017, 0.012, 202, sample_rate=rate
    )

    _add_decayed_sine(
        mono, 0.109, 2300.0, 0.44, 0.0020, 0.014, sample_rate=rate
    )
    _add_decayed_sine(
        mono, 0.109, 5100.0, 0.34, 0.0012, 0.009, sample_rate=rate
    )
    _add_decayed_noise(
        mono, 0.109, 0.40, 0.0018, 0.011, 203, sample_rate=rate
    )

    _add_decayed_sine(
        mono, 0.178, 180.0, 0.18, 0.014, 0.055, sample_rate=rate
    )
    return _to_stereo_pcm16(mono, top_percent=0.82, side_scale=0.11)


def write_samples(root: Path) -> None:
    samples = (
        ("mechanical", "SHUT1.WAV", 2, SAMPLE_RATE_44K, synthesize_mechanical()),
        ("electronic", "SHUT2.WAV", 0, SAMPLE_RATE_44K, synthesize_electronic()),
        ("crisp48", "SHUT3.WAV", 2, SAMPLE_RATE_48K, synthesize_crisp_48k()),
    )
    for folder, filename, volume, sample_rate, pcm in samples:
        out_dir = root / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        wav = encode_wav_pcm16(pcm, sample_rate, 2)
        cfg = encode_shutter_cfg(shutter_name_hash(filename), volume, 1)
        (out_dir / filename).write_bytes(wav)
        (out_dir / "SHUTTER.CFG").write_bytes(cfg)
        print(
            f"{out_dir}: {filename}, {len(wav)} bytes, peak={peak_pcm16(pcm)}, "
            f"rate={sample_rate} Hz, cfgartifact={cfg.hex()}"
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=REPO_ROOT / "samples" / "shutter",
    )
    args = parser.parse_args(argv)
    write_samples(args.output_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
