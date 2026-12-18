#!/usr/bin/env python3
"""Offline Chinese-label width checks. No font rendering or camera access."""
import argparse
import json
from pathlib import Path
import sys
import unicodedata

METRIC_SCHEMA = "zh-glyph-metrics-v1"
SCENARIO_SCHEMA = "zh-layout-scenarios-v1"
# Made-up content boxes, not screen resolutions or Nikon measurements.
SCENARIOS = [
    {"id": "lcd-mode", "surface": "LCD", "font": "normal",
     "text": "照片拍摄菜单", "box_px": 124, "reserved_px": 16},
    {"id": "lcd-mixed-value", "surface": "LCD", "font": "normal",
     "text": "自动 ISO 12800", "box_px": 132, "reserved_px": 12},
    {"id": "evf-message", "surface": "EVF", "font": "compact",
     "text": "当前拍摄设置无法使用", "box_px": 124, "reserved_px": 16},
    {"id": "i-menu-tile", "surface": "i-menu", "font": "compact",
     "text": "自动对焦区域模式", "box_px": 100, "reserved_px": 12},
    {"id": "i-menu-values", "surface": "i-menu", "font": "compact",
     "text": "快门 1/125 s", "box_px": 100, "reserved_px": 16},
]


def pairs_unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def read_json(path):
    with Path(path).open(encoding="utf-8-sig") as f:
        return json.load(f, object_pairs_hook=pairs_unique)


def profile_data(d, schema, items):
    if not isinstance(d, dict) or d.get("schema") != schema:
        raise ValueError(f"expected {schema} object")
    source = d.get("source")
    if not isinstance(source, str) or not source.strip() or items not in d:
        raise ValueError(f"{schema} needs nonempty source and {items}")
    return source, d[items]


def width_int(value):
    return type(value) is int and value >= 0


def safe_scalar(c):
    # Intended for one-line Chinese, Latin, digits, and common punctuation.
    # Deliberately reject combining marks, joiners, emoji, and other scripts.
    if len(c) != 1:
        return False
    if " " <= c <= "~":
        return True
    n, cat = ord(c), unicodedata.category(c)
    name = unicodedata.name(c, "")
    return (name.startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))
            or (0x3000 <= n <= 0x303F and cat[0] in "PZ")
            or (0xFF01 <= n <= 0xFF60 and cat[0] in "LNPS")
            or c in "…·—–‘’“”×°℃±−")


def validate_metrics(d):
    source, fonts = profile_data(d, METRIC_SCHEMA, "fonts")
    if not isinstance(fonts, dict) or not fonts:
        raise ValueError("fonts must be a nonempty object")
    for name, table in fonts.items():
        if not name.strip() or not isinstance(table, dict) or not table:
            raise ValueError(f"invalid font profile {name!r}")
        for glyph, width in table.items():
            if not safe_scalar(glyph) or not width_int(width):
                raise ValueError(f"invalid glyph or nonnegative integer advance: {name}/{glyph!r}")
    return source, fonts


def validate_scenarios(d, fonts):
    source, cases = profile_data(d, SCENARIO_SCHEMA, "cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("cases must be a nonempty array")
    ids = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("each case must be an object")
        for field in ("id", "font", "surface", "text"):
            if not isinstance(case.get(field), str) or not case[field].strip():
                raise ValueError(f"case needs nonempty {field}")
        if case["id"] in ids:
            raise ValueError(f"duplicate case id {case['id']}")
        ids.add(case["id"])
        if case["font"] not in fonts:
            raise ValueError(f"unknown case font {case['font']!r}")
        for field in ("box_px", "reserved_px"):
            if not width_int(case.get(field)):
                raise ValueError(f"{case['id']}: {field} must be a nonnegative integer")
        if case["reserved_px"] > case["box_px"]:
            raise ValueError(f"{case['id']}: reserved width exceeds box width")
    return source, cases


def check_case(case, table, min_slack=2):
    s = case["text"]
    budget = case["box_px"] - case["reserved_px"]
    result = {"id": case["id"], "surface": case["surface"], "font": case["font"],
              "text": s, "box_px": case["box_px"], "reserved_px": case["reserved_px"],
              "budget_px": budget, "text_px": None, "remaining_px": None,
              "shown": None, "shown_px": None}
    invalid = list(dict.fromkeys(c for c in s if not safe_scalar(c)))
    missing = list(dict.fromkeys(c for c in s if c not in table))
    if invalid:
        return dict(result, status="unsupported",
                    unsupported=[f"U+{ord(c):04X}" for c in invalid])
    if missing:
        return dict(result, status="unmeasured", missing=missing)
    full = sum(table[c] for c in s)
    remaining = budget - full
    result.update(text_px=full, remaining_px=remaining)
    if remaining >= 0:
        return dict(result, status="tight" if remaining < min_slack else "fit",
                    shown=s, shown_px=full)
    result["status"] = "overflow"
    if "…" not in table:
        return dict(result, truncation="ellipsis_unmeasured")
    mark = table["…"]
    if mark > budget:
        return dict(result, shown="", shown_px=0, truncation="no_room_for_ellipsis")
    used = mark
    prefix = 0
    for c in s:
        nxt = used + table[c]
        if nxt > budget:
            break
        used = nxt
        prefix += 1
    return dict(result, shown=s[:prefix] + "…", shown_px=used, truncation="tail_ellipsis")


def demo_metrics():
    sample = set("…".join(c["text"] for c in SCENARIOS) + "…")
    fonts = {}
    for name, han, latin in [("normal", 18, 9), ("compact", 15, 8)]:
        fonts[name] = {c: (han if ord(c) > 127 else
                          max(1, latin - 4) if c in " /Iil." else latin)
                       for c in sorted(sample)}
    return {"schema": METRIC_SCHEMA, "source": "invented advances for fixture only",
            "fonts": fonts}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    inputs = p.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--demo", action="store_true", help="use synthetic glyph advances")
    inputs.add_argument("--metrics", help="read user-supplied glyph advances JSON")
    p.add_argument("--scenarios", help="replace built-in hypothetical boxes with scenario JSON")
    p.add_argument("--min-slack", type=int, default=2, help="warn below this many spare pixels")
    p.add_argument("--gate", action="store_true", help="return 1 if any case overflows or cannot be checked")
    args = p.parse_args(argv)
    try:
        if args.min_slack < 0:
            raise ValueError("--min-slack must be nonnegative")
        metric_source, fonts = validate_metrics(demo_metrics() if args.demo else read_json(args.metrics))
        scenario_source, cases = validate_scenarios(
            read_json(args.scenarios) if args.scenarios else {
                "schema": SCENARIO_SCHEMA, "source": "built-in hypothetical content boxes",
                "cases": SCENARIOS}, fonts)
        results = [check_case(c, fonts[c["font"]], args.min_slack) for c in cases]
    except (OSError, ValueError) as e:
        p.error(str(e))
    counts = {status: sum(r["status"] == status for r in results)
              for status in ("fit", "tight", "overflow", "unmeasured", "unsupported")}
    report = {
        "measurement_scope": "offline additive glyph advances, not camera measurement",
        "metric_mode": "synthetic" if args.demo else "user_supplied_unverified",
        "metric_source": metric_source, "scenario_source": scenario_source,
        "minimum_slack_px": args.min_slack, "counts": counts, "cases": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(args.gate and any(counts[s] for s in ("overflow", "unmeasured", "unsupported")))


if __name__ == "__main__":
    sys.exit(main())
