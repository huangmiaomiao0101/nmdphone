"""Offline G1-G3 acceptance. Synthetic network, private disposable overlay fixtures."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ReDroidAudit import schema
from ReDroidWifi.staging import verify_supplicant_bundle as verifier
from ReDroidWifi.staging import ap_routes, supplicant_overlay as overlay

STAGE = ROOT / "ReDroidWifi" / "staging" / "stage_g1_hwsim.sh"
SCRIPT = STAGE.read_text(encoding="utf-8")
G2 = STAGE.with_name("stage_g2_supplicant.sh").read_text(encoding="utf-8")
G3 = STAGE.with_name("stage_g3_ap_network.sh").read_text(encoding="utf-8")
NATIVE = STAGE.with_name("bringup_native_wifi.sh").read_text(encoding="utf-8")
MANIFEST = b"""<manifest version="1.0" type="device">
  <hal format="aidl">
    <name>android.hardware.wifi.supplicant</name>
    <version>4</version><fqname>ISupplicant/default</fqname>
  </hal>
</manifest>"""
INIT = b"""# Extracted service only
service wpa_supplicant /vendor/bin/hw/wpa_supplicant \\
    -g@android:wpa_wlan0 -dd
    interface aidl android.hardware.wifi.supplicant.ISupplicant/default
    socket wpa_wlan0 dgram 660 wifi wifi
    group system wifi inet
    user root
    disabled
    oneshot
