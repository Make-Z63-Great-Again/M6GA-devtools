#!/usr/bin/env python3
"""Generate a zero-dependency Z6III C2.01 Fenestra WLM scaffold."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import unicodedata

ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,14}$")
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
GLYPH_RE = re.compile(r"^U\+([0-9A-F]{4,6})$")
RESERVED_IDS = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
LABEL_BYTES = 47
REQUIRED_CAPABILITIES = 0x310000  # FX_SDK_QUERY | FX_SDK_MENU | FX_SDK_BINDING
FIXED_UI_TEXTS = ("Status", "Ready", "Gated", "Refresh")
MOJIBAKE = ("锟斤拷", "娴嬭瘯", "鏂囧瓧", "璁剧疆", "浣犲ソ", "涓枃")

# Exact C2.01 extension_gate feature IDs and their provider/native locations.
CATEGORIES = {
    "battery_guard": (None, "setup.status.battery_guard"),
    "cfgmenu": ("card.files", "setup.status.z63_config"),
    "compose": ("camera.display.scene", "shooting.display.composition_guide"),
    "false_color": ("camera.video.preview_frame", "shooting.display.false_color"),
    "gyro_gcsv": ("camera.motion.gyro", "shooting.display.gyro_gcsv"),
    "h265_quality": ("camera.video.quality", "video.record.quality.h265"),
    "ai_model_switch": ("camera.ai.model", "af.subject_detection.model"),
    "nraw_tier": ("camera.video.codec_nraw", "video.record.quality.nraw"),
    "paired_hdr": ("camera.video.paired_exposure", "photo.shoot.exposure.paired_hdr"),
    "photo_presets": ("camera.photo.color", "photo.shoot.color.presets"),
    "prores_ctrl": ("camera.video.controls", "video.record.quality.prores"),
    "r3d_ne": ("camera.video.r3d_ne", "video.record.quality.r3d_ne"),
    "raw_quality": ("camera.photo.raw_quality", "photo.shoot.quality.raw"),
    "video_color_lut": ("camera.video.color", "video.record.color.log_lut"),
    "zh_font": ("z63.c201.assets", "system.font.zh_cn_misans"),
}


def text_issues(text: str) -> list[str]:
    issues = []
    if not isinstance(text, str) or not text.strip():
        return ["must be a non-blank string"]
    if len(text.encode("utf-8")) > LABEL_BYTES:
        issues.append(f"UTF-8 length exceeds {LABEL_BYTES} bytes")
    for char in text:
        category = unicodedata.category(char)
        if char == "\ufffd" or category in {"Cc", "Cf", "Zl", "Zp", "Mn", "Me"}:
            issues.append(f"disallowed code point U+{ord(char):04X} ({category})")
    if any(bad in text for bad in MOJIBAKE):
        issues.append("likely mojibake text")
    return issues


def load_glyphs(path: Path | None):
    if path is None:
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("schema") != "fenestra-hif-coverage/v1":
        raise ValueError("glyph manifest must use schema fenestra-hif-coverage/v1")
    if not isinstance(doc.get("source"), str) or not doc["source"].strip():
        raise ValueError("glyph manifest source must be non-blank")
    if not isinstance(doc.get("glyphs"), list) or not doc["glyphs"]:
        raise ValueError("glyph manifest glyphs must be a non-empty list")
    points = set()
    for token in doc["glyphs"]:
        match = GLYPH_RE.fullmatch(token) if isinstance(token, str) else None
        if not match:
            raise ValueError(f"invalid glyph token: {token!r}")
        point = int(match.group(1), 16)
        if point > 0x10FFFF or 0xD800 <= point <= 0xDFFF:
            raise ValueError(f"invalid Unicode scalar: {token}")
        if point in points:
            raise ValueError(f"duplicate glyph token: {token}")
        points.add(point)
    return doc, points


def validate_inputs(module: str, category: str, menu_text: str, version: str,
                    glyph_manifest: Path | None):
    if not ID_RE.fullmatch(module) or module in RESERVED_IDS:
        raise ValueError("module id must match [a-z][a-z0-9_-]{0,14} and not be reserved")
    if category not in CATEGORIES:
        raise ValueError("category must be one of: " + ", ".join(sorted(CATEGORIES)))
    if not SEMVER_RE.fullmatch(version):
        raise ValueError("version must be MAJOR.MINOR.PATCH")
    for text in (menu_text, *FIXED_UI_TEXTS):
        errors = text_issues(text)
        if errors:
            raise ValueError(f"invalid UI text {text!r}: " + "; ".join(errors))
    glyphs = load_glyphs(glyph_manifest)
    if glyphs is not None:
        points = glyphs[1]
        for text in (menu_text, *FIXED_UI_TEXTS):
            missing = [f"U+{ord(char):04X}" for char in sorted(set(text))
                       if ord(char) not in points]
            if missing:
                raise ValueError(f"glyph manifest misses {text!r}: {', '.join(missing)}")
    return glyphs


def c_string(text: str) -> str:
    out = ['"']
    for byte in text.encode("utf-8"):
        if byte == 34 or byte == 92 or byte == 63:
            out.append("\\" + chr(byte))
        elif 32 <= byte <= 126:
            out.append(chr(byte))
        else:
            out.append(f"\\{byte:03o}")
    out.append('"')
    return "".join(out)


def header_source(module: str, category: str, menu_text: str) -> str:
    provider, location = CATEGORIES[category]
    guard = "FENESTRA_WLM_" + module.upper().replace("-", "_") + "_H"
    return f"""#ifndef {guard}
