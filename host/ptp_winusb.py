"""Zero-dependency Windows USB/PTP transport over the system WinUSB driver.

The module imports no third-party packages and never opens a device on import.
USB device interfaces come from SetupAPI; bulk endpoints come from WinUSB.
Only GetDeviceInfo/OpenSession/CloseSession and Fenestra FXP2 operations are
permitted. There is no USB control-transfer, arbitrary PTP opcode or Flash/NOR
write path.
"""
import ctypes as c
import os
from pathlib import Path
import secrets
import struct
import sys
import time
import uuid

from ptp_client import PtpError
from ptp_contract import (
    NoUsbDevice, check_profile, device_info, identify, nikon_interface, validate_transfer,
)
from fenestra_card_ptp import MAX_STANDARD_OBJECT, STANDARD_READ_OPS

GUID_DEVINTERFACE_USB_DEVICE = "{A5DCBF10-6530-11D2-901F-00C04FB951ED}"
DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
ERROR_NO_MORE_ITEMS = 259
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_IO_PENDING = 997
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE_VALUE = c.c_void_p(-1).value

PIPE_TYPE_BULK = 2
PTP_GET_DEVICE_INFO = 0x1001
PTP_OPEN_SESSION = 0x1002
PTP_CLOSE_SESSION = 0x1003
FENESTRA_OPCODES = frozenset((0x95e0, 0x95e1, 0x95e2, 0x95e3))
STANDARD_OPCODES = frozenset((PTP_GET_DEVICE_INFO, PTP_OPEN_SESSION, PTP_CLOSE_SESSION))
STANDARD_OPCODES_EXTENDED = frozenset(STANDARD_OPCODES | STANDARD_READ_OPS)
HEADER = struct.Struct("<IHHI")
WINUSB_HINT = (
    "Power the camera on, reconnect the USB cable, close apps that may own it, "
    "and confirm Device Manager uses the WinUSB driver for USB\\VID_04B0."
)

_ABANDONED_IO = []


class WinUsbEnumerationError(RuntimeError):
    def __init__(self, kind, message, hint=WINUSB_HINT):
        self.kind = kind
        self.hint = hint
        super().__init__(f"{message}. {hint}")


class WinUsbError(OSError):
    def __init__(self, operation, code=None, message=None):
        self.operation = operation
        self.code = code
        text = message or f"{operation} failed"
        if code is not None:
            text += f": [{code}] {_format_win32_error(code)}"
        super().__init__(text)


class _GUID(c.Structure):
    _fields_ = [
        ("Data1", c.c_uint32),
        ("Data2", c.c_uint16),
        ("Data3", c.c_uint16),
        ("Data4", c.c_ubyte * 8),
    ]


class _SP_DEVICE_INTERFACE_DATA(c.Structure):
    _fields_ = [
        ("cbSize", c.c_uint32),
        ("InterfaceClassGuid", _GUID),
        ("Flags", c.c_uint32),
        ("Reserved", c.c_size_t),
    ]


class _USB_INTERFACE_DESCRIPTOR(c.Structure):
    _fields_ = [
        ("bLength", c.c_ubyte),
        ("bDescriptorType", c.c_ubyte),
        ("bInterfaceNumber", c.c_ubyte),
        ("bAlternateSetting", c.c_ubyte),
        ("bNumEndpoints", c.c_ubyte),
        ("bInterfaceClass", c.c_ubyte),
        ("bInterfaceSubClass", c.c_ubyte),
        ("bInterfaceProtocol", c.c_ubyte),
        ("iInterface", c.c_ubyte),
    ]


class _WINUSB_PIPE_INFORMATION(c.Structure):
    _fields_ = [
        ("PipeType", c.c_uint32),
        ("PipeId", c.c_ubyte),
        ("MaximumPacketSize", c.c_uint16),
        ("Interval", c.c_ubyte),
    ]


class _OVERLAPPED(c.Structure):
    _fields_ = [
        ("Internal", c.c_size_t),
        ("InternalHigh", c.c_size_t),
        ("Offset", c.c_uint32),
        ("OffsetHigh", c.c_uint32),
        ("hEvent", c.c_void_p),
    ]


def _guid(value):
    return _GUID.from_buffer_copy(uuid.UUID(value).bytes_le)


def _format_win32_error(code):
    try:
        return c.FormatError(code).strip()
    except Exception:
        return f"Win32 error {code}"


