"""Read-only validation for a narrow generated-media fixture profile."""
import argparse
import hashlib
import json
import os
import re
import stat
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.parsers import expat

MAX_HEIF = 32 << 20
MAX_XMP = 256 << 10
MAX_MANIFEST = 64 << 10
MAX_FIXTURE = 1 << 20
MAX_BOXES = 4096
MAX_ITEMS = 256
MAX_EXTENTS = 4096
MAX_REFS = 4096
MAX_DIM = 65535
MAX_OUTPUT_WIDTH = 8 * MAX_DIM
HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"mif1", b"avif"}
CODED_TYPES = {b"hvc1", b"av01"}
IMAGE_TYPES = CODED_TYPES | {b"grid"}
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#|RDF"
XMPMETA = "adobe:ns:meta/|xmpmeta"
FIXTURE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,55}\.fixture", re.ASCII)
HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)


class Invalid(ValueError):
    """Validation failure, unsupported profile or resource ceiling."""


def need(condition, message):
    if not condition:
        raise Invalid(message)


@dataclass(frozen=True)
class Box:
    kind: bytes
    body: int
    end: int


class Reader:
    def __init__(self, data, start=0, end=None):
        self.data, self.pos = data, start
        self.end = len(data) if end is None else end

    def take(self, n):
        need(0 <= n <= self.end - self.pos, "truncated box field")
        p = self.pos
        self.pos += n
        return self.data[p:self.pos]

    def uint(self, n):
        return int.from_bytes(self.take(n), "big")

    def full(self, versions, flag_mask=0):
        v, f = self.uint(1), self.uint(3)
        need(v in versions and not f & ~flag_mask, "unsupported box version or flags")
        return v, f

    def done(self):
        need(self.pos == self.end, "unexpected trailing box data")


class Layout:
    def __init__(self, data):
        self.data = data
        self.count = 0

    def reader(self, box):
        return Reader(self.data, box.body, box.end)

    def boxes(self, start, end, top=False):
        r = Reader(self.data, start, end)
        while r.pos < end:
            at = r.pos
            size, kind = r.uint(4), r.take(4)
            if size == 1:
                size = r.uint(8)
            elif size == 0:
                need(top, "EOF-sized child box")
                size = end - at
            if kind == b"uuid":
                r.take(16)
            need(r.pos - at <= size <= end - at, "box exceeds parent or header")
            self.count += 1
            need(self.count <= MAX_BOXES, "box count limit")
            yield Box(kind, r.pos, at + size)
            r.pos = at + size


def unique(boxes, kind, optional=False):
    candidates = [b for b in boxes if b.kind == kind]
    need(len(candidates) == 1 or (optional and not candidates),
         "missing or duplicate " + kind.decode("ascii"))
    return candidates[0] if candidates else None


def declared_items(layout, box):
    r = layout.reader(box)
    v, _ = r.full((0, 1))
    count = r.uint(2 if v == 0 else 4)
    need(1 <= count <= MAX_ITEMS, "item count limit")
    children = list(layout.boxes(r.pos, r.end))
    need(len(children) == count, "iinf count mismatch")
    items = {}
    for child in children:
        need(child.kind == b"infe", "unexpected iinf child")
        r = layout.reader(child)
        v, _ = r.full((2, 3), 1)
        ident = r.uint(2 if v == 2 else 4)
        protection = r.uint(2)
        item_kind = r.take(4)
        need(ident and ident not in items and protection == 0,
             "zero/duplicate item ID or protected item")
        # Bounded NUL-terminated item name; MIME/URI's remaining descriptive fields are opaque.
        need(layout.data.find(b"\0", r.pos, min(r.end, r.pos + 1024)) >= 0,
             "unterminated or oversized item name")
        items[ident] = item_kind
    return items


