"""Collect the same allowlisted metrics from a static fixture or an existing Linux target."""

import re

from . import resources, tracefs_parser
from .schema import ContractError, PrerequisiteError, Run, loads, local_path

SERVICES = ("system_server", "surfaceflinger")
# Values not on this list (SSID, URLs, addresses, account names, etc.) never enter a row.
METRICS = {
    "battery.level_pct": (int, "%"),
    "battery.health": (int, None),
    "battery.status": (int, None),
    "battery.charge_counter_uah": (int, "uAh"),
    "battery.current_ua": (int, "uA"),
    "battery.voltage_mv": (int, "mV"),
    "battery.temp_decic": (int, "deciC"),
    "battery.updates_stopped": (bool, None),
    "wifi.enabled": (bool, None),
    "wifi.associated": (bool, None),
    "network.default_net_id": (int, None),
    "network.transports": (list, None),
    "network.interface": (str, None),
    "network.validated": (bool, None),
    "network.dns_count": (int, "count"),
}
_TRANSPORTS = frozenset("WIFI ETHERNET CELLULAR BLUETOOTH VPN LOWPAN WIFI_AWARE USB "
                       "THREAD SATELLITE TEST".split())


def _metric(snapshot, key, typ):
    group, field = key.split(".")
    obj = snapshot.get(group)
    value = obj.get(field) if type(obj) is dict else None
    if type(value) is not typ:
        return None
    if key == "network.interface" and not re.fullmatch(r"[a-zA-Z0-9_-]{1,15}", value):
        return None
    if key == "network.transports":
        if not value or not all(type(v) is str and v in _TRANSPORTS for v in value):
            return None
        return sorted(set(value))
    if key == "battery.level_pct" and not 0 <= value <= 100:
        return None
    if key in ("network.dns_count", "network.default_net_id") and value < 0:
        return None
    return value


def _identifier(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value)


def _snapshot(run, data, ref):
    run.emit("environment", "android", "device", "device.online", True, ref=ref)
    for key, (typ, unit) in METRICS.items():
        value = _metric(data, key, typ)
        run.emit("capability", "android", key.split(".")[0], key, value, unit, ref=ref)
    services = data.get("services")
    for service in SERVICES:
        identity = services.get(service) if type(services) is dict else None
        for field in ("pid", "start_ticks"):
            value = identity.get(field) if type(identity) is dict else None
            if type(value) is not int or value < 0 or (field == "pid" and value == 0):
                value = None
            run.emit("timeline", "android", service, "service." + field, value,
                     "ticks" if field == "start_ticks" else None, ref=ref)


def collect(fixture=None, *, live=False, init_pid=None, run_id=None, device_id=None):
    """No implicit live fallback, including on missing or corrupt fixture files."""
    if live:
        if fixture is not None:
            raise PrerequisiteError("choose fixture or live mode")
        from .live import sample
        data, cgroup, proc = sample(init_pid, device_id if device_id is not None else "nmdphone")
        ref = None
    else:
        if fixture is None or init_pid is not None or device_id is not None:
            raise PrerequisiteError("offline mode requires --fixture DIR")
        root = local_path(fixture)
        ref = "snapshot.json"
        data = loads(local_path(root / ref).read_bytes())
        cgroup, proc = root / "cgroup", root / "proc"
    if not isinstance(data, dict):
        raise ContractError("expected snapshot object")
    if data.get("online") is not True:
        raise PrerequisiteError("device offline or readiness unknown")
    if not all(_identifier(data.get(k)) for k in ("device_id", "boot_id")):
        raise PrerequisiteError("missing or invalid device/boot identity")
    run = Run(data["device_id"], data["boot_id"], run_id, data.get("captured_at"))
    _snapshot(run, data, ref)
    resources.collect_resources(run, cgroup, proc, live=live)
    if not live and local_path(root / "instances/nmdprobe").is_dir():
        tracefs_parser.parse_trace(root, run)
    return run.rows