def _default_last_error():
    getter = getattr(c, "get_last_error", None)
    return getter() if getter is not None else 0


def _load_system_dll(name):
    if sys.platform != "win32":
        raise OSError(f"{name}.dll is available only on Windows")
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        raise OSError("SystemRoot is not set")
    root = Path(system_root) / "System32"
    return c.WinDLL(str(root / f"{name}.dll"), use_last_error=True)


def _prototype(library, name, restype, *argtypes):
    function = getattr(library, name)
    function.restype = restype
    function.argtypes = list(argtypes)


def _configure_setupapi(library):
    _prototype(library, "SetupDiGetClassDevsW", c.c_void_p,
               c.POINTER(_GUID), c.c_wchar_p, c.c_void_p, c.c_uint32)
    _prototype(library, "SetupDiEnumDeviceInterfaces", c.c_int,
               c.c_void_p, c.c_void_p, c.POINTER(_GUID), c.c_uint32,
               c.POINTER(_SP_DEVICE_INTERFACE_DATA))
    _prototype(library, "SetupDiGetDeviceInterfaceDetailW", c.c_int,
               c.c_void_p, c.POINTER(_SP_DEVICE_INTERFACE_DATA), c.c_void_p,
               c.c_uint32, c.POINTER(c.c_uint32), c.c_void_p)
    _prototype(library, "SetupDiDestroyDeviceInfoList", c.c_int, c.c_void_p)


def _configure_kernel32(library):
    _prototype(library, "CreateFileW", c.c_void_p,
               c.c_wchar_p, c.c_uint32, c.c_uint32, c.c_void_p,
               c.c_uint32, c.c_uint32, c.c_void_p)
    _prototype(library, "CloseHandle", c.c_int, c.c_void_p)
    _prototype(library, "CreateEventW", c.c_void_p,
               c.c_void_p, c.c_int, c.c_int, c.c_wchar_p)
    _prototype(library, "ResetEvent", c.c_int, c.c_void_p)
    _prototype(library, "WaitForSingleObject", c.c_uint32, c.c_void_p, c.c_uint32)
    _prototype(library, "GetOverlappedResult", c.c_int,
               c.c_void_p, c.POINTER(_OVERLAPPED), c.POINTER(c.c_uint32), c.c_int)
    _prototype(library, "CancelIoEx", c.c_int,
               c.c_void_p, c.POINTER(_OVERLAPPED))


def _configure_winusb(library):
    _prototype(library, "WinUsb_Initialize", c.c_int,
               c.c_void_p, c.POINTER(c.c_void_p))
    _prototype(library, "WinUsb_Free", None, c.c_void_p)
    _prototype(library, "WinUsb_QueryInterfaceSettings", c.c_int,
               c.c_void_p, c.c_ubyte, c.POINTER(_USB_INTERFACE_DESCRIPTOR))
    _prototype(library, "WinUsb_QueryPipe", c.c_int,
               c.c_void_p, c.c_ubyte, c.c_ubyte,
               c.POINTER(_WINUSB_PIPE_INFORMATION))
    _prototype(library, "WinUsb_ReadPipe", c.c_int,
               c.c_void_p, c.c_ubyte, c.c_void_p, c.c_uint32,
               c.POINTER(c.c_uint32), c.POINTER(_OVERLAPPED))
    _prototype(library, "WinUsb_WritePipe", c.c_int,
               c.c_void_p, c.c_ubyte, c.c_void_p, c.c_uint32,
               c.POINTER(c.c_uint32), c.POINTER(_OVERLAPPED))


class _WinUsbApi:
    def __init__(self, *, setupapi=None, kernel32=None, winusb=None,
                 full=True, last_error=None):
        self.last_error = last_error or _default_last_error
        self.setupapi = setupapi or _load_system_dll("setupapi")
        _configure_setupapi(self.setupapi)
        self.kernel32 = kernel32
        self.winusb = winusb
        if full:
            self.kernel32 = self.kernel32 or _load_system_dll("kernel32")
            self.winusb = self.winusb or _load_system_dll("winusb")
            _configure_kernel32(self.kernel32)
            _configure_winusb(self.winusb)


def _valid_handle(handle):
    return handle not in (None, 0, INVALID_HANDLE_VALUE)


