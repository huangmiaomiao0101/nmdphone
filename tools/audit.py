"""Read-only release check. Only paths, categories and line numbers are reported."""
from pathlib import Path
import argparse
import ipaddress
import os
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
RX = {
    "phone": r"(?<![a-z0-9])(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}(?![a-z0-9])",
    "home": r"(?:[a-z]:[\\/]+(?:Users|Documents and Settings)[\\/]|/(?:home|Users)/[^/\s]+/|(?:^|\s)/mnt/[a-z]/)",
    "social": r"(?:微信号|小红书号|抖音号|QQ号|昵称|uid|user_id|wxid|serialno|设备序列号)\s*[:=：]\s*[a-z0-9_\u4e00-\u9fff-]{4,}|(?<![\w.])[\w.+-]+@[a-z][\w.-]*\.[a-z]{2,}\b",
    "secrets": r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-[a-z]*-?|xox[baprs]-|AIza|AKIA|ASIA)[a-z0-9_-]{16,}|eyJ[\w-]{10,}\.[\w-]{8,}\.[\w-]+|(?:bearer\s+[a-z0-9_.-]{10,})|(?:password|passwd|passphrase|secret|api[_-]?key|access[_-]?key|authorization|cookie|token|密码|密钥)['\"]?\s*[:=：]\s*['\"]?[^\s'\"$]{4,}|https?://[^/\s]+:[^/\s]+@",
    "business": r"(?:收货地址|订单编号|收货人|配送地址|预订编号|支付账号)\s*[:：=]\s*[^\s]{3,}",
    "private": r"(?:^|/)(?:\.codex|\.ssh|\.aws|\.env(?:\..*)?|AGENTS\.md|\.wslconfig|config\.local\.ps1|evidence|credentials?[^/]*|id_(?:rsa|ed25519)[^/]*|\.npmrc|\.netrc|\.git-credentials|\.gitconfig)(?:/|$)|\.(?:pem|key|kdbx|keystore|jks|p12|pfx|sqlite\d*|db|har|log|xml)$",
    "media": r"\.(?:png|gif|webp|jpg|jpeg|bmp|tiff?|heic|mp[34]|webm|mkv|mov|class|dex|apk|jar|so|exe|dll|vhdx?|zip|tar|xz|gz|7z|o|ko|bin|img|pyc)$|(?:^|/)bzImage",
}
IP = re.compile(r"(?<![\w.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![\w.])|(?<![\w:])(?:[a-fA-F0-9]{0,4}:){2,7}[a-fA-F0-9]{0,4}(?![\w:])")
bad = 0


def report(name, kind, line=0):
    global bad
    bad += 1
    print(f"{name}:{line} {kind}")


def check(name, data):
    if len(data) >= 1024 * 1024 or b"\0" in data:
        report(name, "binary/size")
        return
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        report(name, "binary")
        return
    for key in ("private", "media"):
        if re.search(RX[key], name, re.I):
            report(name, key)
    for n, line in enumerate([name] + text.splitlines()):
        for key, pat in RX.items():
            if key not in ("private", "media") and re.search(pat, line, re.I):
                report(name, key, n)
        for raw in IP.findall(line):
            try:
                if ipaddress.ip_address(raw).is_global:
                    report(name, "public IP", n)
            except ValueError:
                pass
        if any(word.casefold() in line.casefold() for word in extra):
            report(name, "private marker", n)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


parser = argparse.ArgumentParser()
parser.add_argument("--head", action="store_true", help="also check committed paths, blobs and author")
args = parser.parse_args()
extra = [w for w in os.environ.get("NMD_PRIVATE_MARKERS", "").split("|") if w]
paths = [p for p in ROOT.rglob("*") if ".git" not in p.relative_to(ROOT).parts]
files = 0
for p in paths:
    name = p.relative_to(ROOT).as_posix()
    if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
        report(name, "link")
    elif p.is_file():
        check(name, p.read_bytes())
        files += 1
    elif p.is_dir():
        check(name, b"")
blobs = 0
if args.head:
    for item in git("ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if not item:
            continue
        info, raw = item.split(b"\t", 1)
        mode, kind, oid = info.split()
        name = raw.decode()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            report(name, "unexpected Git object")
            continue
        check(name, git("cat-file", "blob", oid.decode()))
        blobs += 1
    author = git("log", "-1", "--format=%an <%ae>%n%cn <%ce>%n%B")
    check("commit", author.replace(b"nmdphone" + b"@users.noreply.github.com", b""))
print(f"files={files} head_blobs={blobs} private_markers={len(extra)} hits={bad}")
sys.exit(1 if bad else 0)