#define {guard}
#include <stdint.h>

/* C2.01 extension_gate feature: {category}; native location: {location}.
 * Portable scaffold. Collaborator non-portable builds may add core.hooks
 * and FX_SDK_NATIVE (0x80000); Flash, flashing and internal NVM writes
 * stay prohibited. */
#define FENESTRA_WLM_ID "{module}"
#define FENESTRA_WLM_FEATURE_ID "{category}"
#define FENESTRA_WLM_NATIVE_LOCATION "{location}"
#define FENESTRA_WLM_PROVIDER_BINDING "{provider or ""}"
#define FENESTRA_WLM_HAS_PROVIDER {1 if provider else 0}u
#define FENESTRA_WLM_MENU_TEXT {c_string(menu_text)}
#define FENESTRA_WLM_REQUIRED_CAPABILITIES UINT32_C(0x{REQUIRED_CAPABILITIES:x})
#define FENESTRA_WLM_CONTROL_PAGE 1u
#define FENESTRA_WLM_CONTROL_STATUS 2u
#define FENESTRA_WLM_CONTROL_REFRESH 3u

#endif
"""


C_SOURCE = """/* Generated C2.01 Fenestra scaffold; implement feature behavior through the
 * extension_gate provider binding. Never add firmware writes or raw addresses. */
#include "fenestra_sdk.h"
#include "__HEADER__"

enum { STAGE_OPEN = 0, STAGE_PAGE, STAGE_STATUS, STAGE_REFRESH, STAGE_EVENTS };

static FxSdkClient client;
static uint32_t stage = STAGE_OPEN;
static uint32_t idle;
static uint64_t binding;
static uint32_t provider_ready;

static void copy_text(char *out, uint32_t capacity, const char *text) {
    uint32_t index = 0u;
    if (!out || !capacity || !text) return;
    while (index + 1u < capacity && text[index]) {
        out[index] = text[index];
        ++index;
    }
    while (index < capacity) {
        out[index] = 0;
        ++index;
    }
}

static FxResult put_page(const FxServiceModule *api) {
    FxUiControl control = {0};
    control.abi = 1u;
    control.bytes = (uint32_t)sizeof(control);
    control.id = FENESTRA_WLM_CONTROL_PAGE;
    control.kind = FX_UI_PAGE;
    control.flags = FX_UI_VISIBLE;
    copy_text(control.label, sizeof(control.label), FENESTRA_WLM_MENU_TEXT);
    return fx_sdk_ui(&client, api, &control);
}

