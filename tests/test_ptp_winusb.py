"""Offline WinUSB/PTP fixtures; no camera, driver or Windows DLL is required."""
import ctypes as c
from pathlib import Path
import struct
import sys
import unittest
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))

import ptp_winusb as winusb
from ptp_client import Client, PtpError


def _container(kind, code, tid, data=b""):
    return winusb.HEADER.pack(12 + len(data), kind, code, tid) + data


def _string(text):
    return bytes([len(text) + 1]) + text.encode("utf-16-le") + b"\0\0"


def _device_info(version="C 2.01", model="Z6_3"):
    return (
        struct.pack("<HIH", 100, 10, 100)
        + _string("Nikon") + b"\0\0" + bytes(20)
        + b"".join(_string(text) for text in
                   ("Nikon Corporation", model, version, "serial"))
    )


def _arg_obj(value):
    return getattr(value, "_obj", value)


def _address(value):
    if value is None:
        return 0
    if isinstance(value, c.c_void_p):
        return value.value or 0
    if isinstance(value, int):
        return value
    return c.addressof(value)


class FakeFunction:
    def __init__(self, function):
        self.function = function
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.function(*args)


class FakeDevice:
    def __init__(self):
        self.paths = [
            r"\\?\usb#vid_04b0&pid_0454#z6iii-serial#{a5dcbf10-6530-11d2-901f-00c04fb951ed}",
            r"\\?\usb#vid_1234&pid_5678#other#{a5dcbf10-6530-11d2-901f-00c04fb951ed}",
        ]
        self.last_error = 0
        self.fail_create = False
        self.fail_init = False
        self.short_write = False
        self.fail_write = False
        self.pending_read = False
        self.pending_timeout = False
        self.event_signaled = False
        self.cancel_complete = False
        self.canceled = False
        self.pending_action = None
        self.file_handles = []
        self.closed_handles = []
        self.freed_handle = None
        self.guid = None
        self.flags = None
        self.destroyed = False
        self.interface = (0, 0, 6, 1, 1, 2)
        self.pipes = [(winusb.PIPE_TYPE_BULK, 0x81, 512),
                      (winusb.PIPE_TYPE_BULK, 0x02, 512)]
        self.incoming = bytearray()
        self.fragment = 4096
        self.write_payloads = []
        self.raw_commands = []
        self.vendor_data = self.fxp_hello()
        self.open_code = 0x2001
        self.response_code = 0x2001
        self.bad_tid = False
        self.model = "Z6_3"
        self.version = "C 2.01"
        self.submitted = None
        self.submitted_op = None
        self.session_opened = False
        self.close_session_commands = 0

    @staticmethod
    def fxp_hello():
        return (
            struct.pack("<4sIQ4I", b"FXP2", 2, 0x1234, 1024, 1 << 9, 201, 1)
            + bytes(32)
        )

    def queue(self, raw):
        self.incoming.extend(raw)

    def take(self, maximum):
        if not self.incoming:
            raise AssertionError("fixture read with no queued data")
        count = min(maximum, self.fragment, len(self.incoming))
        data = bytes(self.incoming[:count])
        del self.incoming[:count]
        return data

    @staticmethod
    def _params(raw):
        if len(raw) % 4:
            raise AssertionError("unaligned command parameters")
        return struct.unpack("<" + "I" * (len(raw) // 4), raw) if raw else ()

    def _fxp_reply(self):
        request = self.submitted
        magic, version, op, _session, _rid, count, status, crc = \
            struct.unpack_from("<4sHHQIIII", request)
        if (magic, version, status) != (b"FXP2", 2, 0):
            raise AssertionError("bad FXP2 request")
        if zlib.crc32(request[:28] + bytes(4) + request[32:]) != crc:
            raise AssertionError("bad FXP2 request CRC")
        self.submitted_op = op
        payload = b"debug:" + request[32:32 + count] if op == 10 else b"vendor"
        head = bytearray(request[:24])
        struct.pack_into("<I", head, 20, len(payload))
        raw = bytes(head) + struct.pack("<I", 0x80000000) + bytes(4) + payload
        response_crc = zlib.crc32(raw[:28] + bytes(4) + raw[32:]) & 0xFFFFFFFF
        return raw[:28] + struct.pack("<I", response_crc) + raw[32:]

    def _queue_read(self, opcode, tid, data):
        out_tid = tid + 1 if self.bad_tid else tid
        response = _container(3, self.response_code, out_tid)
        if self.response_code != 0x2001:
            self.queue(response)
            return
        self.queue(_container(2, opcode, out_tid, data) + response)

    def on_write(self, raw):
        length, kind, code, tid = winusb.HEADER.unpack_from(raw)
        if length != len(raw):
            raise AssertionError("PTP container length differs")
        if kind == 1:
            params = self._params(raw[12:])
            self.raw_commands.append((kind, code, tid, params))
            if code == 0x1001:
                self._queue_read(code, tid, _device_info(self.version, self.model))
            elif code == 0x1002:
                self.queue(_container(3, self.open_code, tid))
                if self.open_code == 0x2001:
                    self.session_opened = True
            elif code == 0x1003:
                self.close_session_commands += 1
                self.session_opened = False
                self.queue(_container(3, 0x2001, tid))
            elif code == 0x95e0:
                self._queue_read(code, tid, self.vendor_data)
            elif hasattr(self, "standard_data"):
                self._queue_read(code, tid, self.standard_data)
            elif code == 0x95e2:
                data = self._fxp_reply() if self.response_code == 0x2001 else b""
                self._queue_read(code, tid, data)
            elif code == 0x95e3:
                self._queue_read(code, tid, b"control")
            elif code != 0x95e1:
                self.queue(_container(3, 0x2005, tid))
        elif kind == 2:
            current = self.raw_commands[-1]
            if (current[1], current[2]) != (code, tid):
                raise AssertionError("data phase identity differs")
            if code == 0x95e1:
                self.submitted = raw[12:]
                self.queue(_container(3, self.response_code, tid))
        else:
            raise AssertionError("host sent a response container")

    def command_opcodes(self):
        return [row[1] for row in self.raw_commands]


class FakeSetupApi:
    def __init__(self, device):
        self.device = device
        self.current = None
        self.SetupDiGetClassDevsW = FakeFunction(self.get_class_devs)
        self.SetupDiEnumDeviceInterfaces = FakeFunction(self.enum_interfaces)
        self.SetupDiGetDeviceInterfaceDetailW = FakeFunction(self.get_detail)
        self.SetupDiDestroyDeviceInfoList = FakeFunction(self.destroy_list)

    def get_class_devs(self, guid_ref, enumerator, parent, flags):
        self.device.guid = bytes(_arg_obj(guid_ref))
        self.device.flags = flags
        return 55

    def enum_interfaces(self, device_set, devinfo, guid_ref, index, interface_ref):
        if index >= len(self.device.paths):
            self.device.last_error = winusb.ERROR_NO_MORE_ITEMS
            return 0
        self.current = index
        interface = _arg_obj(interface_ref)
        if interface.cbSize != c.sizeof(winusb._SP_DEVICE_INTERFACE_DATA):
            raise AssertionError("interface cbSize differs")
        return 1

    def get_detail(self, device_set, interface_ref, detail, size, required_ref, devinfo):
        raw = self.device.paths[self.current].encode("utf-16-le") + b"\0\0"
        cb_size = winusb._detail_cb_size()
        needed = cb_size + len(raw)
        required = _arg_obj(required_ref)
        if required is not None:
            required.value = needed
        if detail is None or size < needed:
            self.device.last_error = winusb.ERROR_INSUFFICIENT_BUFFER
            return 0
        if c.c_uint32.from_buffer(detail).value != cb_size:
            raise AssertionError("detail cbSize differs")
        c.memmove(c.addressof(detail) + c.sizeof(c.c_uint32), raw, len(raw))
        return 1

    def destroy_list(self, device_set):
        self.device.destroyed = True
        return 1


class FakeKernel32:
    def __init__(self, device):
        self.device = device
        self.CreateFileW = FakeFunction(self.create_file)
        self.CloseHandle = FakeFunction(self.close_handle)
        self.CreateEventW = FakeFunction(self.create_event)
        self.ResetEvent = FakeFunction(self.reset_event)
        self.WaitForSingleObject = FakeFunction(self.wait)
        self.GetOverlappedResult = FakeFunction(self.overlapped_result)
        self.CancelIoEx = FakeFunction(self.cancel_io)

    def create_file(self, path, access, share, security, disposition, flags, template):
        if self.device.fail_create:
            self.device.last_error = 5
            return winusb.INVALID_HANDLE_VALUE
        self.device.file_handles.append((path, access, share, disposition, flags))
        return 0x101

    def create_event(self, attributes, manual, initial, name):
        return 0x202

    def reset_event(self, handle):
        self.device.event_signaled = False
        return 1

    def wait(self, handle, timeout):
        if self.device.cancel_complete:
            return winusb.WAIT_OBJECT_0
        if self.device.event_signaled:
            return winusb.WAIT_OBJECT_0
        self.device.last_error = winusb.WAIT_TIMEOUT
        return winusb.WAIT_TIMEOUT

    def overlapped_result(self, handle, overlapped_ref, count_ref, wait):
        if self.device.pending_action is None:
            return 0
        kind, buffer, length = self.device.pending_action
        count = _arg_obj(count_ref)
        if kind != "read":
            raise AssertionError("unexpected pending I/O kind")
        chunk = self.device.take(length)
        c.memmove(buffer, chunk, len(chunk))
        count.value = len(chunk)
        self.device.pending_action = None
        return 1

    def cancel_io(self, handle, overlapped_ref):
        self.device.canceled = True
        self.device.cancel_complete = True
        self.device.event_signaled = True
        return 1

    def close_handle(self, handle):
        self.device.closed_handles.append(handle)
        return 1


class FakeWinUsb:
    def __init__(self, device):
        self.device = device
        self.WinUsb_Initialize = FakeFunction(self.initialize)
        self.WinUsb_Free = FakeFunction(self.free)
        self.WinUsb_QueryInterfaceSettings = FakeFunction(self.query_interface)
        self.WinUsb_QueryPipe = FakeFunction(self.query_pipe)
        self.WinUsb_ReadPipe = FakeFunction(self.read_pipe)
        self.WinUsb_WritePipe = FakeFunction(self.write_pipe)

    def initialize(self, file_handle, out_ref):
        if self.device.fail_init:
            self.device.last_error = 31
            return 0
        _arg_obj(out_ref).value = 0x303
        return 1

    def free(self, handle):
        self.device.freed_handle = handle

    def query_interface(self, handle, alternate, descriptor_ref):
        interface, alt, cls, subclass, protocol, endpoints = self.device.interface
        descriptor = _arg_obj(descriptor_ref)
        descriptor.bLength = 9
        descriptor.bDescriptorType = 4
        descriptor.bInterfaceNumber = interface
        descriptor.bAlternateSetting = alternate
        descriptor.bNumEndpoints = endpoints
        descriptor.bInterfaceClass = cls
        descriptor.bInterfaceSubClass = subclass
        descriptor.bInterfaceProtocol = protocol
        descriptor.iInterface = 0
        return 1

    def query_pipe(self, handle, alternate, index, pipe_ref):
        if index >= len(self.device.pipes):
            self.device.last_error = 87
            return 0
        pipe_type, pipe_id, packet = self.device.pipes[index]
        pipe = _arg_obj(pipe_ref)
        pipe.PipeType = pipe_type
        pipe.PipeId = pipe_id
        pipe.MaximumPacketSize = packet
        pipe.Interval = 0
        return 1

    def write_pipe(self, handle, pipe, buffer, length, count_ref, overlapped_ref):
        raw = b"" if not length else c.string_at(_address(buffer), length)
        self.device.write_payloads.append((pipe, raw))
        if pipe != 0x02:
            self.device.last_error = 87
            return 0
        if self.device.short_write and length:
            _arg_obj(count_ref).value = length - 1
            return 1
        if self.device.fail_write:
            self.device.last_error = 5
            return 0
        if length:
            self.device.on_write(raw)
        _arg_obj(count_ref).value = length
        return 1

    def read_pipe(self, handle, pipe, buffer, length, count_ref, overlapped_ref):
        if pipe != 0x81:
            self.device.last_error = 87
            return 0
        if self.device.pending_read or self.device.pending_timeout:
            self.device.event_signaled = not self.device.pending_timeout
            self.device.pending_action = ("read", _address(buffer), length)
            self.device.last_error = winusb.ERROR_IO_PENDING
            return 0
        chunk = self.device.take(length)
        c.memmove(_address(buffer), chunk, len(chunk))
        _arg_obj(count_ref).value = len(chunk)
        return 1


class WinUsbFixture(unittest.TestCase):
    def setUp(self):
        self.install(FakeDevice())

    def install(self, device):
        self.device = device
        self.setup = FakeSetupApi(self.device)
        self.kernel = FakeKernel32(self.device)
        self.winapi = FakeWinUsb(self.device)
        self.api = winusb._WinUsbApi(
            setupapi=self.setup,
            kernel32=self.kernel,
            winusb=self.winapi,
            last_error=lambda: self.device.last_error,
        )

    def transport(self, **options):
        return winusb.WinUsbPtp(api=self.api, **options)


class EnumerationTests(WinUsbFixture):
    def test_enumeration_uses_usb_device_guid_and_setupapi_detail(self):
        paths = winusb.enumerate_winusb_interfaces(api=self.api)
        self.assertEqual(paths, self.device.paths)
        self.assertTrue(paths[0].startswith("\\\\?\\usb#"))
        self.assertEqual(self.device.guid, uuid.UUID(
            winusb.GUID_DEVINTERFACE_USB_DEVICE).bytes_le)
        self.assertEqual(
            self.device.flags,
            winusb.DIGCF_PRESENT | winusb.DIGCF_DEVICEINTERFACE)
        self.assertTrue(self.device.destroyed)

    def test_diagnose_matches_vid_04b0_without_pinning_a_product_id(self):
        nikon = r"\\?\usb#vid_04b0&pid_abcd#serial#{guid}"
        other = r"\\?\usb#vid_1234&pid_0454#other#{guid}"
        report = winusb.diagnose_winusb(
            paths=[other, nikon], winusb_available=True)
        self.assertEqual(report["bus"], "WinUSB")
        self.assertEqual(report["total_interfaces"], 2)
        self.assertEqual(report["nikon_interfaces"], 1)
        self.assertEqual(report["selected"], nikon)
        self.assertTrue(report["ready"])

    def test_diagnose_reports_unavailable_winusb_and_selection_errors(self):
        missing = winusb.diagnose_winusb(
            paths=[self.device.paths[0]], winusb_available=False)
        self.assertFalse(missing["ready"])
        self.assertEqual(missing["nikon_interfaces"], 1)
        self.assertIn("winusb.dll", " ".join(missing["hints"]))
        paths = [self.device.paths[0], self.device.paths[0].replace("z6iii", "second")]
        ambiguous = winusb.diagnose_winusb(paths=paths, winusb_available=True)
        self.assertFalse(ambiguous["ready"])
        self.assertIn("expected one Nikon WinUSB device", ambiguous["selection_error"])
        selected = winusb.diagnose_winusb(
            paths=paths, winusb_available=True, serial="second")
        self.assertEqual(selected["selected"], paths[1])
        self.assertTrue(selected["ready"])


class TransportSelectionTests(WinUsbFixture):
    """Windows picks WinUSB only when WPD exposes zero Nikon interfaces."""

    def test_empty_enumeration_is_distinct_from_wrong_target(self):
        import ptp_transport, ptp_usb, ptp_wpd
        from ptp_contract import NoUsbDevice
        from unittest import mock
        with mock.patch.object(ptp_wpd, 'enumerate_wpd_interfaces', return_value=[]), \
                mock.patch.object(ptp_wpd, 'WpdPtp') as wpd:
            self.assertEqual(ptp_transport._wpd_interface_paths(), [])
            wpd.assert_not_called()
        wpd = ptp_wpd.WpdPtp.__new__(ptp_wpd.WpdPtp)
        wpd.serial = wpd.device_index = None
        with mock.patch.object(ptp_wpd, 'enumerate_wpd_interfaces', return_value=[]), self.assertRaises(NoUsbDevice):
            wpd.__enter__()
        for select in [winusb.WinUsbPtp.select_match, ptp_usb.UsbPtp()._select_device]:
            with self.assertRaises(NoUsbDevice):
                select([])
            with self.assertRaises(RuntimeError) as err:
                select(['first', 'second'])
            self.assertNotIsInstance(err.exception, NoUsbDevice)

    def test_pyusb_coalesced_packets_survive_buffer_release(self):
        import ptp_usb
        transport = ptp_usb.UsbPtp()
        transport.buffer.extend(struct.pack('<IHHI', 15, 2, 0x1001, 1) + b'abc' +
                                struct.pack('<IHHI', 12, 3, 0x2001, 1))
        data = transport._container(1, 3, 0)
        self.assertEqual(transport._container(1, 0, 0), (3, 0x2001, b''))
        self.assertEqual(data, (2, 0x1001, b'abc'))
        self.assertFalse(transport.buffer)

    def _select(self, wpd_paths):
        import ptp_transport
        from unittest import mock
        with mock.patch.object(ptp_transport, "_wpd_interface_paths", return_value=wpd_paths), \
                mock.patch.object(ptp_transport.sys, "platform", "win32"):
            return ptp_transport.open_native_transport(
                profile="auto", timeout_ms=5000)

    def test_wpd_without_nikon_falls_back_to_winusb(self):
        transport = self._select([
            r"\\?\SWD#WPDBUSENUM#_??_USBSTOR#Disk&Ven_JBL&Prod_PS3500#x"
            r"#{53f56307-b6bf-11d0-94f2-00a0c91efb8b}#{6ac27878-a6fa-4155-ba85-f98f491d4f33}",
        ])
        self.assertIsInstance(transport, winusb.WinUsbPtp)

    @unittest.skipUnless(sys.platform == "win32", "requires Windows WPD ctypes.WinDLL")
    def test_wpd_with_nikon_keeps_wpd(self):
        import ptp_wpd
        transport = self._select([
            r"\\?\SWD#WPDBUSENUM#_??_USB#VID_04B0&PID_0454#serial#0"
            r"#{6ac27878-a6fa-4155-ba85-f98f491d4f33}",
        ])
        self.assertIsInstance(transport, ptp_wpd.WpdPtp)


class WinUsbProtocolTests(WinUsbFixture):
    def test_lifecycle_endpoints_and_identity(self):
        with self.transport(read_chunk=512) as transport:
            self.assertEqual(transport.profile, "z63-c202")
            self.assertEqual(transport.identity["model"], "Z6_3")
            self.assertEqual((transport.ep_in, transport.ep_out), (0x81, 0x02))
            self.assertTrue(transport.opened)
            self.assertTrue(self.device.session_opened)
        self.assertEqual(self.device.command_opcodes(), [0x1001, 0x1002, 0x1003])
        self.assertEqual(self.device.freed_handle, 0x303)
        self.assertEqual(set(self.device.closed_handles), {0x101, 0x202})
        self.assertEqual(self.device.file_handles[0][1],
                         winusb.GENERIC_READ | winusb.GENERIC_WRITE)
        self.assertTrue(self.device.file_handles[0][4] & winusb.FILE_FLAG_OVERLAPPED)

    def test_fragmentation_coalescing_and_custom_debug_command(self):
        self.device.fragment = 7
        with self.transport(read_chunk=512) as transport:
            client = Client(transport)
            report = client.hello()
            self.assertEqual(report["session"], 0x1234)
            self.assertEqual(client.query(10, b"custom-debug"), b"debug:custom-debug")
            self.assertEqual(self.device.submitted_op, 10)
            self.assertEqual(transport.buffer, bytearray())
        self.assertEqual(self.device.command_opcodes(),
                         [0x1001, 0x1002, 0x95e0, 0x95e1, 0x95e2, 0x1003])

    def test_overlapped_pending_completion(self):
        with self.transport(read_chunk=512) as transport:
            self.device.pending_read = True
            self.assertEqual(transport.read(0x95e0, (), 64), self.device.vendor_data)
        self.assertEqual(self.device.command_opcodes()[-1], 0x1003)

    def test_overlapped_timeout_cancels_and_taints_without_replay(self):
        with self.transport(read_chunk=512) as transport:
            self.device.pending_timeout = True
            with self.assertRaises(TimeoutError):
                transport.read(0x95e0, (), 64)
            self.assertTrue(transport.tainted)
            self.assertTrue(self.device.canceled)
            writes = len(self.device.write_payloads)
            with self.assertRaises(RuntimeError):
                transport.read(0x95e0, (), 64)
            self.assertEqual(len(self.device.write_payloads), writes)
        self.assertNotIn(0x1003, self.device.command_opcodes())

    def test_packet_multiple_write_sends_zero_length_packet(self):
        with self.transport(read_chunk=512) as transport:
            transport.write(0x95e1, (), bytes(500))
        self.assertIn((0x02, b""), self.device.write_payloads)

    def test_bad_tid_taints_without_close_or_retry(self):
        with self.transport(read_chunk=512) as transport:
            self.device.bad_tid = True
            with self.assertRaises(ValueError):
                transport.read(0x95e0, (), 64)
            self.assertTrue(transport.tainted)
            writes = len(self.device.write_payloads)
            with self.assertRaises(RuntimeError):
                transport.read(0x95e0, (), 64)
            self.assertEqual(len(self.device.write_payloads), writes)
        self.assertNotIn(0x1003, self.device.command_opcodes())

    def test_oversized_data_and_short_write_taint(self):
        with self.transport(read_chunk=512) as transport:
            self.device.vendor_data = bytes(65)
            with self.assertRaises(ValueError):
                transport.read(0x95e0, (), 64)
            self.assertTrue(transport.tainted)
        self.assertNotIn(0x1003, self.device.command_opcodes())

        device = FakeDevice()
        self.install(device)
        with self.transport(read_chunk=512) as transport:
            self.device.short_write = True
            with self.assertRaises(OSError):
                transport.read(0x95e0, (), 64)
            self.assertTrue(transport.tainted)
        self.assertNotIn(0x1003, self.device.command_opcodes())

    def test_busy_response_preserves_framing(self):
        with self.transport(read_chunk=512) as transport:
            self.device.response_code = 0x2019
            with self.assertRaises(PtpError):
                transport.read(0x95e2, (1, 2, 3, 4, 1024), 1056)
            self.assertFalse(transport.tainted)
            self.device.response_code = 0x2001
            self.assertEqual(transport.read(0x95e0, (), 64), self.device.vendor_data)

    def test_invalid_model_does_not_open_session_and_foreign_session_is_not_closed(self):
        self.device.version = "9.99"
        with self.assertRaises(ValueError):
            self.transport(read_chunk=512).__enter__()
        self.assertEqual(self.device.command_opcodes(), [0x1001])
        self.assertEqual(self.device.freed_handle, 0x303)

        device = FakeDevice()
        device.open_code = 0x201E
        self.install(device)
        with self.assertRaises(PtpError):
            self.transport(read_chunk=512).__enter__()
        self.assertEqual(self.device.command_opcodes(), [0x1001, 0x1002])
        self.assertNotIn(0x1003, self.device.command_opcodes())

    def test_endpoint_and_interface_validation(self):
        self.device.pipes = [(winusb.PIPE_TYPE_BULK, 0x81, 512),
                             (3, 0x02, 16)]
        with self.assertRaises(RuntimeError):
            self.transport(read_chunk=512).__enter__()
        self.assertEqual(self.device.command_opcodes(), [])
        self.assertEqual(self.device.freed_handle, 0x303)

        device = FakeDevice()
        device.interface = (0, 0, 8, 6, 0x50, 2)
        self.install(device)
        with self.assertRaises(RuntimeError):
            self.transport(read_chunk=512).__enter__()
        self.assertEqual(self.device.command_opcodes(), [])

    def test_standard_read_whitelist_reaches_exchange(self):
        from fenestra_card_ptp import STANDARD_READ_OPS, MAX_STANDARD_OBJECT
        self.device.standard_data = b"\x01\x00\x00\x00"
        with self.transport(read_chunk=512) as transport:
            for opcode in (0x1004, 0x1009, 0x101b):
                self.assertEqual(transport.standard(opcode, (), maximum=64),
                                 b"\x01\x00\x00\x00")
            self.assertEqual(transport.standard(0x1007, (1, 2, 3, 4, 5), maximum=256).hex(),
                             "01000000")
            self.assertEqual(transport.standard(0x1008, maximum=MAX_STANDARD_OBJECT),
                             b"\x01\x00\x00\x00")
            with self.assertRaises(ValueError):
                transport.standard(0x100f)  # DeleteObject: not a bounded read
            with self.assertRaises(ValueError):
                transport.standard(0x1001)  # GetDeviceInfo is not a read op
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (), payload=b"x")
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (), maximum=0)
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (), maximum=MAX_STANDARD_OBJECT + 1)
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (1,) * 6)
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (-1,))
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (1 << 32,))
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (True,))
            with self.assertRaises(ValueError):
                transport.standard(0x1004, (), maximum=4096.0)
        self.assertEqual(winusb.STANDARD_OPCODES_EXTENDED,
                         frozenset(winusb.STANDARD_OPCODES | STANDARD_READ_OPS))
        self.assertEqual(self.device.command_opcodes()[2:-1], [0x1004, 0x1009, 0x101b, 0x1007, 0x1008])
        self.assertEqual(self.device.raw_commands[5][3], (1, 2, 3, 4, 5))

    def test_no_arbitrary_ptp_or_flash_write_operation(self):
        with self.transport(read_chunk=512) as transport:
            writes = len(self.device.write_payloads)
            for call in (
                lambda: transport.read(0xF001, (), 64),
                lambda: transport.write(0x1007, (), b"x" * 32),
                lambda: transport._exchange(0x1007, (), None, 0, 1, winusb.FENESTRA_OPCODES),
            ):
                with self.assertRaises(ValueError):
                    call()
            self.assertEqual(len(self.device.write_payloads), writes)

    def test_import_and_bad_create_do_not_leak_handles(self):
        self.device.fail_create = True
        with self.assertRaises(winusb.WinUsbError):
            self.transport(read_chunk=512).__enter__()
        self.assertEqual(self.device.closed_handles, [])
        self.assertIsNone(self.device.freed_handle)


if __name__ == "__main__":
    unittest.main()
