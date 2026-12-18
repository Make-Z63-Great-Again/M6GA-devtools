#!/usr/bin/env python3
"""Read-only Z6III C2.01 hardware smoke collector (JSON report).

Collects status, modules, logs, menu and registers via the controlled debug
bridge (supports protocol v2 and read-only v1 auto-negotiation fallback).
Never writes Flash, NOR, NAND, NVM, firmware or card files.
"""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import z63_debug_cli as cli  # noqa: E402


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    return cli.main(["smoke", *args])


if __name__ == "__main__":
    raise SystemExit(main())
