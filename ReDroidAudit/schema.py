"""M0 JSONL v1. The sequence namespace spans all four tables."""

import json
import math
import re
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from uuid import UUID, uuid4

TABLES = ("environment", "capability", "timeline", "fault")
CLOCKS = ("BOOTTIME", "MONOTONIC", "REALTIME", "UNKNOWN")
STATUSES = ("PASS", "FAIL", "UNKNOWN", "UNSUPPORTED", "NOT_APPLICABLE")
FIELDS = frozenset("""
    schema_version table run_id device_id boot_id seq source captured_at
    clock_domain ts_ns subject key value unit status reason evidence_ref
""".split())
KEY = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
                 r"(?:\.[0-9]+)?(?:[Zz]|\+00:00)")


class ContractError(ValueError):
    """Safe to display. Never interpolate untrusted field values."""


class PrerequisiteError(Exception):
    """No usable input, device or output destination."""


def _require(valid, name):
    if not valid:
        raise ContractError("invalid " + name)


def _pairs(items):
    result = {}
    for key, value in items:
        _require(key not in result, "duplicate JSON member")
        result[key] = value
    return result


def _finite(token):
    value = float(token)
    _require(math.isfinite(value), "non-finite number")
    return value


def loads(raw):
    """Decode strictly, including duplicate keys in nested value objects."""
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_finite,
                          parse_float=_finite)
    except ContractError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ContractError("invalid UTF-8 JSON (BOM forbidden)") from exc


def _native(value):
    if type(value) is dict:
        return all(type(k) is str and _native(k) and _native(v) for k, v in value.items())
    if type(value) is list:
        return all(_native(item) for item in value)
    if type(value) is str:
        return not re.search(r"[\ud800-\udfff]", value)
    if type(value) is float:
        return math.isfinite(value)
    return value is None or type(value) in (bool, int)


def int64(value):
    return type(value) is int and -(1 << 63) <= value < (1 << 63)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_row(row):
    _require(type(row) is dict and row.keys() == FIELDS, "v1 field set")
    try:
        _require(_native(row), "JSON value")
    except RecursionError as exc:
        raise ContractError("invalid JSON nesting") from exc
    _require(type(row["schema_version"]) is int and row["schema_version"] == 1,
             "schema_version")
    for field, allowed in (("table", TABLES), ("clock_domain", CLOCKS), ("status", STATUSES)):
        _require(row[field] in allowed, field)
    for field in ("device_id", "boot_id", "source", "subject", "run_id", "captured_at", "key"):
        _require(_text(row[field]), field)
    try:
        _require(str(UUID(row["run_id"])) == row["run_id"].lower(), "run_id")
    except ValueError as exc:
        raise ContractError("invalid run_id") from exc
    stamp = row["captured_at"]
    _require(UTC.fullmatch(stamp), "captured_at UTC")
    try:
        datetime.strptime(stamp[:19].upper(), "%Y-%m-%dT%H:%M:%S")
    except ValueError as exc:
        raise ContractError("invalid captured_at date") from exc
    _require(type(row["seq"]) is int, "seq")
    _require(row["ts_ns"] is None or int64(row["ts_ns"]), "ts_ns")
    _require(KEY.fullmatch(row["key"]), "key")
    for field in ("unit", "reason"):
        _require(row[field] is None or type(row[field]) is str, field)
    _require(row["status"] == "PASS" or _text(row["reason"]), "non-PASS reason")
    ref = row["evidence_ref"]
    if ref is not None:
        _require(_text(ref) and not PureWindowsPath(ref).anchor and ":" not in ref
                 and not re.search(r"[\x00-\x1f]", ref)
                 and all(part.strip() and part.strip() not in (".", "..")
                         for part in re.split(r"[/\\]", ref)), "relative evidence_ref")


def _ordered(row, previous):
    validate_row(row)
    scope = row["run_id"].lower(), row["device_id"], row["source"]
    _require(scope not in previous or row["seq"] > previous[scope], "seq order or duplicate")
    previous[scope] = row["seq"]


def validate_rows(rows):
    previous = {}
    for row in rows:
        _ordered(row, previous)


def local_path(path):
    """Only static local files. Refuse UNC and kernel pseudo-files, even via links."""
    path = Path(path)
    if str(path).startswith(("\\\\", "//")):
        raise PrerequisiteError("local files required")
    try:
        resolved = path.resolve()
    except (ValueError, RuntimeError) as exc:
        raise PrerequisiteError("invalid local path") from exc
    if str(resolved).startswith(("\\\\", "//")) or (
            resolved.anchor == "/" and len(resolved.parts) > 1
            and resolved.parts[1] in ("sys", "proc", "dev")):
        raise PrerequisiteError("static local files required")
    return resolved


def inspect_jsonl(path):
    """Keep scanning after the first error solely to grade higher-priority prerequisites."""
    rows, previous = [], {}
    error = None
    with local_path(path).open("rb") as stream:
        for number, line in enumerate(stream, 1):
            try:
                row = loads(line)
                _ordered(row, previous)
            except ContractError as exc:
                if error is None:
                    error = ContractError(f"line {number}: {exc}")
            else:
                rows.append(row)
    return rows, error


def read_jsonl(path):
    rows, error = inspect_jsonl(path)
    if error:
        raise error
    return rows


def _output(path):
    if path is None or str(path) == "-":
        return nullcontext(sys.stdout.buffer)
    # Never truncate an input, a previous report or an existing device file.
    return local_path(path).open("xb")


def write_bytes(path, data):
    with _output(path) as stream:
        stream.write(data)


def write_jsonl(path, rows):
    rows = list(rows)
    validate_rows(rows)
    with _output(path) as stream:
        for row in rows:
            data = json.dumps(row, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
            stream.write(data.encode("utf-8") + b"\n")


class Run:
    def __init__(self, device_id, boot_id, run_id=None, captured_at=None):
        self.meta = dict(schema_version=1, device_id=device_id, boot_id=boot_id,
                         run_id=str(uuid4()) if run_id is None else run_id,
                         captured_at=(datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                                      if captured_at is None else captured_at))
        self.sequences = Counter()
        self.rows = []

    def emit(self, table, source, subject, key, value, unit=None, *, status=None, reason=None,
             ref=None, domain="UNKNOWN", ts_ns=None):
        self.sequences[source] += 1
        if status is None:
            status = "UNKNOWN" if value is None else "PASS"
        if status == "UNKNOWN" and not reason:
            reason = "missing or invalid evidence"
        self.rows.append(dict(self.meta, table=table, source=source, subject=subject, key=key,
                              value=value, unit=unit, status=status, reason=reason,
                              seq=self.sequences[source], evidence_ref=ref, clock_domain=domain,
                              ts_ns=ts_ns))
