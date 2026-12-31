#!/usr/bin/env python3
"""Offline verification for ReDroidSurface/input uinput virtual touchscreen."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INPUT_DIR = ROOT / "ReDroidSurface" / "input"
TOUCH_C = INPUT_DIR / "touch_uinput.c"
LIFECYCLE_SH = INPUT_DIR / "touch_lifecycle.sh"


def to_wsl_path(p: Path) -> str:
    s = str(p.resolve())
    if os.name == "nt":
        return f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"
    return s


def run_linux(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        full = ["wsl.exe", "-d", "Ubuntu", "-u", "root", "--"] + cmd
    else:
        full = cmd
    return subprocess.run(full, capture_output=True, text=True, timeout=60)


class VirtualTouchTests(unittest.TestCase):
    def test_files_and_atomic_link_guard(self) -> None:
        self.assertTrue(TOUCH_C.is_file(), f"missing {TOUCH_C}")
        self.assertTrue(LIFECYCLE_SH.is_file(), f"missing {LIFECYCLE_SH}")
        c_src = TOUCH_C.read_text(encoding="utf-8")
        sh_src = LIFECYCLE_SH.read_text(encoding="utf-8")
        self.assertIn("INPUT_PROP_DIRECT", c_src)
        self.assertIn("ABS_MT_SLOT", c_src)
        self.assertIn("ABS_MT_TRACKING_ID", c_src)
        self.assertIn("ABS_MT_POSITION_X", c_src)
        self.assertIn("ABS_MT_POSITION_Y", c_src)
        self.assertIn("BTN_TOUCH", c_src)
        self.assertIn("chmod(sock_path, 0600)", c_src)
        # Ensure atomic chown-before-link pattern (no world-writable /dev/input node)
        self.assertIn("mknod -m 660 /dev/.nmd_ts_tmp", sh_src)
        self.assertIn("chown 0:1004 /dev/.nmd_ts_tmp", sh_src)
        self.assertIn("ln /dev/.nmd_ts_tmp", sh_src)
        self.assertNotIn("chmod 666", sh_src)
        self.assertNotIn("mknod -m 666", sh_src)

    def test_lifecycle_shell_syntax(self) -> None:
        res = run_linux(["bash", "-n", to_wsl_path(LIFECYCLE_SH)])
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(res.returncode, 0, f"bash -n failed: {res.stderr}")

    def test_c_core_unit_suite(self) -> None:
        wsl_c = to_wsl_path(TOUCH_C)
        cmd = (
            f"gcc -O2 -Wall -Wextra -Werror -std=c11 -DTOUCH_UINPUT_TEST '{wsl_c}' "
            "-o /tmp/test_touch_uinput && /tmp/test_touch_uinput; rc=$?; "
            "rm -f /tmp/test_touch_uinput; exit $rc"
        )
        res = run_linux(["bash", "-c", cmd])
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(
            res.returncode,
            0,
            f"C unit test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
        )
        self.assertIn("all assertions passed", res.stdout)

    def test_c_daemon_compiles_cleanly(self) -> None:
        wsl_c = to_wsl_path(TOUCH_C)
        cmd = (
            f"gcc -O2 -Wall -Wextra -Werror -std=c11 '{wsl_c}' "
            "-o /tmp/test_touch_daemon; rc=$?; rm -f /tmp/test_touch_daemon; exit $rc"
        )
        res = run_linux(["bash", "-c", cmd])
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(
            res.returncode,
            0,
            f"Daemon build failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
        )


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(VirtualTouchTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
