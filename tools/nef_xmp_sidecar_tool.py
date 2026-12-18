#!/usr/bin/env python3
"""Generate and verify an experimental NEF crop recipe, without opening a NEF.

Use dimensions of the full, upright source before crop and before horizontal
de-squeeze; raw pixel dimensions must be square-pixel sample counts. The
centered, largest-fitting crop is stored in normalized source coordinates.
The factor is optical de-squeeze (e.g. actual 1.33 vs exact 4:3); only width is
scaled, for the geometry report. This program never renders or resamples.

Adobe documents the crs crop fields:
https://developer.adobe.com/xmp/docs/xmp-namespaces/crs/
The normalized geometry convention is this tool's, and the de-squeeze factor
and dimensions live in its own namespace, not an Adobe geometry control.
Neither Adobe import/display nor other editor interoperability is verified.
Nikon NX Studio saves adjustment sidecars as .nksc, not this recipe:
https://nikonimglib.com/nxstdo/onlinehelp/en/save_76.html

Create writes a new .xmp only and refuses an existing destination, including
symlinks or hardlinks. Verify is read-only and understands this tool's own
small UTF-8 RDF profile, not arbitrary camera/editor XMP.
"""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from fractions import Fraction
from xml.etree import ElementTree as ET
from xml.parsers import expat


X = "adobe:ns:meta/"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
CRS = "http://ns.adobe.com/camera-raw-settings/1.0/"
GEOM = "urn:nef-xmp-sidecar:geometry:1.0"
PRESETS = ("4:3", "239:100", "65:24")
MAX_XML = 64 * 1024
MAX_DIM = 1_000_000
EDGE_EPS = Fraction(1, 10**15)
REL_EPS = Fraction(1, 10**9)
EDGES = {"left": "CropLeft", "top": "CropTop", "right": "CropRight", "bottom": "CropBottom"}
XML_FIELDS = {
    CRS: {"HasCrop", "CropAngle", "RawFileName", *EDGES.values()},
    GEOM: {"Profile", "SourceWidth", "SourceHeight", "DisplayAspect", "HorizontalDesqueeze"},
}


def q(namespace, name):
    return f"{{{namespace}}}{name}"


def raw_basename(value):
    if (not value or len(value.encode("utf-8")) > 255 or value[:1] == "."
            or value[-4:].lower() != ".nef" or any(
                not c.isprintable() or c in '\\/:*?"<>|' for c in value)):
        raise ValueError("raw name must be a plain .NEF basename, not a path")
    return value


def dimension(value):
    if not re.fullmatch(r"[1-9][0-9]{0,6}", value) or int(value) > MAX_DIM:
        raise ValueError(f"source dimensions must be integers in [1, {MAX_DIM}]")
    return int(value)


def number(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,6})(?:\.[0-9]{1,16})?", value):
        raise ValueError("expected a bounded unsigned decimal")
    return Fraction(value)


def squeeze_value(value):
    if re.fullmatch(r"[1-9][0-9]{0,15}:[1-9][0-9]{0,15}", value):
        left, right = value.split(":")
        factor = Fraction(int(left), int(right))
    elif re.fullmatch(r"(?:[1-7](?:\.[0-9]{1,12})?|8(?:\.0{1,12})?)", value):
        factor = Fraction(value)
    else:
        raise ValueError("de-squeeze must be a decimal or a numerator:denominator ratio")
    if not 1 <= factor <= 8:
        raise ValueError("de-squeeze must be in [1, 8]")
    return factor


def target_aspect(value):
    if value not in PRESETS:
        raise ValueError(f"target aspect must be one of {', '.join(PRESETS)}")
    return Fraction(value.replace(":", "/"))


def fixed(value, places=16):
    """Round a nonnegative Fraction once, without float intermediates."""
    factor = 10**places
    whole, rem = divmod(value.numerator * factor, value.denominator)
    if rem * 2 >= value.denominator:
        whole += 1
    integer, decimal = divmod(whole, factor)
    return f"{integer}.{decimal:0{places}d}"