def locations(layout, box, items, mdat_ranges, idat):
    r = layout.reader(box)
    v, _ = r.full((0, 1, 2))
    a, b = r.uint(1), r.uint(1)
    off_n, len_n, base_n, idx_n = a >> 4, a & 15, b >> 4, b & 15
    need(all(n in (0, 4, 8) for n in (off_n, len_n, base_n, idx_n)) and
         (v != 0 or idx_n == 0) and len_n != 0, "unsupported iloc field widths")
    width = 4 if v == 2 else 2
    count = r.uint(width)
    need(count == len(items), "iloc/iinf item count mismatch")
    seen, n_ext = set(), 0
    mdat_starts = [lo for lo, _ in mdat_ranges]
    for _ in range(count):
        ident = r.uint(width)
        method = r.uint(2) if v else 0
        reference = r.uint(2)
        base = r.uint(base_n)
        ne = r.uint(2)
        n_ext += ne
        need(ident in items and ident not in seen and reference == 0 and method in (0, 1),
             "unknown/duplicate location item or unsupported extent origin")
        need(1 <= ne and n_ext <= MAX_EXTENTS, "extent count limit")
        seen.add(ident)
        if method == 1:
            need(idat is not None, "idat extent without idat")
        for _ in range(ne):
            if v and idx_n:
                need(r.uint(idx_n) == 0, "unexpected extent index")
            off, size = r.uint(off_n), r.uint(len_n)
            start = base + off
            need(size > 0, "zero-length extent")
            if method == 1:
                need(start + size <= idat.end - idat.body, "extent escapes idat")
            else:
                parent = bisect_right(mdat_starts, start) - 1
                need(parent >= 0 and start + size <= mdat_ranges[parent][1], "extent escapes mdat")
    r.done()
    return n_ext


def properties(layout, box, items):
    children = list(layout.boxes(box.body, box.end))
    ipco = unique(children, b"ipco")
    props = list(layout.boxes(ipco.body, ipco.end))
    need(bool(props), "empty property container")
    mapping = {}
    associations = [b for b in children if b.kind == b"ipma"]
    need(bool(associations), "missing property associations")
    for child in associations:
        r = layout.reader(child)
        v, flags = r.full((0, 1), 1)
        count = r.uint(4)
        need(count <= len(items), "property table item count limit")
        for _ in range(count):
            ident = r.uint(4 if v else 2)
            need(ident in items and ident not in mapping, "unknown/duplicate property item")
            entries = []
            for _ in range(r.uint(1)):
                width = 2 if flags else 1
                essential = 1 << (width * 8 - 1)
                field = r.uint(width)
                index = field & (essential - 1)
                need(index <= len(props) and (index or not field),
                     "invalid property association index")
                if index:
                    entries.append(index)
            need(len(set(entries)) == len(entries), "duplicate property association")
            mapping[ident] = [props[i - 1] for i in entries]
        r.done()
    return mapping


def references(layout, box, items):
    if box is None:
        return []
    r = layout.reader(box)
    v, _ = r.full((0, 1))
    width = 4 if v else 2
    refs, seen = [], set()
    for child in layout.boxes(r.pos, r.end):
        r2 = layout.reader(child)
        src, count = r2.uint(width), r2.uint(2)
        need(src in items and 0 < count <= MAX_REFS - len(refs), "invalid reference count/source")
        for _ in range(count):
            dst = r2.uint(width)
            edge = (child.kind, src, dst)
            need(dst in items and dst != src and edge not in seen,
                 "unknown, self or duplicate item reference")
            seen.add(edge)
            refs.append(edge)
        r2.done()
    return refs


def image_metadata(layout, props):
    metadata = {}
    for kind in (b"ispe", b"pixi", b"hvcC", b"av1C"):
        p = unique(props, kind, optional=True)
        if p is None:
            continue
        r = layout.reader(p)
        if kind == b"ispe":
            r.full((0,))
            w, h = r.uint(4), r.uint(4)
            need(1 <= w <= MAX_DIM and 1 <= h <= MAX_DIM, "invalid image dimensions")
            r.done()
            metadata["size"] = [w, h]
        elif kind == b"pixi":
            r.full((0,))
            channels = r.uint(1)
            need(1 <= channels <= 16, "invalid pixi channel count")
            depths = list(r.take(channels))
            need(all(1 <= x <= 32 for x in depths), "invalid declared pixi depth")
            r.done()
            metadata["pixi_bits"] = depths
        elif kind == b"hvcC":
            header = r.take(23)
            need(header[0] == 1 and header[16] & 0xfc == 0xfc and
                 header[17] & 0xf8 == 0xf8 and header[18] & 0xf8 == 0xf8,
                 "invalid hvcC scalar header")
            luma, chroma = 8 + (header[17] & 7), 8 + (header[18] & 7)
            metadata["codec_bits"] = [luma, chroma, chroma] if header[16] & 3 else [luma]
            metadata["codec_bits_from"] = "hvcC"
        else:
            header = r.take(4)
            need(header[0] == 0x81 and (header[2] & 0x60) != 0x20,
                 "invalid av1C scalar header")
            bit = 12 if header[2] & 0x20 else (10 if header[2] & 0x40 else 8)
            metadata["codec_bits"] = [bit] if header[2] & 0x10 else [bit] * 3
            metadata["codec_bits_from"] = "av1C"
    need(not ({b"hvcC", b"av1C"} <= {p.kind for p in props}), "conflicting codec configs")
    if "pixi_bits" in metadata and "codec_bits" in metadata:
        # A monochrome codec can be declared with multiple reconstructed color channels.
        p, c = metadata["pixi_bits"], metadata["codec_bits"]
        need(p == c or (len(c) == 1 and all(x == c[0] for x in p)),
             "pixi and codec header disagree")
    return metadata


