#!/usr/bin/env python3
"""Offline zh-Hans UI linter for the documented synthetic integration schema."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import unicodedata
from collections.abc import Sequence

UI_SCHEMA = "fenestra-ui-lint/v1"
GLYPH_SCHEMA = "fenestra-hif-coverage/v1"
REPORT_SCHEMA = "fenestra-ui-lint-report/v1"
MAX_BYTES = 16 * 1024 * 1024
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]*")
CODE_POINT = re.compile(r"U\+[0-9A-F]{4,6}")
FORBIDDEN_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}
GBK_SIGNATURES = ("锟斤拷", "娴嬭瘯", "鏂囧瓧", "璁剧疆", "浣犲ソ", "涓枃")


class InputError(ValueError):
    """Unreadable input or violation of the integration schema."""

    code = "INPUT_ERROR"


class InvalidUTF8(InputError):
    code = "INVALID_UTF8"


@dataclass(frozen=True)
class FieldRule:
    max_chars: int
    max_units: int
    required: bool = False


@dataclass(frozen=True)
class WidthModel:
    narrow: int = 1
    wide: int = 2
    ambiguous: int = 1


@dataclass(frozen=True)
class Menu:
    id: str
    scope: str
    priority: int
    text: dict[str, str]


@dataclass(frozen=True)
class UI:
    fields: dict[str, FieldRule]
    width: WidthModel
    menus: list[Menu]


@dataclass(frozen=True)
class Coverage:
    source: str
    glyphs: frozenset[int]


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    code: str
    location: str
    message: str
    position: int | None = None
    code_point: str | None = None


def code_point(cp: int) -> str:
    return f"U+{cp:04X}"


def is_noncharacter(cp: int) -> bool:
    return 0xFDD0 <= cp <= 0xFDEF or (cp & 0xFFFF) in (0xFFFE, 0xFFFF)


def text_problem(cp: int) -> tuple[str, str] | None:
    if 0xD800 <= cp <= 0xDFFF:
        return "INVALID_CODE_POINT", "unpaired surrogate"
    if is_noncharacter(cp):
        return "INVALID_CODE_POINT", "Unicode noncharacter not permitted in UI text"
    if cp == 0xFFFD:
        return "REPLACEMENT_CHAR", "Unicode replacement character"
    category = unicodedata.category(chr(cp))
    if category in FORBIDDEN_CATEGORIES:
        return "CONTROL_CHAR", f"control, format, or line separator ({category})"
    return None


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"duplicate JSON key {ascii(key)}")
        result[key] = value
    return result


def reject_constant(token: str) -> None:
    raise InputError(f"non-JSON number {token}")


def read_json(path: Path, name: str) -> object:
    try:
        with path.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
    except OSError as exc:
        raise InputError(f"{name}: cannot read file (OS error {exc.errno})") from None
    if len(raw) > MAX_BYTES:
        raise InputError(f"{name}: exceeds {MAX_BYTES} bytes")
    try:
        string = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise InvalidUTF8(f"{name}: invalid UTF-8 at byte {exc.start}") from None
    try:
        return json.loads(
            string, object_pairs_hook=unique_object, parse_constant=reject_constant
        )
    except json.JSONDecodeError as exc:
        raise InputError(f"{name}:{exc.lineno}:{exc.colno}: {exc.msg}") from None
    except InputError as exc:
        raise InputError(f"{name}: {exc}") from None
    except RecursionError:
        raise InputError(f"{name}: JSON nesting too deep") from None
    except ValueError:
        raise InputError(f"{name}: JSON number exceeds interpreter limits") from None


def object_at(value: object, where: str, required: str = "", optional: str = "") -> dict:
    if not isinstance(value, dict):
        raise InputError(f"{where}: expected an object")
    mandatory = set(required.split())
    if unexpected := sorted(value.keys() - mandatory - set(optional.split())):
        raise InputError(f"{where}: unknown key {ascii(unexpected[0])}")
    if missing := sorted(mandatory - value.keys()):
        raise InputError(f"{where}: missing key {ascii(missing[0])}")
    return value


def integer(value: object, where: str, *, positive: bool = False) -> int:
    if type(value) is not int or (positive and value <= 0):
        kind = "positive integer" if positive else "integer"
        raise InputError(f"{where}: expected {kind}")
    if not -(2**31) <= value < 2**31:
        raise InputError(f"{where}: expected a signed 32-bit integer")
    return value


def identifier(value: object, where: str) -> str:
    if not isinstance(value, str) or IDENTIFIER.fullmatch(value) is None:
        raise InputError(f"{where}: expected an ASCII identifier matching {IDENTIFIER.pattern}")
    return value


def parse_ui(raw: object) -> UI:
    root = object_at(raw, "UI", "schema fields menus", "width")
    if root["schema"] != UI_SCHEMA:
        raise InputError(f"UI.schema: expected {UI_SCHEMA}")
    width_at = object_at(root.get("width", {}), "UI.width", optional="narrow wide ambiguous")
    width = WidthModel(
        **{name: integer(v, f"UI.width.{name}", positive=True) for name, v in width_at.items()}
    )
    raw_fields = root["fields"]
    if not isinstance(raw_fields, dict) or not raw_fields:
        raise InputError("UI.fields: expected a non-empty object of field rules")
    fields = {}
    for name, spec in sorted(raw_fields.items()):
        identifier(name, "UI.fields key")
        where = f"UI.fields.{name}"
        spec = object_at(spec, where, "max_chars max_units", "required")
        required = spec.get("required", False)
        if type(required) is not bool:
            raise InputError(f"{where}.required: expected a boolean")
        fields[name] = FieldRule(
            integer(spec["max_chars"], f"{where}.max_chars", positive=True),
            integer(spec["max_units"], f"{where}.max_units", positive=True),
            required,
        )
    if not isinstance(root["menus"], list):
        raise InputError("UI.menus: expected an array")
    menus = []
    for i, raw_menu in enumerate(root["menus"]):
        where = f"UI.menus[{i}]"
        menu = object_at(raw_menu, where, "id scope priority zh-Hans")
        menu_id = identifier(menu["id"], f"{where}.id")
        scope = identifier(menu["scope"], f"{where}.scope")
        priority = integer(menu["priority"], f"{where}.priority")
        values = menu["zh-Hans"]
        where += ".zh-Hans"
        if not isinstance(values, dict) or not values:
            raise InputError(f"{where}: expected a non-empty object of configured fields")
        for name, field_rule in fields.items():
            if field_rule.required and name not in values:
                raise InputError(f"{where}: missing required field {ascii(name)}")
        for name, value in sorted(values.items()):
            if name not in fields:
                raise InputError(f"{where}: unconfigured field {ascii(name)}")
            if not isinstance(value, str):
                raise InputError(f"{where}.{name}: expected a string")
        menus.append(Menu(menu_id, scope, priority, values))
    return UI(fields, width, menus)


def parse_coverage(raw: object) -> Coverage:
    manifest = object_at(raw, "glyph manifest", "schema source glyphs")
    if manifest["schema"] != GLYPH_SCHEMA:
        raise InputError(f"glyph manifest.schema: expected {GLYPH_SCHEMA}")
    source = manifest["source"]
    if not isinstance(source, str) or not source.strip() or not source.isprintable():
        raise InputError("glyph manifest.source: expected non-blank printable provenance")
    if not isinstance(manifest["glyphs"], list):
        raise InputError("glyph manifest.glyphs: expected an array")
    glyphs = set()
    for i, value in enumerate(manifest["glyphs"]):
        where = f"glyph manifest.glyphs[{i}]"
        if not isinstance(value, str) or CODE_POINT.fullmatch(value) is None:
            raise InputError(f"{where}: expected canonical U+XXXX hexadecimal notation")
        cp = int(value[2:], 16)
        if code_point(cp) != value or cp > 0x10FFFF:
            raise InputError(f"{where}: invalid or non-canonical code point {value}")
        if problem := text_problem(cp):
            raise InputError(f"{where}: {value}: {problem[1]}")
        if cp in glyphs:
            raise InputError(f"{where}: duplicate code point {value}")
        glyphs.add(cp)
    return Coverage(source, frozenset(glyphs))


def approximate_width(text: str, width: WidthModel) -> int:
    """Estimate additive width units. No glyph metrics, shaping or pixels."""
    units = 0
    for ch in text:
        if text_problem(ord(ch)) or unicodedata.category(ch) in {"Mn", "Me"}:
            continue
        east_asian = unicodedata.east_asian_width(ch)
        if east_asian in {"F", "W"}:
            units += width.wide
        elif east_asian == "A":
            units += width.ambiguous
        else:
            units += width.narrow
    return units


def mojibake_hint(text: str) -> tuple[int, str] | None:
    """Return one cautious heuristic hint, never a finding of invalid Unicode."""
    hits = [
        (start, "resembles a common UTF-8-as-GBK/GB18030 corruption")
        for token in GBK_SIGNATURES
        if (start := text.find(token)) != -1
    ]
    for i, ch in enumerate(text):
        lead = ord(ch)
        if lead in (0xC2, 0xC3):
            size = 2
        elif 0xE0 <= lead <= 0xEF:
            size = 3
        elif 0xF0 <= lead <= 0xF4:
            size = 4
        else:
            continue
        fragment = text[i : i + size]
        if len(fragment) != size:
            continue
        # CP1252 smart punctuation can follow a legitimate standalone Ã.
        # Do not treat those very short pairs as a corruption signal.
        codecs = ("latin-1",) if size == 2 else ("latin-1", "cp1252")
        for codec in codecs:
            try:
                restored = fragment.encode(codec).decode("utf-8")
            except UnicodeError:
                continue
            if len(restored) == 1 and restored.isprintable():
                hits.append((i, f"resembles UTF-8 misdecoded as {codec}"))
                break
        else:
            continue
        break
    return min(hits) if hits else None


def lint(ui: UI, coverage: Coverage) -> list[Diagnostic]:
    diagnostics = []
    ids: dict[str, int] = {}
    priorities: dict[tuple[str, int], int] = {}
    for i, menu in enumerate(ui.menus):
        where = f"UI.menus[{i}] ({menu.id})"
        if (first := ids.setdefault(menu.id, i)) != i:
            diagnostics.append(
                Diagnostic("error", "DUPLICATE_MENU_ID", f"{where}.id",
                           f"already used at UI.menus[{first}].id")
            )
        key = (menu.scope, menu.priority)
        if (first := priorities.setdefault(key, i)) != i:
            diagnostics.append(
                Diagnostic("error", "PRIORITY_COLLISION", f"{where}.priority",
                           f"priority {menu.priority} in scope {menu.scope} already used at "
                           f"UI.menus[{first}].priority")
            )
        for name, text in sorted(menu.text.items()):
            diagnostics.extend(lint_field(f"{where}.zh-Hans.{name}", text, ui.fields[name],
                                          ui.width, coverage))
    return diagnostics


def lint_field(where: str, text: str, rule: FieldRule, width: WidthModel,
               coverage: Coverage) -> list[Diagnostic]:
    diagnostics = []
    if not text.strip():
        diagnostics.append(Diagnostic("error", "EMPTY_TEXT", where, "no non-whitespace text"))
    if len(text) > rule.max_chars:
        diagnostics.append(
            Diagnostic("error", "LENGTH_LIMIT", where,
                       f"{len(text)} code points exceeds limit {rule.max_chars}")
        )
    units = approximate_width(text, width)
    if units > rule.max_units:
        diagnostics.append(
            Diagnostic("error", "WIDTH_LIMIT", where,
                       f"{units} approximate width units exceeds limit {rule.max_units}")
        )
    missing = set()
    for position, ch in enumerate(text):
        cp = ord(ch)
        point = code_point(cp)
        if problem := text_problem(cp):
            code, message = problem
            diagnostics.append(Diagnostic("error", code, where, message, position, point))
        elif cp not in coverage.glyphs and cp not in missing:
            diagnostics.append(
                Diagnostic("error", "MISSING_GLYPH", where,
                           "not covered by the offline glyph manifest", position, point)
            )
            missing.add(cp)
    if hint := mojibake_hint(text):
        position, message = hint
        diagnostics.append(Diagnostic("warning", "LIKELY_MOJIBAKE", where, message, position))
    return diagnostics


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Exit: 0 clean (or warnings only), 1 lint findings fail policy, 2 invalid input.",
    )
    parser.add_argument("--ui", type=Path, required=True, help="UI integration JSON")
    parser.add_argument("--glyph-manifest", type=Path, required=True, help="offline coverage JSON")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--warnings-as-errors", action="store_true")
    args = parser.parse_args(argv)

    source = None
    try:
        ui = parse_ui(read_json(args.ui, "UI"))
        coverage = parse_coverage(read_json(args.glyph_manifest, "glyph manifest"))
        source = coverage.source
    except InputError as exc:
        diagnostics = [Diagnostic("error", exc.code, "input", str(exc))]
        status, exit_code = "invalid_input", 2
    else:
        diagnostics = lint(ui, coverage)
        failed = any(d.severity == "error" or args.warnings_as_errors for d in diagnostics)
        status, exit_code = ("fail", 1) if failed else ("pass", 0)
    errors = sum(d.severity == "error" for d in diagnostics)
    warnings = sum(d.severity == "warning" for d in diagnostics)
    if args.format == "json":
        print(json.dumps({
            "schema": REPORT_SCHEMA, "status": status, "errors": errors, "warnings": warnings,
            "unicode_data_version": unicodedata.unidata_version,
            "glyph_manifest_source": source,
            "diagnostics": [asdict(d) for d in diagnostics],
        }, ensure_ascii=True, sort_keys=True, indent=2))
    else:
        for d in diagnostics:
            point = f" {d.code_point}" if d.code_point else ""
            position = f" at code-point index {d.position}" if d.position is not None else ""
            print(f"{d.severity}: {d.code} {d.location}{position}{point}: {d.message}")
        print(f"{status}: {errors} error(s), {warnings} warning(s)")
        if source is not None:
            print(f"Widths are estimates; glyph coverage uses only manifest source {ascii(source)}.")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
