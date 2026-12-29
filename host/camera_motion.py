"""Read one Nikon Z6III gyro_sidecar triplet offline, returning only bounded summaries.

Wire contract: gyro_clip_writer.c, gyro_sidecar_policy.c and the plugin's
gyro_calibrate.py / gyro_motion.py readers. No other checkout is needed.
"""

from contextlib import ExitStack
import io
import os
from pathlib import Path
import re
import stat
import statistics
import struct


_RAW = struct.Struct("<Q6hI")
_PACKET = struct.Struct("<3Q2I6h15h2h2B4I")
_RESULT = struct.Struct("<QI2BH6h16s132s")
_MAX_ROWS = 65535
_MAX_RESULTS = 16383
_LIMITS = {
    "graw": 144 + _MAX_ROWS * _RAW.size,
    "gvr": 176 + _MAX_ROWS * _PACKET.size + _MAX_RESULTS * _RESULT.size,
    "gcsv": 512 + _MAX_ROWS * 44,  # uint64, three int16 fields, CRLF
}
_PRIMARY, _HISTORY, _MATCH, _AUX, _GAP, _REPEAT, _PROFILE, _SNAPSHOT = (1 << i for i in range(8))
_INVALID_TICK = (1 << 64) - 1
_MAX_RATIO_CODE = 6


class _Invalid(Exception):
    """Only fixed, public reason codes may reach the caller."""


def _require(condition, code):
    if not condition:
        raise _Invalid(code)


def _reject_link(st):
    reparse = getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    _require(not stat.S_ISLNK(st.st_mode) and not reparse, "symlink_refused")


