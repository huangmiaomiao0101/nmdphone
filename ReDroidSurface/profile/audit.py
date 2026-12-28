"""Read-only, offline Android partition/OTA metadata audit. No property generation."""

import argparse
import hashlib
import html
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

PARTITIONS = ("system", "vendor", "product", "system_ext", "odm", "vendor_dlkm")
PREFIX = "(?:" + "|".join(PARTITIONS) + ")"
BUILD = re.compile(
    rf"ro\.(?:{PREFIX}\.)?build\.(version\.(?:incremental|sdk|release|security_patch)"
    r"|security_patch|id|display\.id|tags|type|fingerprint)"
)
PRODUCT = re.compile(rf"ro\.product\.(?:{PREFIX}\.)?(brand|model|device)")
LEGACY = re.compile(r"ro\.(?:boot\.(?:use_redroid_c2|redroid_[a-z0-9_]+|maord)|radio\.noril|berberis\.version)")
FINGERPRINT = re.compile(
    r"(?P<brand>[^/:\s]+)/[^/:\s]+/(?P<device>[^/:\s]+):(?P<release>[^/:\s]+)/"
    r"(?P<id>[^/:\s]+)/(?P<incremental>[^/:\s]+):(?P<type>[^/:\s]+)/(?P<tags>[^/:\s]+)"
)
OTA = {"post-build": "ro.build.fingerprint",
       "post-build-incremental": "ro.build.version.incremental",
       "post-sdk-level": "ro.build.version.sdk",
       "post-security-patch-level": "ro.build.version.security_patch"}


@dataclass(frozen=True)
class Observation:
    source: str
    line: int
    key: str
    value: str
    name: str  # normalized field, never used to replace an observation


@dataclass(frozen=True)
class Finding:
    code: str
    name: str
    reason: str
    evidence: tuple
    status: str = "FAIL"


@dataclass
class Report:
    inputs: dict = field(default_factory=dict)
    observations: list = field(default_factory=list)
    findings: list = field(default_factory=list)

    def note(self, code, name, reason, evidence=(), status="FAIL"):
        self.findings.append(Finding(code, name, reason, tuple(evidence), status))


def normalize(key):
    match = BUILD.fullmatch(key) or PRODUCT.fullmatch(key)
    if match:
        return match[1].removeprefix("version.")
    if LEGACY.fullmatch(key):
        return "legacy"
    return None


def read_source(report, root, path, source):
    data = path.read_bytes()
    ref = path.relative_to(root).as_posix() if path.is_relative_to(root) else None
    if ref and (":" in ref or "\\" in ref or re.search(r"[\x00-\x1f]", ref)
                or any(part.strip() in ("", ".", "..") for part in ref.split("/"))):
        raise ValueError("invalid relative evidence path")
    report.inputs[source] = (ref, hashlib.sha256(data).hexdigest())
    seen = {}
    for number, raw in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("import "):
            report.note("unresolved_import", source, f"第 {number} 行的导入未展开", status="UNKNOWN")
            continue
        match = re.fullmatch(r"\[([A-Za-z0-9_.-]+)\]:\s*\[(.*)\]", line)
        if match:
            original, value = match.groups()
        else:
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)\s*(\??)=(.*)", line)
            if not match:
                report.note("invalid_line", source, f"第 {number} 行格式错误")
                continue
            original, optional, value = match.groups()
            if optional and original in seen:
                continue
        value = value.strip()
        key = OTA.get(original, original) if source == "metadata" else original
        name = normalize(key)
        if not name:
            continue  # never echo unrelated getprop identifiers or other data
        obs = Observation(source, number, original, value, name)
        if original in seen and seen[original].value != value:
            report.note("duplicate_property", original, "同一来源重复定义且值不同", [seen[original], obs])
        seen[original] = obs
        report.observations.append(obs)
    if not seen:
        raise ValueError(f"{source}: no recognized build properties")


