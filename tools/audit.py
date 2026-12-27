"""Read-only privacy check for the working tree, the index or Git object history."""
from pathlib import Path
import argparse
import ipaddress
import os
import re
import stat
import subprocess
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 1024 * 1024
PUBLIC = "nmdphone <nmdphone@users.noreply.github.com>"
GIT_ENV = dict(os.environ, GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
RX = {
    "phone": r"(?<![a-z0-9])(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}(?![a-z0-9])",
    "home": r"(?:[a-z]:[\\/]+(?:Users|Documents and Settings)[\\/]|/(?:home|Users)/[^/\s]+/|(?:^|\s)/mnt/[a-z]/)",
    "social": r"(?:微信号|小红书号|抖音号|QQ号|昵称|uid|user_id|wxid|serialno|设备序列号)\s*[:=：]\s*[a-z0-9_\u4e00-\u9fff-]{4,}|(?<![\w.])[\w.+-]+@[a-z][\w.-]*\.[a-z]{2,}\b",
    "secrets": r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-[a-z]*-?|xox[baprs]-|AIza|AKIA|ASIA)[a-z0-9_-]{16,}|eyJ[\w-]{10,}\.[\w-]{8,}\.[\w-]+|(?:bearer\s+[a-z0-9_.-]{10,})|(?:password|passwd|passphrase|secret|api[_-]?key|access[_-]?key|authorization|cookie|token|密码|密钥)['\"]?\s*[:=：]\s*['\"]?[^\s'\"$]{4,}|https?://[^/\s]+:[^/\s]+@",
    "business": r"(?:收货地址|订单编号|收货人|配送地址|预订编号|支付账号)\s*[:：=]\s*[^\s]{3,}",
}
PATH_RX = {
    "private": r"(?:^|/)(?:\.codex|\.ssh|\.aws|\.env[^/]*|private-markers\.txt|\.idea|\.vscode|\.DS_Store|Thumbs\.db|AGENTS\.md|\.wslconfig|config\.local\.ps1|evidence|credentials?[^/]*|id_(?:rsa|ed25519)[^/]*|\.npmrc|\.netrc|\.git-credentials|\.gitconfig)(?:/|$)|\.(?:pem|key|kdbx|keystore|jks|p12|pfx|sqlite\d*|db|har|log|xml|pcap\w*|dmp|trace|tmp|bak|orig|swp|dump|tokens|session|credentials)$",
    "local": r"(?:^|/)(?:build|dist|out|__pycache__|data|r14|xhs-side|screenshots|logs|backups)(?:/|$)",
    "media": r"\.(?:png|gif|webp|jpg|jpeg|bmp|tiff?|heic|mp[34]|webm|mkv|mov|class|dex|apk|aab|jar|so(?:\.[^/]+)?|exe|dll|vhd\w*|zip|tar|xz|tgz|gz|7z|zst|o|a|ko|bin|img|iso|py[cod])$|(?:^|/)bzImage",
}
IP = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![\w.])|(?<![\w:])(?:[a-fA-F0-9]{0,4}:){2,7}[a-fA-F0-9]{0,4}(?![\w:])")

OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
IDENT = re.compile(re.escape(PUBLIC.encode()) + rb" [0-9]+ [+-][0-9]{4}")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, env=GIT_ENV,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def read_object(proc, oid):
    if not OID.fullmatch(oid):
        raise ValueError("invalid object id")
    proc.stdin.write(oid + b"\n")
    proc.stdin.flush()
    actual, kind, raw_size = proc.stdout.readline().split()
    size = int(raw_size)
    if actual != oid or size < 0:
        raise ValueError("unexpected Git object")
    if size >= LIMIT:
        print(f"object {oid[:12].decode()}: size limit exceeded")
        raise ValueError("oversized Git object")
    data = proc.stdout.read(size)
    if len(data) != size or proc.stdout.read(1) != b"\n":
        raise ValueError("incomplete Git object")
    return kind, data