"""
LIBS = b"# lib64 inventory\nlibc.so\nlibbinder_ndk.so\nlibc++.so\n"


def elf(machine=62, linker=b"/system/bin/linker64", *, strtab=0x605040, index=9, null=True):
    """Stripped PIE. The strings are in a different PT_LOAD with a nonzero file offset."""
    blob = bytearray(0x300)
    struct.pack_into("<16sHHIQQQIHHHHHH", blob, 0, b"\x7fELF\x02\x01\x01", 3, machine,
                     1, 0, 64, 0, 0, 64, 56, 4, 0, 0, 0)

    def ph(n, kind, offset, vaddr, size):
        struct.pack_into("<IIQQQQQQ", blob, 64 + 56 * n, kind, 4, offset, vaddr, 0, size, size, 1)

    strings = b"\0libc.so\0libbinder_ndk.so\0"
    interp = linker + b"\0"
    ph(0, 3, 0x120, 0x401120, len(interp))
    ph(1, 1, 0, 0x401000, 0x200)
    ph(2, 1, 0x200, 0x605000, 0x100)
    ph(3, 2, 0x180, 0x401180, 5 * 16)
    blob[0x120:0x120 + len(interp)] = interp
    blob[0x240:0x240 + len(strings)] = strings
    for n, (tag, value) in enumerate(((1, 1), (1, index), (5, strtab), (10, len(strings)),
                                      (0 if null else 7, 0))):
        struct.pack_into("<qQ", blob, 0x180 + n * 16, tag, value)
    return bytes(blob)


class BundleTests(unittest.TestCase):
    def report(self, code, *, binary=None, manifest=MANIFEST, rc=INIT, libs=LIBS):
        # Keep fixtures entirely in memory, including CLI stdout. Exercise the real
        # parser, size checks, Run, write_jsonl and diagnostics on every case.
        files = {"wpa_supplicant": elf() if binary is None else binary,
                 "manifest.xml": manifest, "init.rc": rc, "libs.txt": libs}
        stdout, stderr = io.TextIOWrapper(io.BytesIO()), io.StringIO()

        def opened(path, mode):
            self.assertEqual(mode, "rb")
            return io.BytesIO(files[path.name])

        with (patch.object(Path, "is_file", lambda p: files.get(p.name) is not None),
              patch.object(Path, "open", opened), redirect_stdout(stdout), redirect_stderr(stderr)):
            result = verifier.main([str(ROOT), "--system-libs", str(ROOT / "libs.txt")])
        self.assertEqual(result, code, stderr.getvalue())
        rows = [schema.loads(line) for line in stdout.buffer.getvalue().splitlines()]
        schema.validate_rows(rows)
        self.assertTrue(rows)
        self.assertEqual(len({r["run_id"] for r in rows}), 1)
        self.assertEqual([r["seq"] for r in rows], list(range(1, len(rows) + 1)))
        errors = [r["key"] for r in rows if r["status"] != "PASS"]
        self.assertEqual(bool(errors), bool(code))
        self.assertEqual(json.loads(stderr.getvalue()), {"exit_code": code, "failed": errors})
        return {row["key"]: row for row in rows}

    def test_x86_64_and_stripped_dynamic_mapping(self):
        rows = self.report(0)
        self.assertEqual(rows["supplicant.e_machine"]["value"], 62)
        self.assertEqual(rows["supplicant.pt_interp"]["value"], "/system/bin/linker64")
        self.assertEqual(rows["supplicant.dt_needed"]["value"], ["libc.so", "libbinder_ndk.so"])
        self.assertEqual(rows["supplicant.missing_libs"]["value"], [])
        self.assertEqual(rows["supplicant.vintf"]["value"]["version"], 4)
        self.assertEqual(rows["supplicant.init_rc"]["value"]["service"], "wpa_supplicant")

    def test_wrong_architecture_and_linker(self):
        for data, field in ((elf(183), "e_machine"), (elf(linker=b"/lib64/ld-linux-x86-64.so.2"), "pt_interp")):
            with self.subTest(field=field):
                self.assertEqual(self.report(1, binary=data)["supplicant." + field]["status"], "FAIL")

    def test_missing_library_exact_match(self):
        rows = self.report(1, libs=b"libc.so\nlibbinder_ndk.so.1\n")
        self.assertEqual(rows["supplicant.missing_libs"]["value"], ["libbinder_ndk.so"])

    def test_invalid_elf_bounds_and_strings(self):
        cases = (elf()[:7], elf()[:220], elf()[:-10], elf(strtab=0x240), elf(index=26),
                 elf(null=False), elf(linker=b"/system/bin/linker64\0extra"),
                 elf().replace(b"\x7fELF\x02", b"\x7fELF\x01"),
                 elf().replace(b"libbinder_ndk.so\0", b"libbinder_ndk.so!"))
        for index, data in enumerate(cases):
            with self.subTest(index=index):
                self.assertEqual(self.report(3, binary=data)["supplicant.elf"]["status"], "FAIL")

    def test_alternate_aidl_declaration_and_apex_service(self):
        manifest = MANIFEST.replace(b"<fqname>ISupplicant/default</fqname>",
                                    b"<interface><name>ISupplicant</name><instance>default</instance></interface>")
        self.report(0, manifest=manifest, rc=INIT.replace(b"/vendor/bin/", b"/apex/com.google.cf.wifi/bin/"))

    def test_invalid_or_unrelated_manifest(self):
        for xml in (MANIFEST.replace(b"aidl", b"hidl"), MANIFEST.replace(b"default", b"other"),
                    MANIFEST.replace(b'device', b'framework'), MANIFEST.replace(b"supplicant", b"hostapd"),
                    b'<manifest type="device"><!--android.hardware.wifi.supplicant--></manifest>'):
            with self.subTest(xml=xml):
                self.assertEqual(self.report(1, manifest=xml)["supplicant.vintf"]["status"], "FAIL")
        for xml in (b"<manifest", b"<!DOCTYPE manifest>" + MANIFEST, MANIFEST.replace(b">4<", b">4.0<")):
            self.report(3, manifest=xml)

    def test_init_scope_and_syntax(self):
        for rc in (INIT.replace(b"service wpa_", b"# service wpa_"), INIT.replace(b"/vendor/bin/hw", b"/tmp"),
                   INIT.replace(b"interface aidl", b"# interface aidl"), INIT.replace(b"660", b"888"),
                   INIT.replace(b"default", b"other"), INIT.replace(b"user root", b"user"),
                   INIT + b"    oneshot\n", INIT + b"    unknown foo\n", INIT + b"    class \"weird\n",
                   INIT + b"service rename_eth0 /vendor/bin/rename_netiface eth0 other\n",
                   INIT + b"    class main \\", INIT + b"on boot\n"):
            with self.subTest(rc=rc):
                self.assertEqual(self.report(3, rc=rc)["supplicant.init_rc"]["status"], "FAIL")

    def test_input_priority_and_inventory_format(self):
        self.report(3, libs=b"/vendor/lib64/libc.so\n")
        self.report(3, libs=b"")
        self.report(3, libs=b"\xff")
        self.report(4, binary=elf(183), rc=b"bad", libs=None)

    def test_real_cli_missing_directory(self):
        # A regular file cannot be an extracted bundle directory.
        p = subprocess.run([sys.executable, "-B", verifier.__file__, str(STAGE),
                            "--system-libs", str(STAGE / "absent")],
                           capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 4, p.stderr)
        rows = [schema.loads(line) for line in p.stdout.splitlines()]
        schema.validate_rows(rows)
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["reason"] == "INPUT_UNAVAILABLE" for row in rows))


# Bash stdin stays in memory. Even on a fully provisioned machine this PATH cannot
# reach Docker, nsenter, modprobe or a package manager.
MISSING = "PATH=/__offline_g1__\nuname() { echo test-kernel; }\n" + SCRIPT
FAKE_HOST = r"""
preflight() { :; }
pin_target() { cid=lab; target=$(identity); }
readlink() { if [[ $1 == /proc/self/* ]]; then echo host; else echo guest; fi; }
local_docker() {
    case "$1" in
        container) printf '%064d /%s 101 true bridge\n' 1 "$container" ;;
        port) echo "$published" ;;
        *) exit 80 ;;
    esac
}
ss() {
    [[ $* == "-H -4 -ltn sport = :$adb_port" ]] || exit 85
    echo "LISTEN 0 4096 $listener 0.0.0.0:*"
}
ip() { echo "default via $gateway dev eth0"; }
net() {
    case "$*" in
        'ip -4 -o route show table all') echo "default via 172.17.0.1 dev $interface table eth0" ;;
        'ip -4 -o addr show dev eth0 scope global') echo "2: eth0 inet 172.17.0.2/16" ;;
        'ss -H -ltn sport = :5555') echo "LISTEN 0 50 *:$innerport *:*" ;;
        'ip -o link show') echo "2: eth0@if3: <UP>"; echo "$extra_link" ;;
        'iw phy') : ;;
        *) echo "unexpected nsenter" >&2; return 90 ;;
    esac
}
apply() { exit 81; }
rm() { echo "would remove owned files"; }
rmdir() { echo "would remove state"; }
kill() { exit 82; }
rmmod() { exit 83; }
modprobe() { exit 84; }
extra_link=
published=127.0.0.1:16558
listener=$published
interface=eth0
gateway=10.0.0.1
innerport=5555
"""


def shell(prefix, code, *args, syntax=False):
    return subprocess.run([*prefix, "--noprofile", "--norc", *(["-n"] if syntax else []), "-s", "--", *args],
                          input=code.encode(), capture_output=True, timeout=20, cwd=ROOT)


class StageTests(unittest.TestCase):
    def check_bash(self, prefix):
        p = shell(prefix, SCRIPT, syntax=True)
        self.assertEqual(p.returncode, 0, (p.stdout, p.stderr))
        for args in ([], ["--dry-run", "--container", "lab"]):
            p = shell(prefix, MISSING, *args)
            self.assertEqual(p.returncode, 4, (p.stdout, p.stderr))
            expected = b"lab" if args else b"nmdphone"
            self.assertIn(b"--dry-run container=" + expected, p.stdout)
            for dep in (b"mac80211_hwsim.ko", b"iw", b"hostapd", b"dnsmasq", b"nsenter", b"docker"):
                self.assertIn(dep, p.stderr)
            self.assertIn(b"no changes", p.stderr)

    @classmethod
    def setUpClass(cls):
        if os.name == "nt":
            cls.bash = str(Path(shutil.which("git")).resolve().parents[1] / "bin" / "bash.exe")
        else:
            cls.bash = "bash"

    def test_local_syntax_and_dry_run(self):
        self.check_bash([self.bash])

    def test_invalid_modes_and_container(self):
        for args in (["--dry-run", "--apply"], ["--container"], ["--container", "-bad"],
                     ["--container", "bad name"], ["--container", "lab", "--container", "other"],
                     ["--container", "1foo"], ["--container", "bad.name"], ["--container", "a" * 33],
                     ["--status"], ["--adb-port"], ["--adb-port", "16559", "--adb-port", "16560"],
                     ["--unknown"], *[["--adb-port", bad] for bad in
                                     ("", "0", "1023", "65536", "999999", "-1024", "1+2", "0x4100")]):
            with self.subTest(args=args):
                p = shell([self.bash], MISSING, *args)
                self.assertEqual(p.returncode, 4)
                self.assertNotIn(b"prerequisites", p.stderr)

    def mock_shell(self, command, expected):
        # Load function definitions only. All management observations are synthetic.
        functions, guard, _ = SCRIPT.partition("if [[ ${BASH_SOURCE[0]")
        self.assertTrue(guard)
        p = shell([self.bash], functions + FAKE_HOST + "\n" + command + "\n")
        self.assertEqual(p.returncode, expected, (p.stdout, p.stderr))
        return p

    def test_management_baseline_and_drift(self):
        setup = "parse_args; pin_target; baseline=$(snapshot); "
        self.assertIn(b"unchanged", self.mock_shell(setup + "management_ok", 0).stdout)
        for change in ("interface=wlan0", "listener=0.0.0.0:16558", "listener=127.0.0.1:165580",
                       "published=127.0.0.1:16559", "gateway=10.0.0.2", "innerport=5556"):
            with self.subTest(change=change):
                p = self.mock_shell(setup + change + "; management_ok", 1)
                self.assertIn(b"changed/unavailable", p.stderr)

    def test_custom_endpoint_checked_by_docker_and_ss(self):
        setup = "parse_args --adb-port 23456 --container lab; pin_target; "
        self.mock_shell(setup + "snapshot", 1)
        self.mock_shell(setup + "listener=127.0.0.1:23456; snapshot", 1)
        p = self.mock_shell(setup + "published=127.0.0.1:23456; listener=$published; snapshot", 0)
        self.assertIn(b"127.0.0.1:23456", p.stdout)

    def test_ready_dry_run_is_read_only(self):
        p = self.mock_shell("check_free() { check_target_free; }; main --dry-run --container lab", 0)
        self.assertIn(b"plan only", p.stdout)
        self.assertIn(b"unchanged", p.stdout)

    def test_existing_wlan0_is_not_replaced(self):
        p = self.mock_shell("extra_link='3: wlan0@eth0: <UP>'; check_target_free", 4)
        self.assertIn(b"already exists", p.stderr)

    def test_rollback_guards_and_order(self):
        # A foreign module and a failed hostapd identity check both block unload.
        setup = r"""
stop_ap() { echo stop; }
management_ok() { echo verify; }
module=/dev/null
owned_module() { return 1; }
"""
        p = self.mock_shell(setup + "rollback", 1)
        self.assertIn(b"refusing unload", p.stderr)
        self.assertEqual(p.stdout.splitlines(), [b"stop", b"verify"])
        setup += "release_radios() { echo release; }\n"
        p = self.mock_shell(setup + "stop_ap() { return 1; }; rollback", 1)
        self.assertEqual(p.stdout.splitlines(), [b"verify"])
        p = self.mock_shell(setup + "management_ok() { return 1; }; rollback", 1)
        self.assertIn(b"retaining", p.stderr)
        self.assertNotIn(b"would remove", p.stdout)
        p = self.mock_shell(setup + "trap on_failure EXIT; exit 23", 23)
        self.assertEqual(p.stdout.splitlines(), [b"stop", b"release", b"verify",
                                                 b"would remove owned files", b"would remove state"])

    def test_probe_only_on_sta_phy(self):
        probe = r"""
ssid=redroid-g1-test
sta_index=14
virtual() {
    case "$*" in
        'iw dev wlan0 info') echo "    wiphy $reported_index" ;;
        'ip link set dev wlan0 up') echo up ;;
        'ip link set dev wlan0 down') echo down ;;
        'timeout 8 iw dev wlan0 scan freq 2412 flush ssid redroid-g1-test') echo "SSID: $ssid" ;;
        *) exit 85 ;;
    esac
}
"""
        self.assertFalse(self.mock_shell(probe + "reported_index=1; check_ap virtual", 1).stdout)
        self.assertEqual(self.mock_shell(probe + "reported_index=$sta_index; check_ap virtual", 0).stdout.splitlines(),
                         [b"up", b"down"])


class OverlayTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.source = self.base / "Cuttlefish bundle"
        self.source.mkdir()
        self.libs = self.base / "libs.txt"
        self.libs.write_bytes(LIBS)
        self.binary = self.source / "wpa_supplicant"
        self.binary.write_bytes(elf())
        (self.source / "manifest.xml").write_bytes(MANIFEST)
        (self.source / "init.rc").write_bytes(INIT)
        self.root = self.base / "stage"
        self.target = self.root / "lab"
        self.session = self.root / ".lab.g2"
        if os.name == "nt":
            # POSIX flock is the only platform-specific operation in the transaction.
            lock = patch.object(overlay, "locked", lambda parent: nullcontext())
            lock.start()
            self.addCleanup(lock.stop)

    def invoke(self, mode="--apply", code=0, root=None):
        output = io.TextIOWrapper(io.BytesIO())
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            result = overlay.main(mode, "lab", str(root or self.root), str(self.source), str(self.libs))
        self.assertEqual(result, code)
        data = output.buffer.getvalue()
        if mode != "--rollback":
            schema.validate_rows([schema.loads(line) for line in data.splitlines()])
        return data

    def test_gate_and_dry_run_are_read_only(self):
        self.invoke("--dry-run")
        self.assertFalse(self.root.exists())
        self.binary.write_bytes(elf(183))
        self.assertIn(b"EXPECTED_X86_64", self.invoke(code=1))
        self.binary.write_bytes(elf())
        self.libs.write_bytes(b"libc.so\n")
        self.assertIn(b"MISSING_DEPENDENCIES", self.invoke(code=1))
        (self.source / "init.rc").write_bytes(b"on boot\n")
        self.invoke(code=3)
        self.assertFalse(self.root.exists())

    def test_apply_repeat_restore_without_source(self):
        self.root.mkdir(mode=0o700)
        old = self.target / overlay.INIT
        old.parent.mkdir(parents=True)
        old.write_bytes(b"original")
        self.invoke()
        self.assertEqual(old.read_bytes(), INIT)
        self.assertEqual((self.target / overlay.VENDOR).read_bytes(), elf())
        self.assertEqual((self.target / overlay.MANIFEST).read_bytes(), MANIFEST)
        stamp = old.stat().st_mtime_ns
        self.invoke()
        self.assertEqual(old.stat().st_mtime_ns, stamp)
        self.binary.unlink()
        self.invoke("--rollback")
        self.invoke("--rollback")
        self.assertEqual(old.read_bytes(), b"original")
        self.assertFalse(self.session.exists())
        self.assertFalse((self.target / overlay.VENDOR).exists())

    def test_apex_and_verified_bytes_only(self):
        (self.source / "init.rc").write_bytes(INIT.replace(b"/vendor/", b"/apex/com.google.cf.wifi/"))
        verify = verifier.verify

        def changed_after_read(*args, **kwargs):
            result = verify(*args, **kwargs)
            self.binary.write_bytes(b"swapped")
            return result

        with patch.object(verifier, "verify", changed_after_read):
            self.invoke()
        self.assertEqual((self.target / overlay.APEX).read_bytes(), elf())
        self.invoke("--rollback")
        self.assertFalse(self.root.exists())

    def test_reject_paths_and_foreign_content(self):
        for path in ("../stage", "relative", "//invalid/share", self.source, self.source / "staged",
                     self.base / "a" / ".." / "out"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.invoke(root=path)
        self.root.mkdir(mode=0o700)
        self.target.mkdir()
        foreign = self.target / "keep"
        foreign.write_bytes(b"do not remove")
        with self.assertRaises(ValueError):
            self.invoke()
        self.assertTrue(foreign.exists())
        with patch.object(Path, "is_symlink", lambda p: p == self.binary):
            with self.assertRaisesRegex(ValueError, "link"):
                self.invoke("--dry-run")

    def test_foreign_journal_backup_and_overlay_drift(self):
        self.root.mkdir(mode=0o700)
        self.target.mkdir()
        self.invoke()
        journal = self.session / "session.json"
        original = journal.read_bytes()
        journal.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.invoke("--rollback")
        journal.write_bytes(original)
        for path in (self.session / "original" / "vendor", self.target / "apex"):
            path.mkdir()
            with self.assertRaises(ValueError):
                self.invoke("--rollback")
            self.assertTrue(journal.exists())
            path.rmdir()
        (self.source / "init.rc").write_bytes(INIT + b"\n")
        with self.assertRaises(ValueError):
            self.invoke()
        self.invoke("--rollback")

    def test_failure_between_renames_restores_original(self):
        self.root.mkdir(mode=0o700)
        self.target.mkdir()
        rename = Path.rename

        def interrupted(path, dest):
            if path.name == "next":
                raise OSError("publish failed")
            return rename(path, dest)

        with patch.object(Path, "rename", interrupted), self.assertRaisesRegex(OSError, "publish failed"):
            self.invoke()
        self.assertTrue(self.target.is_dir())
        self.assertFalse(self.session.exists())


class RouteGuardTests(unittest.TestCase):
    def setUp(self):
        self.pool = {"Subnet": "172.17.0.0/16"}
        self.nic = {"ifname": "eth0", "flags": ["UP"],
                    "addr_info": [{"local": "172.17.0.2", "prefixlen": 16}]}
        self.out = {"dev": "docker0", "dst": "172.17.0.2", "prefsrc": "172.17.0.1"}
        self.back = {"dev": "eth0", "dst": "172.17.0.1"}
        self.host = [{"dst": "default", "dev": "eth0"}, {"dst": "172.17.0.0/16", "dev": "docker0"}]
        self.guest = [{"dst": "default", "dev": "wlan0"}, {"dst": "172.17.0.0/16", "dev": "eth0"}]

    def validate(self):
        return ap_routes.validate("192.168.247.1/24", [self.pool], [self.nic], [self.out], [self.back],
                                  self.host, self.guest)

    def test_business_default_can_switch_but_peer_is_direct(self):
        self.host.append({"dst": "192.168.247.0/24", "dev": "g1ap0"})
        self.guest.append({"dst": "192.168.247.42", "dev": "wlan0"})
        self.assertIn("172.17.0.1", self.validate())
        for routes in (self.host, self.guest):
            with patch.dict(routes[1], dst="default"), self.assertRaisesRegex(ValueError, "ADB_ETH0_ROUTE_LOST"):
                self.validate()
        for key, value in (("dev", "wlan0"), ("gateway", "10.0.0.1"), ("flags", ["linkdown"])):
            with patch.dict(self.back, {key: value}), self.assertRaisesRegex(ValueError, "ADB_ETH0_ROUTE_LOST"):
                self.validate()

    def test_overlap_and_management_leak(self):
        for prefix in ("192.168.0.0/16", "192.168.247.0/24", "192.168.247.128/25"):
            with patch.dict(self.pool, Subnet=prefix), self.assertRaises(ValueError):
                self.validate()
            self.host.append({"dst": prefix, "dev": "vpn0"})
            with self.assertRaises(ValueError):
                self.validate()
            self.host.pop()
        self.guest.append({"dst": "192.168.247.30", "dev": "eth0"})
        with self.assertRaisesRegex(ValueError, "WIFI_ON_MANAGEMENT_INTERFACE"):
            self.validate()

    def test_policy_throw_route_is_not_overlap(self):
        self.host.append({"type": "throw", "dst": "192.168.0.0/16", "table": "31452"})
        self.assertIn("172.17.0.1", self.validate())


# Restrict all mutations to a per-test working directory. Network, namespace
# and process operations are shell functions, never commands from the host.
FAKE_AP = r"""
session=$PWD/g3
config=$session/dnsmasq.conf
pid_file=$session/dnsmasq.pid
ap_id="lab 12"
addr=
dns=77
route=stable
private_dir() { [[ -d $1 && ! -L $1 ]]; }
lock_target() { owner=$(ap_token); }
ap_token() { echo "$ap_id"; }
running_ap() { :; }
observe() { echo "$route"; }
ip() {
    case "$*" in
        '-4 -o address show dev g1ap0') [[ -z $addr ]] || echo "2: g1ap0 inet $addr scope global $label\ valid_lft forever";;
        '-4 address add 192.168.247.1/24 brd + dev g1ap0')
            addr=$address
            [[ -z ${race:-} ]] || return 2
            echo added;;
        '-4 address del 192.168.247.1/24 dev g1ap0') addr=; echo removed;;
        *) exit 90;;
    esac
}
dnsmasq() {
    if [[ $1 == --test && $2 == --conf-file=- ]]; then cat > /dev/null; return; fi
    [[ $1 == "--conf-file=$config" ]] || exit 91
    echo started
    echo "$dns" > "$pid_file"
}
dns_token() { echo "$dns 100"; }
stop_dns() { echo stopping; }
ss() { echo "UNCONN 0 0 192.168.247.1:53 0.0.0.0:* users:((dnsmasq,pid=$dns,fd=8))"; }
dig() { echo 192.168.247.1; }
docker() { exit 92; }
nsenter() { exit 93; }
kill() { exit 94; }
python3() { exit 95; }
"""


class ScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = (str(Path(shutil.which("git")).resolve().parents[1] / "bin" / "bash.exe")
                    if os.name == "nt" else "bash")
        guard = "if [[ ${BASH_SOURCE[0]"
        cls.g1 = SCRIPT.partition(guard)[0]
        cls.g3 = cls.g1 + G3.partition('source "$here/stage_g1_hwsim.sh"')[2].partition(guard)[0]
        cls.native = cls.g3 + NATIVE.partition('source "$here/stage_g3_ap_network.sh"')[2].partition(guard)[0]
        cls.g2 = G2.partition(guard)[0]

    def test_g3_snapshot_keeps_adb_checks_without_eth0_default(self):
        host = FAKE_HOST.replace("default via 172.17.0.1 dev", "172.17.0.0/16 dev")
        p = shell([self.bash], self.g3 + host + """
parse_args; pin_target
snapshot management-peer
if snapshot; then exit 80; fi
listener=0.0.0.0:16558
if snapshot management-peer; then exit 81; fi
""")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(b"172.17.0.0/16 dev eth0", p.stdout)

    def test_shell_syntax_and_scope(self):
        for script in (G2, G3, NATIVE):
            p = shell([self.bash], script, syntax=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            for forbidden in ("docker cp", "adb shell", "adb disconnect",
                              "ip link set", "ip route add", "ip rule", "ip addr flush", "sysctl",
                              "systemctl", "rm -rf", "killall", "pkill", "iptables -F"):
                self.assertNotIn(forbidden, script)
        for script in (G2, G3):
            for forbidden in ("docker exec", "iptables"):
                self.assertNotIn(forbidden, script)
        self.assertNotIn("/etc/resolv.conf", G2)
        self.assertEqual([line for line in G3.splitlines() if "/etc/resolv.conf" in line],
                         ["resolv-file=/etc/resolv.conf"])
        self.assertNotIn("no-poll", G3)
        self.assertIn("verify_supplicant_bundle.py", G2)
        self.assertIn("! -e $state/g3", SCRIPT)
        for token in ("interface=g1ap0", "except-interface=lo", "except-interface=eth0", "bind-interfaces",
                      "dhcp-range=192.168.247.", "pidfd_send_signal", "ip -4 address del", "dev g1ap0"):
            self.assertIn(token, G3)

    def test_cli_rejects_invalid_modes_and_paths_before_tools(self):
        common = ("--dry-run --apply", "--apply --apply", "--container", "--container ../x",
                  "--container a --container b", "--unknown")
        for code, extra in ((self.g2, ("--bundle-dir", "--apply", "--rollback --bundle-dir x",
                                      "--bundle-dir x --stage-dir a --staging-dir b",
                                      "--bundle-dir x --system-libs --apply")),
                            (self.g3, ("--interface eth0", "--state-dir /", "--subnet 172.17.0.0/16")),
                            (self.native, ("--ssid x", "--interface eth0", "--container -bad",
                                           "--rollback --apply", "--container 'bad name'"))):
            cases = "\n".join(f"( main {args} ) && exit 80 || [[ $? == 4 ]] || exit 81"
                              for args in common + extra)
            p = shell([self.bash], code + "\nPATH=/__offline__\nlock_target() { exit 82; }\n" + cases + "\n")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn(b"python3 required", p.stderr)

    def test_g2_cli_passes_verifier_inputs_without_splitting(self):
        code = self.g2 + r"""
python3() { exit 80; }
exec() { printf '%s\n' "$@"; }
main --bundle-dir 'my bundle' --stage-dir '/tmp/one two'
"""
        p = shell([self.bash], code)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines()[-5:], [b"--dry-run", b"nmdphone", b"/tmp/one two", b"my bundle",
                                                     b"my bundle/system-libs.txt"])

    def ap(self, code, expected=0):
        with TemporaryDirectory() as tmp:
            p = subprocess.run([self.bash, "--noprofile", "--norc", "-s"],
                               input=(self.g3 + FAKE_AP + "\n" + code + "\n").encode(),
                               capture_output=True, timeout=20, cwd=tmp)
        self.assertEqual(p.returncode, expected, (p.stdout, p.stderr))
        return p

    def test_dry_run_apply_repeat_and_rollback(self):
        p = self.ap("""
main
[[ ! -e $session ]]
main --apply
main --apply
main --rollback
main --rollback
[[ ! -e $session && -z $addr ]]
""")
        self.assertIn(b"plan only", p.stdout)
        self.assertIn(b"already staged", p.stdout)
        for token in (b"added", b"started", b"stopping", b"removed"):
            self.assertEqual(p.stdout.splitlines().count(token), 1, p.stdout)

    def test_apply_failure_automatically_unwinds(self):
        p = self.ap("dig() { echo wrong; }; main --apply", 1)
        self.assertIn(b"rolling back", p.stderr)
        self.assertEqual(p.stdout.splitlines()[-2:], [b"stopping", b"removed"])

    def test_rollback_does_not_remove_racing_address(self):
        p = self.ap("race=1; main --apply", 2)
        self.assertIn(b"retaining", p.stderr)
        self.assertNotIn(b"removed", p.stdout)
        self.assertNotIn(b"started", p.stdout)

    def test_rollback_rejects_foreign_state_and_drift(self):
        for change in ("ap_id=foreign", 'echo foreign > "$config"', 'echo wrong > "$session/owner"'):
            with self.subTest(change=change):
                p = self.ap("main --apply; " + change + "; main --rollback", 4)
                self.assertNotIn(b"stopping", p.stdout)
                self.assertNotIn(b"removed", p.stdout)
        for change in ("stop_dns() { return 1; }", "addr=10.0.0.1/24"):
            p = self.ap("main --apply; " + change + "; main --rollback", 1)
            self.assertIn(b"retaining", p.stderr)
            self.assertNotIn(b"removed", p.stdout)
        p = self.ap("main --apply; route=drift; main --rollback", 1)
        self.assertIn(b"ADB_ETH0_ROUTE_LOST", p.stderr)
        self.assertIn(b"retaining", p.stderr)

    def test_dns_pid_reuse_blocks_signal(self):
        # Keep the real stop_dns guard. Use the shell's own PID and reject
        # the mismatched birth time before reaching the mocked signal helper.
        guard = G3.split("\nstop_dns() {", 1)[1].split("\nhealthy()", 1)[0]
        p = self.ap("main --apply\nstop_dns() {" + guard + r"""
echo "$$ 1" > "$session/process"
dns_token() { echo "$$ 2"; }
main --rollback
""", 1)
        self.assertNotIn(b"removed", p.stdout)


def link_directory(source, dest):
    if os.name == "nt":
        # Junctions provide true directory identity for Bash -ef without
        # requiring Windows Developer Mode or administrator privileges.
        import _winapi
        _winapi.CreateJunction(str(source), str(dest))
    else:
        dest.symlink_to(source, target_is_directory=True)


def radio_fixture(root):
    (root / "fixture").touch()
    for name in ("idle", "all", "moved", "empty", "fresh", "renamed"):
        (root / name).mkdir()
    singleton = root / "idle/phy0"
    singleton.mkdir()
    (singleton / "index").write_text("0\n")
    for name in ("all", "moved"):
        link_directory(singleton, root / name / "phy0")
    for n, dev, final in ((0, "wlAP", "g1ap0"), (1, "wlSTA", "wlan0")):
        radio = root / "radios" / f"hwsim{n}"
        phy = radio / "ieee80211" / f"phy{n + 3}"
        phy.mkdir(parents=True)
        (phy / "index").write_text(f"{n + 3}\n", newline="\n")
        link_directory(radio, phy / "device")
        link_directory(phy, root / "all" / phy.name)
        if n == 0:
            link_directory(phy, root / "moved" / phy.name)
        nic = radio / "net" / dev
        nic.mkdir(parents=True)
        (nic / "ifindex").write_text(str(n + 11))
        (nic / "address").write_text("02:00:00:00:00:01")
        link_directory(phy, nic / "phy80211")
        link_directory(nic, root / "fresh" / dev)
        link_directory(nic, root / "renamed" / final)
    monitor = root / "fresh/hwsim0"
    monitor.mkdir()
    (monitor / "ifindex").write_text("10")
    link_directory(monitor, root / "renamed/hwsim0")


class NativeTests(unittest.TestCase):
    start = ["load", "rename-ap", "rename-sta", "mac-ap", "mac-sta", "ap-start", "scan", "move-4", "scan",
             "address-add", "dns-start"]
    connected = ["add-nat", "add-out", "add-back", "add-eth", "enable", "connect"]
    remove_rules = ["del-eth", "del-back", "del-out", "del-nat"]
    stop = ["dns-stop", "address-del", "ap-stop", "return-4", "unload"]

    @classmethod
    def setUpClass(cls):
        cls.bash = (str(Path(shutil.which("git")).resolve().parents[1] / "bin" / "bash.exe")
                    if os.name == "nt" else "bash")
        cls.fixture = (Path(__file__).parent / "fixtures/native_host.sh").read_text(encoding="utf-8")

    def simulate(self, code, events, expected=0, standalone=False):
        # Use the production functions, including the EXIT traps and state files.
        # Only the machine observations, processes and network commands are fake.
        guard = "if [[ ${BASH_SOURCE[0]"
        g1 = SCRIPT.partition(guard)[0].replace("\nmain() {", "\ng1_main() {")
        g3 = G3.partition('source "$here/stage_g1_hwsim.sh"')[2].partition(guard)[0]
        program = g1 + g3.replace("\nmain() {", "\ng3_main() {")
        if not standalone:
            program += NATIVE.partition('source "$here/stage_g3_ap_network.sh"')[2].partition(guard)[0]
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            radio_fixture(root)
            p = subprocess.run([self.bash, "--noprofile", "--norc", "-s"],
                               input=(program + "\n" + self.fixture + "\n" + code + "\n").encode(),
                               capture_output=True, timeout=120, cwd=tmp)
            log = (root / "events").read_text().splitlines()
            self.assertEqual(p.returncode, expected, (p.stdout, p.stderr, log))
            self.assertEqual(log, events, (p.stdout, p.stderr))
            self.assertTrue((root / "idle/phy0").is_dir())
            if events and events[-1] == "unload":
                self.assertFalse((root / "session").exists())
                self.assertFalse((root / "module").exists())
        return p

    def test_standalone_dynamic_radios_and_rollback(self):
        self.simulate("""
g1_main --apply --container lab
[[ $(<"$state/phys") == 'phy3 3 wlAP phy4 4 wlSTA' ]]
g3_main --apply --container lab
g3_main --rollback --container lab
g1_main --rollback --container lab
""", self.start + self.stop, standalone=True)

    def test_dry_run_and_busy_host(self):
        p = self.simulate(r"""
main
[[ ! -e $state && ! -e $module ]]
for dev in wlan0 wlan1 g1ap0 hwsim0; do
    mkdir "$net_class/$dev"
    (check_free) && exit 81 || [[ $? == 4 ]]
    rmdir "$net_class/$dev"
done
mkdir "$module"
(check_free) && exit 82 || [[ $? == 4 ]]
rmdir "$module"
listing=$'phy#0\n\tInterface unrelated0'
(check_free) && exit 83 || [[ $? == 4 ]]
listing=
mkdir "$wireless/phy0/device"
(check_free) && exit 84 || [[ $? == 4 ]]
rmdir "$wireless/phy0/device"
echo 0 > "$forwarding"
(main --apply) && exit 85 || [[ $? == 4 ]]
broken=adb
echo 1 > "$forwarding"
main --apply
""", [], 4)
        self.assertIn(b"--dry-run container=nmdphone", p.stdout)
        self.assertIn(b"plan only", p.stdout)
        self.assertIn(b"host PHY already exists", p.stderr)
        self.assertIn(b"host wireless interface already exists", p.stderr)
        self.assertIn(b"forwarding is disabled", p.stderr)
        self.assertIn(b"cannot verify eth0", p.stderr)

    def test_native_idempotence_and_foreign_state(self):
        p = self.simulate(r"""
main --apply
[[ $(<"$state/phys") == 'phy3 3 wlAP phy4 4 wlSTA' ]]
main --apply
main --dry-run
(main --rollback --container other) && exit 81 || [[ $? == 4 ]]
(printf -v docker_id '%064d' 2; docker_running=false; main --rollback) && exit 82 || [[ $? == 4 ]]
(g1_main --rollback) && exit 83 || [[ $? == 4 ]]
(g3_main --rollback) && exit 84 || [[ $? == 4 ]]
record=$(<"$state/phys")
echo 'phy3 3 wlAP phy4 1 wlSTA' > "$state/phys"
(main --rollback) && exit 85 || [[ $? == 4 ]]
echo "$record" > "$state/phys"
(guest_index=14; main --apply) && exit 86 || [[ $? == 4 ]]
(broken=lock; main --rollback) && exit 87 || [[ $? == 1 ]]
main --rollback
main --rollback
""", self.start + self.connected + self.remove_rules + self.stop)
        self.assertEqual(p.stdout.count(b"already healthy"), 2)
        self.assertNotIn(b"wpa_passphrase=", p.stdout + p.stderr)

    def test_stopped_container_and_missing_rule(self):
        self.simulate("""
main --container lab --apply
unset 'rules[out]'
main --container lab --apply
docker_running=false
wireless=$base/all
main --container lab --rollback
""", self.start + self.connected + ["add-out"] + self.remove_rules +
                      [e for e in self.stop if e != "return-4"])
        # Stopped container whose moved STA PHY stays detached until module unload.
        self.simulate("""
main --container lab --apply
docker_running=false
main --container lab --rollback
""", self.start + self.connected + self.remove_rules +
                      [e for e in self.stop if e != "return-4"])

    def test_live_rollback_keeps_management_rule_until_radio_returns(self):
        self.simulate("""
main --apply
require_mgmt_on_undo=1
main --rollback
[[ $mgmt_rule == 0 ]]
""", self.start + self.connected + self.remove_rules + self.stop)

    def test_status_read_only_and_custom_port(self):
        self.simulate(r"""
(main --status) && exit 81 || [[ $? == 2 ]]
[[ ! -e $state ]]
main --apply --container lab --adb-port 23456
main --status --container lab --adb-port 23456
(main --rollback --container lab) && exit 82 || [[ $? == 4 ]]
(main --status --container lab) && exit 83 || [[ $? == 4 ]]
(wifi=off; main --status --container lab --adb-port 23456) && exit 84 || [[ $? == 1 ]]
(unset 'rules[out]'; main --status --container lab --adb-port 23456) && exit 85 || [[ $? == 1 ]]
(mgmt_rule=0; main --status --container lab --adb-port 23456) && exit 86 || [[ $? == 1 ]]
main --rollback --container lab --adb-port 23456
[[ $mgmt_rule == 0 ]]
""", self.start + self.connected + self.remove_rules + self.stop)

    def test_existing_management_rule_is_preserved(self):
        self.simulate(r"""
mgmt_rule=1
main --apply
[[ ! -e $state/management ]]
main --rollback
[[ $mgmt_rule == 1 ]]
""", self.start + self.connected + self.remove_rules + self.stop)

    def test_loads_xt_comment_module_on_cold_boot(self):
        self.simulate("""
rmdir "$comment_module"
main --apply
[[ -d $comment_module ]]
main --rollback
""", self.start + ["load-comment"] + self.connected + self.remove_rules + self.stop)

    def test_custom_ssid_and_ethernet_demotion(self):
        self.simulate("""
eth_default=1
main --apply --ssid Home_Lab_5G
[[ $(awk -F= '$1=="ssid" {print $2}' "$conf") == Home_Lab_5G ]]
[[ $(<"$net_class/g1ap0/address") == c4:6e:1f:4b:92:18 ]]
[[ $(<"$net_class/wlan0/address") == 50:ec:50:7b:34:2c ]]
main --status
main --rollback
""", self.start + self.connected + ["demote-eth"] + self.remove_rules + self.stop)

    def test_partial_firewall_and_connect_failures_unwind(self):
        self.simulate("broken=back; main --apply",
                      self.start + ["add-nat", "add-out", "del-out", "del-nat"] + self.stop, 24)
        self.simulate("broken=connect; main --apply",
                      self.start + self.connected + self.remove_rules + self.stop, 23)


if __name__ == "__main__":
    unittest.main(verbosity=2)
