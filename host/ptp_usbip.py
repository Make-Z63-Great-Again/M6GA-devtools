"""Pure-Python USB/IP PTP transport (QEMU fixture and hosts without vhci).

The server is QEMU's `-machine usbip=tcp:<host>:<port>` endpoint. Only
standard read opcodes and the four audited FXP2 vendor operations are allowed.
"""
import secrets
import socket
import struct
import time

from ptp_client import PtpError
from ptp_contract import check_profile, identify, validate_transfer
from ptp_usb import HEADER as PTP_HEADER, device_info
from fenestra_card_ptp import STANDARD_READ_OPS

USBIP_VERSION = 0x0111
USBIP_OP_IMPORT = 0x8003
USBIP_CMD_SUBMIT = 1
USBIP_RET_SUBMIT = 3
BUSID = b"1-1"


class UsbIpPtp:
    def __init__(self, address, *, timeout_ms=5000, profile="auto",
                 read_chunk=65536, wait_for_boot=False):
        if not isinstance(address, str) or not address:
            raise ValueError("USB/IP address required")
        if not 1 <= timeout_ms <= 300000:
            raise ValueError("USB/IP timeout 1..300000 ms")
        if not 512 <= read_chunk <= 1024 * 1024:
            raise ValueError("USB/IP read chunk 512..1 MiB")
        self.address = address
        self.timeout_ms = timeout_ms
        self.wait_for_boot = wait_for_boot
        self.read_chunk = read_chunk
        self.expected_profile = check_profile(profile)
        self.sock = None
        self.seq = 0
        self.tid = 0
        self.opened = False
        self.tainted = False
        self.ep_in = None
        self.ep_out = None
        self.ep_int = None
        self.interface = None
        self.profile = None
        self.identity = None
        self.vid = self.pid = 0
        self.buffer = bytearray()

    def _connect_socket(self):
        where = self.address
        if where.startswith("tcp:"):
            where = where[4:]
        if where.startswith("unix:"):
            path = where[5:]
            if not hasattr(socket, "AF_UNIX"):
                raise RuntimeError("AF_UNIX unavailable on this host")
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout_ms / 1000)
            sock.connect(path)
            return sock
        if ":" not in where:
            raise ValueError("USB/IP address must be host:port or unix:<path>")
        host, port_text = where.rsplit(":", 1)
        sock = socket.create_connection((host, int(port_text)),
                                        timeout=self.timeout_ms / 1000)
        sock.settimeout(self.timeout_ms / 1000)
        return sock

    @staticmethod
    def _recvn(sock, count, deadline=None):
        timeout = sock.gettimeout()
        if deadline is None:
            deadline = time.monotonic() + timeout
        chunks = bytearray()
        try:
            while len(chunks) < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("USB/IP reply timed out")
                sock.settimeout(remaining)
                part = sock.recv(count - len(chunks))
                if not part:
                    raise IOError("USB/IP server closed connection")
                chunks.extend(part)
        finally:
            sock.settimeout(timeout)
        return bytes(chunks)

    def _import_device(self):
        self.boot_deadline = None
        end = None
        if self.wait_for_boot:
            self.boot_deadline = time.monotonic() + 180
            # A QEMU listener can be up before the camera has enumerated.
            while True:
                now = time.monotonic()
                if now >= self.boot_deadline:
                    raise TimeoutError("no camera enumerated on USB/IP")
                end = min(self.boot_deadline, now + self.sock.gettimeout())
                self.sock.sendall(struct.pack(">HHI", USBIP_VERSION, 0x8005, 0))
                ver, op, status, count = struct.unpack(">HHII", self._recvn(self.sock, 12, end))
                if (ver, op, status) != (USBIP_VERSION, 5, 0) or count > 1:
                    raise IOError("invalid QEMU USB/IP device list")
                if count:
                    dev = self._recvn(self.sock, 312, end)
                    if dev[256:288].rstrip(b"\0") != BUSID:
                        raise IOError("unexpected USB/IP bus id")
                    self._recvn(self.sock, 4 * dev[311], end)
                    break
                time.sleep(min(0.25, max(0, self.boot_deadline - time.monotonic())))
        request = struct.pack(">HHI", USBIP_VERSION, USBIP_OP_IMPORT, 0) + \
            BUSID.ljust(32, b"\0")
        self.sock.sendall(request)
        version, code, status = struct.unpack(">HHI", self._recvn(self.sock, 8, end))
        if status or (version & 0xff) != (USBIP_VERSION & 0xff) or code != 0x0003:
            raise IOError(f"USB/IP import failed status={status} code={code:#x}")
        descriptor = self._recvn(self.sock, 312, end)
        self.vid, self.pid = struct.unpack(">HH", descriptor[300:304])

    def _submit(self, ep, direction, length=0, setup=b"\0" * 8, data=b"", *, boot=False, deadline=None):
        if self.sock is None or self.tainted:
            raise RuntimeError("USB/IP transport closed or uncertain")
        self.seq += 1
        seq = self.seq
        amount = length if direction else len(data)
        header = struct.pack(">IIIII", USBIP_CMD_SUBMIT, seq, 0x00010002,
                             direction, ep)
        header += struct.pack(">IiiiI", 0, amount, 0, 0, 0) + setup
        if self.boot_deadline is not None and (boot or ep == 0):
            now = time.monotonic()
            deadline = self.boot_deadline if boot else min(self.boot_deadline, now + self.sock.gettimeout())
            if now >= deadline:
                raise TimeoutError("USB/IP startup deadline expired before the first command")
        if ep:
            self.boot_deadline = None
        self.sock.sendall(header + (b"" if direction else data))
        try:
            raw = self._recvn(self.sock, 48, deadline)
        except TimeoutError as exc:
            if boot:
                raise TimeoutError("PTP startup timed out waiting for bulk OUT. Check the guest Linux image.") from exc
            raise
        cmd, reply_seq = struct.unpack_from(">II", raw)
        status, actual = struct.unpack_from(">ii", raw, 20)
        # This synchronous client has exactly one outstanding request.
        if cmd != USBIP_RET_SUBMIT or reply_seq != seq or not 0 <= actual <= amount:
            raise IOError("USB/IP reply identity or length differs")
        return status, self._recvn(self.sock, actual, deadline) if direction and actual else b""

    def _control(self, request_type, request, value, index, data_or_len):
        setup_in = bool(request_type & 0x80)
        length = data_or_len if setup_in else len(data_or_len)
        setup = struct.pack("<BBHHH", request_type, request, value, index, length)
        status, data = self._submit(
            0, 1 if setup_in else 0, length, setup,
            b"" if setup_in else data_or_len)
        if status:
            raise IOError(f"USB/IP control request failed: {status}")
        return data

    def _bulk_out(self, endpoint, data, *, boot=False):
        status, _ = self._submit(endpoint, 0, data=data, boot=boot)
        if status:
            self.tainted = True
            raise IOError(f"USB/IP bulk OUT failed: {status}")

    def _bulk_in(self, endpoint, length):
        deadline = time.monotonic() + self.timeout_ms / 1000
        while time.monotonic() < deadline:
            status, data = self._submit(endpoint, 1, length, deadline=deadline)
            if status:
                self.tainted = True
                raise IOError(f"USB/IP bulk IN failed: {status}")
            if data:
                return data
        raise TimeoutError("PTP bulk IN timed out waiting for data")

    def _configure(self):
        device = self._control(0x80, 6, 0x0100, 0, 18)
        if len(device) != 18:
            raise ValueError("short USB device descriptor")
        header = self._control(0x80, 6, 0x0200, 0, 9)
        if len(header) != 9:
            raise ValueError("short USB configuration header")
        total = struct.unpack_from("<H", header, 2)[0]
        if total < 9 or total > 4096:
            raise ValueError("invalid USB configuration length")
        config = self._control(0x80, 6, 0x0200, 0, total)
        if len(config) != total:
            raise ValueError("short USB configuration descriptor")
        self.config_value = config[5]
        i = 0
        still = False
        interface = None
        ep_in = ep_out = ep_int = None
        while i + 2 <= len(config) and config[i]:
            length, kind = config[i], config[i + 1]
            if length < 2 or i + length > len(config):
                raise ValueError("malformed USB configuration descriptor")
            if kind == 4:  # interface
                interface = config[i + 2]
                still = (config[i + 5] == 6 and config[i + 6] == 1 and
                         config[i + 7] == 1)
                ep_in = ep_out = ep_int = None
            elif kind == 5 and still:  # endpoint
                address, attributes = config[i + 2], config[i + 3] & 3
                if attributes == 2 and address & 0x80:
                    ep_in = address & 0x0f
                elif attributes == 2 and not address & 0x80:
                    ep_out = address & 0x0f
                elif attributes == 3:
                    ep_int = address & 0x0f
                if ep_in is not None and ep_out is not None:
                    self.interface = interface
                    self.ep_in = ep_in
                    self.ep_out = ep_out
                    self.ep_int = ep_int
            i += length
        if self.ep_in is None or self.ep_out is None:
            raise IOError("no Still Image/PTP bulk endpoint pair")
        self._control(0x00, 9, self.config_value, 0, b"")

    def _transaction(self, opcode, params=(), payload=None, maximum=0):
        if self.sock is None or self.tainted:
            raise RuntimeError("USB/IP transport closed or uncertain")
        if self.tid >= 0xFFFFFFFE:
            raise RuntimeError("PTP transaction IDs exhausted")
        self.tid += 1
        tid = self.tid
        command = PTP_HEADER.pack(12 + 4 * len(params), 1, opcode, tid)
        if params:
            command += struct.pack(f"<{len(params)}I", *params)

        def fill(need):
            while len(self.buffer) < need:
                self.buffer.extend(self._bulk_in(self.ep_in, self.read_chunk))

        def container():
            fill(12)
            length, kind, code, tx = PTP_HEADER.unpack_from(self.buffer, 0)
            if kind not in (2, 3) or tx != tid or length < 12:
                self.tainted = True
                raise ValueError("PTP container identity differs")
            if kind == 3 and (length > 32 or (length - 12) % 4):
                raise ValueError("invalid PTP response parameters")
            if length > maximum + 12 and kind == 2:
                self.tainted = True
                raise ValueError("PTP data container exceeds bound")
            fill(length)
            body = bytes(memoryview(self.buffer)[12:length])
            del self.buffer[:length]
            return kind, code, body

        data_payload = None
        try:
            boot = self.wait_for_boot and tid == 1 and opcode == 0x1001 and payload is None
            self._bulk_out(self.ep_out, command, boot=boot)
            if payload is not None:
                data = PTP_HEADER.pack(12 + len(payload), 2, opcode, tid) + bytes(payload)
                self._bulk_out(self.ep_out, data)
            for _ in range(4):
                kind, code, body = container()
                if kind == 2:
                    if (code != opcode or payload is not None or not maximum or
                            data_payload is not None):
                        self.tainted = True
                        raise ValueError("unexpected PTP data container")
                    data_payload = body
                    continue
                if self.buffer:
                    raise ValueError("unsolicited PTP data after response")
                if code != 0x2001:
                    raise PtpError(code)
                if maximum and payload is None and data_payload is None:
                    self.tainted = True
                    raise ValueError("successful PTP read missing data container")
                return data_payload if data_payload is not None else b""
            self.tainted = True
            raise ValueError("too many PTP containers for one transaction")
        except PtpError:
            raise
        except BaseException:
            if not self.tainted:
                self.tainted = True
            raise

    def standard(self, opcode, params=(), payload=None, maximum=4096):
        if opcode not in STANDARD_READ_OPS or payload is not None:
            raise ValueError("only bounded standard PTP read operations are allowed")
        if type(maximum) is not int or not 1 <= maximum <= 0xFFFFFFFF:
            raise ValueError("standard PTP read maximum differs")
        if any(type(n) is not int or not 0 <= n < 1 << 32 for n in params) or len(params) > 5:
            raise ValueError("invalid standard PTP parameters")
        return self._transaction(opcode, tuple(params), None, maximum)

    def read(self, opcode, params, maximum):
        validate_transfer(opcode, params, None, maximum)
        return self._transaction(opcode, tuple(params), None, maximum)

    def write(self, opcode, params, payload):
        validate_transfer(opcode, params, payload, 0)
        self._transaction(opcode, tuple(params), payload, 0)

    def __enter__(self):
        self.sock = self._connect_socket()
        try:
            self._import_device()
            if self.vid != 0x04B0:
                raise ValueError("expected Nikon USB vendor 0x04b0")
            self._configure()
            raw_info = self._transaction(0x1001, (), None, 65536)
            info = device_info(raw_info)
            self.profile = identify(info["model"], info["version"], self.expected_profile)
            self.identity = info
            deadline = time.monotonic() + self.timeout_ms / 1000
            while True:
                try:
                    self._transaction(0x1002, (secrets.randbelow(0xFFFFFFFF) + 1,), None, 0)
                    self.opened = True
                    break
                except PtpError as exc:
                    if exc.code == 0x2019 and time.monotonic() < deadline:
                        time.sleep(0.05)
                        continue
                    raise
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            if self.opened and not self.tainted and self.sock is not None:
                try:
                    self._transaction(0x1003, (), None, 0)
                except Exception:
                    pass
        finally:
            self.opened = False
            if self.sock is not None:
                try:
                    self.sock.close()
                except Exception:
                    pass
                self.sock = None

    def __exit__(self, kind, *args):
        try:
            self.close()
        except Exception:
            if kind is None:
                raise
        return False
