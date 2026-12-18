#!/usr/bin/env python3
"""Summarize already-exported, trusted AArch64 debug snapshots offline (Python 3.10+).

This is the local normalized trace v1 schema, not a device or wire format.
Input JSON is one event object or an array. JSONL is one event object per
nonblank UTF-8 line. Example objects, with entirely synthetic values:

  {"kind":"gate","time_ms":0,"state":"closed"}
  {"kind":"fault","time_ms":2,"esr":"0x94000004","far":"0x1008","pc":"0x1010"}

time_ms is a nonnegative integer on one elapsed-time clock per file. Gate
observations are open, closed or unknown; they do not control a gate.
A fault requires the full unsigned ESR, not just its ISS/DFSC. Optional FAR
and PC are unsigned 64-bit integers, 0x-prefixed hex strings, or null. ESR
also accepts integer and hex forms. Addresses in the snapshot must already
be in the same address space as the caller's independently known window.

Allowed fields only; no message text, raw register dumps, packet payloads,
automatic window discovery, address untagging, or device access. Pointing to
a known mapping does not establish that a faulting access actually reached it.
Never share the original snapshot just because its report is sanitized.

Run: python3 debug_trace_analyzer.py trace.jsonl --base 0x1000 --mapped-size 0x100
Without BOTH window options, the CLI either omits offsets (neither) or
rejects the invocation (only one). Machine-readable report goes to stdout.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any

MAX_INPUT_BYTES = 1 << 20
MAX_JSONL_LINE_BYTES = 4096
MAX_RECORDS = 4096
MAX_TIME_MS = (1 << 53) - 1
MAX_UINT64 = (1 << 64) - 1
MAX_MAPPED_SIZE = 1 << 32
HEX_UINT64 = re.compile(r"0[xX][0-9a-fA-F]{1,16}")
DEC_UINT64 = re.compile(r"[0-9]{1,20}")
GATE_STATES = frozenset(("open", "closed", "unknown"))
DATA_ABORT_EC = frozenset((0x24, 0x25))
EC_SHIFT = 26
EC_MASK = 0x3F
DFSC_MASK = 0x3F
FNV_BIT = 1 << 10


class TraceError(ValueError):
    """An input or configuration error with a sanitized diagnostic."""


def _uint64(value: Any, field: str, *, cli_decimal: bool = False) -> int:
    if type(value) is int:
        number = value
    elif type(value) is str and HEX_UINT64.fullmatch(value):
        number = int(value, 16)
    elif cli_decimal and type(value) is str and DEC_UINT64.fullmatch(value):
        number = int(value, 10)
    else:
        raise TraceError(f"{field} must be an unsigned 64-bit integer or 0x hex")
    if not 0 <= number <= MAX_UINT64:
        raise TraceError(f"{field} exceeds unsigned 64-bit range")
    return number


@dataclass(frozen=True, repr=False)
class AddressWindow:
    """Caller-asserted half-open mapping. Values are never emitted."""
    base: int
    size: int

    def __post_init__(self) -> None:
        base = _uint64(self.base, "base")
        size = _uint64(self.size, "mapped-size")
        if type(self.base) is not int or type(self.size) is not int:
            raise TraceError("address window requires integer base and size")
        if base == 0:
            raise TraceError("base must be nonzero")
        if not 0 < size <= MAX_MAPPED_SIZE:
            raise TraceError("mapped-size must be positive and at most 4 GiB")
        if base + size > MAX_UINT64 + 1:
            raise TraceError("address window exceeds unsigned 64-bit range")


# Architecture sources:
# Arm Cortex-R82 TRM, FAR_EL1 (EC and validity of FAR):
# https://developer.arm.com/documentation/102670/0300/AArch64-registers/AArch64-register-descriptions/AArch64-Generic-System-control-register-description/FAR-EL1--Fault-Address-Register--EL1-
# Linux AArch64 fault-info table (common DFSC categories):
# https://github.com/torvalds/linux/blob/master/arch/arm64/mm/fault.c
# These are coarse categories, not a CPU feature probe or root-cause diagnosis.
def _dfsc_category(dfsc: int) -> str:
    if dfsc <= 0x03 or dfsc == 0x29:
        return "address_size"
    if 0x04 <= dfsc <= 0x07 or dfsc == 0x2B:
        return "translation"
    if 0x08 <= dfsc <= 0x0B:
        return "access_flag"
    if 0x0C <= dfsc <= 0x0F:
        return "permission"
    if dfsc == 0x10:
        return "synchronous_external"
    if dfsc == 0x11:
        return "tag_check"
    if 0x13 <= dfsc <= 0x17:
        return "synchronous_external_table_walk"
    if dfsc == 0x18 or 0x1B <= dfsc <= 0x1F:
        return "parity_or_ecc"
    if dfsc == 0x21:
        return "alignment"
    if 0x23 <= dfsc <= 0x28:
        return "granule_protection"
    if dfsc == 0x30:
        return "tlb_conflict"
    if dfsc == 0x31:
        return "unsupported_atomic_update"
    return "unknown_dfsc"


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name, value in pairs:
        if name in fields:
            raise TraceError("duplicate field")
        fields[name] = value
    return fields


def _parse_int(token: str) -> int:
    if len(token.removeprefix("-")) > 20:
        raise TraceError("JSON integer too long")
    return int(token)


def _reject_number(_token: str) -> Any:
    raise TraceError("only integer JSON numbers are allowed")


def _decode_json(data: bytes) -> Any:
    try:
        return json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_int=_parse_int,
            parse_float=_reject_number,
            parse_constant=_reject_number,
        )
    except UnicodeDecodeError:
        raise TraceError("input is not valid UTF-8") from None
    except json.JSONDecodeError:
        raise TraceError("invalid JSON") from None
    except RecursionError:
        raise TraceError("JSON nesting too deep") from None


def _normalize_record(obj: Any) -> dict[str, Any]:
    if type(obj) is not dict:
        raise TraceError("event must be an object")
    kind = obj.get("kind")
    if kind == "gate":
        if obj.keys() != {"kind", "time_ms", "state"}:
            raise TraceError("gate fields must be kind, time_ms, and state")
        state = obj["state"]
        if type(state) is not str or state not in GATE_STATES:
            raise TraceError("gate state must be open, closed, or unknown")
        normalized: dict[str, Any] = {"kind": "gate", "state": state}
    elif kind == "fault":
        required = {"kind", "time_ms", "esr"}
        if not required <= obj.keys() <= (required | {"far", "pc"}):
            raise TraceError("fault requires kind, time_ms, esr; optional far and pc")
        normalized = {"kind": "fault", "esr": _uint64(obj["esr"], "esr")}
        for field in ("far", "pc"):
            value = obj.get(field)
            normalized[field] = None if value is None else _uint64(value, field)
    else:
        raise TraceError("event kind must be gate or fault")
    timestamp = obj["time_ms"]
    if type(timestamp) is not int or not 0 <= timestamp <= MAX_TIME_MS:
        raise TraceError("time_ms must be an integer from 0 to 2^53-1")
    normalized["time_ms"] = timestamp
    return normalized


def _parse_records(data: bytes, input_format: str) -> list[dict[str, Any]]:
    if len(data) > MAX_INPUT_BYTES:
        raise TraceError("input exceeds 1 MiB")
    records: list[dict[str, Any]] = []
    if input_format == "json":
        decoded = _decode_json(data)
        rows = decoded if type(decoded) is list else [decoded]
        if len(rows) > MAX_RECORDS:
            raise TraceError("too many events")
        for number, obj in enumerate(rows, 1):
            try:
                records.append(_normalize_record(obj))
            except TraceError as exc:
                raise TraceError(f"event {number}: {exc}") from None
    elif input_format == "jsonl":
        for number, line in enumerate(data.split(b"\n"), 1):
            try:
                if len(line) > MAX_JSONL_LINE_BYTES:
                    raise TraceError("line exceeds 4096 bytes")
                if line.strip(b" \t\r") == b"":
                    continue
                if len(records) == MAX_RECORDS:
                    raise TraceError("too many events")
                records.append(_normalize_record(_decode_json(line)))
            except TraceError as exc:
                raise TraceError(f"line {number}: {exc}") from None
    else:
        raise TraceError("input format must be json or jsonl")
    if not records:
        raise TraceError("no trace events")
    return records


def _location(address: int | None, window: AddressWindow | None) -> dict[str, Any]:
    if address is None:
        return {"status": "missing"}
    if window is None:
        return {"status": "no_window"}
    if window.base <= address < window.base + window.size:
        return {"status": "relative", "offset_bytes": address - window.base}
    return {"status": "outside_window"}


def _fault(event: dict[str, Any], window: AddressWindow | None) -> dict[str, Any]:
    esr = event["esr"]
    ec = (esr >> EC_SHIFT) & EC_MASK
    pc = _location(event["pc"], window)
    if ec not in DATA_ABORT_EC:
        return {
            "category": "not_data_abort",
            "far": {"status": "not_data_abort"},
            "pc": pc,
        }

    dfsc = esr & DFSC_MASK
    category = _dfsc_category(dfsc)
    fnv = bool(esr & FNV_BIT)
    # FnV is architecturally meaningful for certain aborts. Suppress FAR
    # whenever set as a conservative rule, even if reserved for this DFSC.
    if fnv:
        far = {"status": "fnv"}
    elif category == "unknown_dfsc":
        far = {"status": "fault_code_unclassified"}
    else:
        far = _location(event["far"], window)
    return {
        "category": category,
        "data_abort_class": "lower_el" if ec == 0x24 else "current_el",
        "dfsc": dfsc,
        "fnv_bit_set": fnv,
        "far": far,
        "pc": pc,
    }


def analyze(
    data: bytes, input_format: str, window: AddressWindow | None = None
) -> dict[str, Any]:
    """Return the sanitized report or raise TraceError; never a partial report."""
    records = _parse_records(data, input_format)
    ordered = sorted(enumerate(records, 1), key=lambda pair: pair[1]["time_ms"])
    first_ms = ordered[0][1]["time_ms"]
    gate_state = "unknown"
    gate_seen = False
    transitions = 0
    states: Counter[str] = Counter()
    faults: Counter[str] = Counter()
    timeline: list[dict[str, Any]] = []
    for source_record, event in ordered:
        elapsed_ms = event["time_ms"] - first_ms
        base = {"kind": event["kind"], "elapsed_ms": elapsed_ms, "record": source_record}
        if event["kind"] == "gate":
            previous_state = gate_state if gate_seen else None
            gate_state = event["state"]
            changed = gate_seen and gate_state != previous_state
            transitions += changed
            gate_seen = True
            states[gate_state] += 1
            timeline.append(
                {**base, "previous_state": previous_state, "state": gate_state,
                 "transition": changed}
            )
        else:
            classified = _fault(event, window)
            faults[classified["category"]] += 1
            timeline.append({**base, "gate_state": gate_state, **classified})
    return {
        "report_schema": "normalized_debug_trace_v1",
        "validation_scope": "offline_only_not_device_or_wire_verified",
        "address_window_used": window is not None,
        "events": len(records),
        "duration_ms": timeline[-1]["elapsed_ms"],
        "gate": {
            "observations": dict(sorted(states.items())),
            "transitions": transitions,
            "last_state": gate_state if gate_seen else None,
        },
        "fault_categories": dict(sorted(faults.items())),
        "timeline": timeline,
    }


def _read_snapshot(path: Path) -> bytes:
    # Read only a regular local file; no stdin, special files, or final symlinks.
    # Check both before opening and on the acquired descriptor.
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise TraceError("input must be a regular file, not a symlink")
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise TraceError("input must be a regular file")
            if info.st_size > MAX_INPUT_BYTES:
                raise TraceError("input exceeds 1 MiB")
            return stream.read(MAX_INPUT_BYTES + 1)
    except (OSError, ValueError) as exc:
        if isinstance(exc, TraceError):
            raise
        raise TraceError("could not read input file") from None


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default error may echo user-provided paths or arguments.
        del message
        raise TraceError("invalid command line; see --help")


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(
        prog="debug_trace_analyzer.py",
        description="Summarize a trusted, pre-exported normalized JSON/JSONL trace offline.",
        allow_abbrev=False,
    )
    parser.add_argument("snapshot", type=Path, help="local .json or .jsonl snapshot")
    parser.add_argument("--format", choices=("json", "jsonl"), help="override file extension")
    parser.add_argument("--base", help="nonzero known mapping base, decimal or hex")
    parser.add_argument("--mapped-size", help="positive mapping length in bytes, decimal or hex")
    try:
        args = parser.parse_args(argv)
        if (args.base is None) != (args.mapped_size is None):
            raise TraceError("--base and --mapped-size must be supplied together")
        window = None if args.base is None else AddressWindow(
            _uint64(args.base, "base", cli_decimal=True),
            _uint64(args.mapped_size, "mapped-size", cli_decimal=True),
        )
        input_format = args.format or args.snapshot.suffix.lower().removeprefix(".")
        if input_format not in ("json", "jsonl"):
            raise TraceError("use a .json/.jsonl snapshot or specify --format")
        report = analyze(_read_snapshot(args.snapshot), input_format, window)
    except TraceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