def validate_heif(data):
    """Validate a generated still-image HEIF/AVIF profile; never decode bytes in extents."""
    need(type(data) is bytes and len(data) <= MAX_HEIF, "HEIF byte limit")
    m = Layout(data)
    top = list(m.boxes(0, len(data), top=True))
    ftyp = unique(top, b"ftyp")
    need(top[0] == ftyp and not any(b.kind == b"moov" for b in top),
         "not a generated still-image layout")
    r = m.reader(ftyp)
    major = r.take(4)
    r.take(4)
    brands = [major]
    while r.pos < r.end:
        need(len(brands) <= 64, "too many brands")
        brands.append(r.take(4))
    need(bool(set(brands) & HEIF_BRANDS), "not a recognized HEIF-family brand")
    meta = unique(top, b"meta")
    r = m.reader(meta)
    r.full((0,))
    children = list(m.boxes(r.pos, r.end))
    r = m.reader(unique(children, b"hdlr"))
    r.full((0,))
    need(r.uint(4) == 0 and r.take(4) == b"pict", "not a picture metadata handler")
    r.take(12)
    r = m.reader(unique(children, b"pitm"))
    v, _ = r.full((0, 1))
    primary = r.uint(2 if v == 0 else 4)
    r.done()
    items = declared_items(m, unique(children, b"iinf"))
    need(items.get(primary) in IMAGE_TYPES, "unsupported or missing primary item")
    ranges = [(b.body, b.end) for b in top if b.kind == b"mdat"]
    extent_count = locations(m, unique(children, b"iloc"), items, ranges,
                             unique(children, b"idat", optional=True))
    mapping = properties(m, unique(children, b"iprp"), items)
    edges = references(m, unique(children, b"iref", optional=True), items)
    details = {}
    dependencies = defaultdict(list)
    for kind, src, dst in edges:
        if kind == b"dimg":
            dependencies[src].append(dst)
            need(items[src] == b"grid" and items[dst] in IMAGE_TYPES, "unsupported derived-image edge")
    for ident, kind in items.items():
        if kind not in IMAGE_TYPES:
            continue
        md = image_metadata(m, mapping.get(ident, []))
        need("size" in md, "image item lacks ispe dimensions")
        expected = {b"hvc1": "hvcC", b"av01": "av1C"}.get(kind)
        need(md.get("codec_bits_from") == expected, "wrong or missing image codec config")
        details[ident] = md

    depth = {}
    pending = set(details)
    while pending:
        ready = {i for i in pending if all(j in depth for j in dependencies[i])}
        need(bool(ready), "derived-image reference cycle")
        for i in ready:
            md = details[i]
            d = md.get("pixi_bits", md.get("codec_bits"))
            source = "pixi" if "pixi_bits" in md else md.get("codec_bits_from")
            if items[i] == b"grid":
                dep = dependencies[i]
                need(bool(dep), "grid has no source tiles")
                tile_depths = {tuple(depth[j]["bits"]) for j in dep}
                need(len(tile_depths) == 1, "grid tiles have inconsistent declared depth")
                tile = list(next(iter(tile_depths)))
                need(d is None or d == tile or (len(tile) == 1 and all(x == tile[0] for x in d)),
                     "grid pixi and tile headers disagree")
                if d is None:
                    d, source = tile, "consistent dimg tile metadata"
            depth[i] = {"bits": d, "source": source}
        pending -= ready

    def label(value):
        return value.decode("ascii", "backslashreplace")

    p = details[primary]
    return {
        "validation": "generated_container_metadata_only",
        "major_brand": label(major),
        "box_count": m.count,
        "item_count": len(items),
        "extent_count": extent_count,
        "primary": {"id": primary, "type": label(items[primary]), "size": p["size"], **depth[primary]},
        "items": [{"id": i, "type": label(t), **details.get(i, {}), **depth.get(i, {})}
                  for i, t in sorted(items.items())],
        "references": [{"type": label(k), "from": a, "to": b} for k, a, b in edges],
    }


