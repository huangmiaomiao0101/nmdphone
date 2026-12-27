import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_state import FIXTURES
import check

CLI = Path(__file__).resolve().parents[2] / "ReDroid-Wifi.py"


def run(*args):
    return subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)],
                          capture_output=True, encoding="utf-8", timeout=10, check=False)


class CliTests(unittest.TestCase):
    def test_no_empty_success(self):
        with patch.object(unittest.defaultTestLoader, "discover", return_value=unittest.TestSuite()):
            with patch("sys.stderr"):
                self.assertNotEqual(check.main(), 0)

    def test_jsonl_and_diagnostics_separate(self):
        for name, code in (("sequence", 0), ("vpn", 0), ("split", 1),
                           ("adb", 1), ("route", 1), ("dns", 1), ("dhcp", 1)):
            with self.subTest(name=name):
                p = run("check-state", "--fixture", FIXTURES / (name + ".json"))
                self.assertEqual(p.returncode, code, p.stderr)
                rows = [json.loads(line) for line in p.stdout.splitlines()]
                report = json.loads(p.stderr)
                self.assertEqual(len(rows), len(report["samples"]) * 7)
                self.assertEqual(report["exit_code"], code)

    def test_offline_default_and_gates(self):
        p = run("inventory")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)["source"], "offline-example")
        p = run("gate-report", "--fixture", FIXTURES / "gate-g2.json", "--through", "G2")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["advance"])

    def test_bad_inputs_do_not_fall_back(self):
        for args, rc in ((["inventory", "--live"], 4),
                         (["inventory", "--container", "lab"], 4),
                         (["inventory", "--live-readonly", "--container", "../lab"], 4),
                         (["check-state", "--wifi", CLI], 4),
                         (["inventory", "--fixture", FIXTURES / "absent.json"], 4),
                         (["inventory", "--fixture", CLI], 3),
                         (["gate-report", "--fixture", FIXTURES / "vpn.json"], 3)):
            p = run(*args)
            self.assertEqual(p.returncode, rc, p.stderr)
            self.assertFalse(p.stdout)
            self.assertNotIn("Traceback", p.stderr)
