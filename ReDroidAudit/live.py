"""Explicit Linux-only mode. No client capable of starting WSL, Docker or ADB."""

import re
import subprocess
import sys
from pathlib import Path

from .collector import SERVICES
from .schema import PrerequisiteError

# Run fixed filters inside the target. Do not return raw dumps, SSIDs, DNS
# addresses or LinkProperties to the collector, even on parse failure.
_WIFI = r"""/system/bin/cmd wifi status | /system/bin/awk '
/^Wifi is enabled/ {print "enabled 1"}
/^Wifi is disabled/ {print "enabled 0"}
/^Wifi is connected/ {print "associated 1"}
/^Wifi is not connected/ {print "associated 0"}
'"""
_NETWORK = r"""/system/bin/dumpsys connectivity | /system/bin/awk '
/Active default network: [0-9]+/ {
  if ($NF ~ /^[0-9]+$/) {id=$NF; print "default_net_id", id}
}
id && index($0,"network{" id "}") && /NetworkAgentInfo/ {
  if (match($0,/InterfaceName: [A-Za-z0-9_-]+/))
    print "interface", substr($0,RSTART+15,RLENGTH-15)
  if (match($0,/Transports: [A-Z0-9_|]+/))
    print "transports", substr($0,RSTART+12,RLENGTH-12)
  if (match($0,/Capabilities: [A-Z0-9_&]+/))
    print "validated", (substr($0,RSTART,RLENGTH) ~ /[ &]VALIDATED(&|$)/)
  if (match($0,/DnsAddresses: \[[^]]*\]/)) {
    s=substr($0,RSTART+15,RLENGTH-16)
    gsub(/[ \t]/,"",s)
    print "dns_count", (length(s) ? split(s,a,",") : 0)
  }
  exit
}
'"""
_COMMANDS = {
    "identity": ("/system/bin/getprop", "ro.boot.maord"),
    "battery": ("/system/bin/dumpsys", "battery"),
    "wifi": ("/system/bin/sh", "-c", _WIFI),
    "network": ("/system/bin/sh", "-c", _NETWORK),
    **{name: ("/system/bin/pidof", name) for name in SERVICES},
}


def _query(pid, probe):
    argv = ["/usr/bin/nsenter", "--target", str(pid), "--mount", "--pid",
            "--root", "--wd", "--", *_COMMANDS[probe]]
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=8, check=True,
                                env={"PATH": "/system/bin", "ANDROID_ROOT": "/system",
                                     "ANDROID_DATA": "/data"})
        return result.stdout.decode("utf-8", errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _battery(text):
    labels = {"health": "health", "status": "status", "charge counter": "charge_counter_uah",
              "current now": "current_ua", "current now (ua)": "current_ua",
              "voltage": "voltage_mv", "temperature": "temp_decic",
              "level": "level", "scale": "scale"}
    values = {}
    for line in text.lower().splitlines():
        key, _, raw = line.strip().partition(":")
        if key in labels and re.fullmatch(r"-?[0-9]+", raw.strip()):
            values[labels[key]] = int(raw)
    if values.pop("scale", None) == 100 and "level" in values:
        values["level_pct"] = values.pop("level")
    if "current battery service state:" in text.lower():
        values["updates_stopped"] = "UPDATES STOPPED" in text.upper()
    return values


def _network(text):
    result = {}
    for line in text.splitlines():
        key, _, raw = line.partition(" ")
        if key in ("enabled", "associated", "validated") and raw in ("0", "1"):
            result[key] = raw == "1"
        elif key in ("default_net_id", "dns_count") and raw.isdecimal():
            result[key] = int(raw)
        elif key == "transports":
            result[key] = raw.split("|")
        elif key == "interface":
            result[key] = raw
    return result


def _ticks(stat):
    # /proc/PID/stat field 2 (comm) may itself contain spaces and ')'.
    return int(stat.read_text(encoding="ascii").rsplit(")", 1)[1].split()[19])


def sample(pid, device_id="nmdphone"):
    if not re.fullmatch(r"[a-z][a-z0-9]{0,31}", device_id):
        raise PrerequisiteError("invalid container marker")
    if sys.platform != "linux" or type(pid) is not int or pid <= 1:
        raise PrerequisiteError("--live requires Linux and the running nmdphone --init-pid")
    proc = Path("/proc")
    target = proc / str(pid)
    status = (target / "status").read_text(encoding="ascii")
    if not re.search(r"^NSpid:[ \t]+\d+(?:[ \t]+\d+)*[ \t]+1$", status, re.M):
        raise PrerequisiteError("expected container init PID")
    start = _ticks(target / "stat")
    if _query(pid, "identity") != device_id:
        raise PrerequisiteError("Android offline, inaccessible or wrong device")
    path = next((s[3:] for s in (target / "cgroup").read_text().splitlines()
                 if s.startswith("0::/")), "")
    if path in ("", "/") or ".." in Path(path).parts:
        raise PrerequisiteError("missing dedicated cgroup v2")
    services = {}
    for name in SERVICES:
        raw = _query(pid, name)
        if raw.isdecimal():
            service = {"pid": int(raw)}
            try:
                service["start_ticks"] = _ticks(target / "root/proc" / raw / "stat")
            except (OSError, ValueError, IndexError):
                pass
            if _query(pid, name) == raw:
                services[name] = service
    data = dict(device_id=device_id, boot_id=(proc / "sys/kernel/random/boot_id").read_text().strip(),
                online=True, services=services, battery=_battery(_query(pid, "battery")),
                wifi=_network(_query(pid, "wifi")), network=_network(_query(pid, "network")))
    if _ticks(target / "stat") != start:
        raise PrerequisiteError("target changed during collection")
    return data, Path("/sys/fs/cgroup") / path.lstrip("/"), proc