def inspect(report):
    groups = defaultdict(list)
    keys = defaultdict(list)
    derived = defaultdict(list)
    for obs in report.observations:
        value, name = obs.value, obs.name
        if name == "legacy":
            report.note("legacy_property", obs.key, "存在遗留配置，请核对用途", [obs])
            continue
        if obs.source != "metadata":
            keys[obs.key].append(obs)
        if not value:
            code = "empty_vendor_patch" if obs.key == "ro.vendor.build.security_patch" else "empty_property"
            report.note(code, obs.key, "属性为空", [obs])
            continue
        groups[name].append(obs)
        if name == "fingerprint":
            match = FINGERPRINT.fullmatch(value)
            if not match:
                report.note("invalid_fingerprint", name, "构建指纹格式错误", [obs])
            else:
                for part, token in match.groupdict().items():
                    derived[part].append((token, obs))
        elif name == "sdk" and not re.fullmatch(r"[1-9][0-9]*", value):
            report.note("invalid_sdk", name, "SDK 应为正整数", [obs])
        elif name == "security_patch":
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError:
                report.note("invalid_patch", obs.key, "补丁日期格式或日期无效", [obs])

    if "ro.vendor.build.security_patch" not in keys:
        report.note("missing_vendor_patch", "ro.vendor.build.security_patch",
                    "没有 vendor 补丁日期证据", status="UNKNOWN")
    for key, entries in keys.items():
        if (any(e.source == "runtime" for e in entries) and
                any(e.source in PARTITIONS for e in entries) and len({e.value for e in entries}) > 1):
            report.note("runtime_mismatch", key, "运行时与文件中同名属性不一致", entries)

    for name, entries in groups.items():
        observed = [e for e in entries if e.source != "metadata"]
        references = [e for e in entries if e.source == "metadata"]
        if name not in ("security_patch", "display.id") and len({e.value for e in observed}) > 1:
            report.note("partition_drift", name, "分区或运行时取值不同", observed)
        for reference in references:
            # OTA patch dates refer to the platform, not the vendor patch level.
            targets = [e for e in observed if e.key == reference.key] if reference.key.startswith("ro.") else observed
            if reference.key == "post-security-patch-level":
                targets = [e for e in observed if e.key == "ro.build.version.security_patch"]
            different = [e for e in targets if e.value != reference.value]
            if different:
                report.note("metadata_mismatch", name, "与所提供的构建元数据不符", [reference, *different])
            elif not targets:
                report.note("metadata_unverified", name, "没有可比对的属性", [reference], "UNKNOWN")

    for name, tokens in derived.items():
        for token, fp in tokens:
            # Match the same namespace first; a second partition with the
            # expected value must not mask a mismatch in this partition.
            prefix = fp.key.removesuffix(".fingerprint")
            if name in ("brand", "device"):
                exact = "ro.product" + prefix[2:].removesuffix(".build") + "." + name
            else:
                suffix = ("version." if name in ("release", "incremental") else "") + name
                exact = prefix + "." + suffix
            candidates = [e for e in groups[name] if (e.source == "metadata") == (fp.source == "metadata")]
            same_key = [e for e in candidates if e.key == exact]
            local = [e for e in candidates if e.source == fp.source]
            matching = [e for e in local if e.key == exact] or same_key or local or candidates
            if matching and token not in {e.value for e in matching}:
                report.note("fingerprint_mismatch", name, "指纹组成与属性不一致", [fp, *matching])

    releases = [e for k in ("tags", "fingerprint", "display.id")
                for e in groups[k] if "release-keys" in e.value.lower()]
    for obs in groups["display.id"] + groups["tags"]:
        if releases and re.search(r"eng\.root|test-keys", obs.value, re.I):
            report.note("release_conflict", obs.key, "工程构建标记与 release-keys 冲突",
                        [obs, *[e for e in releases if e != obs]])


def audit(root, runtime=None, metadata=None):
    root = Path(root).resolve()
    report = Report()
    for part in PARTITIONS:
        options = [root / part / "build.prop", root / part / "etc" / "build.prop",
                   root / f"{part}.build.prop", root / f"{part}.prop"]
        paths = [path for path in options if path.is_file()]
        if len(paths) != 1:
            raise ValueError(f"{part}: expected exactly one build.prop, found {len(paths)}")
        read_source(report, root, paths[0], part)
    read_source(report, root, Path(runtime).resolve() if runtime else root / "getprop.txt", "runtime")
    if metadata:
        read_source(report, root, Path(metadata).resolve(), "metadata")
    inspect(report)
    return report


