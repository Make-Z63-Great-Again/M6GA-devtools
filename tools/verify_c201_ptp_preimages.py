"""Verify C2.01 PTP hook/callback preimages against the pinned stock EG."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
from z63_ptp_profile import verify as verify_ptp  # noqa: E402
from z63_debug_preimages import verify as verify_debug  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    try:
        original = args.firmware.read_bytes()
        report = verify_ptp(original)
        report["debug"] = verify_debug(original)
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, indent=2))
        return 1
    report["ok"] = True
    if not args.quiet:
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
