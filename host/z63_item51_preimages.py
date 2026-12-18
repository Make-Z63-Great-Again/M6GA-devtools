"""Pinned C2.01 preimages for the Item 51 native-menu/video slice.

Every runtime hook or stock table this feature consumes is pinned here.  The
Port installer hashes these windows before it commits any route; a mismatch
aborts installation with FX_INTEGRITY.  The addresses came from independent
disassembly of the unmodified C2.01 image, not from z63patch.
"""
from hashlib import sha256
import os
import struct

BASE = 0x40160000
STAGE6_SAFE_BEGIN = 0x41800000
STAGE6_SAFE_END = 0x451F9000  # 0x41800000-0x451f8fff inclusive
STAGE6_DDR_BEGIN = 0xA00000000
STAGE6_DDR_END = 0xA40000000
FX_Z63_PREIMAGE_DEFERRED = 1
FX_Z63_PREIMAGE_HOST_VERIFIED = 2
DATA_VA = 0xA02808000
DATA_OFFSET = 0x5095000
IMAGE_SHA256 = os.environ.get("FENESTRA_C201_IMAGE_SHA256")

# (name, virtual address, byte length, SHA-256 of the unmodified image bytes)
WINDOWS = (
    ("menu.page", 0x403edb18, 0x34, "00bc14103c5f91003185846a0eaaafa473b32de86fe2948b4707f8b833532204"),
    ("menu.text", 0x40339f30, 0x6C, "366c1a304e32e745c6f2641d084d2c334960f26e895eb9b35d98a02f863af2ce"),
    ("menu.navigate", 0x403c0464, 0x10, "f6cefc70ffdb159bac2c5e629dd86637f8fb701a59dc51f827ffd429a3ba3d31"),
    ("video.descriptor", 0xA028CAE10, 0x40, "d2afbf4ffe2c063348f1de6e6345d007d33784c16535129372c546988a56656e"),
    ("video.header", 0x43CB3758, 0x110, "cea1c2b5ae7e7695430e5ff03ab9c912b653489c7812f25c3ccb55ffeb3338a7"),
    ("video.rows", 0x43CB3868, 0x7BC, "16650ac7b983da0252b8039034131246899d0f7f72aad2bd25f2839e3629e195"),
    ("video.events", 0x43CB4028, 0x168, "a3fbc78a4801874178ae2838bbc085ce15a81711c0a03f83a8b0c874ffb872cb"),
    ("video.nraw_events", 0x43CDBCF8, 0x580, "34f31e7f2167d1bf36e3f6ed1c6462ecd08f7ee4e4b93523889872969d91350f"),
    ("setup.descriptor", 0xA028D5590, 0x40, "e9b580d506d734383f96076c9e3327f2ae80e352d72022d417a937e14e3c4ed8"),
    ("setup.header", 0x43E2A5E0, 0x110, "99087ceca3f1a9953089a5e3d3fbef336891995880499b1678f1b60bc7352786"),
    ("setup.rows", 0x43E2A6F0, 0x898, "af932d33669a7ee214cb269d24d02ba23339a5abceb542a1ed7c626fccd6f1fc"),
    ("setup.events", 0x43E2AF88, 0x190, "3b2580a7edd0d9ac093221b8c2da053a28ac5398c5ac5fc056febde539a265e7"),
    ("setup.navigation", 0x43E5C558, 0x700, "7fd517712d2fe3694cacb95e210dcf9e5d58a95e18ddcfdd042caf20629828b0"),
    ("h265.selector", 0x402FBF00, 0xD0, "63ac42f25ff7f11a87dba7679e9d4bf1411cd66f881c41b13415b68b8fb2cfa9"),
    ("h265.rate", 0x402FF230, 0x110, "bc7a095f554ab47a7ff6d0fc1e42fdcfb8fb49571392c950a6bacd88f41b0cf0"),
    ("h265.rate_leaf", 0x402FFA48, 0x28, "64e584936fb7db741cc83f0dcf4b65b4d7e35f4eff8ef76ac8d6a8ec124fd416"),
    ("h265.table", 0x42AC02FC, 0x894, "1a9dc170c4ece2b1456e504c9574320b83409b6c5ec819cf9f94c5ed0cd63be5"),
    ("nraw.callers", 0x40E67880, 0x1F0, "910eaca852d9a3333735ba18090101abc4ef643ca28604463001dbb65d5b8828"),
    ("nraw.budget", 0x40E67D0C, 0x2E0, "575d82233eed885b9770ad8c7b6d74a794b74cf78ba05a3bdc56b2a702fb93f3"),
    ("nraw.factor", 0x45501514, 0x24, "e7ffc24dceb03a023f83023118c287d551b7aa0cb8d986b15d1c72201eec2f6d"),
    ("desq.window_leaf", 0x411894D8, 0x64, "9328fb8fcd6ec5bf94cb9db70e6d4b19b2ab2e80146e0be227f8e4106742cad1"),
    ("desq.view", 0x40F1B700, 0x3E0, "59580540c3275e0c6c6c88930ef03c9be3e06fbb8c2a47cbfb08e6a3c79ae288"),
    ("desq.window_builder", 0x40F1E0E0, 0x90, "8454bc5f8530c5d7455f558679089e03c71fc8b9d250b11393bb2e0c8b1da73c"),
    ("desq.memcmp", 0x4163B3C0, 0xAC, "0cb8c7585dfa74d39c648a48bd35d47dc903ac1b24b8a3a82d91015cf42b312b"),
    ("desq.af_calls", 0x40394200, 0x1000, "85d017db9a1b22f8a68055cb00da76457fab80ba1065f13eafab8d81e05695f8"),
    ("desq.af_leaf", 0x40394E88, 0xC4, "2cb3f8319eb8d0ae15b06907ce9e0df46b87ff5a0c0664d3c86c476124c15d06"),
    ("desq.touch_calls", 0x4045BE00, 0x300, "0f6b47db24b83a29eb45787bac488fadf591f17c2635bf4049cf0fea78171724"),
    ("desq.touch_leaf", 0x4045C1FC, 0x260, "9c38433e098acdb36040f9980860c8ee586019a9ea600fa46b79624d18c6d33e"),
    ("desq.lit_leaf", 0x41188EC0, 0xC0, "967fd746b49384472801ce1c79bac1e6b2462dc1c7896623097406c062649c5e"),
    ("desq.lit_thunk", 0x403FF1B0, 0x1C, "eef82755636da3e36352f5ec2a7898d6c2e9bf5e8211ce3da804fb8c42b9e2f4"),
    ("desq.inset", 0x44B189A8, 0x20, "7e728493fabb84203508ff3bdfde4a098662f7af28583d5dff3cee09d57d6dba"),
)