def crop_edges(width, height, target, squeeze):
    """Exact maximum centered crop on the source plane, before serialization."""
    raw_aspect = target / squeeze
    span_x = min(Fraction(1), raw_aspect * height / width)
    span_y = min(Fraction(1), Fraction(width, height) / raw_aspect)
    if span_x * width < 1 or span_y * height < 1:
        raise ValueError("result would retain fewer than one source pixel on an axis")
    return dict(left=(1 - span_x) / 2, top=(1 - span_y) / 2,
                right=(1 + span_x) / 2, bottom=(1 + span_y) / 2)


def build_xmp(raw, width, height, preset, squeeze):
    coords = crop_edges(width, height, target_aspect(preset), squeeze)
    for prefix, uri in (("x", X), ("rdf", RDF), ("crs", CRS), ("zgeom", GEOM)):
        ET.register_namespace(prefix, uri)
    meta = ET.Element(q(X, "xmpmeta"))
    rdf = ET.SubElement(meta, q(RDF, "RDF"))
    props = {q(RDF, "about"): "", q(CRS, "RawFileName"): raw,
             q(CRS, "HasCrop"): "True", q(CRS, "CropAngle"): "0"}
    props.update({q(CRS, name): fixed(coords[key]) for key, name in EDGES.items()})
    props.update({q(GEOM, "Profile"): "1", q(GEOM, "SourceWidth"): str(width),
                  q(GEOM, "SourceHeight"): str(height), q(GEOM, "DisplayAspect"): preset,
                  q(GEOM, "HorizontalDesqueeze"): f"{squeeze.numerator}:{squeeze.denominator}"})
    ET.SubElement(rdf, q(RDF, "Description"), props)
    return ET.tostring(meta, encoding="utf-8", xml_declaration=True) + b"\n"


def parse_xmp(data):
    """Stream a fixed 3-element profile; reject DTDs before any entity parsing."""
    if len(data) > MAX_XML:
        raise ValueError(f"XMP exceeds {MAX_XML} bytes")
    data.decode("utf-8-sig")  # No alternate encodings or embedded decoder tricks.
    expected = (f"{X} xmpmeta", f"{RDF} RDF", f"{RDF} Description")
    attrs_allowed = {f"{RDF} about"} | {f"{ns} {k}" for ns, names in XML_FIELDS.items() for k in names}
    depth = count = 0
    fields = {}

    def start(tag, attrs):
        nonlocal depth, count, fields
        if depth >= len(expected) or count != depth or tag != expected[depth]:
            raise ValueError("not this tool's single-description XMP profile")
        if depth < 2 and attrs:
            raise ValueError("unexpected XML wrapper attributes")
        if depth == 2:
            if set(attrs) != attrs_allowed or attrs[f"{RDF} about"] != "":
                raise ValueError("missing or unsupported XMP recipe properties")
            fields = dict(attrs)
        depth += 1
        count += 1

    def end(_tag):
        nonlocal depth
        depth -= 1

    def char(data_chunk):
        if data_chunk.strip():
            raise ValueError("unexpected XML text")

    def reject(*_args):
        raise ValueError("DTD and custom entities are forbidden")

    def declaration(_version, encoding, _standalone):
        if encoding and encoding.lower() != "utf-8":
            raise ValueError("this XMP profile must use UTF-8")

    parser = expat.ParserCreate("UTF-8", " ")
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = char
    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    parser.XmlDeclHandler = declaration
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.Parse(data, True)
    if count != len(expected) or depth or not fields:
        raise ValueError("missing XMP recipe")
    return fields