def validate_xmp(data):
    """Syntax and limits for one UTF-8 RDF/XMP envelope; no fetching or rewriting."""
    need(type(data) is bytes and 0 < len(data) <= MAX_XMP, "XMP byte limit")
    need(b"\0" not in data, "XMP must be UTF-8 XML without NUL bytes")
    try:
        data.decode("utf-8")
    except UnicodeError as e:
        raise Invalid("XMP must be UTF-8") from e
    p = expat.ParserCreate(encoding="UTF-8", namespace_separator="|")
    depth = nodes = rdf = ns = 0

    def forbidden(*_):
        raise Invalid("XMP DTD/entity declarations, external references and encodings are forbidden")

    def declaration(_version, encoding, _standalone):
        if encoding is not None and encoding.lower() != "utf-8":
            forbidden()

    def namespace(_prefix, _uri):
        nonlocal ns
        ns += 1
        need(ns <= 256, "XMP namespace declaration limit")

    def start(name, attrs):
        nonlocal depth, nodes, rdf
        depth += 1
        nodes += 1
        if nodes == 1:
            need(name in (XMPMETA, RDF), "XMP root is not xmpmeta or RDF")
        need(depth <= 24 and nodes <= 2048 and len(attrs) <= 32, "XMP structure limit")
        if name == RDF:
            need(depth <= 2, "nested RDF envelope")
            rdf += 1
            need(rdf == 1, "duplicate RDF envelope")

    def end(_name):
        nonlocal depth
        depth -= 1

    p.XmlDeclHandler = declaration
    p.StartNamespaceDeclHandler = namespace
    p.StartElementHandler, p.EndElementHandler = start, end
    p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.ExternalEntityRefHandler = forbidden
    p.UnparsedEntityDeclHandler = p.SkippedEntityHandler = p.NotationDeclHandler = forbidden
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        p.Parse(data, True)
    except expat.ExpatError as e:
        raise Invalid(f"malformed XMP XML (line {e.lineno}, column {e.offset})") from e
    need(rdf == 1, "missing RDF envelope")
    return {"validation": "xmp_envelope_only", "nodes": nodes, "bytes": len(data)}


def integer(x, lo, hi):
    return type(x) is int and lo <= x <= hi


def desqueeze_crop(width, height, numerator, denominator, crop=None):
    """Horizontally desqueeze then crop on the resulting integer pixel grid."""
    need(integer(width, 1, MAX_DIM) and integer(height, 1, MAX_DIM), "invalid source dimensions")
    need(integer(numerator, 1, 1000000) and integer(denominator, 1, 1000000) and
         denominator <= numerator <= 8 * denominator, "invalid rational squeeze factor")
    full_w = (2 * width * numerator + denominator) // (2 * denominator)
    if crop is None:
        crop = (0, 0, full_w, height)
    need(isinstance(crop, (tuple, list)) and len(crop) == 4 and
         all(integer(v, 0, MAX_OUTPUT_WIDTH) for v in crop), "invalid crop")
    x, y, w, h = crop
    need(w > 0 and h > 0 and x + w <= full_w and y + h <= height, "crop escapes desqueezed grid")
    return {"source": [width, height], "desqueezed": [full_w, height],
            "crop_xywh": list(crop), "output": [w, h], "resampled": False}


def json_pairs(pairs):
    obj = {}
    for k, v in pairs:
        need(k not in obj, "duplicate JSON key")
        obj[k] = v
    return obj


def reject_json_constant(_):
    raise Invalid("nonstandard JSON constant")


def load_json(data):
    need(type(data) is bytes and 0 < len(data) <= MAX_MANIFEST, "manifest byte limit")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=json_pairs,
                          parse_constant=reject_json_constant)
    except Invalid:
        raise
    except (ValueError, RecursionError) as e:
        raise Invalid("invalid UTF-8 JSON manifest") from e


