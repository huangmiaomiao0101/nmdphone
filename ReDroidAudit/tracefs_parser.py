"""Decode static nmdprobe exports. Never open a trace_pipe or configure tracing."""

import re
from collections import Counter
from dataclasses import dataclass

from .resources import parse_cpuset, unsigned
from .schema import CLOCKS, int64, loads, local_path

# Only capture the numeric task ID, CPU, timestamp and tracepoint. comm and
# syscall argument strings (which may include paths or URLs) must not escape.
_LINE = re.compile(
    r"^.*?-(?P<pid>\d+)\s+(?:\(\s*[-\d]+\)\s+)?\[(?P<cpu>\d+)\]\s+"
    r"(?:\S+\s+)?(?P<sec>\d+)\.(?P<frac>\d{1,9}):\s+"
    r"(?:(?:syscalls|raw_syscalls|binder|sched):)?(?P<name>[a-zA-Z0-9_]+)"
    r"(?P<tail>:.*|\(.*|\s+->.*)$"
)
_NUMBER = re.compile(
    r"(?:^|[\s,(])(start_ticks|starttime|child_pid|pid|sig|id|nr|cmd|ret|transaction|debug_id|"
    r"dest_proc|dest_thread|dest_node|target_node|reply|flags|code|to_proc|to_thread|target_pid)"
    r"[=:]\s*(-?(?:0x[0-9A-Fa-f]+|[0-9]+))\b"
)
_HEADER = re.compile(r"entries-in-buffer/entries-written:\s*(\d+)/(\d+)")
_CLOCK = {"boot": "BOOTTIME", "mono": "MONOTONIC", "realtime": "REALTIME"}


@dataclass
class Event:
    ts: int
    cpu: int
    pid: int
    name: str
    fields: dict


def _event(line):
    match = _LINE.match(line)
    if not match:
        raise ValueError("malformed event")
    ts = int(match["sec"]) * 10**9 + int(match["frac"].ljust(9, "0"))
    name, tail = match["name"], match["tail"]
    if not int64(ts) or not name.startswith(("sys_", "binder_", "sched_")):
        raise ValueError("unrecognized event")
    if tail.strip() in (":", "->") or (tail.startswith("(") and not tail.endswith(")")):
        raise ValueError("truncated event")
    tail = re.sub(r'"[^"]*(?:"|$)', "", tail)
    fields = {}
    if name.startswith("sys_") and tail.startswith(("(", " ")):
        name = ("sys_enter_" if tail.startswith("(") else "sys_exit_") + name[4:]
    if name.startswith("sys_"):
        nr = re.match(r":\s*NR\s+(\d+)", tail)
        if nr:
            fields["nr"] = int(nr[1])
        ret = re.match(r"(?:\s*->|:\s*NR\s+\d+\s*=)\s*(-?(?:0x[\da-fA-F]+|\d+))\b", tail)
        if ret:
            fields["ret"] = int(ret[1], 16 if "x" in ret[1] else 10)
    for key, raw in _NUMBER.findall(tail):
        fields[key] = int(raw, 16 if "x" in raw else 10)
    if name == "sched_process_fork" and "child_pid" not in fields:
        raise ValueError("no child PID")
    return Event(ts, int(match["cpu"]), int(match["pid"]), name, fields)


def parse_stats(text):
    result = {}
    for line in text.splitlines():
        label, _, raw = line.partition(":")
        key = "_".join(label.split())
        if key in ("entries", "overrun", "commit_overrun", "dropped_events"):
            if key in result:
                raise ValueError("duplicate CPU statistic")
            result[key] = unsigned(raw)
    return result


def _clock(read, issues):
    raw = read("trace_clock") or ""
    selected = re.findall(r"\[([^\]]+)\]", raw)
    name = selected[0] if len(selected) == 1 else raw.strip()
    domain = _CLOCK.get(name, name if name in CLOCKS else "UNKNOWN")
    if domain == "UNKNOWN":
        issues.add("unknown trace clock")
    raw = read("clock.json", optional=True)
    if raw is None:
        return domain, None
    try:
        info = loads(raw)
        target, offset, error = info["target_domain"], info["offset_ns"], info["error_ns"]
        if (domain == "UNKNOWN" or target not in CLOCKS or target in ("UNKNOWN", domain)
                or not int64(offset) or not int64(error) or error < 0
                or info.get("source_domain", domain) != domain):
            raise ValueError("invalid clock calibration")
        return domain, (target, offset, error)
    except (ValueError, KeyError, TypeError):
        issues.add("invalid cross-clock calibration")
        return domain, None


