#!/usr/bin/env python3
"""Read-only consistency audit of three explicitly normalized projections."""
import argparse
import json
from pathlib import Path
import re
import stat

SCHEMA = "wlm-binding-audit/v1"
LIMIT = 2 * 1024 * 1024
MAX_FINDINGS = 256
NAME = r"[A-Za-z_][A-Za-z0-9_.-]{0,127}"
NAME_RE = re.compile(NAME)
TOKENS = re.compile(
    r"(?P<skip>[ \t\n]+|//[^\n]*|/\*[\s\S]*?\*/)"
    rf'|(?P<name>"{NAME}")|(?P<word>[A-Za-z_][A-Za-z0-9_]*)'
    r"|(?P<punct>[{}\[\](),;=])"
)

class Incomplete(Exception):
    def __init__(self, code, **location):
        self.code = code
        self.location = location

def pairs_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Incomplete("duplicate_metadata_key")
        result[key] = value
    return result

def reject_constant(_value):
    raise Incomplete("invalid_metadata_json")

def parse_metadata(text):
    try:
        obj = json.loads(text, object_pairs_hook=pairs_no_duplicates, parse_constant=reject_constant)
    except json.JSONDecodeError as exc:
        raise Incomplete("invalid_metadata_json", line=exc.lineno, column=exc.colno) from None
    except (RecursionError, ValueError):
        raise Incomplete("unsupported_metadata") from None
    if (not isinstance(obj, dict)
            or set(obj) != {"schema", "required_caps", "projection_complete"}
            or obj["schema"] != SCHEMA or not isinstance(obj["projection_complete"], bool)):
        raise Incomplete("unsupported_metadata")
    if not obj["projection_complete"]:
        raise Incomplete("projection_not_attested")
    values = obj["required_caps"]
    if not isinstance(values, list):
        raise Incomplete("invalid_required_caps")
    for index, cap in enumerate(values, 1):
        if not isinstance(cap, str) or not NAME_RE.fullmatch(cap):
            raise Incomplete("invalid_capability_identifier", index=index)
    return values

def lex(text):
    text = text.replace("\r\n", "\n")
    pos = 0
    line = 1
    line_start = 0
    while pos < len(text):
        match = TOKENS.match(text, pos)
        if not match:
            raise Incomplete("unsupported_token", line=line, column=pos - line_start + 1)
        value = match[0]
        kind = match.lastgroup
        if kind != "skip":
            yield (kind, value, line, pos - line_start + 1)
        if "\n" in value:
            line += value.count("\n")
            line_start = pos + value.rfind("\n") + 1
        pos = match.end()
    yield ("end", "", line, pos - line_start + 1)

class Tokens:
    def __init__(self, text):
        self.stream = iter(lex(text))
        self.peek = next(self.stream)
    def take(self, *, value=None, kind=None):
        token = self.peek
        if ((value is not None and token[1] != value) or (kind is not None and token[0] != kind)):
            raise Incomplete("unsupported_form", line=token[2], column=token[3])
        if token[0] != "end":
            self.peek = next(self.stream)
        return token
    def literal(self, *values):
        for value in values:
            self.take(value=value)
    def name(self):
        _, quoted, line, column = self.take(kind="name")
        return quoted[1:-1], {"line": line, "column": column}

def parse_calls(text):
    tokens = Tokens(text)
    tokens.literal("wlm_calls", "{")
    result = []
    while tokens.peek[1] != "}":
        tokens.literal("call", "(")
        result.append(tokens.name())
        tokens.literal(")", ";")
    tokens.literal("}", ";")
    tokens.take(kind="end")
    return result

def parse_sdk(text):
    tokens = Tokens(text)
    tokens.literal("static", "const", "struct", "audit_binding", "sdk_bindings", "[", "]", "=", "{")
    result = []
    while tokens.peek[1] != "}":
        tokens.literal("{")
        binding, location = tokens.name()
        tokens.literal(",")
        cap, _ = tokens.name()
        tokens.literal("}")
        result.append((binding, cap, location))
        if tokens.peek[1] != "}":
            tokens.literal(",")
    tokens.literal("}", ";")
    tokens.take(kind="end")
    return result

def audit(texts):
    findings = []
    finding_count = 0
    def add(code, source, **location):
        nonlocal finding_count
        finding_count += 1
        if len(findings) < MAX_FINDINGS:
            findings.append({"code": code, "source": source, **location})
    parsed = {}
    for source, parse in (("metadata", parse_metadata), ("source", parse_calls), ("sdk", parse_sdk)):
        try:
            item = texts[source]
            if isinstance(item, Incomplete):
                raise item
            parsed[source] = parse(item)
        except Incomplete as exc:
            add(exc.code, source, **exc.location)
    complete = len(parsed) == 3
    if complete:
        declared = {}
        for index, cap in enumerate(parsed["metadata"], 1):
            if cap in declared:
                add("duplicate_required_cap", "metadata", index=index)
            else:
                declared[cap] = index
        registry, conflicting = {}, set()
        for name, cap, location in parsed["sdk"]:
            if name not in registry:
                registry[name] = cap
            else:
                if registry[name] != cap:
                    conflicting.add(name)
                    add("conflicting_registration", "sdk", **location)
                else:
                    add("duplicate_registration", "sdk", **location)
        observed, seen_calls = set(), set()
        resolved = True
        for name, location in parsed["source"]:
            if name in seen_calls:
                continue
            seen_calls.add(name)
            if name not in registry:
                add("unregistered_call", "source", **location)
                resolved = False
            elif name in conflicting:
                add("ambiguous_call_registration", "source", **location)
                resolved = False
            else:
                cap = registry[name]
                if cap not in declared and cap not in observed:
                    add("required_cap_not_declared", "source", **location)
                observed.add(cap)
        if resolved:
            for cap, index in declared.items():
                if cap not in observed:
                    add("declared_cap_not_observed", "metadata", index=index)
    return {
        "schema": SCHEMA,
        "scope": "normalized_projections_only",
        "production_coverage": "not_assessed",
        "analysis_complete": complete,
        "status": ("incomplete" if not complete else "findings" if findings else "consistent"),
        "finding_count": finding_count,
        "findings_truncated": finding_count > MAX_FINDINGS,
        "findings": findings,
    }

def read_input(path):
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return Incomplete("not_regular_file")
        with path.open("rb") as stream:
            content = stream.read(LIMIT + 1)
    except OSError:
        return Incomplete("unreadable_input")
    if len(content) > LIMIT:
        return Incomplete("input_too_large")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return Incomplete("invalid_utf8")
    if "\x00" in text:
        return Incomplete("invalid_text")
    return text

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only comparison of attested normalized binding/capability inputs."
    )
    for option in ("metadata", "source", "sdk"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args(argv)
    result = audit({source: read_input(path) for source, path in vars(args).items()})
    print(json.dumps(result, indent=2))
    return {"consistent": 0, "findings": 1, "incomplete": 2}[result["status"]]

if __name__ == "__main__":
    raise SystemExit(main())
