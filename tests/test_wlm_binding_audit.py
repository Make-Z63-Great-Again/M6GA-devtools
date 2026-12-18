from pathlib import Path as _Path
import sys as _sys
if str(_Path(__file__).resolve().parents[1] / 'tools') not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'tools'))
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wlm_binding_audit as wlm

def metadata(caps=None, complete=True):
    return json.dumps({"schema": wlm.SCHEMA,
        "required_caps": ["cap.sample"] if caps is None else caps,
        "projection_complete": complete})

CALLS = 'wlm_calls { call("image.sample"); };'
SDK = 'static const struct audit_binding sdk_bindings[] = {{"image.sample", "cap.sample"},};'

def audit(meta=None, calls=CALLS, sdk=SDK):
    return wlm.audit({"metadata": metadata() if meta is None else meta, "source": calls, "sdk": sdk})

def codes(report):
    return [item["code"] for item in report["findings"]]

class AuditTests(unittest.TestCase):
    def test_consistent_comments_and_repeated_calls(self):
        report = audit(calls='/* leading */\r\nwlm_calls {\r\n call("image.sample");\r\n// call("decoy");\r\ncall("image.sample");\r\n};')
        self.assertEqual(report["status"], "consistent")
        self.assertEqual(report["production_coverage"], "not_assessed")
        self.assertTrue(report["analysis_complete"])
    def test_empty(self):
        self.assertEqual(audit(metadata([]), "wlm_calls {};", SDK.replace('{"image.sample", "cap.sample"},', ''))["status"], "consistent")
    def test_missing_and_unused(self):
        self.assertEqual(codes(audit(metadata(["cap.other"]))),
                         ["required_cap_not_declared", "declared_cap_not_observed"])
    def test_unknown_dedup_and_redaction(self):
        report = audit(calls='wlm_calls { call("unlisted"); call("unlisted"); };')
        self.assertEqual(codes(report), ["unregistered_call"])
        self.assertNotIn("unlisted", json.dumps(report))
    def test_duplicate(self):
        self.assertEqual(codes(audit(metadata(["cap.sample", "cap.sample"]),
            sdk=SDK.replace("},};", '}, {"image.sample", "cap.sample"},};'))),
            ["duplicate_required_cap", "duplicate_registration"])
    def test_conflicting(self):
        self.assertEqual(codes(audit(sdk=SDK.replace("},};", '}, {"image.sample", "cap.other"},};'))),
            ["conflicting_registration", "ambiguous_call_registration"])
    def test_unsupported_forms(self):
        for source, sdk in (
                ('call("image.sample");', SDK),
                ('wlm_calls { dynamic("image.sample"); };', SDK),
                (CALLS + " /*", SDK),
                (CALLS + " extra", SDK),
                (CALLS, "#if FEATURE\n"+SDK+"\n#endif"),
                (CALLS, SDK.replace('{"image.sample", "cap.sample"}', 'ENTRY("image.sample")')),
                (CALLS, SDK.replace('"cap.sample"', "0x510203")),
                (CALLS.replace("image.sample", r"image\x2esample"), SDK),
                (CALLS, SDK.replace("},};", '}{ "foo", "cap.foo" }};'))):
            with self.subTest(source=source, sdk=sdk):
                report = audit(calls=source, sdk=sdk)
                self.assertEqual(report["status"], "incomplete")
                self.assertFalse(report["analysis_complete"])
                self.assertNotIn("0x510203", json.dumps(report))
                self.assertNotIn("image.sample", json.dumps(report))
    def test_metadata(self):
        for text, expected in (
               (metadata().replace('"required_caps":','"required_caps": [], "required_caps":'), "duplicate_metadata_key"),
               (metadata([5]), "invalid_capability_identifier"),
               (metadata(complete=False), "projection_not_attested"),
               (metadata().replace("true","1"), "unsupported_metadata"),
               ('{"required_caps":[]}', "unsupported_metadata"),
               (metadata() + "\n?", "invalid_metadata_json"),
               (metadata().replace('"cap.sample"','NaN'), "invalid_metadata_json")):
            with self.subTest(expected=expected):
                self.assertEqual(codes(audit(text)), [expected])
    def test_read_failure(self):
        self.assertEqual(codes(audit(wlm.Incomplete("unreadable_input"))), ["unreadable_input"])
    def test_truncated_findings(self):
        report = audit(calls="wlm_calls {"+"".join('call("sample_%d");'%i for i in range(300))+"};")
        self.assertEqual(report["finding_count"], 300)
        self.assertTrue(report["findings_truncated"])
        self.assertEqual(len(report["findings"]), wlm.MAX_FINDINGS)
    def test_main_contract(self):
        for data, code, status in ((metadata(),0,"consistent"),(metadata([]),1,"findings"),
                                    (metadata(complete=False),2,"incomplete")):
            with self.subTest(code=code):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), patch.object(wlm, "read_input", side_effect=[data,CALLS,SDK]):
                    self.assertEqual(wlm.main(["--metadata","a","--source","b","--sdk","c"]),code)
                self.assertEqual(json.loads(out.getvalue())["status"], status)
    def test_real_cli(self):
        script = (Path(__file__).resolve().parents[1] / "tools" / "wlm_binding_audit.py").resolve()
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            meta,source,sdk=(folder/name for name in ("metadata.json","calls","sdk.audit.c"))
            source.write_text(CALLS,encoding="utf-8")
            sdk.write_text(SDK,encoding="utf-8")
            for data, code, status in ((metadata().encode(),0,"consistent"),(metadata([]).encode(),1,"findings"),
                                    (b"\xff",2,"incomplete"),(b"\x00",2,"incomplete"),
                                    (b" "*(wlm.LIMIT+1),2,"incomplete")):
                with self.subTest(code=code, size=len(data)):
                    meta.write_bytes(data)
                    result=subprocess.run([sys.executable,str(script),"--metadata",str(meta),
                     "--source",str(source),"--sdk",str(sdk)],capture_output=True,text=True,check=False,timeout=10)
                    self.assertEqual(result.returncode,code,result.stderr)
                    self.assertEqual(json.loads(result.stdout)["status"],status)
                    self.assertFalse(result.stderr)
                    self.assertNotIn(d,result.stdout)

if __name__=="__main__":
    unittest.main()