static FxResult put_status(const FxServiceModule *api) {
    FxUiControl control = {0};
    control.abi = 1u;
    control.bytes = (uint32_t)sizeof(control);
    control.id = FENESTRA_WLM_CONTROL_STATUS;
    control.parent = FENESTRA_WLM_CONTROL_PAGE;
    control.kind = FX_UI_DIALOG;
    control.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    copy_text(control.label, sizeof(control.label), "Status");
    copy_text(control.text, sizeof(control.text), provider_ready ? "Ready" : "Gated");
    return fx_sdk_ui(&client, api, &control);
}

static FxResult put_refresh(const FxServiceModule *api) {
    FxUiControl control = {0};
    control.abi = 1u;
    control.bytes = (uint32_t)sizeof(control);
    control.id = FENESTRA_WLM_CONTROL_REFRESH;
    control.parent = FENESTRA_WLM_CONTROL_PAGE;
    control.kind = FX_UI_ACTION;
    control.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    copy_text(control.label, sizeof(control.label), "Refresh");
    return fx_sdk_ui(&client, api, &control);
}

int fenestra_module_entry(const FxModuleServices *base) {
    if (!base || base->bytes != sizeof(FxServiceModule)) return 1;
    const FxServiceModule *api = (const FxServiceModule *)base;
    if (api->service_abi != FX_SERVICE_ABI) return 2;
    if ((api->capabilities & FENESTRA_WLM_REQUIRED_CAPABILITIES) !=
        FENESTRA_WLM_REQUIRED_CAPABILITIES)
        return 3;

    if (client.pending) {
        FxServiceReply reply;
        FxResult taken = fx_sdk_take(&client, api, &reply);
        if (taken == FX_BUSY) return 0;
        if (taken != FX_OK) return 4;
        if (reply.result == FX_BUSY) return 0;
        if (stage == STAGE_OPEN) {
            provider_ready = 0u;
            if (FENESTRA_WLM_HAS_PROVIDER && reply.result == FX_OK && reply.value[0]) {
                binding = reply.value[0];
                provider_ready = 1u;
            }
            stage = STAGE_PAGE;
            return 0;
        }
        if (stage == STAGE_PAGE) {
            if (reply.result != FX_OK) return 5;
            stage = STAGE_STATUS;
            return 0;
        }
        if (stage == STAGE_STATUS) {
            if (reply.result != FX_OK) return 6;
            stage = STAGE_REFRESH;
            return 0;
        }
        if (stage == STAGE_REFRESH) {
            if (reply.result != FX_OK) return 7;
            stage = STAGE_EVENTS;
            return 0;
        }
        if (stage == STAGE_EVENTS && reply.result == FX_OK &&
            reply.bytes == sizeof(FxUiEvent)) {
            FxUiEvent event;
            for (uint32_t i = 0u; i < sizeof(event); ++i)
                ((uint8_t *)&event)[i] = reply.data[i];
            if (event.control == FENESTRA_WLM_CONTROL_REFRESH &&
                event.event == FX_INPUT_ACTIVATE)
                stage = STAGE_STATUS;
        }
        (void)binding;
        return 0;
    }

    FxResult result = FX_OK;
    if (stage == STAGE_OPEN) {
#if FENESTRA_WLM_HAS_PROVIDER
        result = fx_sdk_open(&client, api, FENESTRA_WLM_PROVIDER_BINDING, 1u);
#else
        stage = STAGE_PAGE;
        return 0;
#endif
    } else if (stage == STAGE_PAGE) {
        result = put_page(api);
    } else if (stage == STAGE_STATUS) {
        result = put_status(api);
    } else if (stage == STAGE_REFRESH) {
        result = put_refresh(api);
    } else if (stage == STAGE_EVENTS) {
        if (++idle < 32u) return 0;
        idle = 0u;
        result = fx_sdk_events(&client, api);
    }
    return result == FX_OK ? 0 : 8;
}
"""


TEST_SOURCE = """\"\"\"Generated offline host contract checks (stdlib only).\"\"\"
import json
from pathlib import Path
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE_ID = __ID__
FEATURE_ID = __FEATURE__
PROVIDER = __PROVIDER__
MENU_TEXT = __MENU__
FIXED_TEXTS = ("Status", "Ready", "Gated", "Refresh")
MOJIBAKE = ("锟斤拷", "娴嬭瘯", "鏂囧瓧", "璁剧疆", "浣犲ソ", "涓枃")


