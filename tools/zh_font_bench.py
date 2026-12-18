#!/usr/bin/env python3
"""Check a user-provided Han list against an offline glyph lookup manifest."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import sys
import time
import unicodedata

SCHEMA = "zh-hif-lookup-v1"
REQUIRED = 3500


def tag(cp):
    return f"U+{cp:04X}"


def codepoint(text):
    if not isinstance(text, str):
        raise ValueError("codepoint must be a string")
    if re.fullmatch(r"U\+[0-9A-Fa-f]{4,6}", text):
        cp = int(text[2:], 16)
    elif len(text) == 1:
        cp = ord(text)
    else:
        raise ValueError(f"expected one scalar or U+XXXX, got {text!r}")
    if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
        raise ValueError(f"invalid Unicode scalar {text!r}")
    return cp


def parse_list(text, required=REQUIRED):
    seen = set()
    items = []
    for no, line in enumerate(text.splitlines(), 1):
        part = line.split("#", 1)[0].strip()
        if not part:
            continue
        try:
            cp = codepoint(part)
            name = unicodedata.name(chr(cp), "")
            if not name.startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-")):
                raise ValueError(f"{tag(cp)} is not an assigned Han ideograph in this Unicode database")
            if cp in seen:
                raise ValueError(f"duplicate {tag(cp)}")
        except ValueError as e:
            raise ValueError(f"Han list line {no}: {e}") from e
        seen.add(cp)
        items.append(cp)
    if len(items) != required:
        raise ValueError(f"expected {required} unique Han codepoints, got {len(items)}")
    return items


def pairs_unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"duplicate JSON key {k!r}")
        result[k] = v
    return result


def parse_manifest(text):
    d = json.loads(text, object_pairs_hook=pairs_unique)
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ValueError(f"expected {SCHEMA} manifest")
    source = d.get("source")
    glyphs = d.get("codepoints")
    if not isinstance(source, str) or not source.strip() or not isinstance(glyphs, list):
        raise ValueError("manifest requires nonempty source and codepoints array")
    coverage = set()
    for n, value in enumerate(glyphs, 1):
        try:
            cp = codepoint(value)
            if cp in coverage:
                raise ValueError(f"duplicate {tag(cp)}")
        except ValueError as e:
            raise ValueError(f"manifest entry {n}: {e}") from e
        coverage.add(cp)
    return source, coverage


def shuffled(items, seed):
    def key(cp):
        return hashlib.sha256(f"{seed}:{cp:06X}".encode("ascii")).digest(), cp
    return sorted(items, key=key)


def nearest_rank_95(xs):
    return sorted(xs)[(95 * len(xs) + 99) // 100 - 1]


def bench(index, queries, sample_count, passes, reference_coverage):
    contains = index.__contains__
    one_pass_hits = sum(cp in reference_coverage for cp in queries)

    def run(n):
        return sum(sum(map(contains, queries)) for _ in range(n))

    if run(1) != one_pass_hits:
        raise RuntimeError("lookup warmup tally disagrees with manifest")
    ns = []
    lookups = len(queries) * passes
    for _ in range(sample_count):
        start = time.perf_counter_ns()
        hits = run(passes)
        ns.append(time.perf_counter_ns() - start)
        if hits != one_pass_hits * passes:
            raise RuntimeError("lookup tally disagrees with manifest")
    return {
        "queries_per_pass": len(queries), "hits_per_pass": one_pass_hits,
        "misses_per_pass": len(queries) - one_pass_hits,
        "query_sha256": hashlib.sha256(b"".join(c.to_bytes(4, "big") for c in queries)).hexdigest(),
        "lookups_per_sample": lookups, "samples_ns": ns,
        "median_batch_ns_per_lookup": round(statistics.median(ns) / lookups, 2),
        "p95_batch_ns_per_lookup": round(nearest_rank_95(ns) / lookups, 2),
    }


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--han-list", required=True, help="UTF-8 list you have rights to use; exactly 3500 unique Han scalars")
    p.add_argument("--han-source", required=True, help="record the list's source and usage permission")
    p.add_argument("--manifest", required=True, help=f"read-only {SCHEMA} JSON projection")
    p.add_argument("--seed", type=int, default=6305)
    p.add_argument("--samples", type=int, default=21)
    p.add_argument("--passes", type=int, default=10)
    p.add_argument("--require-full", action="store_true", help="return 1 if any Han entry is absent")
    args = p.parse_args(argv)
    try:
        if not args.han_source.strip():
            raise ValueError("--han-source must be nonempty")
        if not 1 <= args.samples <= 100 or not 1 <= args.passes <= 100:
            raise ValueError("--samples and --passes must be between 1 and 100")
        han_bytes = Path(args.han_list).read_bytes()
        manifest_bytes = Path(args.manifest).read_bytes()
        requested = parse_list(han_bytes.decode("utf-8-sig"))
        source, coverage = parse_manifest(manifest_bytes.decode("utf-8-sig"))
    except (OSError, ValueError) as e:
        p.error(str(e))
    missing = [cp for cp in requested if cp not in coverage]
    hit_count = len(requested) - len(missing)
    order = shuffled(requested, args.seed)
    # A repeated 32-codepoint slice models locality without claiming a renderer cache.
    hot = (order[:32] * ((len(order) + 31) // 32))[:len(order)]
    index = dict.fromkeys(coverage, True)
    results = {
        name: bench(index, seq, args.samples, args.passes, coverage)
        for name, seq in (("list_order", requested), ("stable_shuffled", order),
                          ("repeated_32", hot))
    }
    report = {
        "scope": "host Python dictionary lookup, no font bytes, rendering or camera timing",
        "manifest_source_unverified": source, "manifest_sha256": digest(manifest_bytes),
        "han_source_declared": args.han_source, "han_list_sha256": digest(han_bytes),
        "unicode_database": unicodedata.unidata_version, "seed": args.seed,
        "coverage": {"requested": len(requested), "manifest_codepoints": len(coverage),
                     "hits": hit_count, "misses": len(missing),
                     "indexed_coverage_pct": round(100 * hit_count / len(requested), 4),
                     "missing_codepoints": [tag(c) for c in missing]},
        "workloads": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(args.require_full and bool(missing))


if __name__ == "__main__":
    sys.exit(main())