# (name, site address, original instruction word, branch target, link)
SITES = (
    ("menu.page", 0x403EDB18, 0x7100181F, None, False),
    ("menu.text", 0x40339F30, 0xD29F3108, None, False),
    ("menu.navigate", 0x403C0464, 0xF81D0FFE, None, False),
    ("h265.selector", 0x402FBFCC, 0x144CFD7D, 0x4163B5C0, False),
    ("h265.rate", 0x402FF284, 0x940001F1, 0x402FFA48, True),
    ("nraw.primary", 0x40E678C4, 0x94000112, 0x40E67D0C, True),
    ("nraw.secondary", 0x40E67A4C, 0x940000B0, 0x40E67D0C, True),
    ("desq.window.view", 0x40F1BAD4, 0x9409B681, 0x411894D8, True),
    ("desq.window.frame", 0x40F1E160, 0x9409ACDE, 0x411894D8, True),
    ("desq.mask.a", 0x40F1B7F0, 0x941C7EF4, 0x4163B3C0, True),
    ("desq.mask.b", 0x40F1B880, 0x941C7ED0, 0x4163B3C0, True),
    ("desq.af.0", 0x40394324, 0x940002D9, 0x40394E88, True),
    ("desq.af.1", 0x403944FC, 0x94000263, 0x40394E88, True),
    ("desq.af.2", 0x403945F4, 0x94000225, 0x40394E88, True),
    ("desq.af.3", 0x40395064, 0x97FFFF89, 0x40394E88, True),
    ("desq.touch.0", 0x4045BE6C, 0x940000E4, 0x4045C1FC, True),
    ("desq.touch.1", 0x4045BF3C, 0x940000B0, 0x4045C1FC, True),
    ("desq.touch.2", 0x4045BF54, 0x940000AA, 0x4045C1FC, True),
    ("desq.touch.3", 0x4045BF60, 0x940000A7, 0x4045C1FC, True),
    ("desq.touch.4", 0x4045C0A8, 0x94000055, 0x4045C1FC, True),
    ("desq.lit", 0x40394368, 0x9401AB92, 0x403FF1B0, True),
)

SELECT_EVENTS = (0x2B3, 0x2B8, 0x2CC, 0x2DB)
TERMINAL_EVENT = 0x3F2
NRAW_FACTORS = (10, 20, 30, 40, 50, 60, 70, 15, 25)


def offset(address):
    if BASE <= address < BASE + 0x40000000:
        return address - BASE
    if DATA_VA <= address < DATA_VA + 0x3D9028:
        return address - DATA_VA + DATA_OFFSET
    raise ValueError(f"C2.01 address {address:#x} is outside the pinned image")


def branch_target(word, site):
    immediate = word & 0x03FFFFFF
    if immediate & 0x02000000:
        immediate -= 0x04000000
    return (site + (immediate << 2)) & 0xFFFFFFFFFFFFFFFF