def octal_utf8(text):
    out = ['"']
    for byte in text.encode("utf-8"):
        if byte == 34 or byte == 92 or byte == 63:
            out.append("\\\\" + chr(byte))
        elif 32 <= byte <= 126:
            out.append(chr(byte))
        else:
            out.append(f"\\\\{byte:03o}")
    out.append('"')
    return "".join(out)


class ScaffoldContractTests(unittest.TestCase):
    def test_manifest_and_extension_gate_contract(self):
        manifest = json.loads((ROOT / f"{MODULE_ID}.manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "fenestra.module-manifest/v1")
        self.assertEqual(manifest["package_id"], MODULE_ID)
        self.assertEqual(manifest["feature_id"], FEATURE_ID)
        self.assertEqual(manifest["file"], f"{MODULE_ID}.wlm")
        self.assertEqual(manifest["target"], "portable")
        self.assertTrue(manifest["portable"])
        self.assertEqual(manifest["entry_abi"], 1)
        self.assertEqual(manifest["required_capabilities"], 0x310000)
        header = (ROOT / f"{MODULE_ID}.h").read_text(encoding="ascii")
        self.assertIn(f'#define FENESTRA_WLM_FEATURE_ID "{FEATURE_ID}"', header)
        self.assertIn(f'#define FENESTRA_WLM_PROVIDER_BINDING "{PROVIDER}"', header)
        self.assertIn(f"#define FENESTRA_WLM_MENU_TEXT {octal_utf8(MENU_TEXT)}", header)
        source = (ROOT / f"{MODULE_ID}.c").read_text(encoding="ascii")
        self.assertIn("int fenestra_module_entry", source)
        self.assertIn("fx_sdk_take", source)
        self.assertNotIn("FX_SDK_NATIVE", source)

    def test_misans_ui_text_rules(self):
        for text in (MENU_TEXT, *FIXED_TEXTS):
            self.assertTrue(text.strip())
            self.assertLessEqual(len(text.encode("utf-8")), 47)
            for char in text:
                self.assertNotEqual(char, "\\ufffd")
                self.assertNotIn(unicodedata.category(char), {"Cc", "Cf", "Zl", "Zp", "Mn", "Me"})
            self.assertFalse(any(bad in text for bad in MOJIBAKE))

    def test_optional_misans_glyph_manifest(self):
        path = ROOT / f"{MODULE_ID}.glyphs.json"
        if not path.exists():
            self.skipTest("add a verified fenestra-hif-coverage/v1 manifest via --glyph-manifest")
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(doc.get("schema"), "fenestra-hif-coverage/v1")
        self.assertTrue(str(doc.get("source", "")).strip())
        points = {int(token[2:], 16) for token in doc["glyphs"]}
        for text in (MENU_TEXT, *FIXED_TEXTS):
            for char in set(text):
                self.assertIn(ord(char), points)

    def test_preimage_placeholder_is_fail_closed(self):
        doc = json.loads((ROOT / f"{MODULE_ID}.preimages.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "fenestra.wlm-preimages/v1")
        self.assertEqual(doc["module_id"], MODULE_ID)
        self.assertEqual(doc["feature_id"], FEATURE_ID)
        self.assertEqual(doc["status"], "placeholder")
        self.assertFalse(doc["verified"])
        self.assertTrue(doc["fail_closed"])
        self.assertEqual(doc["windows"], [])
        self.assertEqual(doc["instruction_sites"], [])


if __name__ == "__main__":
    unittest.main()
"""


def generate(module: str, category: str, menu_text: str, output_dir: Path,
             version: str = "0.1.0", glyph_manifest: Path | None = None) -> dict:
    glyphs = validate_inputs(module, category, menu_text, version, glyph_manifest)
    output_dir = output_dir.resolve()
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(f"output directory already exists: {output_dir}")
    provider, location = CATEGORIES[category]
    manifest = {
        "schema": "fenestra.module-manifest/v1",
        "feature_id": category,
        "package_id": module,
        "file": f"{module}.wlm",
        "version": version,
        "target": "portable",
        "portable": True,
        "entry_abi": 1,
        "sha256": "",
        "bytes": 0,
        "sdk_min": "1.0.0",
        "sdk_max": None,
        "required_capabilities": REQUIRED_CAPABILITIES,
        "optional_capabilities": 0,
        "requires": [],
        "provides_services": [],
        "conflicts": [],
        "nor_overlays": [],
    }
    preimages = {
        "schema": "fenestra.wlm-preimages/v1",
        "module_id": module,
        "feature_id": category,
        "status": "placeholder",
        "verified": False,
        "fail_closed": True,
        "stage6": {
            "safe_rodata_begin": "0x41800000",
            "safe_rodata_end": "0x451f8fff",
            "deferred_host_verified_flags": "0x3",
        },
        "windows": [],
        "instruction_sites": [],
    }
    test_name = "test_" + module.replace("-", "_") + ".py"
    test_text = (TEST_SOURCE
                 .replace("__ID__", json.dumps(module))
                 .replace("__FEATURE__", json.dumps(category))
                 .replace("__PROVIDER__", json.dumps(provider or ""))
                 .replace("__MENU__", json.dumps(menu_text, ensure_ascii=True)))
    output_dir.mkdir(parents=True)
    (output_dir / f"{module}.c").write_text(
        C_SOURCE.replace("__HEADER__", f"{module}.h"), encoding="ascii")
    (output_dir / f"{module}.h").write_text(
        header_source(module, category, menu_text), encoding="ascii")
    (output_dir / f"{module}.manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (output_dir / f"{module}.preimages.json").write_text(
        json.dumps(preimages, indent=2) + "\n", encoding="utf-8")
    tests_dir = output_dir / "tests"
    tests_dir.mkdir()
    (tests_dir / test_name).write_text(test_text, encoding="utf-8")
    extra = []
    if glyphs is not None:
        glyph_name = f"{module}.glyphs.json"
        (output_dir / glyph_name).write_text(
            json.dumps(glyphs[0], indent=2) + "\n", encoding="utf-8")
        extra.append(glyph_name)
    return {
        "module": module,
        "category": category,
        "native_location": location,
        "provider_binding": provider,
        "output_dir": str(output_dir),
        "files": [f"{module}.c", f"{module}.h", f"{module}.manifest.json",
                  f"{module}.preimages.json", f"tests/{test_name}", *extra],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", help="lowercase module/package id (max 15 chars)")
    parser.add_argument("--category", required=True, choices=sorted(CATEGORIES),
                        help="extension_gate feature id")
    parser.add_argument("--menu-text", required=True, help="Fenestra page label (UTF-8)")
    parser.add_argument("--version", default="0.1.0", help="manifest SemVer")
    parser.add_argument("--glyph-manifest", type=Path,
                        help="optional verified fenestra-hif-coverage/v1 JSON")
    parser.add_argument("--output-dir", type=Path,
                        help="new output directory (default: wlm-src/<module>)")
    args = parser.parse_args(argv)
    try:
        result = generate(
            args.module,
            args.category,
            args.menu_text,
            args.output_dir or Path("wlm-src") / args.module,
            args.version,
            args.glyph_manifest,
        )
    except (OSError, ValueError) as error:
        print(f"fenestra_new_wlm: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
