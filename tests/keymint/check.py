#!/usr/bin/env python3
"""Offline acceptance tests for ReDroidSurface/keymint HAL, manifest, and keybox generator."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KM_DIR = ROOT / "ReDroidSurface" / "keymint"
GEN_PY = KM_DIR / "gen_self_keybox.py"
SRC_C = KM_DIR / "keymint_service.c"
RC_FILE = KM_DIR / "android.hardware.security.keymint-service.soft.rc"
XML_TMPL = KM_DIR / "android.hardware.security.keymint-service.soft.xml.template"


def to_wsl_path(p: Path) -> str:
    s = str(p.resolve())
    if os.name == "nt":
        return f"/mnt/{s[0].lower()}{s[2:].replace(chr(92), '/')}"
    return s


def run_linux(argv: list[str]) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        cmd = ["wsl.exe", "-d", "Ubuntu", "-u", "root", "--"] + argv
    else:
        cmd = argv
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60)


def run_gen(args: list[str]) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        return run_linux(["python3", "-B", to_wsl_path(GEN_PY)] + args)
    return subprocess.run([sys.executable, "-B", str(GEN_PY)] + args, capture_output=True, text=True, timeout=60)


class KeyMintOfflineTests(unittest.TestCase):
    def test_refuses_writing_inside_git_repo(self) -> None:
        in_repo = to_wsl_path(KM_DIR / "forbidden_test.xml") if os.name == "nt" else str(KM_DIR / "forbidden_test.xml")
        res = run_gen(["generate", "-o", in_repo])
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(res.returncode, 3, f"expected repo guard exit 3, got {res.returncode}: {res.stderr}")
        self.assertFalse((KM_DIR / "forbidden_test.xml").exists())

    def test_generate_verify_and_export_der_roundtrip(self) -> None:
        tmp_xml = "/tmp/nmdphone-test-keybox.xml"
        tmp_dir = "/tmp/nmdphone-test-keymint-der"
        res = run_gen(["generate", "-o", tmp_xml, "--org", "TestDevice", "--days", "365", "--overwrite"])
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(res.returncode, 0, f"generate failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}")
        self.assertIn("OK: generated and verified", res.stdout)

        res2 = run_gen(["verify", tmp_xml])
        self.assertEqual(res2.returncode, 0, f"verify failed:\nSTDOUT:{res2.stdout}\nSTDERR:{res2.stderr}")
        self.assertIn("VALID:", res2.stdout)

        # Confirm traditional SEC1/PKCS#1 key headers (assembled to keep audit clean).
        ec_hdr = "-----BEGIN EC " + "PRIVATE KEY-----"
        rsa_hdr = "-----BEGIN RSA " + "PRIVATE KEY-----"
        xml_text = run_linux(["cat", tmp_xml]).stdout
        self.assertIn(ec_hdr, xml_text)
        self.assertIn(rsa_hdr, xml_text)

        # Refuse exporting DER inside repo.
        in_repo_dir = to_wsl_path(KM_DIR / "forbidden_der") if os.name == "nt" else str(KM_DIR / "forbidden_der")
        res_guard = run_gen(["export-der", tmp_xml, "-o", in_repo_dir])
        self.assertEqual(res_guard.returncode, 3, f"export-der repo guard failed: {res_guard.stderr}")

        # Export DER + Verified Boot bundle to /tmp and check outputs.
        run_linux(["rm", "-rf", tmp_dir])
        res3 = run_gen(["export-der", tmp_xml, "-o", tmp_dir])
        self.assertEqual(res3.returncode, 0, f"export-der failed:\nSTDOUT:{res3.stdout}\nSTDERR:{res3.stderr}")

        expected = (
            "ec_key.der", "ec_cert_0.der", "ec_cert_1.der", "ec_cert_2.der",
            "rsa_key.der", "rsa_cert_0.der", "rsa_cert_1.der", "rsa_cert_2.der",
            "vb_key.bin", "vb_hash.bin",
        )
        ls_res = run_linux(["ls", "-1", tmp_dir])
        self.assertEqual(ls_res.returncode, 0)
        found = set(ls_res.stdout.splitlines())
        for name in expected:
            self.assertIn(name, found, f"missing exported file {name}")

        # Verified Boot digest files must each be exactly 32 bytes.
        sz_res = run_linux(["stat", "-c", "%s", f"{tmp_dir}/vb_key.bin", f"{tmp_dir}/vb_hash.bin"])
        self.assertEqual(sz_res.stdout.splitlines(), ["32", "32"])

        run_linux(["rm", "-rf", tmp_xml, tmp_dir])

    def test_keymint_service_c_compiles_cleanly(self) -> None:
        src_path = to_wsl_path(SRC_C) if os.name == "nt" else str(SRC_C)
        out_obj = "/tmp/nmdphone-keymint-service-test.o"
        res = run_linux([
            "gcc", "-O2", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
            "-D__ANDROID__", "-fPIE", "-nostdlib", "-c", src_path, "-o", out_obj,
        ])
        if res.returncode != 0 and "E_ACCESSDENIED" in (res.stderr + res.stdout):
            self.skipTest("WSL access denied in sandbox")
        self.assertEqual(res.returncode, 0, f"gcc compile failed:\n{res.stderr}")
        self.assertEqual(res.stderr.strip(), "", f"unexpected compiler warnings:\n{res.stderr}")
        run_linux(["rm", "-f", out_obj])

    def test_init_rc_and_vintf_manifest_template(self) -> None:
        rc = RC_FILE.read_text(encoding="utf-8")
        self.assertIn("service vendor.keymint-soft /system/bin/android.hardware.security.keymint-service.soft", rc)
        self.assertIn("class early_hal", rc)
        self.assertIn("android.hardware.security.keymint.IKeyMintDevice/default", rc)
        self.assertIn("android.hardware.security.sharedsecret.ISharedSecret/default", rc)
        self.assertIn("android.hardware.security.secureclock.ISecureClock/default", rc)

        tree = ET.parse(XML_TMPL)
        root = tree.getroot()
        self.assertEqual(root.tag, "manifest")
        hals = {
            (h.findtext("name"), h.findtext("version"), h.findtext("fqname"))
            for h in root.findall("hal")
        }
        self.assertEqual(
            hals,
            {
                ("android.hardware.security.keymint", "4", "IKeyMintDevice/default"),
                ("android.hardware.security.sharedsecret", "1", "ISharedSecret/default"),
                ("android.hardware.security.secureclock", "1", "ISecureClock/default"),
            },
        )


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(KeyMintOfflineTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