def private_markers():
    words = os.getenv("NMD_PRIVATE_MARKERS", "").replace("|", "\n").splitlines()
    if local := os.getenv("LOCALAPPDATA"):
        path = Path(local) / "nmdphone" / "private-markers.txt"
        if path.resolve().is_relative_to(ROOT):
            raise ValueError("marker file inside repository")
        try:
            words.extend(path.read_text(encoding="utf-8-sig").splitlines())
        except FileNotFoundError:
            pass
    if any("\0" in word for word in words):
        raise ValueError("invalid private markers")
    return {normalize(word.strip()) for word in words if word.strip()}


class Audit:
    def __init__(self, markers):
        self.markers = markers
        self.hits = self.files = self.blobs = self.commits = self.trees = self.tags = 0

    def report(self, where, issue, line=0):
        self.hits += 1
        print(f"{where}:{line} {issue}")

    def text(self, where, value):
        for number, line in enumerate(value.splitlines(), 1):
            folded = normalize(line)
            if any(word in folded for word in self.markers):
                self.report(where, "private marker", number)
            for key, pattern in RX.items():
                part = line.replace(PUBLIC, "") if key == "social" else line
                if re.search(pattern, part, re.I):
                    self.report(where, key, number)
            for raw in IP.findall(line):
                try:
                    if ipaddress.ip_address(raw).is_global:
                        self.report(where, "public IP", number)
                except ValueError:
                    pass

    def content(self, where, data):
        if len(data) >= LIMIT or b"\0" in data:
            self.report(where, "binary/size")
            return
        try:
            self.text(where, data.decode("utf-8-sig"))
        except UnicodeDecodeError:
            self.report(where, "binary")

    def path(self, where, name):
        # Never print the offending name itself if the path is sensitive.
        before = self.hits
        self.text(where, name)
        if not name.isprintable() or "\\" in name or ":" in name or any(
                part in ("", ".", "..", ".git") for part in name.lower().split("/")):
            raise ValueError("invalid path")
        for key, pattern in PATH_RX.items():
            if re.search(pattern, name, re.I):
                self.report(where, key)
        return name if before == self.hits else where

    def workspace(self):
        # --exclude-standard applies only to untracked files. An ignored file
        # already in the index is always checked, including forced additions.
        entries = git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
        for number, raw in enumerate(entries.split(b"\0"), 1):
            if not raw:
                continue
            name = raw.decode()
            label = self.path(f"path#{number}", name)
            path = ROOT
            for part in name.split("/"):
                path = path / part
                try:
                    info = path.lstat()
                except FileNotFoundError:  # tracked, deleted locally
                    break
                if stat.S_ISLNK(info.st_mode) or (
                        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    self.report(label, "link")
                    break
            else:
                if not stat.S_ISREG(info.st_mode):
                    self.report(label, "unexpected file type")
                    continue
                with path.open("rb") as file:
                    self.content(label, file.read(LIMIT))
                self.files += 1

    def identity(self, where, value):
        if not IDENT.fullmatch(value):
            self.report(where, "unexpected identity")

    def index(self):
        for role in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            value = git("var", role).rstrip(b"\r\n")
            self.identity(role, value)
            self.content(role, value)
        objects = []
        for number, entry in enumerate(git("ls-files", "--stage", "-z").split(b"\0"), 1):
            if not entry:
                continue
            info, raw = entry.split(b"\t", 1)
            mode, oid, stage = info.split()
            label = self.path(f"index#{number}", raw.decode())
            if mode not in (b"100644", b"100755") or stage != b"0":
                self.report(label, "non-regular or unmerged index entry")
            else:
                objects.append((oid, b"blob", label))
        self.objects(objects)

    def metadata(self, where, kind, data, history, pending):
        self.content(where, data)
        fields = {}
        for line in data.partition(b"\n\n")[0].split(b"\n"):
            key, _, value = line.partition(b" ")
            fields.setdefault(key, []).append(value)
        if kind == b"tag":
            self.tags += 1
            self.identity(where, only(fields[b"tagger"]))
            pending.append((only(fields[b"object"]), b"tip", ""))
        else:
            self.commits += 1
            for key in (b"author", b"committer"):
                self.identity(where, only(fields[key]))
            pending.append((only(fields[b"tree"]), b"tree", ""))
            if history:
                pending.extend((parent, b"commit", "") for parent in fields.get(b"parent", []))

    def tree(self, where, data, oid_bytes, prefix, pending):
        # Each tree entry is <mode> SP <name> NUL <raw object id>. A shared
        # tree can appear at several paths, all of which need checking.
        self.trees += 1
        pos = 0
        while pos < len(data):
            end = data.index(b"\0", pos)
            mode, raw = data[pos:end].split(b" ", 1)
            pos = end + 1 + oid_bytes
            oid = data[end + 1:pos].hex().encode()
            name = prefix + raw.decode()
            label = self.path(f"{where}@{end}", name)
            if mode == b"40000":
                pending.append((oid, b"tree", name + "/"))
            elif mode in (b"100644", b"100755"):
                pending.append((oid, b"blob", label))
            else:
                self.report(label, "unexpected Git object")

    def objects(self, pending, history=False):
        # Follow raw parents even in a shallow clone. Missing objects fail the
        # check. Replacement refs and implicit downloads are disabled.
        seen = {}
        with subprocess.Popen(["git", "cat-file", "--batch"], cwd=ROOT, env=GIT_ENV,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                while pending:
                    oid, expected, name = pending.pop()
                    key = (oid, name if expected == b"tree" else "")
                    kinds = (b"commit", b"tag") if expected == b"tip" else (expected,)
                    if key in seen:
                        if seen[key] not in kinds:
                            raise ValueError("inconsistent Git object type")
                        continue
                    kind, data = read_object(proc, oid)
                    if kind not in kinds:
                        raise ValueError("unexpected Git object type")
                    seen[key] = kind
                    where = f"{kind.decode()} {oid[:12].decode()}"
                    if kind == b"blob":
                        self.blobs += 1
                        self.content(f"{where} {name}", data)
                    elif kind == b"tree":
                        self.tree(where, data, len(oid) // 2, name, pending)
                    else:
                        self.metadata(where, kind, data, history, pending)
            except BaseException:
                # Stop a writer blocked on an oversized or invalid object.
                proc.kill()
                raise
            proc.stdin.close()
            if proc.wait():
                raise ValueError("git cat-file failed")

    def tips(self, args):
        if args.pre_push:
            for number, record in enumerate(sys.stdin.buffer, 1):
                local, new, remote, old = record.split()
                if not OID.fullmatch(new) or not OID.fullmatch(old) or len(new) != len(old):
                    raise ValueError("invalid pre-push input")
                if new.strip(b"0"):  # A deleted ref contributes no objects.
                    self.text(f"ref#{number}", local.decode() + "\n" + remote.decode())
                    yield new
        else:
            for ref in args.push or ["HEAD"]:
                self.text("ref", ref)
                yield git("rev-parse", "--verify", "--end-of-options", ref).strip()


def only(items):
    item, = items
    return item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--head", action="store_true", help="check working tree and HEAD snapshot")
    mode.add_argument("--index", action="store_true", help="check complete index and proposed identity")
    mode.add_argument("--push", nargs="+", metavar="REF", help="check all history reachable from refs")
    mode.add_argument("--pre-push", action="store_true", help="read ref updates from Git on stdin")
    args = parser.parse_args()
    markers = private_markers()
    release = bool(args.index or args.push or args.pre_push)
    if release and not markers:
        print("private_markers=0 non-release: configure external private markers before publishing")
        return 2
    audit = Audit(markers)
    if args.index:
        audit.index()
    else:
        if not release:
            audit.workspace()
        if args.head or release:
            audit.objects([(oid, b"tip", "") for oid in audit.tips(args)], history=release)
    print(f"files={audit.files} blobs={audit.blobs} trees={audit.trees} "
          f"commits={audit.commits} tags={audit.tags} private_markers={len(markers)} "
          f"hits={audit.hits}" + ("" if release else " non-release"))
    return int(bool(audit.hits))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
        # Git errors and exceptions may include private names or file contents.
        print("Audit incomplete. Check markers, Git objects, file sizes and UTF-8 encoding.",
              file=sys.stderr)
        sys.exit(2)
