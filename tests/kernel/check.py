#!/usr/bin/env python3
"""Offline verification for ReDroidKernel patch and build script."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KERNEL_DIR = ROOT / "ReDroidKernel"
PATCH_PATH = KERNEL_DIR / "maord-container-ns.patch"
BUILD_SH = KERNEL_DIR / "build-kernel.sh"
README_MD = KERNEL_DIR / "README.md"

EXPECTED_FILES = {
    "include/linux/maord_ns_view.h",
    "kernel/sys.c",
    "fs/proc/version.c",
    "fs/proc/cmdline.c",
    "arch/x86/kernel/cpu/proc.c",
    "fs/proc/stat.c",
    "drivers/base/cpu.c",
    "fs/proc/task_mmu.c",
    "fs/proc_namespace.c",
    "net/ipv4/tcp_ipv4.c",
    "net/ipv6/tcp_ipv6.c",
}


def to_wsl_path(p: Path) -> str:
    s = str(p.resolve())
    if os.name == "nt":
        drive = s[0].lower()
        rest = s[2:].replace("\\", "/")
        return f"/mnt/{drive}{rest}"
    return s


def run_wsl(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        full = ["wsl.exe", "-d", "Ubuntu", "-u", "root", "--"] + cmd
    else:
        full = cmd
    return subprocess.run(full, capture_output=True, text=True, timeout=60)


class KernelPatchTests(unittest.TestCase):
    def test_files_exist(self) -> None:
        self.assertTrue(PATCH_PATH.is_file(), f"missing {PATCH_PATH}")
        self.assertTrue(BUILD_SH.is_file(), f"missing {BUILD_SH}")
        self.assertTrue(README_MD.is_file(), f"missing {README_MD}")

    def test_patch_targets_and_guards(self) -> None:
        text = PATCH_PATH.read_text(encoding="utf-8")
        targets = set(re.findall(r"^diff --git a/(\S+) b/\S+$", text, flags=re.M))
        self.assertEqual(targets, EXPECTED_FILES)
        self.assertIn("core_param(maord_ns_view", text)
        self.assertIn("task_active_pid_ns(current) == &init_pid_ns", text)
        self.assertIn(">= 10000", text)
        self.assertIn("MAORD_VIRTUAL_CPUS", text)
        self.assertIn("anon_vma_name(vma)", text)
        self.assertIn("maord_is_hidden_anon_name", text)
        self.assertIn('"swiftshader"', text)
        self.assertIn("maord_should_skip_mount_root", text)
        self.assertIn("maord_sanitize_mount_root", text)
        self.assertIn("maord_is_hidden_tcp_port", text)
        self.assertIn("tcp4_seq_show", text)
        self.assertIn("tcp6_seq_show", text)

    def test_unified_diff_hunk_counts(self) -> None:
        lines = PATCH_PATH.read_text(encoding="utf-8").splitlines()
        hunk_re = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
        i = 0
        hunks = 0
        while i < len(lines):
            m = hunk_re.match(lines[i])
            if not m:
                i += 1
                continue
            hunks += 1
            exp_old = int(m.group(2)) if m.group(2) is not None else 1
            exp_new = int(m.group(4)) if m.group(4) is not None else 1
            got_old = 0
            got_new = 0
            i += 1
            while i < len(lines) and not lines[i].startswith(("@@ ", "diff --git ", "--- ", "+++ ")):
                line = lines[i]
                if line.startswith(" "):
                    got_old += 1
                    got_new += 1
                elif line.startswith("-"):
                    got_old += 1
                elif line.startswith("+"):
                    got_new += 1
                elif line.startswith("\\"):
                    pass
                else:
                    self.fail(f"Unexpected line inside hunk {hunks}: {line!r}")
                i += 1
            self.assertEqual((got_old, got_new), (exp_old, exp_new), f"Hunk {hunks} line count mismatch")
        self.assertGreaterEqual(hunks, 10)

    def test_anon_and_path_filter_c_logic(self) -> None:
        text = PATCH_PATH.read_text(encoding="utf-8")
        # Extract the two helper functions from the patch's new header and compile-test them in WSL GCC.
        hdr_lines = []
        in_hdr = False
        for line in text.splitlines():
            if line.startswith("diff --git a/include/linux/maord_ns_view.h "):
                in_hdr = True
                continue
            if in_hdr and line.startswith("diff --git "):
                break
            if in_hdr and line.startswith("+") and not line.startswith("+++"):
                hdr_lines.append(line[1:])
        hdr_src = "\n".join(hdr_lines)
        m_path = re.search(r"static inline bool maord_is_hidden_path\(.*?\n\}", hdr_src, flags=re.S)
        m_anon = re.search(r"static inline bool maord_is_hidden_anon_name\(.*?\n\}", hdr_src, flags=re.S)
        m_skip_mnt = re.search(r"static inline bool maord_should_skip_mount_root\(.*?\n\}", hdr_src, flags=re.S)
        m_san_mnt = re.search(r"static inline const char \*maord_sanitize_mount_root\(.*?\n\}", hdr_src, flags=re.S)
        m_tcp = re.search(r"static inline bool maord_is_hidden_tcp_port\(.*?\n\}", hdr_src, flags=re.S)
        self.assertIsNotNone(m_path, "missing maord_is_hidden_path in header")
        self.assertIsNotNone(m_anon, "missing maord_is_hidden_anon_name in header")
        self.assertIsNotNone(m_skip_mnt, "missing maord_should_skip_mount_root in header")
        self.assertIsNotNone(m_san_mnt, "missing maord_sanitize_mount_root in header")
        self.assertIsNotNone(m_tcp, "missing maord_is_hidden_tcp_port in header")

        c_prog = (
            "#include <assert.h>\n#include <stdbool.h>\n#include <stdint.h>\n#include <string.h>\n"
            "typedef uint16_t u16;\n"
            + m_path.group(0) + "\n"
            + m_anon.group(0) + "\n"
            + m_skip_mnt.group(0) + "\n"
            + m_san_mnt.group(0) + "\n"
            + m_tcp.group(0) + "\n"
            + "int main(void) {\n"
            + '  assert(!maord_is_hidden_path(NULL));\n'
            + '  assert(maord_is_hidden_path("/system/lib64/libberberis_exec_region.so"));\n'
            + '  assert(maord_is_hidden_path("/var/lib/docker/overlay2/x"));\n'
            + '  assert(maord_is_hidden_path("/vendor/lib64/hw/vulkan.pastel.so"));\n'
            + '  assert(!maord_is_hidden_path("/system/lib64/libc.so"));\n'
            + '  assert(!maord_is_hidden_anon_name(NULL));\n'
            + '  assert(maord_is_hidden_anon_name("swiftshader_jit"));\n'
            + '  assert(maord_is_hidden_anon_name("llvmpipe_jit"));\n'
            + '  assert(maord_is_hidden_anon_name("berberis_code"));\n'
            + '  assert(!maord_is_hidden_anon_name("dalvik-main space"));\n'
            + '  assert(!maord_is_hidden_anon_name("scudo:primary"));\n'
            + '  assert(!maord_is_hidden_anon_name("libc_malloc"));\n'
            + '  assert(maord_should_skip_mount_root("/var/lib/docker/containers/abc/hosts"));\n'
            + '  assert(maord_should_skip_mount_root("/opt/a/b/.empty"));\n'
            + '  assert(!maord_should_skip_mount_root("/opt/a/b/data"));\n'
            + '  assert(!maord_should_skip_mount_root("/"));\n'
            + '  assert(strcmp(maord_sanitize_mount_root("/opt/a/b"), "/") == 0);\n'
            + '  assert(strcmp(maord_sanitize_mount_root("/opt/a/b/data"), "/data") == 0);\n'
            + '  assert(strcmp(maord_sanitize_mount_root("/opt/a/b/media/0/Android/data"), "/media/0/Android/data") == 0);\n'
            + '  assert(strcmp(maord_sanitize_mount_root("/system.slice/docker-abc123.scope"), "/") == 0);\n'
            + '  assert(strcmp(maord_sanitize_mount_root("/system/etc"), "/system/etc") == 0);\n'
            + '  assert(maord_is_hidden_tcp_port(5555, 0));\n'
            + '  assert(maord_is_hidden_tcp_port(44321, 5555));\n'
            + '  assert(!maord_is_hidden_tcp_port(44321, 443));\n'
            + "  return 0;\n}\n"
        )
        # Pass c_prog via stdin so GCC compiles and runs the extracted helper functions directly.
        if os.name == "nt":
            full = ["wsl.exe", "-d", "Ubuntu", "-u", "root", "--", "bash", "-c",
                    "gcc -x c -Wall -Werror - -o /tmp/test_maord_filter && /tmp/test_maord_filter; rc=$?; rm -f /tmp/test_maord_filter; exit $rc"]
        else:
            full = ["bash", "-c", "gcc -x c -Wall -Werror - -o /tmp/test_maord_filter && /tmp/test_maord_filter; rc=$?; rm -f /tmp/test_maord_filter; exit $rc"]
        res = subprocess.run(full, input=c_prog, capture_output=True, text=True, timeout=30)
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(res.returncode, 0, f"C filter test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")

    def test_build_script_syntax_and_readonly_apply_check(self) -> None:
        wsl_sh = to_wsl_path(BUILD_SH)
        res = run_wsl(["bash", "-n", wsl_sh])
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(res.returncode, 0, f"bash -n failed: {res.stderr}")

        ksrc = os.getenv("NMD_KERNEL_SRC", "/opt/nmdphone-kernel/kernel-wifi")
        chk = run_wsl(["test", "-d", f"{ksrc}/.git"])
        if chk.returncode != 0:
            self.skipTest(f"{ksrc} not present")

        res2 = run_wsl(["bash", wsl_sh, "--check-only", "--kernel-src", ksrc])
        self.assertEqual(
            res2.returncode,
            0,
            f"build-kernel.sh --check-only failed:\nSTDOUT:\n{res2.stdout}\nSTDERR:\n{res2.stderr}",
        )
        self.assertIn("OK: patch applies cleanly.", res2.stdout)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(KernelPatchTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