def _timeline(run, events, domain, calibration, issues, ref):
    # A comm change can be exec/rename. Only a lifecycle boundary or distinct
    # start tick proves that a numeric PID now identifies another task.
    seen, exited, ticks = set(), set(), {}
    generations = Counter()
    events.sort(key=lambda item: item.ts)
    for event in events:
        pid, fields = event.pid, event.fields
        start = fields.get("start_ticks", fields.get("starttime"))
        reused = pid in exited or (start is not None and pid in ticks and ticks[pid] != start)
        if reused:
            generations[pid] += 1
            exited.discard(pid)
            ticks.pop(pid, None)
        if start is not None:
            ticks[pid] = start
        seen.add(pid)
        value = dict(pid=pid, cpu=event.cpu, event=event.name, generation=generations[pid] + 1,
                     pid_reused=reused, fields=fields)
        if event.name == "sched_process_exit":
            exited.add(pid)
        elif event.name == "sched_process_fork":
            child = fields["child_pid"]
            if child in seen:
                exited.add(child)
        if calibration:
            target, offset, error = calibration
            aligned = event.ts + offset
            if int64(aligned):
                value.update(target_domain=target, aligned_ts_ns=aligned, clock_error_ns=error)
            else:
                issues.add("cross-clock overflow")
        group = "syscalls" if event.name.startswith("sys_") else event.name.split("_")[0]
        run.emit("timeline", "tracefs", f"pid{pid}", "trace." + group, value,
                 domain=domain, ts_ns=event.ts, ref=ref)


def parse_trace(path, run):
    """Append one export to run. Return whether the trace has complete coverage."""
    root = local_path(path)
    if not root.is_dir():
        raise FileNotFoundError("missing export directory")
    prefix = "instances/nmdprobe/" if local_path(root / "instances/nmdprobe").is_dir() else ""
    issues = set()

    def read(name, optional=False):
        try:
            return local_path(root / prefix / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            if not optional:
                issues.add("missing " + name)
        except (OSError, UnicodeError):
            issues.add("unreadable " + name)
        return None

    domain, calibration = _clock(read, issues)
    text = read("trace") or ""
    events, header, ncpus = [], None, None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            counts = _HEADER.search(line)
            cpus = re.search(r"#P:\s*(\d+)", line)
            try:
                if counts:
                    header = tuple(map(int, counts.groups()))
                elif "entries-in-buffer/" in line:
                    issues.add("malformed trace counts")
                if cpus:
                    ncpus = int(cpus[1])
            except ValueError:
                issues.add("malformed trace header")
            if re.search(r"LOST\s+\d+\s+EVENTS", line, re.I):
                issues.add("lost events")
            continue
        try:
            events.append(_event(line))
        except ValueError:
            issues.add("lost or unparseable event")
    if not events or (header and header != (len(events), len(events))):
        issues.add("empty, truncated or overwritten trace")
    by_cpu = Counter(event.cpu for event in events)
    _timeline(run, events, domain, calibration, issues, prefix + "trace")

    expected = set()
    cpu_list = read("cpus", optional=True)
    if cpu_list is not None:
        try:
            expected = parse_cpuset(cpu_list)
        except ValueError:
            issues.add("invalid CPU list")
    elif ncpus and ncpus <= 65536:
        expected = set(range(ncpus))
    if not expected:
        issues.add("missing CPU inventory")
    if ncpus is not None and len(expected) != ncpus:
        issues.add("CPU inventory mismatch")
    observed = set(by_cpu)
    try:
        for entry in local_path(root / prefix / "per_cpu").iterdir():
            match = re.fullmatch(r"cpu([0-9]+)", entry.name)
            if match:
                observed.add(int(match[1]))
    except OSError:
        issues.add("missing per-CPU directory")
    if observed - expected:
        issues.add("unexpected CPU")

    inventory_ok = bool(expected) and not (observed - expected) and (
        ncpus is None or ncpus == len(expected))
    totals = {"overrun": [], "dropped_events": []}
    for cpu in sorted(expected | observed):
        name = f"per_cpu/cpu{cpu}/stats"
        try:
            stats = parse_stats(read(name) or "")
        except ValueError:
            stats = {}
            issues.add("malformed CPU statistics")
        if "entries" in stats and stats["entries"] != by_cpu[cpu]:
            issues.add("per-CPU entry count mismatch")
        if stats.get("commit_overrun"):
            issues.add("commit overrun")
        for key, values in totals.items():
            count = stats.get(key)
            if count is None:
                issues.add("missing CPU counters")
            elif count:
                issues.add(key)
            values.append(count)
            run.emit("fault", "tracefs", f"cpu{cpu}", "trace." + key, count, "count",
                     ref=prefix + name if count is not None else None)
    for key, values in totals.items():
        total = sum(values) if inventory_ok and None not in values else None
        run.emit("fault", "tracefs", "nmdprobe", "trace." + key, total, "count")
    run.emit("fault", "tracefs", "nmdprobe", "trace.complete", not issues,
             status="UNKNOWN" if issues else "PASS", reason=", ".join(sorted(issues)) or None)
    return not issues