def fields(obj, expected):
    return type(obj) is dict and set(obj) == set(expected.split())


def fixture_name(name):
    return type(name) is str and bool(FIXTURE_NAME.fullmatch(name))


def validate_shift_manifest(data, fixtures):
    """Validate an explicit in-memory mapping name -> synthetic opaque bytes."""
    m = load_json(data)
    need(fields(m, "schema width height reference frames") and
         m["schema"] == "synthetic_pixel_shift_v1", "unknown synthetic manifest schema")
    need(integer(m["width"], 1, MAX_DIM) and integer(m["height"], 1, MAX_DIM),
         "invalid manifest dimensions")
    frames = m["frames"]
    need(type(frames) is list and len(frames) in (4, 8, 16, 32), "unsupported fixture frame count")
    need(type(fixtures) is dict and len(fixtures) == len(frames), "wrong explicit fixture count")
    need(all(fixture_name(name) for name in fixtures), "invalid explicit fixture filename")
    names, total = set(), 0
    for index, frame in enumerate(frames):
        need(fields(frame, "index name offset_half_px bytes sha256"), "invalid fixture frame fields")
        name, offset = frame["name"], frame["offset_half_px"]
        need(type(frame["index"]) is int and frame["index"] == index, "fixture indexes not ordered")
        need(fixture_name(name) and name not in names and name in fixtures, "duplicate/missing fixture")
        need(type(offset) is list and len(offset) == 2 and all(integer(v, -8, 8) for v in offset),
             "invalid half-pixel fixture offset")
        n, digest = frame["bytes"], frame["sha256"]
        need(integer(n, 1, MAX_FIXTURE) and type(digest) is str and bool(HEX64.fullmatch(digest)),
             "invalid fixture size/digest declaration")
        payload = fixtures[name]
        need(type(payload) is bytes and len(payload) == n, "fixture byte count mismatch")
        need(hashlib.sha256(payload).hexdigest() == digest, "fixture SHA-256 mismatch")
        names.add(name)
        total += n
    need(fixture_name(m["reference"]) and m["reference"] in names, "unknown reference frame")
    return {"validation": "explicit_synthetic_fixtures_only", "frames": len(frames),
            "reference": m["reference"], "declared_size": [m["width"], m["height"]], "bytes": total}


def read_regular(path, maximum):
    # O_NONBLOCK avoids hanging on a FIFO; payload must be an explicitly named regular file.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        st = os.fstat(handle.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_size <= maximum, "not a bounded regular file")
        data = handle.read(maximum + 1)
        need(len(data) == st.st_size and len(data) <= maximum, "file size changed or limit exceeded")
        return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("heif", "xmp"):
        modes.add_parser(mode).add_argument("path", type=Path)
    geometry = modes.add_parser("geometry")
    for field in ("width", "height", "numerator", "denominator"):
        geometry.add_argument(field, type=int)
    geometry.add_argument("--crop", nargs=4, type=int, metavar=("X", "Y", "W", "H"))
    shift = modes.add_parser("pixel-shift")
    shift.add_argument("manifest", type=Path)
    shift.add_argument("--fixture", action="append", default=[], metavar="NAME=PATH")
    args = parser.parse_args(argv)
    try:
        if args.mode == "heif":
            result = validate_heif(read_regular(args.path, MAX_HEIF))
        elif args.mode == "xmp":
            result = validate_xmp(read_regular(args.path, MAX_XMP))
        elif args.mode == "geometry":
            result = desqueeze_crop(args.width, args.height, args.numerator, args.denominator, args.crop)
        else:
            need(len(args.fixture) in (4, 8, 16, 32), "wrong explicit fixture count")
            manifest = read_regular(args.manifest, MAX_MANIFEST)
            explicit = {}
            for spec in args.fixture:
                name, sep, path = spec.partition("=")
                need(sep and path and fixture_name(name) and name not in explicit,
                     "invalid/duplicate explicit fixture argument")
                # The name and path are both caller-provided; manifest strings are never opened.
                need(Path(path).suffix == ".fixture", "only explicit .fixture inputs are allowed")
                explicit[name] = read_regular(path, MAX_FIXTURE)
            result = validate_shift_manifest(manifest, explicit)
    except (Invalid, OSError) as e:
        parser.exit(2, f"validation failed: {e}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
