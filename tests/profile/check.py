"""Offline six-partition acceptance. All device data and Android commands are synthetic."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NMDPHONE = Path(os.environ.get("NMDPHONE_ROOT", ROOT.parent / "nmdphone"))
PROFILE = ROOT / "ReDroidSurface" / "profile"
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
if (NMDPHONE / "ReDroidAudit").is_dir():
    sys.path.insert(1, str(NMDPHONE))

from ReDroidAudit import schema
from ReDroidSurface.profile import audit

INCREMENT = "OS2.0.206.0.WNCCNXM"
PATCH = "2025-06-05"
ENGINEERING = "eng.root.20250605.123456"
FILES = {
    "system": "_system_build.prop",
    "vendor": "_vendor_build.prop",
    "system_ext": "_system_ext_etc_build.prop",
    "product": "_product_etc_build.prop",
    "odm": "_odm_etc_build.prop",
    "vendor_dlkm": "_vendor_dlkm_etc_build.prop",
}


def fixture(part, clean=False, increment=INCREMENT, patch=PATCH):
    fp = f"fixture/lab/board:16/LAB.1/{increment}:user/release-keys"
    dirty = ENGINEERING if part == "vendor" else "eng.root"
    operator = " ?= " if part == "vendor" else "="
    text = (
        "# 注释 eng.root test-keys\r\n"
        f"ro.{part}.build.fingerprint={fp}\r\n"
        f"  ro.{part}.build.version.incremental{operator}{increment if clean else dirty}  \n"
        "persist.fixture.value=eng.root=a=b\r\n"
    )
    if part == "system":
        # A correct global incremental exposes partition_drift as well as six
        # fingerprint mismatches. audit.py does not inspect build.user/host.
        display = f"{increment} release-keys" if clean else f"{ENGINEERING} test-keys"
        text = "\ufeff" + text + (
            f"ro.build.display.id=LAB.1 {display}\n"
            f"ro.build.version.incremental={increment}\n"
            f"ro.build.version.security_patch={patch}\n"
            f"ro.build.user={'android-build' if clean else 'root'}\n"
            f"ro.build.host={'release-builder' if clean else 'd'}\n"
        )
    if part == "vendor":
        text += f"ro.vendor.build.security_patch={patch if clean else ''}\r\n"
        text += "# ro.boot.use_redroid_c2=1\n"
        if not clean:
            text += "ro.boot.use_redroid_c2=1\n"
    return (text + "# no final newline").encode("utf-8")


def snapshot(root):
    return {p.name: p.read_bytes() for p in root.iterdir()}


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="profile-")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.source = self.work / "input"
        self.dest = self.work / "out"
        self.source.mkdir()
        for part, name in FILES.items():
            (self.source / name).write_bytes(fixture(part))

    def audit_export(self, root):
        # Independently exercise the stock entry point with its native layout.
        view = self.work / (root.name + "-audit")
        for part, name in FILES.items():
            (view / part).mkdir(parents=True)
            shutil.copyfile(root / name, view / part / "build.prop")
        (view / "getprop.txt").write_bytes(b"[ro.build.tags]: [release-keys]\n")
        return audit.audit(view)

    def cli(self, expected=0, *, source=None, dest=None, check=True):
        args = [sys.executable, "-B", str(PROFILE / "normalize.py"),
                "--in-dir", str(source or self.source), "--out-dir", str(dest or self.dest)]
        if check:
            args.append("--check")
        run = subprocess.run(args, cwd=self.work, capture_output=True, timeout=20, check=False)
        self.assertEqual(run.returncode, expected, run.stderr)
        self.assertNotIn(b"Traceback", run.stderr)
        rows = [schema.loads(line) for line in run.stdout.splitlines()]
        if check and expected != 2:
            self.assertTrue(rows)
            self.assertTrue(run.stdout.endswith(b"\n"))
            schema.validate_rows(rows)
            self.assertTrue(all(r["source"] == "profile" for r in rows))
        else:
            self.assertFalse(rows)
        return rows

    def test_ten_failures_to_zero(self):
        original = snapshot(self.source)
        issues = [f for f in self.audit_export(self.source).findings if f.status == "FAIL"]
        self.assertCountEqual([(f.code, f.name) for f in issues], [
            ("release_conflict", "ro.build.display.id"),
            ("partition_drift", "incremental"),
            ("empty_vendor_patch", "ro.vendor.build.security_patch"),
            ("legacy_property", "ro.boot.use_redroid_c2"),
        ] + [("fingerprint_mismatch", "incremental")] * 6)
        self.assertCountEqual([f.evidence[0].source for f in issues
                               if f.code == "fingerprint_mismatch"], FILES)
        rows = self.cli()
        self.assertEqual(snapshot(self.source), original)
        output = snapshot(self.dest)
        self.assertEqual(output, {name: fixture(part, clean=True) for part, name in FILES.items()})
        self.assertFalse(self.audit_export(self.dest).findings)
        self.assertFalse([r for r in rows if r["status"] == "FAIL"])
        self.assertEqual({r["evidence_ref"]: r["value"] for r in rows
                          if r["key"] == "profile.input_sha256" and r["status"] == "PASS"},
                         {name: hashlib.sha256(data).hexdigest() for name, data in output.items()})
        again = self.work / "again"
        self.cli(source=self.dest, dest=again, check=False)
        self.assertEqual(snapshot(again), output)

    def test_vendor_noril_only_remaining_failure(self):
        for part, name in FILES.items():
            (self.source / name).write_bytes(fixture(part, clean=True))
        vendor = self.source / FILES["vendor"]
        prefix = vendor.read_bytes() + b"\n# ro.radio.noril=yes\r\n"
        prefix += b"\n" * (30 - prefix.count(b"\n"))
        suffix = b"ro.radio.noril.extra=yes\n"
        vendor.write_bytes(prefix + b"ro.radio.noril=yes\r\n" + suffix)
        original = snapshot(self.source)
        failures = [f for f in self.audit_export(self.source).findings if f.status == "FAIL"]
        self.assertEqual([(f.code, f.name, f.evidence[0].source, f.evidence[0].line)
                          for f in failures], [("legacy_property", "ro.radio.noril", "vendor", 31)])
        rows = self.cli()
        self.assertEqual(snapshot(self.source), original)
        self.assertEqual(snapshot(self.dest), {**original, vendor.name: prefix + suffix})
        self.assertFalse(self.audit_export(self.dest).findings)
        self.assertFalse([r for r in rows if r["status"] == "FAIL"])

    def test_derive_references_and_keep_nonempty_vendor_patch(self):
        for part, name in FILES.items():
            (self.source / name).write_bytes(fixture(part, increment="73", patch="2026-04-05"))
        self.cli()
        vendor = (self.dest / FILES["vendor"]).read_bytes()
        self.assertIn(b"security_patch=2026-04-05\r\n", vendor)
        self.assertIn(b"incremental ?= 73  \n", vendor)
        path = self.source / FILES["vendor"]
        path.write_bytes(path.read_bytes().replace(b"security_patch=\r", b"security_patch=2026-03-05\r"))
        other = self.work / "other"
        self.cli(dest=other)
        self.assertIn(b"security_patch=2026-03-05\r\n", (other / path.name).read_bytes())

    def test_invalid_platform_patch(self):
        (self.source / FILES["system"]).write_bytes(fixture("system", patch="2025-02-29"))
        self.cli(2)
        self.assertFalse(self.dest.exists())

    def test_unrelated_failures_are_reported(self):
        with (self.source / FILES["odm"]).open("ab") as stream:
            stream.write(b"\nro.odm.build.version.sdk=invalid\n")
        rows = self.cli(1)
        self.assertEqual([r["key"] for r in rows if r["status"] == "FAIL"],
                         ["profile.invalid_sdk"])

    def test_no_overwrite_or_nested_output(self):
        original = snapshot(self.source)
        self.cli(2, dest=self.source)
        self.cli(2, dest=self.source / "subdir")
        self.assertEqual(snapshot(self.source), original)
        self.dest.mkdir()
        (self.dest / FILES["odm"]).write_bytes(b"existing")
        self.cli(2)
        self.assertEqual(snapshot(self.dest), {FILES["odm"]: b"existing"})

    def test_ambiguous_and_missing_input(self):
        path = self.source / FILES["product"]
        path.write_bytes(fixture("product", increment="different"))
        self.cli(2)
        self.assertFalse(self.dest.exists())
        path.unlink()
        self.cli(2)
        self.assertFalse(self.dest.exists())


# Shell functions keep the simulated state in memory. An empty command search
# path prevents a missing stub from ever reaching a device utility.
MOCK = b"""
PATH=/no-such-android-tools
name=Lab
declare -A props=(
    [ro.boot.serialno]=FIXTURE_42
    [ro.boot.verifiedbootstate]=green
    [ro.boot.flash.locked]=1
    [ro.boot.vbmeta.device_state]=locked
    [ro.crypto.type]=file
    [ro.crypto.metadata.enabled]=true
)
getprop() { echo "${props[$1]-}"; }
setprop() {
    echo "write $1"
    props[$1]=$2
}
settings() {
    [ "$2 $3" = 'global device_name' ] || return 1
    case "$1" in
        get) echo "$name" ;;
        put) echo "name $4"; name=$4 ;;
        *) return 1 ;;
    esac
}
"""


class BootTests(unittest.TestCase):
    script = (PROFILE / "boot_identity_sync.sh").read_bytes()

    def bash(self, cmd, *args, script=None, code=0, cwd=None):
        run = subprocess.run([*cmd, "--noprofile", "--norc", *args],
                             input=self.script if script is None else script,
                             capture_output=True, timeout=30, check=False, cwd=cwd)
        diagnostic = run.stdout + run.stderr
        if cmd[0] == "wsl.exe" and run.returncode and b"E_ACCESSDENIED" in diagnostic.replace(b"\0", b""):
            self.skipTest("WSL service denied access (E_ACCESSDENIED)")
        self.assertEqual(run.returncode, code, diagnostic)
        self.assertNotIn(b"FIXTURE_42", diagnostic)
        return run

    def preview(self, cmd):
        self.bash(cmd, "-n", "-s")
        explicit = self.bash(cmd, "-s", "--", "--dry-run")
        self.assertEqual(self.bash(cmd, "-s").stdout, explicit.stdout)
        self.assertEqual(explicit.stdout.decode().splitlines(), [
            "dry-run: ro.serialno=<existing serial>",
            "dry-run: ro.boot.serialno=<existing serial>",
            "dry-run: ro.boot.verifiedbootstate=green",
            "dry-run: ro.boot.flash.locked=1",
            "dry-run: ro.boot.vbmeta.device_state=locked",
            "dry-run: ro.crypto.state=encrypted",
            'dry-run: settings put global device_name "Xiaomi 14"',
        ])

    @unittest.skipUnless(os.name == "nt", "Windows WSL launcher only")
    def test_wsl_syntax_and_dry_run(self):
        self.preview(["wsl.exe", "-d", "Ubuntu", "--exec", "bash"])

    def test_isolated_shell(self):
        cmd = ["bash"]
        if os.name == "nt":
            cmd = [str(Path(shutil.which("git")).parents[1] / "bin" / "bash.exe")]
        self.preview(cmd)
        self.bash(cmd, "-s", "--", "--apply", "--dry-run", code=2)
        harness = MOCK + b"sync_once() {\n" + self.script + b"\n}\n"
        result = self.bash(cmd, "-s", script=harness + b"sync_once --apply\nsync_once --apply\n")
        self.assertEqual(result.stdout.splitlines(), [
            b"write ro.serialno", b"write ro.crypto.state", b"name Xiaomi 14"])
        # A late conflict must block even an earlier, otherwise valid write.
        for conflict in (b"props[ro.boot.flash.locked]=0", b"props[ro.serialno]=OTHER",
                         b"props[ro.crypto.state]=unencrypted"):
            with self.subTest(conflict=conflict):
                blocked = self.bash(cmd, "-s", code=1,
                                    script=harness + conflict + b"\nsync_once --apply\n")
                self.assertIn(b"conflicting read-only property", blocked.stderr)
                self.assertEqual(blocked.stdout, b"")

        # Substitute only the kernel file path. No host boot data is accessed.
        missing = harness.replace(b"/proc/bootconfig", b"./bootconfig") + b"""
props[ro.boot.verifiedbootstate]=''
props[ro.boot.flash.locked]=''
props[ro.boot.vbmeta.device_state]=''
sync_once --apply
sync_once --apply
"""
        with tempfile.TemporaryDirectory(prefix="boot-profile-") as tmp:
            blocked = self.bash(cmd, "-s", script=missing, cwd=tmp, code=1)
            self.assertIn(b"missing boot evidence", blocked.stderr)
            self.assertEqual(blocked.stdout, b"")
            (Path(tmp) / "bootconfig").write_bytes(
                b'androidboot.verifiedbootstate = "green"\nandroidboot.flash.locked = "1"\n'
                b'androidboot.vbmeta.device_state = "locked"\n')
            result = self.bash(cmd, "-s", script=missing, cwd=tmp)
            self.assertEqual(result.stdout.splitlines(), [
                b"write ro.serialno", b"write ro.boot.verifiedbootstate", b"write ro.boot.flash.locked",
                b"write ro.boot.vbmeta.device_state", b"write ro.crypto.state", b"name Xiaomi 14"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