def verify_xmp(data):
    """Verify serialized edges without calling crop_edges or regenerating XML."""
    attrs = parse_xmp(data)

    def get(ns, key):
        return attrs[f"{ns} {key}"]

    if (get(GEOM, "Profile") != "1" or get(CRS, "HasCrop") != "True"
            or number(get(CRS, "CropAngle")) != 0):
        raise ValueError("expected an enabled, unrotated, profile-1 crop")
    raw = raw_basename(get(CRS, "RawFileName"))
    width = dimension(get(GEOM, "SourceWidth"))
    height = dimension(get(GEOM, "SourceHeight"))
    preset = get(GEOM, "DisplayAspect")
    expected = target_aspect(preset)
    squeeze = squeeze_value(get(GEOM, "HorizontalDesqueeze"))
    rect = {key: number(get(CRS, name)) for key, name in EDGES.items()}
    l, t, r, b = (rect[key] for key in ("left", "top", "right", "bottom"))
    if not (0 <= l < r <= 1 and 0 <= t < b <= 1):
        raise ValueError("crop edges are not ordered inside [0, 1]")
    if abs(l + r - 1) > EDGE_EPS or abs(t + b - 1) > EDGE_EPS:
        raise ValueError("crop is not centered")
    if max(r - l, b - t) < 1 - EDGE_EPS:
        raise ValueError("crop is not largest-fitting")

    raw_w, raw_h = (r - l) * width, (b - t) * height
    if min(raw_w, raw_h) < 1 - EDGE_EPS * max(width, height):
        raise ValueError("crop span is less than one source pixel")
    display_w = raw_w * squeeze
    ratio = display_w / raw_h
    if abs(ratio - expected) > REL_EPS * expected:
        raise ValueError("de-squeezed aspect does not match the target")

    # Inverse witness: reconstruct the *cropped* normalized horizontal edges
    # from the requested display aspect and measured vertical span.
    inverse_span = expected * raw_h / squeeze / width
    inv_l, inv_r = (1 - inverse_span) / 2, (1 + inverse_span) / 2
    # Bound the effect of rounding both serialized vertical coordinates
    # (and therefore their span) before projecting back into normalized X.
    inverse_eps = EDGE_EPS * (1 + expected * height / squeeze / width)
    if abs(l - inv_l) > inverse_eps or abs(r - inv_r) > inverse_eps:
        raise ValueError("display-to-source inverse projection disagrees")

    return {
        "profile": "nef-xmp-sidecar/1",
        "raw_name_label_only": raw,
        "source_size_assumed_px": [width, height],
        "normalized_source_edges": {k: fixed(v) for k, v in rect.items()},
        "native_crop_px_continuous": [fixed(raw_w, 8), fixed(raw_h, 8)],
        "display_px_continuous": [fixed(display_w, 8), fixed(raw_h, 8)],
        "target_display_aspect": preset,
        "measured_display_aspect": fixed(ratio, 12),
        "horizontal_desqueeze": f"{squeeze.numerator}:{squeeze.denominator}",
        "inverse_check": "passed",
        "editor_application_verified": False,
    }


def xmp_path(path):
    if path.suffix.lower() != ".xmp" or ":" in path.name:
        raise ValueError("path must use an .xmp extension and cannot name a file stream")
    return path


def read_limited(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(xmp_path(path), flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_XML:
            raise ValueError(f"XMP must be a regular file at most {MAX_XML} bytes")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read(MAX_XML + 1)
    finally:
        os.close(fd)


def write_new(path, payload):
    # Stage alongside the destination; link publishes complete bytes without
    # clobbering an existing directory entry, including a symlink or hardlink.
    # Filesystems without hard links fail closed (no replacement fallback).
    path = xmp_path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".nef-xmp-", delete=False) as tmp:
        staging = tmp.name
        try:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.link(staging, path)
        finally:
            os.unlink(staging)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = cli.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="write a new recipe, never overwrite")
    create.add_argument("--raw-name", required=True, help="basename label only; file is never opened")
    create.add_argument("--width", required=True, help="upright full source width")
    create.add_argument("--height", required=True, help="upright full source height")
    create.add_argument("--ratio", required=True, choices=PRESETS, help="target after de-squeeze")
    create.add_argument("--squeeze", default="1", help="horizontal factor, e.g. 1.33 or 4:3")
    create.add_argument("--output", required=True, type=Path, help="new .xmp path")
    verify = sub.add_parser("verify", help="re-read the .xmp and independently verify its geometry")
    verify.add_argument("input", type=Path, help="existing .xmp path")
    args = cli.parse_args(argv)
    try:
        if args.command == "create":
            path = xmp_path(args.output)
            data = build_xmp(raw_basename(args.raw_name), dimension(args.width),
                             dimension(args.height), args.ratio, squeeze_value(args.squeeze))
            report = verify_xmp(data)
            write_new(path, data)
        else:
            path = xmp_path(args.input)
            report = verify_xmp(read_limited(path))
    except (OSError, ValueError, expat.ExpatError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
