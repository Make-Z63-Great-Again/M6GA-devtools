#!/usr/bin/env python3
"""Check offline label candidates against caller-verified code-point manifests."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata


ID = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,62}\Z")
CODE_POINT = re.compile(r"U\+[0-9A-F]{4,6}\Z")
CANDIDATES = ("text", "curated", "ascii_fallback")


class InputError(ValueError):
    """Malformed or unsafe audit input."""


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError(f"duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def read_json(path):
    try:
        raw = path.read_bytes()
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object), raw
    except (OSError, ValueError, RecursionError) as exc:
        raise InputError(f"{path}: {exc}") from exc


def fields(obj, required, optional=()):
    if not isinstance(obj, dict):
        raise InputError("expected a JSON object")
    missing = set(required) - obj.keys()
    extra = obj.keys() - set(required) - set(optional)
    if missing or extra:
        raise InputError(f"missing fields: {sorted(missing)!r}; "
                         f"unknown fields: {sorted(extra)!r}")


def version(obj):
    if type(obj["version"]) is not int or obj["version"] != 1:
        raise InputError("version must be integer 1")


def checked_text(value, name, ascii_only=False):
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{name} must be a nonblank string")
    for char in value:
        if ascii_only:
            safe = "\x20" <= char <= "\x7E"
        else:
            safe = (char.isprintable() and unicodedata.category(char)[0] != "M"
                    and not 0x1F3FB <= ord(char) <= 0x1F3FF)
        if not safe:
            raise InputError(f"{name}: disallowed code point U+{ord(char):04X}")
    if len(value.encode("utf-8")) > 256:
        raise InputError(f"{name} exceeds 256 UTF-8 bytes")
    return value


def load_labels(path):
    obj, _ = read_json(path)
    fields(obj, ("version", "labels"))
    version(obj)
    if not isinstance(obj["labels"], list) or not obj["labels"]:
        raise InputError("labels must be a nonempty array")
    by_id = {}
    for row in obj["labels"]:
        fields(row, ("id", "text"), ("curated", "ascii_fallback"))
        key = row["id"]
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise InputError(f"invalid label id: {key!r}")
        if key in by_id:
            raise InputError(f"duplicate label id: {key!r}")
        by_id[key] = {
            kind: checked_text(row[kind], f"{key}.{kind}", kind == "ascii_fallback")
            for kind in CANDIDATES if kind in row
        }
    return sorted(by_id.items())


def load_coverage(path, face):
    obj, raw = read_json(path)
    fields(obj, ("version", "face", "evidence", "codepoints"))
    version(obj)
    if obj["face"] != face:
        raise InputError(f"{path}: face must be {face!r}")
    evidence = checked_text(obj["evidence"], f"{face}.evidence")
    if not isinstance(obj["codepoints"], list):
        raise InputError(f"{face}.codepoints must be an array of explicit U+HEX scalars")
    points = set()
    for token in obj["codepoints"]:
        if not isinstance(token, str) or not CODE_POINT.fullmatch(token):
            raise InputError(f"{face}: invalid code point: {token!r}")
        point = int(token[2:], 16)
        if point > 0x10FFFF or 0xD800 <= point <= 0xDFFF:
            raise InputError(f"{face}: not a Unicode scalar: {token}")
        if point in points:
            raise InputError(f"{face}: duplicate code point: {token}")
        points.add(point)
    return points, {"evidence": evidence, "manifest_sha256": hashlib.sha256(raw).hexdigest()}


def audit(labels, stock, misans):
    """MiSans is a comparison face only; stock evidence controls selection."""
    def missing(value, points):
        if points is None:
            return None
        return [f"U+{p:04X}" for p in sorted(set(map(ord, value)) - points)]

    rows = []
    selected = []
    for key, values in labels:
        candidates = {
            kind: {"text": value, "stock_missing": missing(value, stock),
                   "misans_missing": missing(value, misans)}
            for kind, value in values.items()
        }
        choice = next((kind for kind, data in candidates.items()
                       if data["stock_missing"] == []), None)
        if choice is not None:
            selected.append((key, values[choice]))
        rows.append({"id": key, "selected": choice, "candidates": candidates})
    return rows, selected


def c_literal(value):
    # Every UTF-8 byte is separated by a backslash, terminating the preceding
    # C hex escape. The source is ASCII, with no raw quote, control, or trigraph
    # from input. IDs are string data, never expanded into identifier tokens.
    return '"' + "".join(f"\\x{b:02X}" for b in value.encode("utf-8")) + '"'


def render_header(rows):
    lines = [
        "/* Generated by stock_zh_glyph_guard.py; do not edit. */",
        "/* Zero rows is a placeholder, not a verified label set. */",
        "#ifndef Z63_ZH_FALLBACK_LABELS_H",
        "#define Z63_ZH_FALLBACK_LABELS_H",
        "",
        "#include <limits.h>",
        "#include <stddef.h>",
        "",
        "#if CHAR_BIT != 8",
        '#error "z63 label table requires 8-bit bytes"',
        "#endif",
        "",
        "typedef struct {",
        "    const char *id;",
        "    const char *label_utf8;",
        "} z63_zh_label;",
        "",
        f"#define Z63_ZH_LABEL_COUNT {len(rows)}u",
        "static const z63_zh_label z63_zh_fallback_labels[] = {",
    ]
    lines.extend(
        f"    {{ {c_literal(key)}, {c_literal(value)} }}," for key, value in rows
    )
    lines.extend(["    { NULL, NULL }", "};", "", "#endif", ""])
    return "\n".join(lines)


def write_header(path, contents):
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="ascii", newline="\n", dir=path.parent,
            prefix=".zh_labels_", delete=False
        ) as out:
            temp_path = Path(out.name)
            out.write(contents)
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--stock", type=Path, required=True)
    parser.add_argument("--misans", type=Path)
    parser.add_argument("--header", type=Path, help="write only if all stock labels pass")
    args = parser.parse_args(argv)
    try:
        if args.header is not None:
            inputs = [p.resolve() for p in (args.labels, args.stock, args.misans)
                      if p is not None]
            if args.header.resolve() in inputs:
                raise InputError("header output must not alias an input")
        labels = load_labels(args.labels)
        stock, stock_info = load_coverage(args.stock, "stock")
        misans, misans_info = (load_coverage(args.misans, "misans")
                               if args.misans is not None else (None, None))
        rows, selected = audit(labels, stock, misans)
        passed = len(selected) == len(rows)
        if passed and args.header is not None:
            write_header(args.header, render_header(selected))
        print(json.dumps({
            "version": 1, "stock": stock_info, "misans": misans_info,
            "passed": passed, "labels": rows
        }, ensure_ascii=True, indent=2))
        return 0 if passed else 1
    except (InputError, OSError, RuntimeError) as exc:
        print(f"glyph guard: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
