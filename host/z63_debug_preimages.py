"""Pinned C2.01 stock windows used by the controlled debug bridge.

The remote-key path calls the stock key-input enqueue function plus the GUI
event_group/event_set pair. Their entry windows and native setters are hashed
at build time and their first instruction words are checked again before every
PTP debug request.
Rows outside stage-6 mapped EG/DDR are classified deferred + host-verified
(flags 0x3) by the shared item51 preimage policy.
"""
from hashlib import sha256
import os
import struct

from z63_item51_preimages import window_flags

BASE = 0x40160000
IMAGE_BYTES = 88830365
IMAGE_SHA256 = os.environ.get("FENESTRA_C201_IMAGE_SHA256")

WINDOWS = (
    ("remote.event_group", 0x403EDDF0, 16,
     "0a9ee1b23cfd2f4eefbcff0483001ac1eb021c24e811f08b0477eaa50a4b8584"),
    ("remote.event_set", 0x403EDEBC, 16,
     "c16dbca81a33999541c86ab6fbfcaf9d02ff146fbac57b8ffca628a3ea09f7ea"),
    ("remote.event_set_dispatch", 0x40D325A0, 60,
     "b245ce6bc27f95a7a76ec5fff93884c5eee99927113a1d617109ab80dcf90a7e"),
    ("remote.event_set_native", 0x4017FFC4, 32,
     "c9760d5341f41a8b0175ce94fd5de6cbdc6db94e18ff50ec96227d9343122a82"),
    ("remote.event_set_irq_native", 0x40180184, 32,
     "c9760d5341f41a8b0175ce94fd5de6cbdc6db94e18ff50ec96227d9343122a82"),
    ("remote.key_enqueue", 0x403F903C, 16,
     "01d21dd84c45f826f89d5746a9bf3478923640c4f490181ff752b3a1b6862202"),
)

RUNTIME_CHECKS = (
    (0x403EDDF0, 0xD281B500), (0x403EDDF4, 0xF2A06840),
    (0x403EDDF8, 0xF2C00140), (0x403EDDFC, 0xF2E00000),
    (0x403EDEBC, 0xF9400000), (0x403EDEC0, 0xB4000040),
    (0x403EDEC4, 0x142511B7), (0x403EDEC8, 0xD65F03C0),
    (0x40D325A0, 0xF81E0FFE), (0x40D325A4, 0xA9014FF4),
    (0x40D325A8, 0x2A0103F3), (0x40D325AC, 0xAA0003F4),
    (0x4017FFC4, 0xA9BC67FE), (0x4017FFC8, 0xA9015FF8),
    (0x4017FFCC, 0xA90257F6), (0x4017FFD0, 0xA9034FF4),
    (0x40180184, 0xA9BC67FE), (0x40180188, 0xA9015FF8),
    (0x4018018C, 0xA90257F6), (0x40180190, 0xA9034FF4),
    (0x403F903C, 0xA9BC7BFD), (0x403F9040, 0xA9015FF8),
    (0x403F9044, 0xA90257F6), (0x403F9048, 0xA9034FF4),
)

def verify(original):
    if len(original) != IMAGE_BYTES:
        raise ValueError(f"Z6III C2.01 EG size differs: {len(original)}")
    digest = sha256(original).hexdigest()
    if IMAGE_SHA256 and digest != IMAGE_SHA256:
        raise ValueError("Z6III C2.01 EG SHA-256 differs")

    windows = []
    for name, address, size, digest in WINDOWS:
        start = address - BASE
        if start < 0 or start + size > len(original):
            raise ValueError(f"{name} outside EG: {address:#x}+{size:#x}")
        actual = sha256(original[start:start + size]).hexdigest()
        if actual != digest:
            raise ValueError(f"{name} preimage differs at {address:#x}+{size:#x}")
        windows.append({"name": name, "address": hex(address), "length": size,
                        "sha256": digest, "flags": window_flags(address, size)})
    for address, expected in RUNTIME_CHECKS:
        start = address - BASE
        if start < 0 or start + 4 > len(original):
            raise ValueError(f"runtime word outside EG: {address:#x}")
        actual = struct.unpack_from("<I", original, start)[0]
        if actual != expected:
            raise ValueError(
                f"debug instruction differs at {address:#x}: "
                f"{actual:#010x} != {expected:#010x}")
    return {
        "application_sha256": IMAGE_SHA256 or digest,
        "windows": windows,
        "runtime_words": len(RUNTIME_CHECKS),
        "fail_closed": True,
    }


def rows(original):
    verify(original)
    return [(name, address, size, bytes.fromhex(digest))
            for name, address, size, digest in WINDOWS]
