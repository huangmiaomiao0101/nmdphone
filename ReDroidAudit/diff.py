"""Evidence grading and baseline comparison for M0 v1."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .collector import METRICS, SERVICES
from .schema import TABLES, ContractError, PrerequisiteError, inspect_jsonl, validate_rows

PRIORITY = (4, 3, 1, 2, 0)
LABELS = ("通过", "确定性回归", "证据不完整", "契约不兼容", "前置条件不足")
TRACE = {"trace.complete", "trace.overrun", "trace.dropped_events"}
RESOURCE = {"cpu.allowed_count", "memory.current_bytes", "memory.oom_kill"}


def exit_code(*codes):
    return next(code for code in PRIORITY if code in codes or code == 0)


def _safe(text):
    return text if re.fullmatch(r"[A-Za-z0-9_.-]{1,90}", text) else "[已省略]"


def _display(row):
    if row is None:
        return "—"
    value = row["value"]
    if value is None or type(value) in (bool, int, float):
        return json.dumps(value)
    if row["key"] == "network.interface" and type(value) is str:
        return _safe(value)
    if row["key"] == "network.transports" and isinstance(value, list):
        return ", ".join(_safe(v) for v in value if isinstance(v, str))
    return row["status"]


def _change(previous, current):
    a, b = _display(previous[-1]), _display(current[-1])
    detail = f"{a} → {b}" if a != b else "观测序列有变化"
    if len(previous) != len(current):
        detail += f"（{len(previous)} → {len(current)} 条）"
    return detail


@dataclass
class Report:
    code: int = 0
    findings: dict = field(default_factory=dict)
    before: Counter = field(default_factory=Counter)
    after: Counter = field(default_factory=Counter)

    def add(self, code, message):
        self.code = exit_code(self.code, code)
        self.findings[code, message] = None

    def markdown(self):
        lines = ["# ReDroid 四表基线差分", "", f"**{LABELS[self.code]}（退出码 {self.code}）**",
                 "", "| 表 | 基线行数 | 当前行数 |", "| --- | ---: | ---: |"]
        for table in TABLES:
            lines.append(f"| {table} | {self.before[table]} | {self.after[table]} |")
        lines.extend(["", "## 变化与证据", ""])
        for code in PRIORITY:
            for severity, message in self.findings:
                if severity == code:
                    label = LABELS[code] if code else "观察"
                    lines.append(f"- **{label}**　{message}")
        if not self.findings:
            lines.append("未发现变化。")
        return "\n".join(lines) + "\n"


def _name(row):
    return " / ".join(_safe(row[k]) for k in ("device_id", "table", "source", "subject", "key"))


def _quality(row):
    key, status, value = row["key"], row["status"], row["value"]
    if key == "device.online" and (value is not True or status != "PASS"):
        return 4
    if status == "NOT_APPLICABLE":
        return 0
    if key in TRACE:
        if status != "PASS":
            return 2
        if key == "trace.complete":
            return 0 if value is True else 2
        return 0 if type(value) is int and value == 0 else 2
    if status == "FAIL":
        return 1
    if status != "PASS" or value is None:
        return 2
    if key in RESOURCE or key in ("service.pid", "service.start_ticks"):
        if type(value) is not int or value < 0:
            return 2
    if key == "service.restart" and value is True and row["subject"] in SERVICES:
        return 1
    return 0


def assess(rows, report=None, *, baseline=False):
    report = report or Report()
    side = "基线" if baseline else "当前"
    if not rows:
        report.add(2, side + "无数据行")
    counts = report.before if baseline else report.after
    groups = defaultdict(set)
    for row in rows:
        counts[row["table"]] += 1
        groups[row["run_id"].lower(), row["device_id"]].add((row["subject"], row["key"]))
        code = _quality(row)
        if code:
            report.add(2 if baseline and code == 1 else code,
                       f"{side} {_name(row)}（{row['status']}，{_display(row)}）")
    for (_, device), subjects in groups.items():
        keys = {key for _, key in subjects}
        required = set()
        if "device.online" in keys:
            required.update(METRICS)
            required.update(RESOURCE)
            for service in SERVICES:
                for key in ("service.pid", "service.start_ticks"):
                    if (service, key) not in subjects:
                        report.add(2, f"{side} {_safe(device)} 缺少 {service} {key}")
        if any(k.startswith("trace.") for k in keys):
            required.update(TRACE)
        for key in sorted(required - keys):
            report.add(2, f"{side} {_safe(device)} 缺少 {key}")
    return report


def _index(rows):
    result = defaultdict(list)
    for row in rows:
        result[tuple(row[k] for k in ("device_id", "table", "source", "subject", "key"))].append(row)
    return result


def _regression(old, new):
    key, a, b = old["key"], old["value"], new["value"]
    if old["unit"] != new["unit"]:
        return 3, "单位不兼容"
    if type(a) is not type(b):
        return 3, "值类型不兼容"
    if key == "memory.oom_kill" or (key in ("service.pid", "service.start_ticks")
                                     and new["subject"] in SERVICES):
        if old["boot_id"] != new["boot_id"]:
            return 2, "跨启动，无法比较进程或累计计数"
        if key == "memory.oom_kill":
            if b > a:
                return 1, f"OOM kill 增加 {b - a}"
            if b < a:
                return 2, "OOM 计数回退"
        elif b != a:
            return 1, "核心服务重启"
    if key in ("wifi.enabled", "wifi.associated", "network.validated") and a is True and b is False:
        return 1, "网络能力丢失"
    if key == "battery.updates_stopped" and a is False and b is True:
        return 1, "电池更新停止"
    if key == "network.dns_count" and type(a) is int and a > 0 and b == 0:
        return 1, "默认网络无 DNS"
    if key == "network.transports" and isinstance(a, list) and "WIFI" in a and "WIFI" not in b:
        return 1, "默认网络失去 WIFI 传输能力"
    return 0, ""


def _compare(before, after, report):
    for rows, baseline in ((before, True), (after, False)):
        if rows is None:
            continue
        assess(rows, report, baseline=baseline)
        if len({r["run_id"].lower() for r in rows}) > 1:
            report.add(4, "每个差分输入只能包含一次运行")
    if report.code in (3, 4):
        return report
    if before and after and {r["device_id"] for r in before} != {r["device_id"] for r in after}:
        report.add(4, "基线与当前设备集合不一致")
        return report
    left, right = _index(before), _index(after)
    for identity in sorted(left.keys() | right.keys()):
        previous, current = left[identity], right[identity]
        old = previous[-1] if previous else None
        new = current[-1] if current else None
        label = _name(new or old)
        if not current:
            event = old["key"] in ("trace.syscalls", "trace.binder", "trace.sched")
            report.add(0 if event else 2, label + (" 本次未观察到" if event else " 当前缺失"))
            continue
        if not previous:
            report.add(0, label + " 新增")
        elif old["status"] == "PASS" and new["status"] == "NOT_APPLICABLE":
            report.add(2, label + " 当前已不可比")
        if previous and (len(previous) != len(current) or any(
                (a["status"], a["value"]) != (b["status"], b["value"])
                for a, b in zip(previous, current))):
            report.add(0, f"{label}　{_change(previous, current)}")
        # Inspect every observation, including a transient restart before the last sample.
        for row in current:
            if row["status"] != "PASS" or _quality(row):
                continue
            if old and old["status"] == "PASS" and not _quality(old):
                code, message = _regression(old, row)
                if code:
                    report.add(code, f"{label} {message}（{_display(old)} → {_display(row)}）")
            old = row
    return report


def compare(before, after):
    """Compare like sources only. seq orders samples, it never identifies a metric."""
    report = Report()
    inputs = []
    for rows in (before, after):
        rows = list(rows)
        try:
            validate_rows(rows)
        except ContractError as exc:
            report.add(3, str(exc))
            rows = None
        inputs.append(rows)
    return _compare(*inputs, report)


def inspect_files(*paths):
    """Inspect both sides even when one fails, preserving 4 > 3 > 1 > 2 > 0."""
    report = Report()
    inputs = []
    for i, path in enumerate(paths):
        baseline = len(paths) == 2 and i == 0
        side = "基线" if baseline else "当前"
        try:
            rows, error = inspect_jsonl(path)
            if error:
                report.add(3, f"{side} {error}")
        except (OSError, PrerequisiteError):
            report.add(4, f"{side}输入不可读")
            rows = None
        inputs.append(rows)
    if len(inputs) == 2:
        return _compare(*inputs, report)
    if inputs[0] is not None:
        assess(inputs[0], report)
    return report
