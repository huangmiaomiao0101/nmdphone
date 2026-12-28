"""Generated local fixtures. All build identities and timestamps are test data."""
import contextlib
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from uuid import UUID

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "ReDroidSurface" / "profile"))
import audit

FP = "fixture/lab/board:16/LAB.1/42:user/release-keys"
SCHEMA = set("""schema_version table run_id device_id boot_id seq source captured_at
                clock_domain ts_ns subject key value unit status reason evidence_ref""".split())


def fixture(root):
    for part in audit.PARTITIONS:
        path = root / part / "build.prop"
        path.parent.mkdir()
        path.write_text(f"""# static test capture
ro.{part}.build.version.incremental=42
ro.{part}.build.fingerprint={FP}
ro.{part}.build.version.sdk=36
ro.{part}.build.version.release=16
ro.product.{part}.brand=fixture
ro.product.{part}.model=Bench
ro.product.{part}.device=board
""", encoding="utf-8")
    with (root / "vendor" / "build.prop").open("a", encoding="utf-8") as stream:
        stream.write("ro.vendor.build.security_patch=2026-01-01\n")
    (root / "getprop.txt").write_text(f"""[ro.build.fingerprint]: [{FP}]
[ro.build.tags]: [release-keys]
[ro.build.version.incremental]: [42]
[ro.build.version.security_patch]: [2026-02-01]
[ro.product.model]: [Bench]
[ro.serialno]: [DO_NOT_EXPORT]
""", encoding="utf-8")
    (root / "metadata").write_text(f"""post-build={FP}
post-build-incremental=42
post-sdk-level=36
post-security-patch-level=2026-02-01
""", encoding="utf-8")


