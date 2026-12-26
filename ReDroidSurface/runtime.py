"""Read-only live comparison, offline verification and staging. Run as WSL root."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

base = Path(__file__).resolve().parent
archive = base / "maody-runtime.tar.xz"
lock = base / "maody-runtime.json"
link = "system/etc/berberis/cpuinfo.arm64.txt"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def live():
    info = json.loads(subprocess.check_output(["docker", "inspect", os.getenv("NMD_CONTAINER","nmdphone")]))[0]
    if not info["State"]["Running"]:
        raise SystemExit("container offline")
    return Path(f'/proc/{info["State"]["Pid"]}/root'), {
        k: info[k] for k in ("Image", "Path", "Args")}


def entry(path):
    s = path.lstat()
    if stat.S_ISREG(s.st_mode):
        value = digest(path.read_bytes())
    elif stat.S_ISLNK(s.st_mode):
        value = os.readlink(path)
    elif stat.S_ISDIR(s.st_mode):
        value = "dir"
    else:
        raise ValueError(path)
    return [oct(stat.S_IMODE(s.st_mode)), s.st_uid, s.st_gid, value]


def check(root, files):
    for name, expected in files.items():
        if entry(root / name) != expected:
            raise ValueError(name)
    if not (root / link).samefile(root / "system/etc/cpuinfo.arm64.txt"):
        raise ValueError(link)


def originals(root, output):
    seen = set()
    for row in (base / "r14.sha").read_text().splitlines():
        expected, name = row.split("  ", 1)
        if not name.startswith(("./bin/", "./lib64/", "./etc/")) or ".." in Path(name).parts:
            raise ValueError(name)
        deployed = name.replace("/arm64", "/xhs64").replace(
            "ld.config.arm64", "ld.config.xhs64").replace("libndk_translation", "libmao_translation")
        source = root / "system" / deployed
        data = source.read_bytes().replace(b"/xhs64", b"/arm64").replace(
            b"ld.config.xhs64", b"ld.config.arm64").replace(b"libmao_translation", b"libndk_translation")
        if digest(data) != expected:
            raise ValueError(name)
        seen.add(name)
        if output:
            dest = output / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as f:
                f.write(data)
            dest.chmod(stat.S_IMODE(source.stat().st_mode))
    if len(seen) != 83:
        raise ValueError("r14.sha")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--stage", type=Path, help="new WSL directory for system/ and r14/")
    args = parser.parse_args()
    spec = json.loads(lock.read_text())
    files = spec["files"]
    if digest(archive.read_bytes()) != spec["sha256"]:
        raise ValueError("archive SHA-256 mismatch")
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        root = Path(tmp)
        if args.stage:
            root = args.stage
            if root.parent != Path("/dev/shm"):
                parser.error("use a new directory directly under /dev/shm")
            root.mkdir(mode=0o700)
        subprocess.run(["tar", "--numeric-owner", "-xJpf", archive, "-C", root], check=True)
        check(root, files)
        originals(root, root / "r14" if args.stage else None)
        print(f"archive OK, {len(files)} entries, r14 83/83")
        if args.live:
            deployed, config = live()
            spec["config"]["Args"] = [("androidboot.maord="+os.getenv("NMD_CONTAINER","nmdphone")) if a.startswith("androidboot.maord=") else a for a in spec["config"]["Args"]]
            if config != spec["config"]:
                raise ValueError("base image or Android arguments changed")
            check(deployed, files)
            print("container OK")


if __name__ == "__main__":
    main()
