"""Decode an offline 76-byte snapshot of the Z6III C2.01 control page."""

import hashlib
import json
from pathlib import Path
import struct
import sys


def decode(path):
    raw = path.read_bytes()
    if len(raw) != 76:
        raise ValueError(f"need 76 bytes, got {len(raw)}")

    u32 = lambda offset: struct.unpack_from("<I", raw, offset)[0]
    u64 = lambda offset: struct.unpack_from("<Q", raw, offset)[0]
    phase_names = ("idle", "STARTED", "SKIPPED", "HANDED_OFF", "READY")
    stage_names = (
        "NONE", "LOADER_READ", "CORE_ENTERED", "PORT_READ", "PORT_VALIDATE",
        "PORT_COPY", "PORT_INSTALL", "PORT_ATTACH", "COMPLETE",
        "ATTACH_DEFERRED",
    )
    result_names = (
        "OK", "ARGUMENT", "STATE", "CAPABILITY", "BUDGET", "BUSY", "STALE",
        "TIMEOUT", "IO", "BOUNDS", "INTEGRITY", "CLOSE", "EMPTY",
        "INTERRUPTED",
    )
    gate_names = (
        "AFTER", "ATTACHED", "ABORT", "READY", "COMMITTING", "COMMITTED",
        "ROLLBACK_FAILED", "COMMIT_UNCERTAIN", "BARRIER_EXPIRED",
        "START_OPEN", "START_CLOSED", "WORKERS_CLAIMED",
        "WORKERS_CONFIRMED",
    )
    flag_names = (
        "EARLY_BARRIER", "COMMIT_LINEAR", "FNB3_EXT_HDR", "CONTROL_VER",
        "PIE_DDR", "MULTI_ROOT", "PROGRESS_LEASE",
    )
    mount_names = ("PENDING", "READY", "FAILED")
    phase = u32(0)
    gate = u32(4)
    boot_drive = u32(16)
    stage = u32(20)
    result = u32(24)
    flags = u32(32)
    mount = u32(48)
    return {
        "source": path.name,
        "address": "0x00000000401ff000",
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "phase": phase,
        "phase_name": phase_names[phase] if phase < len(phase_names) else "unknown",
        "gate": f"0x{gate:08x}",
        "gate_bits": [name for bit, name in enumerate(gate_names) if gate & (1 << bit)],
        "port_state": f"0x{u64(8):016x}",
        "boot_drive": f"0x{boot_drive:08x}",
        "drive": (
            chr(boot_drive & 0xFF)
            if boot_drive & 0xFFFFFF00 == 0x46584400 else ""
        ),
        "core_stage": stage,
        "core_stage_name": stage_names[stage] if stage < len(stage_names) else "unknown",
        "core_result": result,
        "core_result_name": result_names[result] if result < len(result_names) else "unknown",
        "loader_abi": u32(28),
        "loader_flags": f"0x{flags:08x}",
        "loader_flag_bits": [name for bit, name in enumerate(flag_names) if flags & (1 << bit)],
        "progress_seq": u32(36),
        "alias_address": f"0x{u64(40):016x}",
        "mount_latch": mount,
        "mount_latch_name": mount_names[mount] if mount < len(mount_names) else "unknown",
        "open_trace": f"0x{u32(60):08x}",
        "diag_words": [f"0x{u32(offset):08x}" for offset in (64, 68, 72)],
        "raw_hex": raw.hex(),
    }


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        raise SystemExit("usage: boot-diag-decode.py BOOT-DIAG-76.bin")
    print(json.dumps(decode(Path(args[0])), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