def xiaomi14_conflicts(root):
    # Reproduce the contradictions, never issue a real device identity.
    path = root / "system" / "build.prop"
    with path.open("a", encoding="utf-8") as stream:
        stream.write("ro.build.display.id=LAB eng.root.20261226 test-keys\n")
    path = root / "vendor" / "build.prop"
    text = path.read_text(encoding="utf-8").replace("2026-01-01", "").replace("incremental=42", "incremental=43")
    path.write_text(text + "ro.radio.noril=yes\n", encoding="utf-8")
    with (root / "getprop.txt").open("a", encoding="utf-8") as stream:
        stream.write("[ro.boot.use_redroid_c2]: [1]\n")
    path = root / "vendor_dlkm" / "build.prop"
    text = path.read_text(encoding="utf-8").replace("/42:user", "/stale:user")
    path.write_text(text, encoding="utf-8")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE, prefix=".profile-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture(self.root)
        self.metadata = self.root / "metadata"

    def report(self):
        return audit.audit(self.root, metadata=self.metadata)

    def codes(self):
        return {(e.code, e.name) for e in self.report().findings}

    def test_clean_and_provenance(self):
        report = self.report()
        self.assertFalse(report.findings)
        self.assertEqual(set(report.inputs), {*audit.PARTITIONS, "runtime", "metadata"})
        self.assertEqual(len(audit.PARTITIONS), 6)
        for source, (path, digest) in report.inputs.items():
            self.assertEqual(digest, hashlib.sha256((self.root / path).read_bytes()).hexdigest(), source)
        self.assertIn("post-build-incremental", audit.markdown(report))
        self.assertNotIn("DO_NOT_EXPORT", audit.markdown(report))
        self.assertNotIn("DO_NOT_EXPORT", json.dumps(audit.m0_rows(report)))

    def test_buildprops_xiaomi14(self):
        xiaomi14_conflicts(self.root)
        expected = {("release_conflict", "ro.build.display.id"), ("partition_drift", "incremental"),
                    ("partition_drift", "fingerprint"), ("empty_vendor_patch", "ro.vendor.build.security_patch"),
                    ("legacy_property", "ro.boot.use_redroid_c2"), ("legacy_property", "ro.radio.noril"),
                    ("fingerprint_mismatch", "incremental"), ("metadata_mismatch", "incremental")}
        self.assertFalse(expected - self.codes())
        issues = self.report().findings
        mismatch = [f.evidence[0].source for f in issues if f.code == "fingerprint_mismatch"]
        self.assertIn("vendor", mismatch)
        self.assertIn("vendor_dlkm", mismatch)

    def test_display_conflicts_individually(self):
        path = self.root / "getprop.txt"
        original = path.read_text(encoding="utf-8")
        for marker in ("eng.root", "test-keys"):
            with self.subTest(marker=marker):
                path.write_text(original + f"ro.build.display.id=local {marker}\n", encoding="utf-8")
                self.assertIn(("release_conflict", "ro.build.display.id"), self.codes())

    def test_partition_fields(self):
        path = self.root / "system_ext" / "build.prop"
        original = path.read_text(encoding="utf-8")
        for name in ("sdk", "release", "brand", "model", "device"):
            with self.subTest(name=name):
                path.write_text(re.sub(rf"\.{name}=.*", f".{name}=other", original), encoding="utf-8")
                self.assertIn(("partition_drift", name), self.codes())

    def test_matching_namespace_even_with_swapped_incrementals(self):
        for part, value, fp_inc in (("odm", "42", "43"), ("product", "43", "42")):
            path = self.root / part / "build.prop"
            text = path.read_text(encoding="utf-8").replace("incremental=42", "incremental=" + value)
            path.write_text(text.replace("/42:user", "/" + fp_inc + ":user"), encoding="utf-8")
        mismatches = {e.evidence[0].source for e in self.report().findings if e.code == "fingerprint_mismatch"}
        self.assertEqual(mismatches, {"odm", "product"})

    def test_same_key_runtime_drift_and_blank(self):
        path = self.root / "getprop.txt"
        with path.open("a", encoding="utf-8") as stream:
            stream.write("[ro.product.odm.model]: [Other]\n[ro.vendor.build.security_patch]: []\n")
        self.assertIn(("runtime_mismatch", "ro.product.odm.model"), self.codes())
        self.assertIn(("empty_vendor_patch", "ro.vendor.build.security_patch"), self.codes())

    def test_blank_missing_and_invalid_patch_are_distinct(self):
        path = self.root / "vendor" / "build.prop"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("2026-01-01", "2026-02-30"), encoding="utf-8")
        self.assertIn(("invalid_patch", "ro.vendor.build.security_patch"), self.codes())
        path.write_text(text.split("ro.vendor.build.security_patch")[0], encoding="utf-8")
        issues = [f for f in self.report().findings if f.code == "missing_vendor_patch"]
        self.assertEqual([f.status for f in issues], ["UNKNOWN"])

    def test_file_layout_and_parser(self):
        path = self.root / "odm" / "build.prop"
        (path.parent / "etc").mkdir()
        path.rename(path.parent / "etc" / "build.prop")
        path = self.root / "system" / "build.prop"
        path.rename(self.root / "system.prop")
        path = self.root / "getprop.txt"
        path.write_text("# android\n ro.build.tags = release-keys\nro.build.tags?=ignored\n"
                        "ro.build.display.id=abc=x |<tag>\nro.build.tags=test-keys\n"
                        "import /no/such/file\nbad line\nro.build.fingerprint=invalid\n", encoding="utf-8-sig")
        codes = {e.code for e in self.report().findings}
        self.assertTrue({"invalid_line", "unresolved_import", "invalid_fingerprint", "duplicate_property"} <= codes)
        text = audit.markdown(self.report())
        self.assertNotIn("ignored", text)
        self.assertIn("abc=x &#124;&lt;tag&gt;", text)

    def test_missing_ambiguous_and_empty_inputs(self):
        path = self.root / "product" / "build.prop"
        path.write_text("# no data\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no recognized"):
            self.report()
        alt = self.root / "product.prop"
        alt.write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError, "found 2"):
            self.report()
        alt.unlink()
        path.unlink()
        with self.assertRaisesRegex(ValueError, "found 0"):
            self.report()

    def test_metadata_is_evidence_not_replacement(self):
        self.metadata.write_text("ro.build.version.incremental=9999\n", encoding="utf-8")
        report = self.report()
        self.assertIn(("metadata_mismatch", "incremental"), self.codes())
        self.assertEqual([e.value for e in report.observations if e.source == "runtime"
                          and e.name == "incremental"], ["42"])
        rows = audit.m0_rows(audit.audit(self.root))
        unknown = [r for r in rows if r["subject"] == "metadata"]
        self.assertEqual(len(unknown), 1)
        self.assertEqual(unknown[0]["status"], "UNKNOWN")
        self.assertIsNone(unknown[0]["value"])

    def test_m0_jsonl_and_cli(self):
        xiaomi14_conflicts(self.root)
        target, md = self.root / "result.jsonl", self.root / "result.md"
        args = [sys.executable, "-B", audit.__file__, str(self.root), "--device-id", "fixture",
                "--boot-id", "test-boot", "--jsonl", str(target), "--markdown", str(md)]
        result = subprocess.run(args, capture_output=True, timeout=15)
        self.assertEqual((result.returncode, result.stderr), (1, b""))
        self.assertIn("release_conflict", md.read_text(encoding="utf-8"))
        data = target.read_bytes()
        self.assertTrue(data.endswith(b"\n") and b"\r" not in data)
        rows = [json.loads(line.decode("utf-8")) for line in data.splitlines()]
        self.assertTrue(any(row["table"] == "fault" for row in rows))
        self.assertEqual(len({r["run_id"] for r in rows}), 1)
        for n, row in enumerate(rows, 1):
            self.assertEqual(set(row), SCHEMA)
            self.assertEqual(str(UUID(row["run_id"])), row["run_id"])
            self.assertEqual(row["device_id"], "fixture")
            self.assertEqual(row["boot_id"], "test-boot")
            self.assertEqual((row["schema_version"], row["seq"]), (1, n))
            self.assertIn(row["status"], {"PASS", "FAIL", "UNKNOWN"})
            self.assertIn(row["table"], {"environment", "fault"})
            self.assertTrue(row["status"] == "PASS" or row["reason"])
            self.assertRegex(row["key"], r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$")
            self.assertEqual(row["clock_domain"], "UNKNOWN")
            self.assertIsNone(row["ts_ns"])
            self.assertTrue(row["captured_at"].endswith("Z"))
            datetime.fromisoformat(row["captured_at"][:-1])
            if row["evidence_ref"]:
                self.assertTrue((self.root / row["evidence_ref"]).is_file())
        audit_root = next(
            (base for base in (ROOT, Path(os.environ.get("NMDPHONE_ROOT", ROOT.parent / "nmdphone")))
             if (base / "ReDroidAudit" / "schema.py").is_file()),
            None,
        )
        if audit_root is not None:
            sys.path.insert(0, str(audit_root))
            try:
                from ReDroidAudit.schema import read_jsonl
                self.assertEqual(read_jsonl(target), rows)
            finally:
                sys.path.pop(0)

    def test_cli_no_overwrite(self):
        output = self.root / "result.md"
        args = [str(self.root), "--markdown", str(output)]
        self.assertEqual(audit.main(args), 0)
        original = output.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            audit.main(args)
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(output.read_bytes(), original)
        with self.assertRaises(ValueError):
            audit.m0_rows(self.report(), " ")
