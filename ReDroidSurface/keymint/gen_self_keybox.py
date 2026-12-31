#!/usr/bin/env python3
"""Generate and offline-verify a local self-signed non-expired Keybox XML for KeyMint TA.

This tool creates a fresh, valid 3-level X.509 v3 certificate chain (Root CA ->
Intermediate CA -> Attestation Batch CA) for both ECDSA (P-256) and RSA (2048)
using the system `openssl` binary. Generated files are strictly intended for
out-of-repo private paths (e.g. %LOCALAPPDATA%/nmdphone or /data/adb/teesim).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def run_openssl(args: list[str], cwd: Path) -> str:
    res = subprocess.run(
        ["openssl"] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed ({res.returncode}): {res.stderr.strip()}")
    return res.stdout


def write_ca_ext(path: Path, pathlen: int | None) -> None:
    bc = "CA:TRUE" if pathlen is None else f"CA:TRUE,pathlen:{pathlen}"
    path.write_text(
        "[req]\n"
        "distinguished_name = dn\n"
        "[dn]\n"
        "[v3_ca]\n"
        f"basicConstraints = critical,{bc}\n"
        "keyUsage = critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier = hash\n"
        "authorityKeyIdentifier = keyid:always,issuer\n",
        encoding="utf-8",
    )


def gen_key(alg: str, out_key: Path, cwd: Path) -> None:
    if alg == "ecdsa":
        # AOSP kmr-ta BoringSSL expects SEC1 ECPrivateKey (BEGIN EC PRIVATE KEY), not PKCS#8.
        run_openssl(["ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(out_key)], cwd)
    elif alg == "rsa":
        # AOSP kmr-ta BoringSSL expects PKCS#1 RSAPrivateKey (BEGIN RSA PRIVATE KEY), not PKCS#8.
        tmp_key = cwd / "tmp_rsa_pkcs8.pem"
        run_openssl(["genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(tmp_key)], cwd)
        run_openssl(["rsa", "-traditional", "-in", str(tmp_key), "-out", str(out_key)], cwd)
        tmp_key.unlink(missing_ok=True)
    else:
        raise ValueError(f"unsupported algorithm: {alg}")


def build_chain(alg: str, org: str, days: int, workdir: Path) -> tuple[str, list[str]]:
    tag = alg.upper()
    serial_hex = secrets.token_hex(8)
    root_key = workdir / f"{alg}_root.key"
    inter_key = workdir / f"{alg}_inter.key"
    batch_key = workdir / f"{alg}_batch.key"

    root_crt = workdir / f"{alg}_root.crt"
    inter_csr = workdir / f"{alg}_inter.csr"
    inter_crt = workdir / f"{alg}_inter.crt"
    batch_csr = workdir / f"{alg}_batch.csr"
    batch_crt = workdir / f"{alg}_batch.crt"

    ext_root = workdir / f"{alg}_ext_root.cnf"
    ext_inter = workdir / f"{alg}_ext_inter.cnf"
    ext_batch = workdir / f"{alg}_ext_batch.cnf"
    write_ca_ext(ext_root, 2)
    write_ca_ext(ext_inter, 1)
    write_ca_ext(ext_batch, 0)

    gen_key(alg, root_key, workdir)
    gen_key(alg, inter_key, workdir)
    gen_key(alg, batch_key, workdir)

    run_openssl(
        [
            "req", "-new", "-x509", "-sha256",
            "-key", str(root_key),
            "-out", str(root_crt),
            "-days", str(days),
            "-set_serial", f"0x{secrets.token_hex(8)}",
            "-subj", f"/O={org}/OU=Hardware Security/CN={org} {tag} Attestation Root CA",
            "-config", str(ext_root), "-extensions", "v3_ca",
        ],
        workdir,
    )

    run_openssl(
        [
            "req", "-new", "-sha256",
            "-key", str(inter_key),
            "-out", str(inter_csr),
            "-subj", f"/O={org}/OU=TEE/CN={org} {tag} Attestation Intermediate CA",
        ],
        workdir,
    )
    run_openssl(
        [
            "x509", "-req", "-sha256",
            "-in", str(inter_csr),
            "-CA", str(root_crt), "-CAkey", str(root_key),
            "-set_serial", f"0x{secrets.token_hex(8)}",
            "-out", str(inter_crt),
            "-days", str(days),
            "-extfile", str(ext_inter), "-extensions", "v3_ca",
        ],
        workdir,
    )

    run_openssl(
        [
            "req", "-new", "-sha256",
            "-key", str(batch_key),
            "-out", str(batch_csr),
            "-subj", f"/serialNumber={serial_hex}/title=TEE",
        ],
        workdir,
    )
    run_openssl(
        [
            "x509", "-req", "-sha256",
            "-in", str(batch_csr),
            "-CA", str(inter_crt), "-CAkey", str(inter_key),
            "-set_serial", f"0x{secrets.token_hex(8)}",
            "-out", str(batch_crt),
            "-days", str(days),
            "-extfile", str(ext_batch), "-extensions", "v3_ca",
        ],
        workdir,
    )

    # Keybox order: leaf/batch signing cert first, then intermediate, then root.
    return (
        batch_key.read_text(encoding="utf-8").strip(),
        [
            batch_crt.read_text(encoding="utf-8").strip(),
            inter_crt.read_text(encoding="utf-8").strip(),
            root_crt.read_text(encoding="utf-8").strip(),
        ],
    )


def format_keybox_xml(device_id: str, ec_pair: tuple[str, list[str]], rsa_pair: tuple[str, list[str]]) -> str:
    def render_key(alg: str, key_pem: str, certs: list[str]) -> str:
        cert_blocks = "\n".join(
            f'        <Certificate format="pem">\n{c}\n        </Certificate>'
            for c in certs
        )
        return (
            f'    <Key algorithm="{alg}">\n'
            f'      <PrivateKey format="pem">\n{key_pem}\n      </PrivateKey>\n'
            f'      <CertificateChain>\n'
            f'        <NumberOfCertificates>{len(certs)}</NumberOfCertificates>\n'
            f'{cert_blocks}\n'
            f'      </CertificateChain>\n'
            f'    </Key>'
        )

    return (
        '<?xml version="1.0"?>\n'
        '<AndroidAttestation>\n'
        '  <NumberOfKeyboxes>1</NumberOfKeyboxes>\n'
        f'  <Keybox DeviceID="{device_id}">\n'
        f'{render_key("ecdsa", ec_pair[0], ec_pair[1])}\n'
        f'{render_key("rsa", rsa_pair[0], rsa_pair[1])}\n'
        '  </Keybox>\n'
        '</AndroidAttestation>\n'
    )


def inside_git_worktree(target: Path) -> bool:
    cur = target.resolve().parent
    for p in (cur, *cur.parents):
        if (p / ".git").exists():
            return True
    return False


def verify_keybox(path: Path) -> None:
    if not path.is_file():
        raise RuntimeError(f"missing keybox file: {path}")
    tree = ET.parse(path)
    root = tree.getroot()
    if root.tag != "AndroidAttestation":
        raise RuntimeError(f"unexpected root tag: {root.tag}")
    keybox = root.find("Keybox")
    if keybox is None:
        raise RuntimeError("missing <Keybox> element")

    found_algs: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="kbverify-") as td:
        wd = Path(td)
        for key_el in keybox.findall("Key"):
            alg = (key_el.attrib.get("algorithm") or "").strip().lower()
            if alg not in ("ecdsa", "rsa"):
                raise RuntimeError(f"unsupported key algorithm: {alg!r}")
            found_algs.add(alg)
            priv_el = key_el.find("PrivateKey")
            chain_el = key_el.find("CertificateChain")
            if priv_el is None or chain_el is None or not (priv_el.text or "").strip():
                raise RuntimeError(f"incomplete <Key algorithm={alg!r}>")
            certs = [(c.text or "").strip() for c in chain_el.findall("Certificate")]
            if len(certs) < 2 or any(not c for c in certs):
                raise RuntimeError(f"certificate chain too short for {alg}")

            key_text = priv_el.text.strip()
            key_kind = "EC" if alg == "ecdsa" else "RSA"
            expected_hdr = f"-----BEGIN {key_kind} " + "PRIVATE KEY-----"
            if expected_hdr not in key_text:
                raise RuntimeError(f"{alg}: expected traditional key header {expected_hdr}")

            key_file = wd / f"{alg}.key"
            key_file.write_text(key_text + "\n", encoding="utf-8")
            cert_files = []
            for idx, pem in enumerate(certs):
                cf = wd / f"{alg}_{idx}.crt"
                cf.write_text(pem + "\n", encoding="utf-8")
                cert_files.append(cf)
                # Ensure certificate is currently valid (not expired, not future-dated).
                run_openssl(["x509", "-in", str(cf), "-noout", "-checkend", "0"], wd)

            # Verify private key matches the leaf signing certificate public key.
            key_pub = run_openssl(["pkey", "-in", str(key_file), "-pubout"], wd).strip()
            cert_pub = run_openssl(["x509", "-in", str(cert_files[0]), "-pubkey", "-noout"], wd).strip()
            if key_pub != cert_pub:
                raise RuntimeError(f"{alg}: private key does not match leaf certificate")

            # Verify certificate chain signatures from root -> intermediates -> leaf.
            verify_args = ["verify", "-CAfile", str(cert_files[-1])]
            if len(cert_files) > 2:
                inter_bundle = wd / f"{alg}_untrusted.pem"
                inter_bundle.write_text(
                    "\n".join(cf.read_text(encoding="utf-8") for cf in cert_files[1:-1]),
                    encoding="utf-8",
                )
                verify_args += ["-untrusted", str(inter_bundle)]
            verify_args.append(str(cert_files[0]))
            out = run_openssl(verify_args, wd)
            if ": OK" not in out:
                raise RuntimeError(f"{alg}: chain verification failed: {out}")

    if found_algs != {"ecdsa", "rsa"}:
        raise RuntimeError(f"keybox must contain both ecdsa and rsa keys, got {sorted(found_algs)}")


def export_der_bundle(
    keybox_path: Path,
    out_dir: Path,
    vb_key_hex: str | None = None,
    vb_hash_hex: str | None = None,
) -> None:
    """Export a verified keybox XML into raw DER keys/certs + 32-byte Verified Boot files."""
    verify_keybox(keybox_path)
    tree = ET.parse(keybox_path)
    keybox = tree.getroot().find("Keybox")
    assert keybox is not None

    out_dir.mkdir(parents=True, exist_ok=True)
    ec_root_der = b""
    with tempfile.TemporaryDirectory(prefix="kbexp-") as td:
        wd = Path(td)
        for key_el in keybox.findall("Key"):
            alg = (key_el.attrib.get("algorithm") or "").strip().lower()
            prefix = "ec" if alg == "ecdsa" else "rsa"
            priv_pem = (key_el.find("PrivateKey").text or "").strip() + "\n"
            certs_pem = [(c.text or "").strip() + "\n" for c in key_el.find("CertificateChain").findall("Certificate")]

            pem_key = wd / f"{prefix}.key.pem"
            der_key = out_dir / f"{prefix}_key.der"
            pem_key.write_text(priv_pem, encoding="utf-8")
            if prefix == "ec":
                run_openssl(["ec", "-inform", "PEM", "-in", str(pem_key), "-outform", "DER", "-out", str(der_key)], wd)
            else:
                run_openssl(["rsa", "-traditional", "-inform", "PEM", "-in", str(pem_key), "-outform", "DER", "-out", str(der_key)], wd)
            try:
                os.chmod(der_key, 0o600)
            except OSError:
                pass

            # Remove stale cert indices before writing fresh chain.
            for old in out_dir.glob(f"{prefix}_cert_*.der"):
                old.unlink(missing_ok=True)
            for idx, cpem in enumerate(certs_pem):
                pem_crt = wd / f"{prefix}_{idx}.crt.pem"
                der_crt = out_dir / f"{prefix}_cert_{idx}.der"
                pem_crt.write_text(cpem, encoding="utf-8")
                run_openssl(["x509", "-inform", "PEM", "-in", str(pem_crt), "-outform", "DER", "-out", str(der_crt)], wd)
                try:
                    os.chmod(der_crt, 0o600)
                except OSError:
                    pass
                if prefix == "ec" and idx == len(certs_pem) - 1:
                    ec_root_der = der_crt.read_bytes()

    if vb_key_hex:
        vb_key = bytes.fromhex(vb_key_hex.strip())
    else:
        vb_key = hashlib.sha256(b"vb-key:" + ec_root_der).digest()
    if vb_hash_hex:
        vb_hash = bytes.fromhex(vb_hash_hex.strip())
    else:
        vb_hash = hashlib.sha256(b"vb-hash:" + ec_root_der).digest()
    if len(vb_key) != 32 or len(vb_hash) != 32:
        raise RuntimeError("Verified Boot key and hash must each be exactly 32 bytes (64 hex chars)")

    for fname, raw in (("vb_key.bin", vb_key), ("vb_hash.bin", vb_hash)):
        p = out_dir / fname
        p.write_bytes(raw)
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="generate a local self-signed ECDSA+RSA keybox XML")
    g.add_argument("-o", "--output", required=True, type=Path, help="output XML path (must be outside git repo)")
    g.add_argument("--org", default="Xiaomi", help="organization name for local CA subject")
    g.add_argument("--days", type=int, default=3650, help="validity in days (default 3650)")
    g.add_argument("--device-id", default=None, help="Keybox DeviceID attribute")
    g.add_argument("--overwrite", action="store_true", help="allow overwriting an existing file")

    v = sub.add_parser("verify", help="offline-verify an existing keybox XML")
    v.add_argument("input", type=Path, help="keybox XML path to verify")

    e = sub.add_parser("export-der", help="export a verified keybox XML into DER + Verified Boot files for keymint_service")
    e.add_argument("input", type=Path, help="verified keybox XML path")
    e.add_argument("-o", "--output-dir", required=True, type=Path, help="output directory (must be outside git repo)")
    e.add_argument("--vb-key-hex", default=None, help="optional 64-hex-char verifiedBootKey")
    e.add_argument("--vb-hash-hex", default=None, help="optional 64-hex-char verifiedBootHash")

    args = parser.parse_args(argv)
    if shutil.which("openssl") is None:
        print("ERROR: openssl binary not found in PATH", file=sys.stderr)
        return 2

    if args.cmd == "verify":
        try:
            verify_keybox(args.input)
        except Exception as exc:
            print(f"INVALID: {exc}", file=sys.stderr)
            return 1
        print(f"VALID: {args.input} (ecdsa + rsa chains verified and active)")
        return 0

    if args.cmd == "export-der":
        out_dir: Path = args.output_dir
        if inside_git_worktree(out_dir / "probe"):
            print("ERROR: refusing to export DER key material inside a Git repository", file=sys.stderr)
            return 3
        try:
            export_der_bundle(args.input, out_dir, args.vb_key_hex, args.vb_hash_hex)
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"OK: exported DER attestation bundle and Verified Boot material to {out_dir}")
        return 0

    out: Path = args.output
    if inside_git_worktree(out):
        print("ERROR: refusing to write keybox XML inside a Git repository", file=sys.stderr)
        return 3
    if out.exists() and not args.overwrite:
        print(f"ERROR: output already exists: {out}", file=sys.stderr)
        return 4
    if args.days < 30 or args.days > 7300:
        print("ERROR: --days must be between 30 and 7300", file=sys.stderr)
        return 2

    device_id = args.device_id or f"local-{secrets.token_hex(6)}"
    with tempfile.TemporaryDirectory(prefix="kbgen-") as td:
        wd = Path(td)
        ec_pair = build_chain("ecdsa", args.org, args.days, wd)
        rsa_pair = build_chain("rsa", args.org, args.days, wd)
        xml_text = format_keybox_xml(device_id, ec_pair, rsa_pair)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml_text, encoding="utf-8")
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass

    verify_keybox(out)
    print(f"OK: generated and verified self-signed keybox at {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
