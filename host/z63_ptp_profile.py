"""Pinned Nikon Z6III C2.01 stock PTP preimages and fail-closed checks."""
from pathlib import Path
import hashlib
import os
import struct

APPLICATION_BYTES = 88830365
APPLICATION_SHA256 = os.environ.get("FENESTRA_C201_IMAGE_SHA256")
APPLICATION_BASE = 0x40160000

# Entry points replaced by the C2.01 Port's 24-byte routing veneers.
HOOKS = (
    ("lookup", 0x40830CE4, 16,
     "e7a0eaaf88320d5ef968d15c8dc951f897a1eb0710b84ff341da5f9a633c8e7c"),
    ("session", 0x4082F8DC, 16,
     "16af5555c915553621fbc027032c6a295e86d76ea60ee7aa3c15122e251e6d20"),
    ("operations", 0x40363BB4, 16,
     "0b5edb347f954483ab00f9ef40d860b249ac4f7ec3aaa1c23a169c9fbfb513e6"),
)

# Unmodified callbacks consumed through FxNativePtpProfile.
CALLBACKS = {
    "payload": (0x40831300, 16,
                "4bf0d5929cf7585759315d760e9cc2ffdcecd4d286cd895946c6ea790b8be892"),
    "capacity": (0x4083133C, 8,
                 "e7faac6675aa155fee654b059e50adb7f4436b1f67906ac00edd187decebb138"),
    "incoming": (0x408313E4, 8,
                 "c97468c646b68f998803e298ac602e1ab354727f5b2a5208b55f1780dcc807a7"),
    "response": (0x408313F0, 16,
                 "55eca13144a775733578609eb8c07992a8179dff19321fafb2bb0c2253e42b1d"),
    "send": (0x408316C0, 16,
             "b06d974d4768a724878aab443d55dd8893191c505357142cc14b4bd94fd3b90b"),
}

# Exact caller sites prove which callbacks implement the ABI used by native_ptp.c.
CALL_SITES = (
    ("dispatch_to_lookup", 0x40831114, 0x40830CE4, "b"),
    ("session_caller", 0x4084FF20, 0x4082F8DC, "bl"),
    ("operations_caller", 0x4083AFC4, 0x40363BB4, "bl"),
    ("payload_caller", 0x40830FA0, 0x40831300, "bl"),
    ("capacity_caller", 0x40830FA8, 0x4083133C, "bl"),
    ("incoming_caller", 0x40830E50, 0x408313E4, "bl"),
    ("response_caller", 0x408311BC, 0x408313F0, "bl"),
    ("send_caller", 0x40833A74, 0x408316C0, "bl"),
)

# Words checked again at runtime. None overlaps a hooked 16-byte entry window.
RUNTIME_WORDS = (
    (0x40831300, 0xD29B8D08), (0x40831304, 0xF2A095E8),
    (0x40831308, 0xF2C00148), (0x4083130C, 0xF2E00008),
    (0x40831310, 0xF9400108), (0x40831314, 0x91003100),
    (0x40831318, 0xD65F03C0),
    (0x4083133C, 0x321D47E0), (0x40831340, 0xD65F03C0),
    (0x408313E4, 0x17EC9A08), (0x408313E8, 0x17EC9A19),
    (0x408313F0, 0xF81B0FFE), (0x408313F4, 0xA90167FA),
    (0x408313F8, 0xA9025FF8), (0x408313FC, 0xA90357F6),
    (0x408316C0, 0xF81D0FFE), (0x408316C4, 0xA90157F6),
    (0x408316C8, 0xA9024FF4), (0x408316CC, 0xD29B8D08),
    (0x40830CF4, 0xF9400128), (0x40830CF8, 0xB4000088),
    (0x40830CFC, 0xB940010A), (0x40830D00, 0x6B00015F),
    (0x4082F8EC, 0xB9400109), (0x4082F8F0, 0xB9000100),
    (0x4082F8F4, 0x6B00013F), (0x4082F8F8, 0x54000041),
    (0x40363BC4, 0xAA0003F5), (0x40363BC8, 0xAA0203E0),
    (0x40363BCC, 0x52800041), (0x40363BD0, 0xAA0203F3),
    (0x4083AD7C, 0xD29C5E14), (0x4083AD9C, 0x52804002),
    (0x4083ADB0, 0x6F00E400), (0x4083AE58, 0xD101C3FF),
)

