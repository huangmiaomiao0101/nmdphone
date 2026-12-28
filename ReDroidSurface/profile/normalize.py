"""Normalize six flat build.prop exports offline, keeping the original filenames.

--check emits M0 JSONL on stdout. Exit 0 for success, 1 for remaining FAILs,
2 for invalid inputs, arguments or I/O errors. No runtime capture is inferred.
"""

import argparse
import hashlib
import os
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NMDPHONE = Path(os.environ.get("NMDPHONE_ROOT", ROOT.parent / "nmdphone"))
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
if (NMDPHONE / "ReDroidAudit").is_dir() and str(NMDPHONE) not in sys.path:
    sys.path.insert(1, str(NMDPHONE))

from ReDroidAudit import schema
from ReDroidSurface.profile import audit

FILES = {
    "system": "_system_build.prop",
    "system_ext": "_system_ext_etc_build.prop",
    "product": "_product_etc_build.prop",
    "vendor": "_vendor_build.prop",
    "odm": "_odm_etc_build.prop",
    "vendor_dlkm": "_vendor_dlkm_etc_build.prop",
}
ASSIGN = re.compile(r"([ \t]*([A-Za-z0-9_.-]+)[ \t]*\??=[ \t]*)(.*?)([ \t\r\n]*)")
ENGINEERING = re.compile(r"eng\.root\S*", re.IGNORECASE)


def read_partitions(root):
    # audit.audit() requires a runtime capture and a different directory layout.
    report = audit.Report()
    for part in audit.PARTITIONS:
        path = root / FILES[part]
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"expected a regular file: {path.name}")
        audit.read_source(report, root, path, part)
    return report


def references(report):
    fingerprints = {o.value for o in report.observations if o.name == "fingerprint"}
    if len(fingerprints) != 1:
        raise ValueError("expected one consistent build fingerprint")
    fp = audit.FINGERPRINT.fullmatch(fingerprints.pop())
    if not fp or fp["tags"] != "release-keys":
        raise ValueError("expected a valid release-keys fingerprint")

    patch = None
    if any(o.key == "ro.vendor.build.security_patch" and not o.value for o in report.observations):
        dates = {o.value for o in report.observations if o.key == "ro.build.version.security_patch"}
        if len(dates) != 1:
            raise ValueError("expected one platform security patch date")
        patch = dates.pop()
        if date.fromisoformat(patch).isoformat() != patch:
            raise ValueError("expected a YYYY-MM-DD platform security patch date")
    return fp, patch


def rewrite(data, part, fp, patch):
    # Work around text-mode newline translation, including mixed LF/CRLF files.
    text = data.decode("utf-8")
    lines = ["\ufeff"] if text.startswith("\ufeff") else []
    for line in text.removeprefix("\ufeff").splitlines(keepends=True):
        match = ASSIGN.fullmatch(line)
        if not match:
            lines.append(line)
            continue
        prefix, key, value, suffix = match.groups()
        if key == "ro.build.display.id":
            value = ENGINEERING.sub(lambda _: fp["incremental"], value)
            value = re.sub("test-keys", fp["tags"], value, flags=re.IGNORECASE)
        elif audit.normalize(key) == "incremental" and ENGINEERING.fullmatch(value):
            value = fp["incremental"]
        elif key == "ro.vendor.build.security_patch" and not value and patch:
            value = patch
        elif key == "ro.build.user" and value == "root":
            value = "android-build"
        elif key == "ro.build.host" and value == "d":
            value = "release-builder"
        elif part == "vendor" and (
            key == "ro.radio.noril" or (key == "ro.boot.use_redroid_c2" and value == "1")
        ):
            continue
        lines.append(prefix + value + suffix)
    return "".join(lines).encode("utf-8")


def normalize(source, dest):
    source, dest = schema.local_path(source), schema.local_path(dest)
    if dest.is_relative_to(source) or source.is_relative_to(dest):
        raise ValueError("input and output directories must be separate")
    if dest.exists() and any(dest.iterdir()):
        raise ValueError("output directory must be new or empty")
    report = read_partitions(source)
    fp, patch = references(report)
    outputs = {}
    for part, name in FILES.items():
        data = (source / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != report.inputs[part][1]:
            raise ValueError(f"input changed during normalization: {name}")
        outputs[name] = rewrite(data, part, fp, patch)
    dest.mkdir(parents=True, exist_ok=True)
    for name, data in outputs.items():
        with (dest / name).open("xb") as stream:
            stream.write(data)
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--in-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        dest = normalize(args.in_dir, args.out_dir)
        if args.check:
            report = read_partitions(dest)
            audit.inspect(report)
            schema.write_jsonl("-", audit.m0_rows(report))
            fails = sum(f.status == "FAIL" for f in report.findings)
            print(f"build.prop: {len(report.inputs)} partitions, FAIL={fails}", file=sys.stderr)
            return int(fails > 0)
        return 0
    except (OSError, ValueError, schema.PrerequisiteError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