def validate(original):
    """Return the preimage rows or raise ValueError with the first mismatch."""
    digest = sha256(original).hexdigest()
    if IMAGE_SHA256 and digest != IMAGE_SHA256:
        raise ValueError(f"C2.01 image SHA-256 differs: {digest}")
    rows = []
    for name, address, size, expected in WINDOWS:
        start = offset(address)
        actual = sha256(original[start:start + size]).hexdigest()
        if actual != expected:
            raise ValueError(f"{name} preimage differs at {address:#x}+{size:#x}")
        rows.append((name, address, size, bytes.fromhex(expected)))
    for name, site, expected, target, link in SITES:
        actual = struct.unpack_from("<I", original, offset(site))[0]
        if actual != expected:
            raise ValueError(f"{name} instruction differs at {site:#x}: {actual:#010x}")
        if target is not None:
            opcode = actual >> 26
            if opcode not in ((0x25,) if link else (0x05,)) or branch_target(actual, site) != target:
                raise ValueError(f"{name} branch differs at {site:#x}")
    video_desc = struct.unpack_from("<8Q", original, offset(0xA028CAE10))
    if video_desc[:4] != (0x80001003, 0x43CB3758, 0x43CB3868, 0x43CB4028):
        raise ValueError("video menu descriptor differs")
    if video_desc[4] & 0xFFFF != 45:
        raise ValueError("video menu row count differs")
    nraw_row = struct.unpack_from("<11I", original, offset(0x43CB3868 + 9 * 44))
    if nraw_row[6] != 0x31B5:
        raise ValueError("stock N-RAW row differs")
    nraw_events = offset(0x43CDBCF8)
    terminal = [index for index in range(44)
                if struct.unpack_from("<Q", original, nraw_events + 32 * index)[0] == TERMINAL_EVENT]
    if terminal != [43]:
        raise ValueError("stock video row event table differs")
    factors = struct.unpack_from("<9I", original, offset(0x45501514))
    if factors != NRAW_FACTORS:
        raise ValueError("stock N-RAW factor table differs")
    return rows


def in_stage6_mapped(address, size):
    """Return True iff [address, address+size) lies inside stage-6 mapped EG or DDR."""
    if size <= 0:
        return False
    end = address + size
    return ((BASE <= address and end <= STAGE6_SAFE_END) or
            (STAGE6_DDR_BEGIN <= address and end <= STAGE6_DDR_END))


def in_safe_rodata(address, size):
    """Return True iff [address, address+size) lies strictly inside 0x41800000-0x451f8fff."""
    return size > 0 and STAGE6_SAFE_BEGIN <= address and (address + size) <= STAGE6_SAFE_END


def window_flags(address, size):
    """Tag windows outside stage-6 initial page tables as host-verified & deferred."""
    if in_stage6_mapped(address, size):
        return 0
    return FX_Z63_PREIMAGE_DEFERRED | FX_Z63_PREIMAGE_HOST_VERIFIED


def audit_ranges():
    """Classify all WINDOWS and SITES relative to stage-6 mapped & 0x41800000-0x451f8fff bounds."""
    outside_rodata = []
    deferred_windows = []
    for name, address, size, _expected in WINDOWS:
        if not in_safe_rodata(address, size):
            zone = ("eg_code" if BASE <= address and address + size <= STAGE6_SAFE_BEGIN else
                    "ddr" if STAGE6_DDR_BEGIN <= address and address + size <= STAGE6_DDR_END else
                    "outside_unmapped")
            outside_rodata.append({
                "name": name, "address": f"{address:#x}", "bytes": size,
                "zone": zone, "flags": window_flags(address, size),
            })
        if window_flags(address, size) != 0:
            deferred_windows.append({
                "name": name, "address": f"{address:#x}", "bytes": size,
                "flags": window_flags(address, size),
            })
    outside_sites = [
        {"name": name, "site": f"{site:#x}",
         "zone": "eg_code" if BASE <= site < STAGE6_SAFE_BEGIN else "other"}
        for name, site, _exp, _tgt, _lnk in SITES
        if not (STAGE6_SAFE_BEGIN <= site < STAGE6_SAFE_END)
    ]
    return {
        "safe_rodata_range": [f"{STAGE6_SAFE_BEGIN:#x}", f"{STAGE6_SAFE_END - 1:#x}"],
        "stage6_mapped_code_range": [f"{BASE:#x}", f"{STAGE6_SAFE_BEGIN - 1:#x}"],
        "stage6_mapped_ddr_range": [f"{STAGE6_DDR_BEGIN:#x}", f"{STAGE6_DDR_END - 1:#x}"],
        "windows_outside_safe_rodata": outside_rodata,
        "windows_deferred": deferred_windows,
        "sites_outside_safe_rodata": outside_sites,
    }


def assembly_rows(rows):
    lines = [".p2align 3", ".global fx_z63_item51_preimages", "fx_z63_item51_preimages:"]
    for _name, address, size, expected in rows:
        flags = window_flags(address, size)
        lines.append(f".quad {address:#x}")
        lines.append(f".word {size:#x},{flags:#x}")
        lines.append(".byte " + ",".join(str(byte) for byte in expected))
    lines.extend((".quad 0", ".word 0,0", ".byte " + ",".join("0" for _ in range(32))))
    return lines
