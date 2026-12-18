#!/usr/bin/env python3
"""Reject private host paths and private input references in public deliverables."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = (
    ".github/workflows",
    "README.md",
    "docs/fenestra-dev",
    "docs/z63-debug-bridge.md",
    "skills",
    "scripts",
)
PATTERNS = (
    re.compile(r"(?<![A-Za-z])[C-Z]:\\"),
    re.compile(r"(?<!<)/Users/"),
    re.compile(r"(?<!<)/home/"),
    re.compile(r"\bZ63_STOCK_EG_201\b"),
    re.compile(r"\bFENESTRA_Z63_ORIGINAL\b"),
    re.compile(r"\beg\.bi\b"),
    re.compile(r"\b236bbd87[0-9a-fA-F]*\b"),
    re.compile(r"\bbackup-E-\d{8}\b"),
)


def files():
    for relative in PUBLIC:
        path = ROOT / relative
        if path.is_file():
            yield path
        elif path.is_dir():
            yield from sorted(path.rglob("*"))


def main():
    findings = []
    for path in files():
        if not path.is_file() or path.suffix.lower() not in {
                ".md", ".py", ".ps1", ".sh", ".yml", ".yaml"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for pattern in PATTERNS:
                if pattern.search(line):
                    findings.append((path.relative_to(ROOT).as_posix(), number,
                                     pattern.pattern, line.strip()))
    if findings:
        for relative, number, pattern, line in findings:
            print(f"{relative}:{number}: {pattern}: {line}", file=sys.stderr)
        print(f"sanitization failed: {len(findings)} finding(s)", file=sys.stderr)
        return 1
    print("sanitization passed: no private path, key, or firmware reference")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
