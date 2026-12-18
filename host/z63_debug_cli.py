"""Read-only Nikon Z6III C2.01 debug bridge CLI over native USB/PTP.

Importing this module does not open a camera. The CLI uses the existing
Fenestra Windows WPD / Linux/macOS PyUSB transport and never exposes a write,
flash, NVM, firmware-load or arbitrary native-call command.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import time

from ptp_client import Client

BRIDGE_OPERATION = 10
PROTOCOL_VERSION = 1
HEADER = 32
MAX_DATA = 768
MEMORY_CHUNK = 512
MAX_CLI_READ = 16 * 1024 * 1024

STATUS = 1
REGISTERS = 2
READ_MEMORY = 3
MODULES = 4
LOGS = 5
MENU = 6
TRIGGER = 7
WRITE_MEMORY = 9

STATUS_NAMES = {
    0: "ok",
    1: "argument",
    2: "busy",
    3: "unsupported",
    4: "integrity",
    5: "denied",
    6: "bounds",
    7: "stale",
    8: "not_ready",
}
REGISTER_NAMES = (
    "CurrentEL", "DAIF", "TTBR0_EL1", "TTBR1_EL1", "TCR_EL1",
    "MAIR_EL1", "VBAR_EL1", "TPIDRRO_EL0", "CNTPCT_EL0", "CNTFRQ_EL0",
)
TRIGGER_ACTIONS = {"selftest": 1, "ui-refresh": 2, "ui_refresh": 2}
PHASE_NAMES = ("loading", "active", "finished", "stopped", "fault")


class DebugBridgeError(RuntimeError):
    def __init__(self, status, operation=None):
        name = STATUS_NAMES.get(status, f"unknown_{status}")
        self.status = status
        self.operation = operation
        suffix = f" for operation {operation}" if operation is not None else ""
        super().__init__(f"debug bridge response {name}{suffix}")


class DebugBridgeClient:
    def __init__(self, client):
        if not isinstance(client, Client):
            raise TypeError("Fenetra Client required")
        self.client = client
        self.next_request = 0

    def hello(self):
        report = self.client.hello()
        if not self.client.capabilities & (1 << (BRIDGE_OPERATION - 1)):
            raise RuntimeError("endpoint does not advertise the C2.01 debug bridge")
        return report

    def _request(self, operation, *, arg0=0, address=0, arg1=0):
        self.next_request = (self.next_request % 0xFFFFFFFF) + 1
        request_id = self.next_request
        if not 0 <= address < 1 << 64 or not 0 <= arg0 < 1 << 32 or not 0 <= arg1 < 1 << 32:
            raise ValueError("debug bridge request fields must be uint64/uint32")
        raw = struct.pack(
            "<4sHHIIQII", b"FDBG", PROTOCOL_VERSION, operation, request_id,
            arg0, address, arg1, 0,
        )
        reply = self.client.query(BRIDGE_OPERATION, raw)
        if len(reply) < HEADER:
            raise ValueError("short debug bridge reply")
        magic, version, echoed, echoed_id, status, length, flags, sequence, reserved = \
            struct.unpack_from("<4sHHIIIIII", reply)
        if (magic, version, echoed, echoed_id) != (b"FDBR", PROTOCOL_VERSION, operation, request_id):
            raise ValueError("debug bridge reply identity differs")
        if reserved or not flags & 1 or length > MAX_DATA or len(reply) != HEADER + length:
            raise ValueError("debug bridge reply bounds/read-only flag differs")
        if status:
            raise DebugBridgeError(status, operation)
        return reply[HEADER:], sequence

    def status(self):
        data, _ = self._request(STATUS)
        if len(data) != 56:
            raise ValueError("debug bridge status length differs")
        values = struct.unpack("<14I", data)
        if values[0] != PROTOCOL_VERSION or values[1] != 1 or values[2] != 0:
            raise ValueError("debug bridge endpoint is not read-only protocol v1")
        return {
            "protocol": values[0],
            "read_only": True,
            "write_enabled": False,
            "enabled": bool(values[3]),
            "attached": bool(values[4]),
            "modules": {"total": values[5], "active": values[6]},
            "logs": {"cached": values[7], "dropped": values[8]},
            "trigger": {
                "issue_count": values[9],
                "completed_sequence": values[10],
                "completed_result": values[11],
            },
            "menu_snapshot_ready": bool(values[12]),
            "preimage_ok": bool(values[13]),
        }

    def registers(self):
        data, _ = self._request(REGISTERS)
        if len(data) != 80:
            raise ValueError("debug bridge register payload length differs")
        values = struct.unpack("<10Q", data)
        return {name: f"0x{value:016x}" for name, value in zip(REGISTER_NAMES, values)}

    def read_memory(self, address, length):
        if type(address) is not int or type(length) is not int:
            raise ValueError("integer address and length required")
        if not 0 <= address < 1 << 64 or length < 1 or length > MAX_CLI_READ or address + length > 1 << 64:
            raise ValueError(f"read requires a bounded range of 1..{MAX_CLI_READ} bytes")
        output = bytearray()
        for offset in range(0, length, MEMORY_CHUNK):
            count = min(MEMORY_CHUNK, length - offset)
            data, _ = self._request(
                READ_MEMORY, address=address + offset, arg1=count)
            if len(data) != count:
                raise ValueError("debug bridge short memory read")
            output.extend(data)
        return bytes(output)

    def modules(self, page_size=8):
        if not 1 <= page_size <= 8:
            raise ValueError("module page size must be 1..8")
        cursor = 0
        entries = []
        total = None
        while True:
            data, _ = self._request(MODULES, arg0=cursor, arg1=page_size)
            if len(data) < 8:
                raise ValueError("short module page")
            page_total, count = struct.unpack_from("<II", data, 0)
            if total is None:
                total = page_total
            if total != page_total or count > page_size or len(data) != 8 + count * 64:
                raise ValueError("module page geometry differs")
            for index in range(count):
                record = data[8 + index * 64:8 + (index + 1) * 64]
                name = record[:16].split(b"\0", 1)[0].decode("ascii", "replace")
                digest = record[16:48].hex()
                phase, entered, ui_puts, size = struct.unpack_from("<4I", record, 48)
                entries.append({
                    "index": cursor + index,
                    "file": name,
                    "sha256": digest,
                    "phase": phase,
                    "phase_name": PHASE_NAMES[phase] if phase < len(PHASE_NAMES) else "unknown",
                    "entered": bool(entered),
                    "ui_puts": ui_puts,
                    "bytes": size,
                })
            cursor += count
            if not count or cursor >= total:
                break
        return {"total": total or 0, "modules": entries}

    def logs(self, after=0, count=8, all_records=False):
        if type(after) is not int or not 0 <= after < 1 << 64:
            raise ValueError("log cursor must be uint64")
        if type(count) is not int or not 1 <= count <= 8:
            raise ValueError("log page count must be 1..8")
        remaining = 0 if all_records else count
        records = []
        last = after
        dropped = 0
        while True:
            limit = 8 if all_records else min(8, remaining - len(records))
            if limit <= 0:
                break
            data, _ = self._request(LOGS, address=last, arg1=limit)
            if len(data) < 16:
                raise ValueError("short log page")
            page_last, dropped, page_count = struct.unpack_from("<QII", data, 0)
            if page_count > limit or len(data) != 16 + page_count * 64:
                raise ValueError("log page geometry differs")
            if page_count and page_last <= last:
                raise ValueError("log cursor did not advance")
            for index in range(page_count):
                record = data[16 + index * 64:16 + (index + 1) * 64]
                sequence, time_ms, level, text_bytes = struct.unpack_from("<4I", record, 0)
                if text_bytes >= 48 or sequence <= last:
                    raise ValueError("log record bounds/order differs")
                records.append({
                    "sequence": sequence,
                    "time_ms": time_ms,
                    "level": level,
                    "text": record[16:16 + text_bytes].decode("utf-8", "replace"),
                })
            if page_count:
                last = page_last
            else:
                break
        return {"after": after, "last_sequence": last, "dropped": dropped, "records": records}

    def menu(self):
        data, _ = self._request(MENU)
        if len(data) != 32:
            raise ValueError("debug bridge menu payload length differs")
        installed, rows, catalog, reserved, page, descriptor = struct.unpack("<IIIIQQ", data)
        if reserved:
            raise ValueError("debug bridge menu reserved field differs")
        return {
            "installed": bool(installed),
            "rows": rows,
            "catalog_state": catalog,
            "page_identity": f"0x{page:016x}",
            "descriptor": f"0x{descriptor:016x}",
        }

    def trigger(self, action, wait=True, timeout=5.0):
        if action not in TRIGGER_ACTIONS:
            raise ValueError("action must be selftest or ui-refresh")
        code = TRIGGER_ACTIONS[action]
        data, _ = self._request(TRIGGER, arg0=code)
        if len(data) != 8:
            raise ValueError("debug bridge trigger payload length differs")
        sequence, echoed = struct.unpack("<II", data)
        if not sequence or echoed != code:
            raise ValueError("debug bridge trigger identity differs")
        result = {"sequence": sequence, "action": action, "completed": False, "result": None}
        if not wait:
            return result
        deadline = time.monotonic() + timeout
        while True:
            state = self.status()
            trigger = state["trigger"]
            if trigger["completed_sequence"] >= sequence:
                result["completed"] = True
                result["result"] = trigger["completed_result"]
                return result
            if time.monotonic() >= deadline:
                raise TimeoutError(f"trigger {sequence} not acknowledged; issue state remains queryable")
            time.sleep(0.02)


def _open_transport(args):
    from ptp_transport import open_transport
    return open_transport(
        serial=args.serial,
        device_index=args.device_index,
        detach_kernel_driver=args.detach_kernel_driver,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=(
        "status", "registers", "read", "modules", "logs", "menu", "trigger"))
    parser.add_argument("--address", type=lambda value: int(value, 0))
    parser.add_argument("--length", type=lambda value: int(value, 0), default=256)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--page-size", type=int, default=8)
    parser.add_argument("--after", type=lambda value: int(value, 0), default=0)
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--all", action="store_true", dest="all_records")
    parser.add_argument("--action", choices=sorted(TRIGGER_ACTIONS), default="selftest")
    parser.add_argument("--no-wait", action="store_true")
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--serial")
    parser.add_argument("--device-index", type=int)
    parser.add_argument("--detach-kernel-driver", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "read":
        if args.address is None or not 0 <= args.address < 1 << 64:
            parser.error("read requires a uint64 --address")
        if not 1 <= args.length <= MAX_CLI_READ or args.address + args.length > 1 << 64:
            parser.error(f"read requires --length 1..{MAX_CLI_READ} within uint64")
        if args.output is not None and (args.output.exists() or args.output.is_symlink()):
            parser.error("--output must not already exist")
    elif args.address is not None or args.output is not None:
        parser.error("--address/--output are only valid with read")
    if args.command != "modules" and args.page_size != 8:
        parser.error("--page-size is only valid with modules")
    if args.command != "logs" and (args.after or args.count != 8 or args.all_records):
        parser.error("--after/--count/--all are only valid with logs")
    if args.command == "logs" and (args.after < 0 or args.after >= 1 << 64 or not 1 <= args.count <= 8):
        parser.error("invalid log cursor/count")
    if args.command == "modules" and not 1 <= args.page_size <= 8:
        parser.error("--page-size must be 1..8")
    if args.command != "trigger" and (args.action != "selftest" or args.no_wait):
        parser.error("--action/--no-wait are only valid with trigger")
    if not 0 < args.timeout <= 300:
        parser.error("--timeout must be 0..300 seconds")

    with _open_transport(args) as transport:
        client = Client(transport, timeout=min(30.0, max(3.0, args.timeout)))
        bridge = DebugBridgeClient(client)
        hello = bridge.hello()
        if args.command == "status":
            result = bridge.status()
        elif args.command == "registers":
            result = bridge.registers()
        elif args.command == "read":
            data = bridge.read_memory(args.address, args.length)
            result = {
                "address": f"0x{args.address:016x}",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "atomic_snapshot": False,
            }
            if args.output is not None:
                with args.output.open("xb") as stream:
                    stream.write(data)
                result["output"] = str(args.output.resolve())
            else:
                result["hex"] = data.hex()
        elif args.command == "modules":
            result = bridge.modules(args.page_size)
        elif args.command == "logs":
            result = bridge.logs(args.after, args.count, args.all_records)
        elif args.command == "menu":
            result = bridge.menu()
        else:
            result = bridge.trigger(args.action, not args.no_wait, args.timeout)
        summary = {
            "command": args.command,
            "read_only": True,
            "firmware": hello.get("firmware"),
            "payload_limit": hello.get("payload_limit"),
            "result": result,
        }
        if hello.get("model"):
            summary["model"] = hello["model"]
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