def _winusb_dll_available():
    if sys.platform != "win32":
        return False
    try:
        _load_system_dll("winusb")
        return True
    except OSError:
        return False


def _detail_cb_size():
    return 8 if c.sizeof(c.c_void_p) == 8 else 6


def _decode_detail_path(buffer, offset):
    raw = buffer.raw[offset:]
    for index in range(0, len(raw) - 1, 2):
        if raw[index:index + 2] == b"\0\0":
            if index == 0:
                raise ValueError("empty USB device interface path")
            return raw[:index].decode("utf-16-le", errors="strict")
    raise ValueError("unterminated USB device interface path")


def enumerate_winusb_interfaces(api=None):
    """Enumerate USB device interface paths without opening any device."""
    if api is None:
        if sys.platform != "win32":
            raise WinUsbEnumerationError(
                "unsupported_platform",
                "Windows WinUSB enumeration is only available on Windows",
                "Run this diagnostic on Windows, or use PyUSB on Linux/macOS.")
        try:
            api = _WinUsbApi(full=False)
        except OSError as error:
            raise WinUsbEnumerationError(
                "loader", f"cannot load setupapi.dll: {error}") from error
    setupapi = api.setupapi
    try:
        guid = _guid(GUID_DEVINTERFACE_USB_DEVICE)
        device_set = setupapi.SetupDiGetClassDevsW(
            c.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
        if not _valid_handle(device_set):
            code = api.last_error()
            raise WinUsbEnumerationError(
                "class_devs",
                f"SetupDiGetClassDevsW failed with Win32 error {code}: "
                f"{_format_win32_error(code)}")
        paths = []
        try:
            for index in range(4096):
                interface = _SP_DEVICE_INTERFACE_DATA()
                interface.cbSize = c.sizeof(interface)
                if not setupapi.SetupDiEnumDeviceInterfaces(
                        device_set, None, c.byref(guid), index, c.byref(interface)):
                    code = api.last_error()
                    if code == ERROR_NO_MORE_ITEMS:
                        return paths
                    raise WinUsbEnumerationError(
                        "enum_interfaces",
                        "SetupDiEnumDeviceInterfaces failed with Win32 error "
                        f"{code}: {_format_win32_error(code)}")
                for _ in range(3):
                    required = c.c_uint32()
                    setupapi.SetupDiGetDeviceInterfaceDetailW(
                        device_set, c.byref(interface), None, 0,
                        c.byref(required), None)
                    if not required.value:
                        code = api.last_error()
                        raise WinUsbEnumerationError(
                            "detail_size",
                            "SetupDiGetDeviceInterfaceDetailW returned no size "
                            f"(Win32 error {code})")
                    if required.value > 65536:
                        raise WinUsbEnumerationError(
                            "detail_size",
                            f"USB interface detail size {required.value} exceeds bound")
                    buffer = c.create_string_buffer(required.value)
                    c.c_uint32.from_buffer(buffer).value = _detail_cb_size()
                    if setupapi.SetupDiGetDeviceInterfaceDetailW(
                            device_set, c.byref(interface), buffer, required.value,
                            None, None):
                        try:
                            path = _decode_detail_path(buffer, c.sizeof(c.c_uint32))
                        except ValueError as error:
                            raise WinUsbEnumerationError(
                                "detail_path", f"invalid USB interface detail: {error}") from error
                        paths.append(path)
                        break
                    code = api.last_error()
                    if code != ERROR_INSUFFICIENT_BUFFER:
                        raise WinUsbEnumerationError(
                            "detail_read",
                            "SetupDiGetDeviceInterfaceDetailW failed with Win32 "
                            f"error {code}: {_format_win32_error(code)}")
                else:
                    raise WinUsbEnumerationError(
                        "buffer_size",
                        "USB interface detail kept changing while it was enumerated")
            raise WinUsbEnumerationError(
                "interface_limit", "USB interface enumeration exceeded 4096 entries")
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(device_set)
    except WinUsbEnumerationError:
        raise
    except Exception as error:
        raise WinUsbEnumerationError(
            "api", f"USB device-interface enumeration failed: {error}") from error


def _path_identity(path):
    upper = path.upper()
    marker = "VID_"
    vid = pid = None
    start = upper.find(marker)
    if start >= 0 and start + 8 <= len(upper):
        vid = upper[start + 4:start + 8]
    marker = "PID_"
    start = upper.find(marker)
    if start >= 0 and start + 8 <= len(upper):
        pid = upper[start + 4:start + 8]
    return {"path": path, "vid": vid, "pid": pid, "nikon": nikon_interface(path)}


def classify_winusb_interfaces(paths):
    interfaces = [_path_identity(str(path)) for path in paths]
    hints = []
    if not interfaces:
        hints.append("No Windows USB device interfaces were found. " + WINUSB_HINT)
    elif not any(item["nikon"] for item in interfaces):
        hints.append(
            "Windows USB device interfaces exist, but none has Nikon VID_04B0. "
            "Reconnect the camera or check its USB/PTP mode.")
    return {
        "interfaces": interfaces,
        "total_interfaces": len(interfaces),
        "nikon_interfaces": sum(1 for item in interfaces if item["nikon"]),
        "hints": hints,
    }


def diagnose_winusb(*, serial=None, device_index=None, paths=None,
                    winusb_available=None, api=None):
    """Return a JSON-safe WinUSB enumeration report without opening a device."""
    if serial is not None and device_index is not None:
        raise ValueError("specify at most one of serial or device_index")
    if device_index is not None and (type(device_index) is not int or device_index < 0):
        raise ValueError("device_index must be a non-negative integer")
    available = _winusb_dll_available() if winusb_available is None else bool(winusb_available)
    report = {
        "platform": sys.platform,
        "bus": "WinUSB",
        "supported": sys.platform == "win32",
        "interface_guid": GUID_DEVINTERFACE_USB_DEVICE,
        "winusb_dll_available": available,
        "interfaces": [],
        "total_interfaces": 0,
        "nikon_interfaces": 0,
        "selected": None,
        "selection_error": None,
        "hints": [],
        "ready": False,
    }
    if paths is None:
        if sys.platform != "win32":
            report["hints"].append(
                "WinUSB PTP transport is Windows-only; Linux/macOS use PyUSB.")
            return report
        try:
            paths = enumerate_winusb_interfaces(api=api)
        except WinUsbEnumerationError as error:
            report.update(error=str(error), error_kind=error.kind, hints=[error.hint])
            return report
    report.update(classify_winusb_interfaces(paths))
    if not available:
        report["hints"].append(
            "winusb.dll is unavailable; Windows WinUSB transport cannot open.")
    matches = [item["path"] for item in report["interfaces"] if item["nikon"]]
    if matches:
        try:
            report["selected"] = WinUsbPtp.select_match(
                matches, serial=serial, device_index=device_index)
        except (RuntimeError, ValueError) as error:
            report["selection_error"] = str(error)
            report["hints"].append(
                str(error) + ". Pass --serial <part-of-serial> or --device-index <N>.")
    report["ready"] = bool(report["selected"]) and available
    return report


class WinUsbPtp:
    def __init__(self, timeout_ms=5000, profile="auto", *, serial=None,
                 device_index=None, read_chunk=4096, api=None):
        if not 1 <= timeout_ms <= 300000:
            raise ValueError("WinUSB timeout 1..300000 ms")
        if not (512 <= read_chunk <= 65536 and read_chunk % 512 == 0):
            raise ValueError("WinUSB read chunk 512..65536 (512B aligned)")
        if serial is not None and device_index is not None:
            raise ValueError("specify at most one of serial or device_index")
        if device_index is not None and (type(device_index) is not int or device_index < 0):
            raise ValueError("device_index must be a non-negative integer")
        self.timeout_ms = timeout_ms
        self.expected_profile = check_profile(profile)
        self.serial = serial
        self.device_index = device_index
        self.read_chunk = read_chunk
        self.api = api
        self.path = None
        self.identity = None
        self.profile = None
        self.interface = None
        self.alternate = None
        self.ep_in = self.ep_out = None
        self.packet_in = self.packet_out = None
        self.file_handle = None
        self.event_handle = None
        self.winusb_handle = None
        self.opened = False
        self.tainted = False
        self.tid = 0
        self.session_id = None
        self.buffer = bytearray()

    @staticmethod
    def select_match(matches, *, serial=None, device_index=None):
        if not matches:
            raise NoUsbDevice("no Nikon WinUSB device found")
        if serial is not None:
            needle = str(serial).strip().lower()
            if not needle:
                raise ValueError("serial selector must not be empty")
            found = [match for match in matches if needle in match.lower()]
            if len(found) != 1:
                raise RuntimeError(
                    f"expected one Nikon WinUSB device matching serial {serial!r} "
                    f"(found {len(found)} of {len(matches)})")
            return found[0]
        if device_index is not None:
            if not 0 <= device_index < len(matches):
                raise RuntimeError(
                    f"Nikon WinUSB device index {device_index} out of range "
                    f"(found {len(matches)})")
            return matches[device_index]
        if len(matches) != 1:
            raise RuntimeError(
                f"expected one Nikon WinUSB device (found {len(matches)}; "
                "pass --serial or --device-index)")
        return matches[0]

    def __enter__(self):
        if self.api is None:
            if sys.platform != "win32":
                raise RuntimeError("Windows WinUSB transport requires Windows")
            self.api = _WinUsbApi()
        try:
            paths = enumerate_winusb_interfaces(api=self.api)
            matches = [path for path in paths if nikon_interface(path)]
            self.path = self.select_match(
                matches, serial=self.serial, device_index=self.device_index)
            self._open_device(self.path)
            self._discover_pipes()
            info = device_info(self._exchange(
                PTP_GET_DEVICE_INFO, (), None, 65536, 0, STANDARD_OPCODES))
            if info["manufacturer"].strip().lower() not in ("nikon", "nikon corporation"):
                raise ValueError("expected Nikon manufacturer")
            self.identity = info
            self.profile = identify(info["model"], info["version"], self.expected_profile)
            self.session_id = secrets.randbelow(0xFFFFFFFF) + 1
            self._exchange(
                PTP_OPEN_SESSION, (self.session_id,), None, 0, 0, STANDARD_OPCODES)
            self.opened = True
            return self
        except BaseException:
            try:
                self.close()
            except Exception:
                pass
            raise

    def _open_device(self, path):
        kernel32 = self.api.kernel32
        file_handle = kernel32.CreateFileW(
            path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
            None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OVERLAPPED, None)
        if not _valid_handle(file_handle):
            raise WinUsbError(
                "CreateFileW", self.api.last_error(),
                "cannot open WinUSB device interface; confirm Windows binds this "
                "Nikon camera to WinUSB")
        event_handle = None
        interface_handle = c.c_void_p()
        try:
            event_handle = kernel32.CreateEventW(None, 1, 0, None)
            if not _valid_handle(event_handle):
                raise WinUsbError("CreateEventW", self.api.last_error())
            if not self.api.winusb.WinUsb_Initialize(file_handle, c.byref(interface_handle)):
                raise WinUsbError(
                    "WinUsb_Initialize", self.api.last_error(),
                    "WinUsb_Initialize failed; confirm the camera driver service is WinUSB")
            if not interface_handle.value:
                raise WinUsbError("WinUsb_Initialize", message="WinUSB returned a null handle")
        except BaseException:
            if interface_handle.value:
                self.api.winusb.WinUsb_Free(interface_handle.value)
            if _valid_handle(event_handle):
                kernel32.CloseHandle(event_handle)
            kernel32.CloseHandle(file_handle)
            raise
        self.file_handle = file_handle
        self.event_handle = event_handle
        self.winusb_handle = interface_handle.value

    def _discover_pipes(self):
        descriptor = _USB_INTERFACE_DESCRIPTOR()
        if not self.api.winusb.WinUsb_QueryInterfaceSettings(
                self.winusb_handle, 0, c.byref(descriptor)):
            raise WinUsbError("WinUsb_QueryInterfaceSettings", self.api.last_error())
        if descriptor.bLength < 9 or (
                descriptor.bInterfaceClass,
                descriptor.bInterfaceSubClass,
                descriptor.bInterfaceProtocol) != (6, 1, 1):
            raise RuntimeError("WinUSB interface is not Still Image/PTP (6/1/1)")
        if not descriptor.bNumEndpoints:
            raise RuntimeError("WinUSB PTP interface has no endpoints")
        incoming = []
        outgoing = []
        for index in range(descriptor.bNumEndpoints):
            pipe = _WINUSB_PIPE_INFORMATION()
            if not self.api.winusb.WinUsb_QueryPipe(
                    self.winusb_handle, descriptor.bAlternateSetting,
                    index, c.byref(pipe)):
                raise WinUsbError("WinUsb_QueryPipe", self.api.last_error())
            if pipe.PipeType != PIPE_TYPE_BULK:
                continue
            if pipe.PipeId & 0x80:
                incoming.append((pipe.PipeId, pipe.MaximumPacketSize))
            else:
                outgoing.append((pipe.PipeId, pipe.MaximumPacketSize))
        if len(incoming) != 1 or len(outgoing) != 1:
            raise RuntimeError("PTP bulk endpoint topology differs")
        self.ep_in, self.packet_in = incoming[0]
        self.ep_out, self.packet_out = outgoing[0]
        if self.packet_in not in (64, 512, 1024) or self.packet_out not in (64, 512, 1024):
            raise RuntimeError("unsupported USB bulk packet size")
        if self.read_chunk % self.packet_in:
            raise ValueError("WinUSB read chunk must be a multiple of Bulk IN packet size")
        self.interface = descriptor.bInterfaceNumber
        self.alternate = descriptor.bAlternateSetting

    def _milliseconds(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("PTP transaction deadline; no replay")
        return max(1, int(remaining * 1000))

    def _io(self, operation, function, pipe, buffer, length, deadline):
        kernel32 = self.api.kernel32
        timeout = self._milliseconds(deadline)
        if not kernel32.ResetEvent(self.event_handle):
            raise WinUsbError("ResetEvent", self.api.last_error())
        overlapped = _OVERLAPPED()
        overlapped.hEvent = self.event_handle
        transferred = c.c_uint32()
        completed = function(
            self.winusb_handle, pipe, buffer, length,
            c.byref(transferred), c.byref(overlapped))
        if completed:
            return transferred.value
        code = self.api.last_error()
        if code != ERROR_IO_PENDING:
            raise WinUsbError(operation, code, f"{operation} failed")
        wait = kernel32.WaitForSingleObject(self.event_handle, timeout)
        if wait == WAIT_OBJECT_0:
            if not kernel32.GetOverlappedResult(
                    self.file_handle, c.byref(overlapped),
                    c.byref(transferred), 0):
                raise WinUsbError(operation, self.api.last_error(),
                                  f"GetOverlappedResult failed during {operation}")
            return transferred.value
        kernel32.CancelIoEx(self.file_handle, c.byref(overlapped))
        cancel_wait = kernel32.WaitForSingleObject(self.event_handle, 5000)
        if cancel_wait == WAIT_OBJECT_0:
            kernel32.GetOverlappedResult(
                self.file_handle, c.byref(overlapped), c.byref(transferred), 0)
        else:
            # shortcut: keep a rare uncancelled buffer alive until process exit
            # so the kernel cannot complete into recycled Python memory.
            _ABANDONED_IO.append((overlapped, buffer))
        if wait == WAIT_TIMEOUT:
            raise TimeoutError(f"WinUSB {operation} timed out; transaction uncertain")
        raise WinUsbError(operation, wait,
                          f"WaitForSingleObject returned 0x{wait:08x}")

    def _read_pipe(self, deadline):
        buffer = c.create_string_buffer(self.read_chunk)
        count = self._io(
            "WinUsb_ReadPipe", self.api.winusb.WinUsb_ReadPipe, self.ep_in,
            c.cast(buffer, c.c_void_p), self.read_chunk, deadline)
        if count > self.read_chunk:
            raise ValueError("WinUSB read exceeded requested buffer")
        return buffer.raw[:count]

    def _write_pipe(self, data, deadline):
        if data:
            buffer = c.create_string_buffer(bytes(data), len(data))
            pointer = c.cast(buffer, c.c_void_p)
        else:
            buffer = None
            pointer = None
        count = self._io(
            "WinUsb_WritePipe", self.api.winusb.WinUsb_WritePipe, self.ep_out,
            pointer, len(data), deadline)
        if count != len(data):
            raise OSError(
                f"short WinUSB write ({count} of {len(data)}); "
                "uncertain transaction retained, no replay")

    def _send(self, kind, code, tid, payload, deadline):
        raw = HEADER.pack(12 + len(payload), kind, code, tid) + payload
        self._write_pipe(raw, deadline)
        if kind == 2 and len(raw) % self.packet_out == 0:
            self._write_pipe(b"", deadline)

    def _container(self, tid, maximum, deadline):
        def fill(count):
            while len(self.buffer) < count:
                part = self._read_pipe(deadline)
                if not part:
                    continue
                self.buffer.extend(part)
        fill(12)
        length, kind, code, transaction = HEADER.unpack_from(self.buffer)
        limit = maximum + 12 if kind == 2 else 32
        if length < 12 or length > limit or kind not in (2, 3) or transaction != tid:
            raise ValueError("PTP container identity/type/length differs")
        fill(length)
        payload = bytes(memoryview(self.buffer)[12:length])
        del self.buffer[:length]
        if kind == 3 and len(payload) % 4:
            raise ValueError("PTP response parameter alignment")
        return kind, code, payload

    def _exchange(self, opcode, params, payload, maximum, tid, allowed):
        if opcode not in allowed:
            raise ValueError(f"PTP opcode 0x{opcode:04x} is not permitted")
        if self.winusb_handle is None or self.tainted:
            raise RuntimeError("WinUSB transport closed or uncertain")
        deadline = time.monotonic() + self.timeout_ms / 1000
        try:
            command = struct.pack("<" + "I" * len(params), *params) if params else b""
            self._send(1, opcode, tid, command, deadline)
            if payload is not None:
                self._send(2, opcode, tid, bytes(payload), deadline)
            kind, code, data = self._container(tid, maximum, deadline)
            if kind == 2:
                if payload is not None or not maximum or code != opcode:
                    raise ValueError("unexpected PTP data phase")
                response_kind, code, _ = self._container(tid, 0, deadline)
                if response_kind != 3:
                    raise ValueError("PTP response missing")
            else:
                data = None
            if self.buffer:
                raise ValueError("unsolicited bulk container after response")
            if code != 0x2001:
                raise PtpError(code)
            if maximum and data is None:
                raise ValueError("PTP successful read missing data")
            return data if data is not None else b""
        except PtpError:
            raise
        except BaseException:
            self.tainted = True
            raise

    def transfer(self, opcode, params, payload, maximum):
        if not self.opened:
            raise RuntimeError("PTP session not open")
        params = validate_transfer(opcode, params, payload, maximum)
        if self.tid == 0xFFFFFFFE:
            raise RuntimeError("PTP transaction IDs exhausted; reopen")
        self.tid += 1
        return self._exchange(
            opcode, params, payload, maximum, self.tid, FENESTRA_OPCODES)

    def read(self, opcode, params, maximum):
        return self.transfer(opcode, params, None, maximum)

    def write(self, opcode, params, payload):
        self.transfer(opcode, params, payload, 0)

    def standard(self, opcode, params=(), payload=None, maximum=4096):
        if opcode not in STANDARD_READ_OPS or payload is not None:
            raise ValueError("only bounded standard PTP read operations are allowed")
        if not self.opened or self.tainted:
            raise RuntimeError("PTP session not open")
        if type(maximum) is not int or not 1 <= maximum <= MAX_STANDARD_OBJECT:
            raise ValueError("standard PTP read maximum differs")
        if len(params) > 5 or any(type(n) is not int or not 0 <= n < 1 << 32 for n in params):
            raise ValueError("standard PTP parameters differ")
        if self.tid == 0xFFFFFFFE:
            raise RuntimeError("PTP transaction IDs exhausted; reopen")
        self.tid += 1
        return self._exchange(opcode, tuple(params), None, maximum, self.tid,
                              STANDARD_OPCODES_EXTENDED)

    def _release_handles(self):
        api = self.api
        try:
            if self.winusb_handle is not None and api is not None and api.winusb is not None:
                api.winusb.WinUsb_Free(self.winusb_handle)
        finally:
            self.winusb_handle = None
            try:
                if self.file_handle is not None and api is not None and api.kernel32 is not None:
                    api.kernel32.CloseHandle(self.file_handle)
            finally:
                self.file_handle = None
                try:
                    if self.event_handle is not None and api is not None and api.kernel32 is not None:
                        api.kernel32.CloseHandle(self.event_handle)
                finally:
                    self.event_handle = None
                    self.buffer.clear()

    def close(self):
        try:
            if self.opened and not self.tainted and self.winusb_handle is not None:
                if self.tid < 0xFFFFFFFE:
                    self.tid += 1
                    self._exchange(
                        PTP_CLOSE_SESSION, (), None, 0, self.tid, STANDARD_OPCODES)
        finally:
            self.opened = False
            self._release_handles()

    def __exit__(self, kind, *args):
        try:
            self.close()
        except Exception:
            if kind is None:
                raise
