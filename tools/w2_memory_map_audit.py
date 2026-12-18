"""Read-only, unitless checker for explicitly synthetic allocation declarations.

Run: python3 w2_memory_map_audit.py < fixture.json
Intervals are half-open: [offset, offset + length). The checker reports
invariant violations only; it does not calculate free or usable regions.
"""

import json
import sys

FORMAT = "toy-arena-v1"
MAX_SLOTS = 4096
MAX_ROWS = 2048
MAX_BYTES = 128 * 1024
REPORT = "toy-arena-audit-v1"
ISSUES = ("bounds", "alignment", "overlap")

USAGE = """Usage: python3 w2_memory_map_audit.py < fixture.json

Input, one UTF-8 JSON object using unitless slots:
{"format":"toy-arena-v1","arena_slots":32,
 "allocations":[{"offset":0,"length":4,"alignment":2}]}

The report gives per-issue row counts and zero-based input row indexes.
Only in-arena relative starts are shown, and only for flagged rows.
Overlaps are checked between in-bounds intervals, including misaligned ones.
Exit 0: pass; 1: violations; 2: invalid input. No live input or map support.
"""


class InvalidInput(ValueError):
    """A fixed, non-sensitive reason why the input could not be checked."""


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInput("duplicate_field")
        result[key] = value
    return result


def _small_integer(token):
    if len(token.lstrip("-")) > 5:
        raise InvalidInput("integer_limit")
    return int(token)


def _reject_non_integer(_token):
    raise InvalidInput("non_integer_number")


def audit_bytes(payload):
    """Return a redacted report and an exit code from a synthetic JSON fixture."""
    if len(payload) > MAX_BYTES:
        return _invalid("input_limit")
    try:
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_int=_small_integer,
            parse_float=_reject_non_integer,
            parse_constant=_reject_non_integer,
        )
        return _audit_document(document)
    except InvalidInput as exc:
        return _invalid(str(exc))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        return _invalid("invalid_json")


def _invalid(reason):
    return {"report": REPORT, "status": "invalid", "reason": reason}, 2


def _audit_document(document):
    if type(document) is not dict or set(document) != {
        "format", "arena_slots", "allocations"
    }:
        raise InvalidInput("document_shape")
    if document["format"] != FORMAT:
        raise InvalidInput("fixture_format")
    slots = document["arena_slots"]
    if type(slots) is not int or not 1 <= slots <= MAX_SLOTS:
        raise InvalidInput("arena_limit")
    rows = document["allocations"]
    if type(rows) is not list or len(rows) > MAX_ROWS:
        raise InvalidInput("allocation_limit")

    findings = [set() for _ in rows]
    intervals = []
    for index, row in enumerate(rows):
        if type(row) is not dict or set(row) != {"offset", "length", "alignment"}:
            raise InvalidInput("allocation_shape")
        offset, length, alignment = (row[k] for k in ("offset", "length", "alignment"))
        if any(type(value) is not int for value in (offset, length, alignment)):
            raise InvalidInput("allocation_type")
        if not 1 <= alignment <= MAX_SLOTS or alignment & (alignment - 1):
            raise InvalidInput("alignment_value")
        if not 0 <= offset < slots or not 1 <= length <= slots - offset:
            findings[index].add("bounds")
        else:
            intervals.append((offset, offset + length, index))
        if offset % alignment != 0:
            findings[index].add("alignment")

    # Every overlapping later interval starts before an earlier maximum end.
    # Mark both participants. This identifies implicated rows, not every pair.
    farthest_end, farthest_index = -1, None
    for start, end, index in sorted(intervals):
        if start < farthest_end:
            findings[index].add("overlap")
            findings[farthest_index].add("overlap")
        if end > farthest_end:
            farthest_end, farthest_index = end, index

    counts = {issue: 0 for issue in ISSUES}
    redacted = []
    for index, violations in enumerate(findings):
        if not violations:
            continue
        ordered = [issue for issue in ISSUES if issue in violations]
        for issue in ordered:
            counts[issue] += 1
        item = {"row": index, "violations": ordered}
        offset = rows[index]["offset"]
        if 0 <= offset < slots:
            item["relative_slot"] = offset
        redacted.append(item)

    return {
        "report": REPORT,
        "status": "fail" if redacted else "pass",
        "allocations_checked": len(rows),
        "counts": counts,
        "findings": redacted,
    }, int(bool(redacted))


def main(argv=None, stdin=None, stdout=None):
    """CLI frontend; streams may be injected for dependency-free tests."""
    args = sys.argv[1:] if argv is None else argv
    source = sys.stdin.buffer if stdin is None else stdin
    target = sys.stdout if stdout is None else stdout
    if args == ["--help"] or args == ["-h"]:
        target.write(USAGE)
        return 0
    if args:
        report, code = _invalid("unexpected_argument")
    else:
        try:
            report, code = audit_bytes(source.read(MAX_BYTES + 1))
        except OSError:
            report, code = _invalid("input_read_error")
    print(json.dumps(report, sort_keys=True, separators=(",", ":")), file=target)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