def _read_triplet(folder, stem):
    # The operator selects the root. Never enumerate its contents or probe a movie.
    _require(isinstance(folder, (str, os.PathLike)) and os.fspath(folder), "invalid_directory")
    root = Path(folder).absolute()
    _require(".." not in root.parts, "invalid_directory")
    for parent in reversed(root.parents):
        _reject_link(parent.lstat())
    original = root.lstat()
    _reject_link(original)
    _require(stat.S_ISDIR(original.st_mode), "invalid_directory")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    flags = os.O_RDONLY | nofollow | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    data = {}
    with ExitStack() as stack:
        directory = None
        if os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd:
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | nofollow)
            stack.callback(os.close, directory)
            _require(os.path.samestat(original, os.fstat(directory)), "files_changed")
        files = {}
        for ext, limit in _LIMITS.items():
            # FAT/exFAT copies can preserve either spelling. Do not mix duplicates.
            entries = []
            for suffix in (ext, ext.upper()):
                name = stem + "." + suffix
                path = name if directory is not None else root / name
                try:
                    before = os.stat(path, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                _reject_link(before)
                entries.append((path, before))
            if not entries:
                continue
            path, before = entries[0]
            _require(os.path.samestat(before, entries[-1][1]), "ambiguous_sidecar")
            _require(stat.S_ISREG(before.st_mode), "not_regular_file")
            _require(before.st_size <= limit, "file_too_large")
            fd = os.open(path, flags, dir_fd=directory)
            stack.callback(os.close, fd)
            current = os.fstat(fd)
            _require(stat.S_ISREG(current.st_mode) and os.path.samestat(before, current),
                     "files_changed")
            files[ext] = (path, fd, before)
        missing = sorted(_LIMITS.keys() - files.keys())
        if "graw" in missing or "gcsv" in missing:
            return {}, missing
        for ext, (path, fd, before) in files.items():
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data[ext] = stream.read(before.st_size + 1)
            _require(len(data[ext]) == before.st_size, "files_changed")
        for path, fd, before in files.values():
            after = os.stat(path, dir_fd=directory, follow_symlinks=False)
            _reject_link(after)
            _require(os.path.samestat(before, after) and before.st_mtime_ns == after.st_mtime_ns
                     and before.st_size == after.st_size, "files_changed")
    return data, missing


def _check_header(raw, motion):
    _require(len(raw) >= 144 and raw[:8] == b"M6GAGRY1", "graw_header")
    if motion is not None:
        _require(len(motion) >= 160 and motion[:8] in (b"M6GAVR01", b"M6GAVR02"), "gvr_header")
        _require(raw[8:144] == motion[8:144], "clip_metadata_mismatch")
    (start, duration, scale, version, clip, hz, samples, dropped, rate, num, den,
     source, gscale, _, _, _, _, scale_flags, reserved) = struct.unpack_from("<3Q16I", raw, 8)
    opened, first, last, stopped, rev, ident, freq, flags = struct.unpack_from("<4Q4I", raw, 96)
    _require(version == rev == 1 and clip == ident and hz == freq and hz
             and not reserved and flags & 2 and not flags & ~7 and (not num or den)
             and not scale_flags & ~7 and (not scale_flags & 4 or gscale), "clip_header")
    _require(1 <= samples <= _MAX_ROWS and len(raw) == 144 + samples * _RAW.size, "graw_length")
    _require(first == start and first <= last < _INVALID_TICK and last - first == duration
             and duration >= samples - 1 and (samples > 1 or duration == 0), "clip_timing")
    # An open can be observed after the first EVR sample. Stop may be absent.
    _require(not flags & 1 or opened != _INVALID_TICK, "clip_timing")
    _require(not flags & 4 or (last <= stopped < _INVALID_TICK and
                             (not flags & 1 or opened <= stopped)), "clip_timing")
    tscale = (10**15 + hz // 2) // hz
    _require(not scale or scale == tscale, "clip_time_scale")
    return dict(first=first, last=last, hz=hz, samples=samples, dropped=dropped,
                stopped=stopped if flags & 4 else None,
                num=num, den=den, rate=rate, scale=tscale, gscale=gscale or 1_000_000,
                scale_flags=scale_flags)


def _csv_header(stream, meta):
    def line():
        value = stream.readline(97)
        _require(len(value) <= 96 and value.endswith(b"\n"), "gcsv_header")
        return value[:-1].removesuffix(b"\r")

    for fixed in (b"GYROFLOW IMU LOG", b"version,1.3", b"id,Nikon_Z6III_Fenestra", b"orientation,XYZ"):
        _require(line() == fixed, "gcsv_header")
    # Match the firmware's decimal serialization with integers, including its
    # 15-digit time scale. No floating point conversion of counters or ticks.
    whole, frac = divmod(meta["gscale"], 10**9)
    gain = f"{whole}.{frac:09d}".rstrip("0").rstrip(".")
    whole, frac = divmod(meta["scale"], 10**15)
    _require(line() == f"gscale,{gain}".encode()
             and line() == f"tscale,{whole}.{frac:015d}".encode(), "gcsv_scale_mismatch")
    fps = f"{meta['num']}/{meta['den']}" if meta["num"] else "unknown"
    flags = meta["scale_flags"]
    calibration = "calibrated" if flags & 4 else "uncalibrated"
    for label in (f"# fps,{fps}", f"# sample_rate_hz,{meta['rate'] or 'unknown'}",
                  f"# scale_flags,{flags:#x},{calibration}"):
        _require(line() == label.encode(), "gcsv_metadata_mismatch")
    if meta["dropped"]:
        _require(line() == f"# dropped_samples,{meta['dropped']}".encode(), "gcsv_drop_mismatch")
    _require(line() == b"t,gx,gy,gz", "gcsv_columns")


def _sample(raw, index):
    return _RAW.unpack_from(raw, 144 + index * _RAW.size)


def _raw_and_csv(raw, csv, meta):
    stream = io.BytesIO(csv)
    _csv_header(stream, meta)
    channels = {name: dict(nonzero=0, changes=0, minimum=None, maximum=None,
                           int16_min_hits=0, int16_max_hits=0, changes_per_second=None)
                for name in ("c4", "c5", "c6")}
    previous = None
    intervals = []
    unchanged = []
    repeats = {"first_three": 0, "last_three": 0, "all_six": 0}
    for index in range(meta["samples"]):
        row = _sample(raw, index)
        _require(row[-1] == 0 and (row[0] == meta["first"] if previous is None
                                  else row[0] > previous[0]), "graw_sequence")
        line = stream.readline(45)
        _require(re.fullmatch(rb"[0-9]{1,20}(?:,-?[0-9]{1,5}){3}\r?\n", line), "gcsv_row")
        fields = tuple(map(int, line.split(b",")))
        _require(fields == (row[0] - meta["first"], *row[1:4]), "gcsv_sample_mismatch")
        for axis, counters in enumerate(channels.values(), 4):
            value = row[axis]
            counters["nonzero"] += int(value != 0)
            counters["changes"] += int(previous is not None and value != previous[axis])
            counters["minimum"] = value if previous is None else min(value, counters["minimum"])
            counters["maximum"] = value if previous is None else max(value, counters["maximum"])
            counters["int16_min_hits"] += int(value == -32768)
            counters["int16_max_hits"] += int(value == 32767)
        if previous is not None:
            intervals.append(row[0] - previous[0])
            repeats["first_three"] += int(row[1:4] == previous[1:4])
            repeats["last_three"] += int(row[4:7] == previous[4:7])
            unchanged.append(row[1:7] == previous[1:7])
            repeats["all_six"] += int(unchanged[-1])
        previous = row
    _require(previous[0] == meta["last"], "graw_sequence")
    _require(not stream.read(1), "gcsv_extra_rows")
    timing = {"intervals": len(intervals)}
    if intervals:
        ordered = sorted(intervals)
        median = statistics.median(ordered)
        span = sum(intervals)
        for counters in channels.values():
            counters["changes_per_second"] = round(counters["changes"] * meta["hz"] / span, 3)
        timing.update(effective_hz=round(len(intervals) * meta["hz"] / span, 3),
                      value_changes_per_second=round((len(intervals) - repeats["all_six"]) *
                                                     meta["hz"] / span, 3))
        for same, name in ((True, "unchanged"), (False, "changed")):
            selected = [t for t, equal in zip(intervals, unchanged) if equal == same]
            if selected:
                timing[name + "_median_ms"] = round(statistics.median(selected) * 1000 / meta["hz"], 4)
        for name, value in (("min", ordered[0]), ("median", median),
                            ("p95", ordered[(95 * len(ordered) - 1) // 100]), ("max", ordered[-1])):
            timing[name + "_ms"] = round(value * 1000 / meta["hz"], 4)
    return {"samples": meta["samples"], "dropped_samples": meta["dropped"],
            "sampling": timing, "adjacent_equal": repeats, "channels_4_to_6": channels,
            "file_calibration_flag": bool(meta["scale_flags"] & 4),
            "physical_calibration_verified": False, "actuator_telemetry_verified": False,
            "raw_csv_match": True}


def _packets(motion, raw, meta, start, version, rows, lost):
    counts = dict(rows=rows, overflow=lost, primary=0, history_rows=0, valid_history_points=0,
                  invalid_history_counts=0, matches=0, repeats=0, gaps=0, snapshots=0)
    stamp = 0
    endpoint = None
    previous_index = -1
    previous_primary = False
    group = 0
    for i in range(rows):
        packet = _PACKET.unpack_from(motion, start + i * _PACKET.size)
        tick, now, before, index, flags = packet[:5]
        channels, history, count, mode = packet[5:11], packet[11:26], packet[29], packet[30]
        primary = bool(flags & _PRIMARY)
        _require(not flags & ~(0x7ff if version == 2 else 0xff) and (flags >> 8) <= _MAX_RATIO_CODE
                 and flags & (_PRIMARY | _HISTORY) and flags & (_HISTORY | _REPEAT | _GAP)
                 and (primary or (not mode and not flags & ~(_HISTORY | _GAP)))
                 and not (flags & _HISTORY and flags & (_REPEAT | _SNAPSHOT))
                 and not (flags & _REPEAT and flags & _SNAPSHOT)
                 and (not flags & _MATCH or flags & _HISTORY)
                 and (not any(packet[31:]) or flags & _PROFILE), "gvr_flags")
        _require(mode not in (0, 2) if flags & _AUX else not any(packet[26:29]), "gvr_aux")
        _require(index < meta["samples"], "gvr_index")
        sample = _sample(raw, index)
        _require(tick == sample[0] and channels == sample[1:7], "gvr_sample_mismatch")
        if previous_index == index:
            group += 1
            _require(group <= 7 and not previous_primary and flags & _HISTORY, "gvr_group")
        else:
            group = 1
            _require(previous_index < index and (i == 0 or previous_primary), "gvr_sequence")
        previous_index, previous_primary = index, primary
        if flags & _HISTORY:
            _require(now > stamp and before < now, "gvr_history_time")
            valid = 1 <= count <= 5 and (not before or (now - before) // 8000 == count)
            _require(flags & _GAP or (valid and (not stamp or lost or before == stamp)),
                     "unmarked_history_gap")
            counts["valid_history_points"] += count if valid else 0
            counts["invalid_history_counts"] += int(not valid)
            stamp, endpoint = now, history[-3:]
        else:
            _require(not before and not count and (flags & _SNAPSHOT or not any(history)),
                     "gvr_history_fields")
            if flags & _REPEAT:
                _require(now and now >= stamp and (channels[3:] == endpoint if now == stamp else lost),
                         "gvr_repeat")
            else:
                _require(not now, "gvr_history_fields")
        if flags & (_MATCH | _SNAPSHOT):
            _require(history[-3:] == channels[3:], "gvr_endpoint")
        for bit, key in ((_PRIMARY, "primary"), (_HISTORY, "history_rows"), (_MATCH, "matches"),
                         (_REPEAT, "repeats"), (_GAP, "gaps"), (_SNAPSHOT, "snapshots")):
            counts[key] += int(bool(flags & bit))
    missing = meta["samples"] - counts["primary"]
    _require(not rows or previous_primary, "gvr_unfinished_group")
    _require(missing <= lost <= 7 * missing, "gvr_loss_mismatch")
    counts["missing_primary"] = missing
    return counts


def _results(motion, raw, meta, start, rows, lost):
    stats = dict(rows=rows, lost=lost, mix=0, eis_processed=0, eis_early=0, eis_unknown=0)
    last_tick = observed = 0
    for i in range(rows):
        row = _RESULT.unpack_from(motion, start + i * _RESULT.size)
        tick, num, kind, flags, reserved = row[:5]
        context, payload = row[-2:]
        _require(kind in (1, 2, 3) and not reserved and (flags & 1 or not any(row[5:11])),
                 "gvr_result_fields")
        # 'observed' counts accepted samples. Results are asynchronous; do
        # not splice them onto sample indices, or equate them with video PTS.
        _require(observed <= num <= meta["samples"] and last_tick <= tick < _INVALID_TICK
                 and (not num or _sample(raw, num - 1)[0] <= tick)
                 and (num == meta["samples"] or tick <= _sample(raw, num)[0])
                 and (meta["stopped"] is None or tick <= meta["stopped"]), "gvr_result_time")
        observed, last_tick = num, tick
        if kind == 1:
            _require(not flags & ~11 and not any(context[1:]) and context[0] <= _MAX_RATIO_CODE
                     and bool(flags & 8) == bool(context[0])
                     and not any(payload[41 if flags & 2 else 8:]), "gvr_mix_fields")
            stats["mix"] += 1
        else:
            _require(not flags & ~7, "gvr_eis_fields")
            if not flags & 4:
                _require(not flags & 2 and not any(context), "gvr_eis_fields")
                stats["eis_unknown"] += 1
            else:
                ran = bool(context[7] and struct.unpack_from("<I", context, 8)[0] > 1)
                _require(ran == bool(flags & 2), "gvr_eis_fields")
                stats["eis_processed" if ran else "eis_early"] += 1
    return stats


def _motion(motion, raw, meta):
    version, stride, rows, lost = struct.unpack_from("<4I", motion, 144)
    _require(version == int(motion[6:8]) and stride == _PACKET.size and rows <= _MAX_ROWS
             and meta["samples"] <= rows + lost <= 7 * meta["samples"], "gvr_dimensions")
    start = 160
    results = result_lost = 0
    if version == 2:
        _require(len(motion) >= 176, "gvr_result_header")
        rev, size, results, result_lost = struct.unpack_from("<4I", motion, start)
        _require(rev == 1 and size == _RESULT.size and results <= _MAX_RESULTS, "gvr_result_header")
        start += 16
    offset = start + rows * stride
    _require(len(motion) == offset + results * _RESULT.size, "gvr_length")
    packets = _packets(motion, raw, meta, start, version, rows, lost)
    returns = _results(motion, raw, meta, offset, results, result_lost) if version == 2 else None
    return {"version": version, "packets": packets, "results": returns}


def inspect_motion(folder, stem) -> dict:
    """Inspect exactly one DSC_1234 triplet. Missing GVR preserves verified pair statistics.

    ok means all three formats and cross-file checks passed. complete also
    requires no declared loss or history gaps. Neither establishes calibration.
    """
    output = {"source": "motion", "read_only": True, "ok": False, "complete": False}
    if not isinstance(stem, str) or not re.fullmatch(r"DSC_[0-9]{4}", stem):
        return dict(output, error="invalid_stem")
    try:
        files, missing = _read_triplet(folder, stem)
        if not files:
            return dict(output, error="missing_sidecars", missing=missing)
        raw = files["graw"]
        meta = _check_header(raw, files.get("gvr"))
        report = _raw_and_csv(raw, files["gcsv"], meta)
        if missing:
            return dict(output, error="missing_sidecars", missing=missing, report=report)
        motion = _motion(files["gvr"], raw, meta)
        report["motion"] = motion
        packets = motion["packets"]
        complete = not (meta["dropped"] or packets["overflow"] or packets["gaps"] or
                        packets["snapshots"] or packets["invalid_history_counts"] or
                        packets["matches"] + packets["repeats"] < meta["samples"] or
                        (motion["results"] or {}).get("lost"))
        return dict(output, ok=True, complete=complete, report=report)
    except _Invalid as exc:
        return dict(output, error=str(exc))
    except (OSError, TypeError, ValueError, OverflowError):
        return dict(output, error="input_unavailable")
