"""Private G2 image overlay transaction. No access to a running container."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import verify_supplicant_bundle as verifier
else:
    import verify_supplicant_bundle as verifier


VENDOR = "vendor/bin/hw/wpa_supplicant"
APEX = "apex/com.google.cf.wifi/bin/hw/wpa_supplicant"
MANIFEST = "vendor/etc/vintf/manifest/android.hardware.wifi.supplicant.xml"
INIT = "vendor/etc/init/wpa_supplicant.rc"
FILES = {VENDOR, APEX, MANIFEST, INIT}
DIRS = {p.as_posix() for f in FILES for p in Path(f).parents}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def local(raw):
    path = Path(raw)
    require(raw and not raw.startswith(("//", "\\\\")) and ".." not in path.parts
            and all(c.isprintable() for c in raw), "unsafe path")
    path = path.absolute()
    require(path != path.parent and not (path.anchor == "/" and path.parts[1] in
            {"dev", "proc", "sys"}), "unsafe path")
    for part in (*reversed(path.parents), path):
        require(not part.is_symlink() and not getattr(part, "is_junction", lambda: False)(),
                f"link in path: {part}")
    return path


def private(path):
    local(str(path))
    info = path.stat()
    require(stat.S_ISDIR(info.st_mode), "expected a directory")
    if os.name == "posix":
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700,
                f"expected private staging directory (0700): {path}")


@contextmanager
def locked(parent):
    # Lock an existing inode, including while creating/removing the staging root.
    import fcntl
    info = parent.stat()
    require(info.st_uid in (0, os.geteuid()) and
            (not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX), "unsafe staging parent")
    fd = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def fingerprint(root):
    """Only a dedicated overlay (possibly empty) may ever be renamed."""
    require(not root.is_symlink(), "overlay symlink")
    if not root.exists():
        return None
    entries = {}

    def visit(path):
        key = path.relative_to(root).as_posix()
        info = path.lstat()
        if key in DIRS and stat.S_ISDIR(info.st_mode):
            require(not path.is_mount(), "mounted overlay")
            for child in path.iterdir():
                visit(child)
            digest = None
        else:
            require(key in FILES and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and info.st_size <= 64 << 20, f"unexpected overlay entry: {key}")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries[key] = (digest, info.st_mode, info.st_uid, info.st_gid)

    visit(root)
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def prepare(candidate, files):
    candidate.mkdir()
    for name, data in files.items():
        dest = candidate / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o755 if name in (VENDOR, APEX) else 0o644)
    candidate.chmod(0o755)
    for directory in candidate.rglob("*"):
        if directory.is_dir():
            directory.chmod(0o755)


def inspect_session(state, target):
    private(state)
    record = state / "session.json"
    require({p.name for p in state.iterdir()} <= {"session.json", "original", "next"}
            and not record.is_symlink() and record.is_file() and record.stat().st_nlink == 1
            and record.stat().st_size < 8192, "unsafe G2 journal")
    data = json.loads(record.read_text(encoding="utf-8"))
    require(isinstance(data, dict) and data.get("G2") == str(target)
            and type(data.get("created")) is bool and "old" in data
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                    for v in [data.get("new")] + ([] if data["old"] is None else [data["old"]])),
            "G2 journal identity mismatch")
    current, backup, pending = map(fingerprint, (target, state / "original", state / "next"))
    old, new = data["old"], data["new"]
    require((current, backup, pending) in ((new, old, None), (None, old, new), (old, None, new)),
            "overlay or backup changed, retaining session")
    return data, pending is None


def rollback(state, target):
    data, published = inspect_session(state, target)
    candidate = state / "next"
    if published:
        target.rename(candidate)
    if (state / "original").exists():
        (state / "original").rename(target)
    require(fingerprint(target) == data["old"], "restore failed")
    # Only remove the verified candidate, never the original or arbitrary paths.
    for child in sorted(candidate.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        child.rmdir() if child.is_dir() else child.unlink()
    candidate.rmdir()
    (state / "session.json").unlink()
    state.rmdir()
    if data["created"] and not any(target.parent.iterdir()):
        target.parent.rmdir()


def transact(mode, root, name, files):
    target, state = root / name, root / ("." + name + ".g2")
    created = not root.exists()
    if not created:
        private(root)
    require(not state.is_symlink(), "unsafe session path")
    if mode == "--rollback":
        if state.exists():
            rollback(state, target)
        else:
            print("G2: no owned session", file=sys.stderr)
        return
    if state.exists():
        data, published = inspect_session(state, target)
        require(published and all((target / f).is_file() and (target / f).read_bytes() == b
                                  for f, b in files.items()), "different or incomplete session; rollback first")
        print("G2: already staged", file=sys.stderr)
        return
    old = fingerprint(target)
    if mode == "--dry-run":
        print("G2: plan only", *files, file=sys.stderr)
        return
    if created:
        root.mkdir(mode=0o700)
    try:
        with TemporaryDirectory(dir=root, prefix=".prepare-") as temp:
            work = Path(temp)
            prepare(work / "next", files)
            data = {"G2": str(target), "old": old, "new": fingerprint(work / "next"), "created": created}
            (work / "session.json").write_text(json.dumps(data), encoding="utf-8")
            work.rename(state)
        try:
            if old is not None:
                target.rename(state / "original")
            (state / "next").rename(target)
            inspect_session(state, target)
        except BaseException:
            rollback(state, target)
            raise
    except BaseException:
        if created and root.exists() and not any(root.iterdir()):
            root.rmdir()
        raise
    print("G2: staged", target, file=sys.stderr)


def main(mode, name, stage, bundle, inventory):
    require(mode in ("--dry-run", "--apply", "--rollback") and
            re.fullmatch(r"[a-z][a-z0-9]{0,31}", name), "invalid arguments")
    root = local(stage)
    require(Path(stage).is_absolute() and len(root.parts) >= 3, "use a dedicated absolute staging path")
    print(f"G2 {mode} container={name} offline only", file=sys.stderr)
    files = {}
    if mode != "--rollback":
        source, libs = local(bundle), local(inventory)
        require(root != source and root not in source.parents and source not in root.parents
                and root not in libs.parents and root != libs, "overlapping input and output")
        for f in ("wpa_supplicant", "init.rc", "manifest.xml"):
            local(str(source / f))
        captured = {}
        rows, code = verifier.verify(source, libs, captured=captured)
        verifier.schema.write_jsonl(None, rows)
        if code:
            return code
        rc = next(row["value"] for row in rows if row["key"] == "supplicant.init_rc")
        binary = rc["executable"].lstrip("/")
        require(binary in (VENDOR, APEX), "unsupported executable")
        files = {binary: captured["wpa_supplicant"], MANIFEST: captured["manifest.xml"],
                 INIT: captured["init.rc"]}
    if mode == "--dry-run" or (mode == "--rollback" and not root.exists()):
        transact(mode, root, name, files)
    else:
        with locked(root.parent):
            transact(mode, root, name, files)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except (OSError, ValueError, verifier.schema.PrerequisiteError) as exc:
        print("G2:", exc, file=sys.stderr)
        sys.exit(4)
