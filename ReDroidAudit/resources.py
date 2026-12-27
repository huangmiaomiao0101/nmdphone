"""Parse cgroup v2 and proc snapshots without executing commands."""

import re
from pathlib import Path

from .schema import local_path


def unsigned(text):
    if not re.fullmatch(r"[0-9]+", text.strip()):
        raise ValueError("expected unsigned integer")
    return int(text)


def parse_cpuset(text):
    """Linux cpulist, including discontiguous CPUs. Never double-count overlaps."""
    cpus = set()
    for item in text.strip().split(","):
        start, sep, end = item.partition("-")
        lo = unsigned(start)
        hi = unsigned(end) if sep else lo
        if lo > hi or hi > 1048575:
            raise ValueError("invalid CPU range")
        cpus.update(range(lo, hi + 1))
    return cpus


def parse_counters(text):
    result = {}
    for line in text.strip().splitlines():
        name, raw = line.split()
        if name in result or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise ValueError("invalid counter")
        result[name] = unsigned(raw)
    if not result:
        raise ValueError("missing counters")
    return result


def parse_pressure(text, *, cpu=False):
    """PSI averages are percentages. total is cumulative microseconds."""
    result = {}
    for line in text.strip().splitlines():
        kind, *tokens = line.split()
        if kind not in ("some", "full") or kind in result:
            raise ValueError("invalid PSI row")
        values = {}
        for token in tokens:
            name, raw = token.split("=")
            if name in values:
                raise ValueError("duplicate PSI field")
            if name == "total":
                values[name] = unsigned(raw)
            elif name in ("avg10", "avg60", "avg300") and re.fullmatch(r"\d+(?:\.\d+)?", raw):
                values[name] = float(raw)
                if values[name] > 100:
                    raise ValueError("invalid PSI percentage")
            else:
                raise ValueError("invalid PSI field")
        if len(values) != 4:
            raise ValueError("missing PSI field")
        result[kind] = values
    if "some" not in result or (not cpu and "full" not in result):
        raise ValueError("incomplete PSI")
    return result


def parse_meminfo(text):
    """Separate unitless page counts from kB values converted to bytes."""
    sizes, counts = {}, {}
    for line in text.strip().splitlines():
        name, rest = line.split(":", 1)
        fields = rest.split()
        if (not re.fullmatch(r"[A-Za-z0-9_()]+", name) or name in sizes or name in counts
                or not fields or fields[1:] not in ([], ["kB"])):
            raise ValueError("invalid meminfo")
        if len(fields) == 2:
            sizes[name] = unsigned(fields[0]) * 1024
        else:
            counts[name] = unsigned(fields[0])
    if not {"MemTotal", "MemAvailable"} <= sizes.keys():
        raise ValueError("missing memory sizes")
    return {"bytes": sizes, "counts": counts}


def collect_resources(run, cgroup, proc, *, live=False):
    """Call with explicit roots. Offline roots must point to static copies."""
    def read(root, filename, parser):
        try:
            path = Path(root) / filename
            if not live:
                path = local_path(path)
            return parser(path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            return None

    def metric(table, key, value, filename, unit=None, *, host=False):
        subject = "wsl" if host else "cgroup"
        ref = None if live or value is None else ("proc/" if host else "cgroup/") + filename
        run.emit(table, "resources", subject, key, value, unit, ref=ref)

    filename = "cpuset.cpus.effective"
    cpus = read(cgroup, filename, parse_cpuset)
    metric("environment", "cpu.allowed_count", len(cpus) if cpus else None, filename, "count")
    stat = read(cgroup, "cpu.stat", parse_counters)
    if stat and "usage_usec" not in stat:
        stat = None
    metric("timeline", "cpu.stat", stat, "cpu.stat")
    for field in ("current", "peak"):
        filename = "memory." + field
        metric("timeline", filename + "_bytes", read(cgroup, filename, unsigned), filename, "bytes")
    events = read(cgroup, "memory.events", parse_counters)
    metric("timeline", "memory.events", events, "memory.events")
    metric("fault", "memory.oom_kill", events.get("oom_kill") if events else None,
           "memory.events", "count")
    metric("timeline", "memory.pressure", read(cgroup, "memory.pressure", parse_pressure),
           "memory.pressure")
    metric("timeline", "proc.meminfo", read(proc, "meminfo", parse_meminfo), "meminfo", host=True)
    for kind in ("cpu", "memory", "io"):
        filename = "pressure/" + kind
        value = read(proc, filename, lambda raw: parse_pressure(raw, cpu=kind == "cpu"))
        metric("timeline", "proc.pressure." + kind, value, filename, host=True)
