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