PTP_SESSION_ADDRESS = 0xA04AFDA4C
PTP_OPERATIONS_ADDRESS = 0xA04AFE2F0
PTP_OPERATIONS_CAPACITY = 0x200
PTP_PAYLOAD_ADDRESS = 0x40831300
PTP_CAPACITY_ADDRESS = 0x4083133C
PTP_INCOMING_ADDRESS = 0x408313E4
PTP_RESPONSE_ADDRESS = 0x408313F0
PTP_SEND_ADDRESS = 0x408316C0


def _branch_target(word, site):
    if word >> 26 not in (0x05, 0x25):
        raise ValueError(f"not an AArch64 B/BL at {site:#x}")
    immediate = word & 0x03FFFFFF
    if immediate & 0x02000000:
        immediate -= 0x04000000
    return (site + (immediate << 2)) & 0xFFFFFFFFFFFFFFFF


def verify(original, *, complete=True):
    """Verify the exact stock image or a supplied callback window set.

    Complete verification is the build gate. Runtime verification checks the
    same immutable callback and continuation words before enabling PTP.
    """
    digest = hashlib.sha256(original).hexdigest()
    if complete:
        if len(original) != APPLICATION_BYTES:
            raise ValueError(f"Z6III C2.01 EG size differs: {len(original)}")
        if APPLICATION_SHA256 and digest != APPLICATION_SHA256:
            raise ValueError("Z6III C2.01 EG SHA-256 differs")
    def window(address, length):
        offset = address - APPLICATION_BASE
        if offset < 0 or offset + length > len(original):
            raise ValueError(f"PTP window outside image: {address:#x}+{length:#x}")
        return original[offset:offset + length]

    hooks = []
    for name, address, length, digest in HOOKS:
        if hashlib.sha256(window(address, length)).hexdigest() != digest:
            raise ValueError(f"Z6III C2.01 PTP {name} preimage differs at {address:#x}")
        hooks.append({"name": name, "address": hex(address), "length": length,
                      "sha256": digest})
    callbacks = {}
    for name, (address, length, digest) in CALLBACKS.items():
        if hashlib.sha256(window(address, length)).hexdigest() != digest:
            raise ValueError(f"Z6III C2.01 PTP {name} callback differs at {address:#x}")
        callbacks[name] = {"address": hex(address), "length": length, "sha256": digest}
    for name, site, target, kind in CALL_SITES:
        word = struct.unpack("<I", window(site, 4))[0]
        expected_kind = 0x25 if kind == "bl" else 0x05
        if word >> 26 != expected_kind or _branch_target(word, site) != target:
            raise ValueError(f"Z6III C2.01 PTP {name} differs at {site:#x}")
    for address, expected in RUNTIME_WORDS:
        actual = struct.unpack("<I", window(address, 4))[0]
        if actual != expected:
            raise ValueError(
                f"Z6III C2.01 PTP instruction differs at {address:#x}: "
                f"{actual:#010x} != {expected:#010x}")
    return {
        "application_sha256": APPLICATION_SHA256 or digest,
        "hooks": hooks,
        "callbacks": callbacks,
        "operations_address": hex(PTP_OPERATIONS_ADDRESS),
        "operations_capacity": PTP_OPERATIONS_CAPACITY,
        "session_address": hex(PTP_SESSION_ADDRESS),
        "runtime_words": len(RUNTIME_WORDS),
        "fail_closed": True,
    }


def load(path):
    original = Path(path).read_bytes()
    report = verify(original)
    return original, report
