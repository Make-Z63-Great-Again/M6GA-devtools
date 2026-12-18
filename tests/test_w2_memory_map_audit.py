from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
import io
import json
import random
import unittest

import w2_memory_map_audit as audit


def fixture(rows, slots=32):
    return json.dumps({
        "format": "toy-arena-v1",
        "arena_slots": slots,
        "allocations": rows,
    }).encode("utf-8")


def allocation(offset, length, alignment=1):
    return {"offset": offset, "length": length, "alignment": alignment}


class ArenaAuditTests(unittest.TestCase):
    def test_empty_arena(self):
        report, code = audit.audit_bytes(fixture([]))
        self.assertEqual(code, 0)
        self.assertEqual(report["allocations_checked"], 0)
        self.assertEqual(report["findings"], [])

    def test_adjacency_and_exact_end_are_valid(self):
        report, code = audit.audit_bytes(fixture([
            allocation(16, 16, 16), allocation(0, 16, 16),
        ]))
        self.assertEqual(code, 0)
        self.assertEqual(report["counts"], dict(bounds=0, alignment=0, overlap=0))

    def test_alignment_and_overlap_both_reported(self):
        report, code = audit.audit_bytes(fixture([
            allocation(4, 4, 4), allocation(5, 4, 4),
        ]))
        self.assertEqual(code, 1)
        self.assertEqual(report["counts"], dict(bounds=0, alignment=1, overlap=2))
        self.assertEqual(report["findings"][1], {
            "relative_slot": 5, "row": 1, "violations": ["alignment", "overlap"],
        })

    def test_nested_ranges_and_identical_starts(self):
        report, code = audit.audit_bytes(fixture([
            allocation(0, 16), allocation(4, 1), allocation(8, 1),
            allocation(8, 1), allocation(16, 1),
        ]))
        self.assertEqual(code, 1)
        self.assertEqual(report["counts"]["overlap"], 4)
        self.assertEqual([item["row"] for item in report["findings"]], [0, 1, 2, 3])

    def test_bounds_and_redacted_external_offsets(self):
        report, code = audit.audit_bytes(fixture([
            allocation(-13, 5), allocation(34, 2), allocation(31, 2),
            allocation(0, 0), allocation(1, -1), allocation(0, 32),
        ]))
        self.assertEqual(code, 1)
        self.assertEqual(report["counts"], dict(bounds=5, alignment=0, overlap=0))
        self.assertNotIn("relative_slot", report["findings"][0])
        self.assertNotIn("relative_slot", report["findings"][1])
        self.assertEqual(report["findings"][2]["relative_slot"], 31)
        self.assertNotIn("-13", json.dumps(report))

    def test_random_overlaps_match_pairwise_reference(self):
        rng = random.Random(27)
        for _ in range(150):
            bounds = []
            for _ in range(rng.randrange(0, 40)):
                left = rng.randrange(32)
                bounds.append((left, rng.randrange(left + 1, 33)))
            report, _ = audit.audit_bytes(fixture([
                allocation(left, right - left) for left, right in bounds
            ]))
            expected = {
                i for i, (ai, bi) in enumerate(bounds)
                if any(i != j and ai < bj and aj < bi
                       for j, (aj, bj) in enumerate(bounds))
            }
            actual = {row["row"] for row in report["findings"]}
            self.assertEqual(actual, expected)

    def test_schema_rejects_non_synthetic_labels_and_boolean(self):
        cases = [
            (fixture([dict(allocation(0, 1), label="private-note")]), "allocation_shape"),
            (fixture([allocation(True, 1)]), "allocation_type"),
            (fixture([], slots=True), "arena_limit"),
            (fixture([], slots=4097), "arena_limit"),
            (b'{"format":"other","arena_slots":32,"allocations":[]}', "fixture_format"),
        ]
        for payload, reason in cases:
            with self.subTest(reason=reason):
                report, code = audit.audit_bytes(payload)
                self.assertEqual(code, 2)
                self.assertEqual(report["reason"], reason)
                self.assertEqual(set(report), {"report", "status", "reason"})
                self.assertNotIn("private-note", json.dumps(report))

    def test_malformed_input_and_resource_limits(self):
        cases = [
            (b"\xff", "invalid_json"),
            (b"not JSON", "invalid_json"),
            (b'{"k":0,"k":1}', "duplicate_field"),
            (fixture([allocation(0, 1, 3)]), "alignment_value"),
            (fixture([allocation(0, 1, 0)]), "alignment_value"),
            (fixture([allocation(100000, 1)]), "integer_limit"),
            (fixture([allocation(0, 1.0)]), "non_integer_number"),
            (fixture([allocation(0, float("nan"))]), "non_integer_number"),
            (fixture([allocation(0, 1)] * (audit.MAX_ROWS + 1)), "allocation_limit"),
            (b" " * (audit.MAX_BYTES + 1), "input_limit"),
        ]
        for payload, reason in cases:
            with self.subTest(reason=reason):
                report, code = audit.audit_bytes(payload)
                self.assertEqual((report["reason"], code), (reason, 2))

    def test_deep_nesting_fails_closed(self):
        report, code = audit.audit_bytes(b"[" * 10000 + b"]" * 10000)
        self.assertEqual((report["status"], code), ("invalid", 2))

    def test_main_json_and_exit_codes(self):
        for input_bytes, code, status in [
            (fixture([allocation(4, 4)]), 0, "pass"),
            (fixture([allocation(4, 4, 8)]), 1, "fail"),
            (b"", 2, "invalid"),
        ]:
            with self.subTest(status=status):
                stdout = io.StringIO()
                self.assertEqual(audit.main([], io.BytesIO(input_bytes), stdout), code)
                self.assertEqual(json.loads(stdout.getvalue())["status"], status)

    def test_help_and_unexpected_arguments(self):
        stdout = io.StringIO()
        self.assertEqual(audit.main(["--help"], io.BytesIO(), stdout), 0)
        self.assertIn("toy-arena-v1", stdout.getvalue())
        stdout = io.StringIO()
        self.assertEqual(audit.main(["private-arg"], io.BytesIO(), stdout), 2)
        self.assertNotIn("private-arg", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