def m0_rows(report, device_id="UNKNOWN", boot_id="UNKNOWN"):
    """Use a new analysis run. A static export cannot supply a device clock."""
    if not all(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", v) for v in (device_id, boot_id)):
        raise ValueError("expected non-identifying device and boot labels")
    common = dict(schema_version=1, run_id=str(uuid4()), device_id=device_id, boot_id=boot_id,
                  captured_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                  source="profile", clock_domain="UNKNOWN", ts_ns=None, unit=None)
    rows = []

    def emit(table, subject, key, value, status="PASS", reason=None, ref=None):
        rows.append(dict(common, seq=len(rows) + 1, table=table, subject=subject,
                         key="profile." + key, value=value, status=status, reason=reason,
                         evidence_ref=ref))

    for source, (ref, digest) in report.inputs.items():
        emit("environment", source, "input_sha256", digest, ref=ref)
    if "metadata" not in report.inputs:
        emit("environment", "metadata", "input_sha256", None, "UNKNOWN", "未提供外部构建元数据")
    for obs in report.observations:
        emit("environment", obs.source, obs.key,
             {"field": obs.name, "line": obs.line, "raw": obs.value}, ref=report.inputs[obs.source][0])
    for finding in report.findings:
        evidence = [{"source": e.source, "line": e.line, "key": e.key} for e in finding.evidence]
        ref = report.inputs[finding.evidence[0].source][0] if evidence else None
        emit("fault", "build", finding.code, {"field": finding.name, "evidence": evidence},
             finding.status, finding.reason, ref)
    return rows


def cell(value):
    return "<code>" + html.escape(str(value)).replace("|", "&#124;") + "</code>"


def markdown(report):
    lines = ["# Android 构建属性审计", "",
             "仅比较已采集的属性。分区差异需结合构建记录复核，摘要不证明签名或设备身份。",
             "", "## 检查结果", ""]
    if "metadata" not in report.inputs:
        lines += ["未提供外部构建元数据，仅检查内部一致性。", ""]
    if not report.findings:
        lines += ["在已检查的字段中未发现矛盾。"]
    for f in report.findings:
        evidence = "、".join(f"{e.source} L{e.line}" for e in f.evidence)
        lines.append(f"- **{f.status}** {cell(f.code)} {cell(f.name)} {f.reason} {evidence}".rstrip())
    lines += ["", "## 来源", "", "| 来源 | 相对路径 | SHA-256 |", "|---|---|---|"]
    for source, (ref, digest) in report.inputs.items():
        lines.append(f"| {source} | {cell(ref or '外部输入')} | {cell(digest)} |")
    lines += ["", "## 规范化字段与原值", "", "| 字段 | 来源 | 行 | 属性 | 原值 |", "|---|---|---:|---|---|"]
    for e in sorted(report.observations, key=lambda item: item.name):
        lines.append(f"| {e.name} | {e.source} | {e.line} | {cell(e.key)} | {cell(e.value)} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--runtime", type=Path, help="default ROOT/getprop.txt")
    parser.add_argument("--metadata", type=Path, help="trusted build.prop or OTA text metadata")
    parser.add_argument("--device-id", default="UNKNOWN")
    parser.add_argument("--boot-id", default="UNKNOWN")
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--jsonl", type=Path)
    args = parser.parse_args(argv)
    try:
        report = audit(args.root, args.runtime, args.metadata)
        rows = m0_rows(report, args.device_id, args.boot_id)
        outputs = [p.resolve() for p in (args.markdown, args.jsonl) if p]
        if len(set(outputs)) != len(outputs) or any(p.exists() for p in outputs):
            raise ValueError("reports need separate new paths")
        if args.markdown or not args.jsonl:
            data = markdown(report).encode("utf-8")
            if args.markdown:
                with args.markdown.open("xb") as stream:
                    stream.write(data)
            else:
                sys.stdout.buffer.write(data)
        if args.jsonl:
            with args.jsonl.open("x", encoding="utf-8", newline="\n") as stream:
                for row in rows:
                    stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    return int(bool(report.findings))


if __name__ == "__main__":
    sys.exit(main())
