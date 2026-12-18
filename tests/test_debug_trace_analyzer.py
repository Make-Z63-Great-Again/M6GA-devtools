"""Unit and CLI checks using synthetic normalized offline snapshots only."""

from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

from debug_trace_analyzer import (
    MAX_INPUT_BYTES,
    MAX_JSONL_LINE_BYTES,
    MAX_MAPPED_SIZE,
    MAX_RECORDS,
    MAX_TIME_MS,
    MAX_UINT64,
    AddressWindow,
    TraceError,
    analyze,
)

CURRENT = 0x94000000
LOWER = 0x90000000
FNV = 1 << 10
BASE = 0x5AAABBCD0000
WINDOW = AddressWindow(BASE, 0x100)
SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "debug_trace_analyzer.py"


def gate(timestamp=0, state="closed"):
    return {"kind": "gate", "time_ms": timestamp, "state": state}


def fault(timestamp=0, esr=CURRENT | 4, **locations):
    return {"kind": "fault", "time_ms": timestamp, "esr": esr, **locations}


def as_json(value):
    return json.dumps(value).encode("utf-8")


def as_jsonl(*events):
    return b"\n".join(map(as_json, events)) + b"\n"


class OfflineAnalysisTests(unittest.TestCase):
    def test_json_array_object_jsonl_produce_same_report(self):
        events = [gate(12), fault(13, pc=BASE + 4), gate(14, "open")]
        self.assertEqual(analyze(as_json(events), "json", WINDOW),
                         analyze(as_jsonl(*events), "jsonl", WINDOW))
        self.assertEqual(analyze(as_json(events[0]), "json"),
                         analyze(as_json([events[0]]), "json"))
        self.assertEqual(analyze(b"\r\n \t\r\n" + as_jsonl(*events), "jsonl", WINDOW),
                         analyze(as_json(events), "json", WINDOW))

    def test_data_abort_categories_and_masks(self):
        expected = {
            0x00: "address_size",
            0x07: "translation",
            0x0A: "access_flag",
            0x0D: "permission",
            0x10: "synchronous_external",
            0x11: "tag_check",
            0x15: "synchronous_external_table_walk",
            0x18: "parity_or_ecc",
            0x21: "alignment",
            0x27: "granule_protection",
            0x29: "address_size",
            0x2B: "translation",
            0x30: "tlb_conflict",
            0x31: "unsupported_atomic_update",
            0x3F: "unknown_dfsc",
        }
        for dfsc, name in expected.items():
            for ec, origin in ((CURRENT, "current_el"), (LOWER, "lower_el")):
                with self.subTest(dfsc=dfsc, origin=origin):
                    # High bits and unrelated ISS bits must not affect DFSC.
                    esr = ec | dfsc | (1 << 6) | (1 << 25) | (1 << 32)
                    item = analyze(as_json(fault(esr=hex(esr))), "json")["timeline"][0]
                    self.assertEqual((item["category"], item["dfsc"], item["data_abort_class"]),
                                     (name, dfsc, origin))
                    self.assertFalse(item["fnv_bit_set"])

    def test_unrelated_exception_has_no_data_abort_interpretation(self):
        item = analyze(as_json(fault(esr=0x8400040C, far=BASE, pc=BASE + 8)),
                       "json", WINDOW)["timeline"][0]
        self.assertEqual(item["category"], "not_data_abort")
        self.assertEqual(item["far"], {"status": "not_data_abort"})
        self.assertEqual(item["pc"], {"status": "relative", "offset_bytes": 8})
        self.assertNotIn("dfsc", item)
        self.assertNotIn("fnv_bit_set", item)

    def test_far_never_normalized_when_fnv_set(self):
        for dfsc in (0x10, 0x04):
            with self.subTest(dfsc=dfsc):
                item = analyze(as_json(fault(esr=CURRENT | dfsc | FNV,
                                              far=BASE + 32, pc=BASE + 16)),
                               "json", WINDOW)["timeline"][0]
                self.assertTrue(item["fnv_bit_set"])
                self.assertEqual(item["far"], {"status": "fnv"})
                self.assertEqual(item["pc"], {"status": "relative", "offset_bytes": 16})

    def test_unknown_dfsc_does_not_assert_far_validity(self):
        item = analyze(as_json(fault(esr=CURRENT | 0x3F, far=BASE + 24)),
                       "json", WINDOW)["timeline"][0]
        self.assertEqual(item["far"], {"status": "fault_code_unclassified"})

    def test_window_is_half_open_and_does_not_echo_addresses(self):
        events = [fault(far=BASE, pc=hex(BASE + 255)),
                  fault(far=BASE - 1, pc=BASE + 256)]
        report = analyze(as_json(events), "json", WINDOW)
        left, right = report["timeline"]
        self.assertEqual(left["far"], {"status": "relative", "offset_bytes": 0})
        self.assertEqual(left["pc"], {"status": "relative", "offset_bytes": 255})
        self.assertEqual(right["far"], {"status": "outside_window"})
        self.assertEqual(right["pc"], {"status": "outside_window"})
        serialized = json.dumps(report).lower()
        for value in (BASE, BASE + 255, BASE - 1, BASE + 256, CURRENT | 4):
            self.assertNotIn(str(value), serialized)
            self.assertNotIn(hex(value), serialized)
        self.assertNotIn('"esr"', serialized)
        self.assertNotIn('"base"', serialized)

    def test_max_address_is_included_when_end_is_2_to_64(self):
        item = analyze(as_json(fault(pc=MAX_UINT64)), "json",
                       AddressWindow(MAX_UINT64, 1))["timeline"][0]
        self.assertEqual(item["pc"], {"status": "relative", "offset_bytes": 0})

    def test_no_window_missing_and_null(self):
        report = analyze(as_json(fault(far=None, pc=BASE + 4)), "json")
        self.assertFalse(report["address_window_used"])
        self.assertEqual(report["timeline"][0]["far"], {"status": "missing"})
        self.assertEqual(report["timeline"][0]["pc"], {"status": "no_window"})
        self.assertIsNone(report["gate"]["last_state"])
        self.assertEqual(report["timeline"][0]["gate_state"], "unknown")

    def test_window_rejects_invalid_configuration(self):
        cases = [(0, 1), (1, 0), (1, -1), (1, MAX_MAPPED_SIZE + 1),
                 (True, 11), (BASE, "0x10"), (MAX_UINT64, 2)]
        for base, size in cases:
            with self.subTest(base=base, size=size), self.assertRaises(TraceError):
                AddressWindow(base, size)

    def test_timeline_orders_records_with_ties_in_input_order(self):
        events = [fault(19), gate(10), gate(19, "open"), fault(19),
                  gate(20, "open"), gate(21, "unknown"), fault(21)]
        report = analyze(as_json(events), "json")
        self.assertEqual([item["record"] for item in report["timeline"]],
                         [2, 1, 3, 4, 5, 6, 7])
        self.assertEqual([item["elapsed_ms"] for item in report["timeline"]],
                         [0, 9, 9, 9, 10, 11, 11])
        self.assertEqual([item["gate_state"] for item in report["timeline"]
                          if item["kind"] == "fault"], ["closed", "open", "unknown"])
        self.assertEqual([item["transition"] for item in report["timeline"]
                          if item["kind"] == "gate"], [False, True, False, True])
        self.assertEqual(report["fault_categories"], {"translation": 3})
        self.assertEqual(report["gate"], {
            "observations": {"closed": 1, "open": 2, "unknown": 1},
            "last_state": "unknown",
            "transitions": 2,
        })
        self.assertEqual(report["duration_ms"], 11)
        self.assertEqual(report["validation_scope"], "offline_only_not_device_or_wire_verified")

    def test_rejects_unrecognized_fields_and_invalid_snapshot_types(self):
        cases = [123, [], {"kind": "camera", "time_ms": 0}, gate(state=[]),
                 gate(state="address-should-not-leak"), gate(True), gate(-1),
                 gate(MAX_TIME_MS + 1), {**gate(), "extra": "value-should-not-leak"},
                 {"kind": "fault", "time_ms": 4}, fault(esr=True), fault(esr="42"),
                 fault(esr=MAX_UINT64 + 1), fault(pc=-1), fault(far="0x"),
                 fault(far=3.5)]
        for obj in cases:
            with self.subTest(obj=obj), self.assertRaises(TraceError) as caught:
                analyze(as_json(obj), "json", WINDOW)
            self.assertNotIn("should-not-leak", str(caught.exception))

    def test_rejects_duplicates_and_nonstandard_json_numbers(self):
        examples = [
            b'{"kind":"gate","time_ms":0,"state":"open","state":"closed"}',
            b'{"kind":"gate","time_ms":NaN,"state":"closed"}',
            b'{"kind":"gate","time_ms":1e9,"state":"closed"}',
            b'{"kind":"gate","time_ms":999999999999999999999,"state":"closed"}',
            b'{"kind":"gate","time_ms":0,"state":"\xff"}',
            b'[' * 4000 + b']' * 4000,
        ]
        for index, data in enumerate(examples):
            with self.subTest(index=index), self.assertRaises(TraceError):
                analyze(data, "json")

    def test_file_line_and_record_limits(self):
        with self.assertRaisesRegex(TraceError, "exceeds 1 MiB"):
            analyze(b" " * (MAX_INPUT_BYTES + 1), "json")
        with self.assertRaisesRegex(TraceError, "line 2: line exceeds"):
            analyze(as_jsonl(gate()) + b" " * (MAX_JSONL_LINE_BYTES + 1), "jsonl")
        max_rows = [gate()] * MAX_RECORDS
        self.assertEqual(analyze(as_json(max_rows), "json")["events"], MAX_RECORDS)
        for input_format, encoded in (("json", as_json(max_rows + [gate()])),
                                       ("jsonl", as_jsonl(*max_rows, gate()))):
            with self.subTest(input_format=input_format):
                with self.assertRaisesRegex(TraceError, "too many events"):
                    analyze(encoded, input_format)

    def test_jsonl_identifies_physical_line_number_without_echoing_record(self):
        data = as_jsonl(gate()) + b'\n{"kind":"private-value","time_ms":0}'
        with self.assertRaisesRegex(TraceError, "^line 3: event kind") as caught:
            analyze(data, "jsonl")
        self.assertNotIn("private-value", str(caught.exception))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "trace.jsonl"
        self.path.write_bytes(as_jsonl(gate(), fault(1, far=BASE + 16)))

    def run_cli(self, *args):
        return subprocess.run([sys.executable, "-B", str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, timeout=5)

    def test_cli_deterministic_and_redacted(self):
        args = (self.path, "--base", hex(BASE), "--mapped-size", "256")
        first, second = self.run_cli(*args), self.run_cli(*args)
        self.assertEqual((first.returncode, first.stderr), (0, ""))
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(json.loads(first.stdout)["timeline"][1]["far"],
                         {"status": "relative", "offset_bytes": 16})
        self.assertNotIn(hex(BASE), first.stdout)

    def test_cli_accepts_format_override_for_normalized_file(self):
        other = self.path.with_suffix(".snapshot")
        other.write_bytes(as_json(fault()))
        result = self.run_cli(other, "--format", "json")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(json.loads(result.stdout)["events"], 1)

    def test_cli_error_does_not_echo_args_paths_or_partial_report(self):
        bad_path = self.path.with_name("private-value.jsonl")
        bad = self.run_cli(bad_path)
        bad_option = self.run_cli(self.path, "--format", "private-value")
        missing_size = self.run_cli(self.path, "--base", hex(BASE))
        self.path.write_bytes(as_jsonl(gate()) + b'{"kind":"private-value"}\n')
        invalid_record = self.run_cli(self.path)
        for result in (bad, bad_option, missing_size, invalid_record):
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            self.assertTrue(result.stderr.startswith("error:"))
            self.assertNotIn("private-value", result.stderr)
            self.assertNotIn(hex(BASE), result.stderr)
        self.assertIn("line 2:", invalid_record.stderr)

    def test_cli_rejects_directories_symlinks_and_fifos_without_reading(self):
        link = self.path.with_name("link.jsonl")
        folder = self.path.with_name("folder.jsonl")
        folder.mkdir()
        options = [folder]
        if hasattr(os, "symlink"):
            try:
                link.symlink_to(self.path)
            except OSError:
                pass  # Creating symlinks requires extra privileges on some hosts.
            else:
                options.append(link)
        if hasattr(os, "mkfifo"):
            fifo = self.path.with_name("fifo.jsonl")
            os.mkfifo(fifo)
            options.append(fifo)
        for path in options:
            with self.subTest(path=path.name):
                response = self.run_cli(path)
                self.assertEqual((response.returncode, response.stdout), (2, ""))
                self.assertIn("regular file", response.stderr)

    def test_cli_rejects_oversized_file(self):
        with self.path.open("wb") as stream:
            stream.truncate(MAX_INPUT_BYTES + 1)
        response = self.run_cli(self.path)
        self.assertEqual((response.returncode, response.stdout), (2, ""))
        self.assertIn("exceeds 1 MiB", response.stderr)


if __name__ == "__main__":
    unittest.main()
