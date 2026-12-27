"""Synthetic inputs only. Each case writes its own private tree below tests/audit."""

import json

SNAPSHOT = {
    "online": True, "device_id": "nmdphone", "boot_id": "boot-1",
    "captured_at": "2026-12-27T00:00:00.000000001Z",
    "services": {"system_server": {"pid": 83, "start_ticks": 131},
                 "surfaceflinger": {"pid": 27, "start_ticks": 86}},
    "battery": {"level_pct": 88, "health": 2, "status": 3, "charge_counter_uah": 3123456,
                "current_ua": -85000, "voltage_mv": 3900, "temp_decic": 281,
                "updates_stopped": False},
    "wifi": {"enabled": True, "associated": True},
    "network": {"default_net_id": 100, "transports": ["WIFI"], "interface": "wlan0",
                "validated": True, "dns_count": 2},
}
SOME = "some avg10=1.25 avg60=0.02 avg300=0.01 total=123456\n"
PSI = SOME + "full avg10=0.00 avg60=0.00 avg300=0.00 total=17\n"
RESOURCES = {
    "cgroup/cpuset.cpus.effective": "0,2-4,7\n",
    "cgroup/cpu.stat": "usage_usec 120000000\nuser_usec 80000000\nsystem_usec 40000000\n",
    "cgroup/memory.current": "6039797760\n",
    "cgroup/memory.peak": "6979321856\n",
    "cgroup/memory.events": "low 0\nhigh 1\nmax 4\noom 0\noom_kill 0\noom_group_kill 0\n",
    "cgroup/memory.pressure": PSI,
    "proc/meminfo": "MemTotal: 8388608 kB\nMemAvailable: 2147483 kB\nHugePages_Total: 0\n",
    "proc/pressure/cpu": SOME, "proc/pressure/io": PSI, "proc/pressure/memory": PSI,
}
TRACE = """# tracer: nop
# entries-in-buffer/entries-written: 5/5   #P:2
  new-name-42    [001] ....1  6000000.000000005: binder:binder_transaction_received: transaction=55
  worker-42      [000] ...1.  6000000.000000001: syscalls:sys_enter_ioctl: fd: 3, cmd: 0x40046213, arg: 0xff
  worker-42      [000] ...1.  6000000.000000003: sched_process_exit: comm=worker pid=42 prio=120
  worker-42      [001] ...1.  6000000.000000002: binder_transaction: transaction=55 dest_proc=101 dest_thread=0 flags=0x1 code=0x2
  parent-21 (   21) [000] ...1.  6000000.000000004: sched_process_fork: pid=21 child_pid=42
"""
CPU0 = "entries: 3\noverrun: 0\ncommit overrun: 0\ndropped events: 0\n"
CPU1 = "entries: 2\noverrun: 0\ncommit overrun: 0\ndropped events: 0\n"
EXPORT = {
    "trace": TRACE, "trace_clock": "local global [boot] mono\n",
    "per_cpu/cpu0/stats": CPU0, "per_cpu/cpu1/stats": CPU1,
    "clock.json": json.dumps(dict(source_domain="BOOTTIME", target_domain="MONOTONIC",
                                  offset_ns=-500, error_ns=17)),
}


def write_tree(root, files):
    for name, content in files.items():
        if content is not None:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(content.encode("utf-8"))


def export(root, **changes):
    instance = root / "instances/nmdprobe"
    write_tree(instance, {**EXPORT, **changes})
    return instance


def fixture(root, snapshot=SNAPSHOT, **changes):
    write_tree(root, {"snapshot.json": json.dumps(snapshot), **RESOURCES, **changes})
    return root
