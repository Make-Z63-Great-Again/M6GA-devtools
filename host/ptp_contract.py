"""Shared host identities and existing FXP2 transaction bounds; no device access."""
from pathlib import Path
import re
import struct
import sys

_HOST_DIR = str(Path(__file__).resolve().parent)
if _HOST_DIR not in sys.path:
    sys.path.insert(0, _HOST_DIR)
from platform_profiles import PROFILES as _TARGET_PROFILES

PROFILES = {
    name: cfg['ptp_identity']
    for name, cfg in _TARGET_PROFILES.items()
    if 'ptp_identity' in cfg
}


class NoUsbDevice(RuntimeError):
    """Enumeration found no Nikon device before any session or transaction."""


def check_profile(profile):
    if profile not in ('auto', *PROFILES):
        allowed = ', '.join(('auto', *PROFILES))
        raise ValueError(f'PTP profile must be one of: {allowed}')
    return profile


def identify(model, version, profile='auto'):
    check_profile(profile)
    for name, (models, versions) in PROFILES.items():
        if model in models and version in versions and profile in ('auto', name):
            return name
    raise ValueError('PTP model/firmware differs from the selected Fenestra profile')


def nikon_interface(path):
    # Do not guess Z9's product ID from another model. WPD properties and FXP2
    # metadata establish the model/version after opening the single Nikon path.
    return bool(re.search(r'VID_04B0&PID_[0-9A-F]{4}(?:[&#\\]|$)', path.upper()))


def device_info(raw):
    """Bounded PTP DeviceInfo dataset parser, including UTF-16 code units."""
    offset = 0

    def take(n):
        nonlocal offset
        if n < 0 or n > len(raw) - offset:
            raise ValueError('truncated DeviceInfo')
        value = raw[offset:offset + n]
        offset += n
        return value

    def string():
        n = take(1)[0]
        if not n:
            return ''
        value = take(n * 2)
        if value[-2:] != b'\0\0':
            raise ValueError('DeviceInfo string terminator')
        return value[:-2].decode('utf-16-le', errors='strict')

    take(8)  # StandardVersion, VendorExtensionID, VendorExtensionVersion
    string()
    take(2)  # VendorExtensionDesc, FunctionalMode
    arrays = []
    for _ in range(5):
        n = struct.unpack('<I', take(4))[0]
        if n > 4096:
            raise ValueError('oversized DeviceInfo array')
        arrays.append(struct.unpack('<' + 'H' * n, take(n * 2)))
    manufacturer, model, version, serial = (string() for _ in range(4))
    if offset != len(raw):
        raise ValueError('DeviceInfo trailing bytes')
    return dict(
        manufacturer=manufacturer, model=model, version=version,
        serial=serial, operations=arrays[0])


MAX_PAYLOAD_UPPER = 262144
MAX_FRAME = MAX_PAYLOAD_UPPER + 32


def validate_transfer(opcode, params, payload, maximum):
    params = tuple(params)
    if (not isinstance(opcode, int) or len(params) > 5 or
            any(type(n) is not int or not 0 <= n < 1 << 32 for n in params)):
        raise ValueError('PTP parameters')
    if payload is not None:
        if opcode != 0x95e1 or maximum != 0 or not 32 <= len(payload) <= MAX_FRAME:
            raise ValueError('invalid Fenestra submit')
    elif (opcode not in (0x95e0, 0x95e2, 0x95e3) or
          type(maximum) is not int or not 1 <= maximum <= MAX_FRAME):
        raise ValueError('invalid Fenestra read')
    return params
