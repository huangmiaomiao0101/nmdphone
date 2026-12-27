import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import CPU0, CPU1, SNAPSHOT, TRACE, export, fixture, write_tree
from ReDroidAudit import collector, diff, live, resources, schema, tracefs_parser

HERE = Path(__file__).resolve().parent
CLI = HERE.parents[1] / "ReDroid-Audit.py"


def find(rows, key, subject=None):
    return next(r for r in rows if r["key"] == key and (not subject or r["subject"] == subject))


def one():
    run = schema.Run("nmdphone", "boot-1")
    run.emit("timeline", "android", "system_server", "service.pid", 42)
    return run.rows[0]


class Offline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def cli(self, code, *args):
        result = subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)], cwd=self.root,
                                capture_output=True, timeout=20)
        self.assertEqual(code, result.returncode, result.stderr)
        return result.stdout

    def save(self, name, rows):
        target = self.root / name
        schema.write_jsonl(target, rows)
        return target


class SchemaTests(Offline):
    def test_exact_fields_and_types(self):
        row = one()
        for key in row:
            partial = row.copy()
            del partial[key]
            with self.subTest(key=key), self.assertRaises(schema.ContractError):
                schema.validate_row(partial)
        invalid = dict(schema_version=[True, 1.0, 2], run_id=["no", 1], device_id=[None],
                       boot_id=[" "], key=["undotted", "a..b"], table=["event"],
                       source=[[]], subject=[None], seq=[1.1, True], unit=[0],
                       status=["OK", "FAIL", "UNKNOWN", "UNSUPPORTED", "NOT_APPLICABLE"],
                       clock_domain=["local"], reason=[False], ts_ns=[2**63, -2**63-1, True],
                       captured_at=["2026-02-29T00:00:00Z", "2026-12-27 01:00:00",
                                    "2026-12-27T00:00:00+08:00"],
                       value=[{"x": float("nan")}, [float("inf")], (1,), {1: "a"}, "\udfff"],
                       evidence_ref=["/abs", "../x", r"a\..\b", r"\\server\share",
                                     "D:/file", "C:foo", "https://example.invalid/x"])
        for key, values in invalid.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(schema.ContractError):
                    schema.validate_row({**row, key: value})
        with self.assertRaises(schema.ContractError):
            schema.validate_row(dict(row, extra=True))
        schema.validate_row(dict(row, captured_at="2026-12-27T00:00:00+00:00",
                                 value={"a": [None, True, -1.5]}, ts_ns=-2**63))

    def test_order_across_tables_devices_and_sources(self):
        row = one()
        alt = dict(row, table="fault", run_id=row["run_id"].upper())
        for seq in (0, 1):
            with self.assertRaises(schema.ContractError):
                schema.validate_rows([row, dict(alt, seq=seq)])
        schema.validate_rows([row, dict(alt, source="other"), dict(alt, device_id="other"),
                              dict(alt, seq=3)])

    def test_roundtrip_and_reject_bad_encoding_or_numbers(self):
        row = dict(one(), value={"a": ["中文", False, None]})
        path = self.save("valid.jsonl", [row])
        data = path.read_bytes()
        self.assertTrue(data.startswith(b"{"))
        self.assertIn("中文".encode(), data)
        self.assertEqual(schema.read_jsonl(path), [row])
        for idx, bad in enumerate([b"\xef\xbb\xbf" + data, b"\xff", data + b"\n",
                                   data + data, data.replace(b"false", b"NaN"),
                                   data.replace(b"false", b"1e9999"),
                                   data.replace(b'"a":', b'"a":1,"a":')]):
            bad_path = self.root / str(idx)
            bad_path.write_bytes(bad)
            with self.assertRaises(schema.ContractError):
                schema.read_jsonl(bad_path)
        with self.assertRaises(FileExistsError):
            schema.write_jsonl(path, [row])
        self.assertEqual(path.read_bytes(), data)

    def test_no_unsafe_paths(self):
        for path in ("//server/share/file", r"\\server\share\file"):
            with self.assertRaises(schema.PrerequisiteError):
                schema.local_path(path)
        if sys.platform == "linux":
            with self.assertRaises(schema.PrerequisiteError):
                schema.local_path("/sys/kernel/tracing/instances/nmdprobe")


class CollectionTests(Offline):
    def test_normal_no_subprocess_and_no_private_fields(self):
        snapshot = copy.deepcopy(SNAPSHOT)
        snapshot.update(notifications=["PRIVATE"], account="PRIVATE")
        snapshot["wifi"]["ssid"] = "PRIVATE"
        snapshot["network"]["url"] = "https://PRIVATE"
        fixture(self.root, snapshot)
        export(self.root)
        with patch("subprocess.run", side_effect=AssertionError("unexpected process")):
            rows = collector.collect(self.root)
        self.assertEqual(set(schema.TABLES), {r["table"] for r in rows})
        self.assertTrue(set(collector.METRICS) | diff.TRACE | diff.RESOURCE <= {r["key"] for r in rows})
        self.assertTrue(all(r["status"] == "PASS" for r in rows))
        self.assertNotIn("PRIVATE", json.dumps(rows))
        self.assertEqual(diff.compare(rows, rows).code, 0)
        self.assertEqual(find(rows, "battery.current_ua")["value"], -85000)
        self.assertEqual(find(rows, "network.transports")["value"], ["WIFI"])

    def test_missing_and_untrusted_fields_are_not_zero(self):
        snapshot = copy.deepcopy(SNAPSHOT)
        del snapshot["battery"]["current_ua"]
        snapshot["network"].update(interface="https://PRIVATE", transports=["PRIVATE"])
        snapshot["wifi"]["enabled"] = 1
        fixture(self.root, snapshot, **{"cgroup/memory.events": "oom 1\n",
                                       "cgroup/memory.current": None, "cgroup/cpu.stat": "bad"})
        rows = collector.collect(self.root)
        for key in ("battery.current_ua", "network.interface", "network.transports", "wifi.enabled",
                    "memory.oom_kill", "memory.current_bytes", "cpu.stat"):
            r = find(rows, key)
            self.assertIsNone(r["value"])
            self.assertEqual(r["status"], "UNKNOWN")
            self.assertTrue(r["reason"])
        self.assertEqual(diff.assess(rows).code, 2)
        self.assertNotIn("PRIVATE", json.dumps(rows))

    def test_resources(self):
        rows = collector.collect(fixture(self.root))
        self.assertEqual(find(rows, "cpu.allowed_count")["value"], 5)
        self.assertEqual(find(rows, "memory.current_bytes")["value"], 6039797760)
        self.assertEqual(find(rows, "memory.peak_bytes")["value"], 6979321856)
        self.assertEqual(find(rows, "memory.events")["value"]["max"], 4)
        self.assertEqual(find(rows, "memory.oom_kill")["value"], 0)
        self.assertEqual(find(rows, "cpu.stat")["value"]["usage_usec"], 120000000)
        self.assertEqual(find(rows, "memory.pressure")["value"]["full"]["total"], 17)
        self.assertEqual(find(rows, "proc.pressure.io")["value"]["some"]["avg10"], 1.25)
        self.assertNotIn("full", find(rows, "proc.pressure.cpu")["value"])
        self.assertEqual(find(rows, "proc.meminfo")["value"]["bytes"]["MemTotal"], 2**33)
        self.assertEqual(resources.parse_cpuset("1,1-2,5"), {1, 2, 5})
        for bad in ("", "0-", "-1", "3-2", "1,,3"):
            with self.assertRaises(ValueError):
                resources.parse_cpuset(bad)
        with self.assertRaises(ValueError):
            resources.parse_pressure("some avg10=nan avg60=0 avg300=0 total=0", cpu=True)

    def test_live_decoders_and_gate_only_with_mocks(self):
        data = live._battery("Current Battery Service state:\n  level: 67\n scale: 100\n"
                             " Max charging current: 999\n Charge counter: 12\n UPDATES STOPPED")
        self.assertEqual(data, dict(level_pct=67, charge_counter_uah=12, updates_stopped=True))
        self.assertEqual(live._network("enabled 1\nassociated 0\ntransports WIFI|VPN\ndns_count 2"),
                         dict(enabled=True, associated=False, transports=["WIFI", "VPN"], dns_count=2))
        with patch("subprocess.run", side_effect=AssertionError("must not execute")):
            for kwargs in ({}, {"live": True}, {"init_pid": 20}):
                with self.assertRaises(schema.PrerequisiteError):
                    collector.collect(**kwargs)
            with self.assertRaises(KeyError):
                live._query(123, "start")
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"nmdphone")) as mock:
            self.assertEqual(live._query(123, "identity"), "nmdphone")
            self.assertEqual(mock.call_args.args[0][-2:], ["/system/bin/getprop", "ro.boot.maord"])
            self.assertNotIn("shell", mock.call_args.kwargs)

    def test_simulated_linux_proc_and_whitelist(self):
        fixture(self.root)
        stat = "1 (fake ) init) S " + "0 " * 18 + "123 0 0\n"
        write_tree(self.root / "proc", {
            "72/status": "NSpid:\t72\t1\n", "72/stat": stat, "72/cgroup": "0::/cgroup\n",
            "sys/kernel/random/boot_id": "boot-1\n", "72/root/proc/83/stat": stat,
            "72/root/proc/27/stat": stat,
        })
        answers = dict(identity="nmdphone", system_server="83", surfaceflinger="27",
                       wifi="enabled 1\nassociated 1",
                       network="default_net_id 100\ntransports WIFI\ninterface wlan0\nvalidated 1\ndns_count 2",
                       battery="Current Battery Service state:\nlevel: 88\nscale: 100\nhealth: 2\n"
                               "status: 3\nCharge counter: 1\nCurrent now: -4\nvoltage: 3900\ntemperature: 281")
        paths = {"/proc": self.root / "proc", "/sys/fs/cgroup": self.root}
        with patch.object(live, "sys", platform="linux"), \
                patch.object(live, "Path", side_effect=lambda p: paths.get(p, Path(p))), \
                patch.object(live, "_query", side_effect=lambda pid, key: answers[key]), \
                patch("subprocess.run", side_effect=AssertionError("no real process")):
            rows = collector.collect(live=True, init_pid=72)
            self.assertEqual(diff.assess(rows).code, 0)
            self.assertEqual(find(rows, "service.start_ticks")["value"], 123)
            self.assertEqual(find(rows, "memory.current_bytes")["value"], 6039797760)
            answers["identity"] = "other"
            selected = collector.collect(live=True, init_pid=72, device_id="other")
            self.assertEqual({row["device_id"] for row in selected}, {"other"})
            with self.assertRaises(schema.PrerequisiteError):
                collector.collect(live=True, init_pid=72)


class TraceTests(Offline):
    def parse(self, name="trace", **changes):
        instance = export(self.root / name, **changes)
        run = schema.Run("nmdphone", "boot-1")
        tracefs_parser.parse_trace(instance, run)
        schema.validate_rows(run.rows)
        return run.rows

    def test_reorder_lifetime_and_clock_error(self):
        rows = self.parse()
        self.assertIs(find(rows, "trace.complete")["value"], True)
        events = [r for r in rows if r["table"] == "timeline"]
        self.assertEqual([r["ts_ns"] for r in events], list(range(6000000000000001, 6000000000000006)))
        self.assertEqual(events[0]["value"]["fields"]["cmd"], 0x40046213)
        self.assertEqual(events[1]["value"]["fields"]["dest_proc"], 101)
        self.assertEqual(events[1]["clock_domain"], "BOOTTIME")
        last = events[-1]["value"]
        self.assertEqual(last["generation"], 2)
        self.assertTrue(last["pid_reused"])
        self.assertEqual(last["aligned_ts_ns"], 6000000000000005 - 500)
        self.assertEqual(last["clock_error_ns"], 17)

    def test_tick_reuse_rename_and_no_raw_syscall_arguments(self):
        raw = """#P:1
x-3 [000] 1.1: sys_openat(filename: "https://PRIVATE?id=999&pid=8", start_ticks=10)
y-3 [000] 1.2: sys_openat -> 0x1 start_ticks=10
x-3 [000] 1.3: binder_transaction: transaction=2 start_ticks=20
"""
        rows = self.parse(trace=raw, **{"per_cpu/cpu1/stats": None, "clock.json": None})
        self.assertTrue(find(rows, "trace.complete")["value"])
        self.assertNotIn("PRIVATE", json.dumps(rows))
        self.assertEqual(rows[0]["value"]["fields"], {"start_ticks": 10})
        self.assertEqual(rows[1]["value"]["fields"]["ret"], 1)
        self.assertEqual([r["value"]["generation"] for r in rows[:3]], [1, 1, 2])

    def test_sparse_cpu_inventory_and_raw_syscalls(self):
        raw = """x-3 [001] 1.1: raw_syscalls:sys_enter: NR 16 (1,2,3)
x-3 [003] 1.2: raw_syscalls:sys_exit: NR 16 = -2
"""
        stats = "entries: 1\noverrun: 0\ndropped events: 0\n"
        rows = self.parse(trace=raw, cpus="1,3", trace_clock="[mono]", **{
            "clock.json": None, "per_cpu/cpu0/stats": None,
            "per_cpu/cpu1/stats": stats, "per_cpu/cpu3/stats": stats})
        self.assertTrue(find(rows, "trace.complete")["value"])
        self.assertEqual(rows[0]["clock_domain"], "MONOTONIC")
        self.assertEqual(rows[1]["value"]["fields"], {"nr": 16, "ret": -2})

    def test_loss_stats_totals(self):
        rows = self.parse(**{"per_cpu/cpu0/stats": CPU0.replace("overrun: 0", "overrun: 6", 1),
                             "per_cpu/cpu1/stats": CPU1.replace("dropped events: 0", "dropped_events: 7")})
        self.assertEqual(find(rows, "trace.overrun", "cpu0")["value"], 6)
        self.assertEqual(find(rows, "trace.overrun", "nmdprobe")["value"], 6)
        self.assertEqual(find(rows, "trace.dropped_events", "nmdprobe")["value"], 7)
        self.assertIs(find(rows, "trace.complete")["value"], False)
        self.assertEqual(diff.assess(rows).code, 2)

    def test_missing_or_truncated_is_incomplete(self):
        cases = [{"per_cpu/cpu1/stats": None}, {"per_cpu/cpu0/stats": "overrun: 0"},
                 {"per_cpu/cpu1/stats": CPU1.replace("commit overrun: 0", "commit overrun: 1")},
                 {"trace": TRACE + "CPU:1 [LOST 2 EVENTS]\n"}, {"trace": None},
                 {"trace_clock": "local"}, {"clock.json": '{"offset_ns":0}'},
                 {"trace": TRACE.replace("5/5", "5/6")}, {"trace": TRACE.replace("#P:2", "#P:3")}]
        for i, changes in enumerate(cases):
            with self.subTest(i=i):
                rows = self.parse(str(i), **changes)
                self.assertIs(find(rows, "trace.complete")["value"], False)
                self.assertEqual(diff.assess(rows).code, 2)
                if i in (0, 1, 8):
                    self.assertIsNone(find(rows, "trace.dropped_events", "nmdprobe")["value"])


class DiffTests(Offline):
    def test_cli_roundtrip(self):
        fixture(self.root)
        export(self.root)
        base = self.root / "baseline.jsonl"
        new = self.root / "current.jsonl"
        for path in (base, new):
            self.cli(0, "collect", "--fixture", self.root, "-o", path)
            self.cli(0, "validate", path)
        self.assertNotEqual(schema.read_jsonl(base)[0]["run_id"], schema.read_jsonl(new)[0]["run_id"])
        report = self.root / "report.md"
        self.cli(0, "diff", base, new, "--report", report)
        text = report.read_text(encoding="utf-8")
        self.assertIn("未发现变化", text)
        for table in schema.TABLES:
            self.assertIn("| " + table + " |", text)
        original = base.read_bytes()
        self.cli(4, "diff", base, new, "-o", base)
        self.assertEqual(base.read_bytes(), original)

    def test_cli_trace_and_incomplete_snapshot(self):
        fixture(self.root, **{"cgroup/memory.peak": None})
        missing = self.root / "missing.jsonl"
        self.cli(2, "collect", "--fixture", self.root, "-o", missing)
        self.cli(2, "validate", missing)
        export(self.root, **{"per_cpu/cpu1/stats": None})
        data = self.cli(2, "parse-trace", self.root, "--boot-id", "boot-1")
        self.assertIs(json.loads(data.splitlines()[-1])["value"], False)
        instance = export(self.root / "complete")
        path = self.root / "trace.jsonl"
        self.cli(0, "parse-trace", instance, "--boot-id", "boot-1", "-o", path)
        self.cli(0, "validate", path)

    def test_cli_offline_and_no_live_fallback(self):
        fixture(self.root, {"online": False})
        self.assertEqual(self.cli(4, "collect", "--fixture", self.root), b"")
        self.cli(4, "collect")
        self.cli(4, "collect", "--fixture", self.root / "absent")
        self.cli(4, "collect", "--li")
        self.cli(4, "collect", "--fixture", self.root, "--live")
        self.cli(4, "validate", self.root / "absent")

    def test_cli_priority_and_version(self):
        rows = collector.collect(fixture(self.root))
        base = self.save("base", rows)
        bad = self.root / "wrong-version"
        bad.write_text(json.dumps(dict(one(), schema_version=2)), encoding="utf-8")
        self.cli(3, "validate", bad)
        offline = self.save("offline", [dict(one(), key="device.online", value=False,
                                           status="FAIL", reason="offline")])
        self.cli(4, "diff", offline, bad)
        self.cli(4, "diff", bad, offline)
        self.cli(4, "diff", bad, self.root / "absent")
        mixed = self.root / "mixed"
        mixed.write_bytes(bad.read_bytes() + b"\n" + offline.read_bytes())
        self.cli(4, "validate", mixed)
        self.cli(4, "diff", mixed, base)
        with self.assertRaises(schema.ContractError):
            schema.read_jsonl(mixed)
        find(rows, "memory.oom_kill")["value"] = 2
        find(rows, "service.pid", "surfaceflinger")["value"] += 1
        find(rows, "battery.current_ua").update(status="UNKNOWN", reason="not available", value=None)
        changed = self.save("changed", rows)
        self.cli(3, "diff", bad, changed)
        text = self.cli(1, "diff", base, changed).decode("utf-8")
        self.assertIn("OOM kill 增加 2", text)
        self.assertIn("核心服务重启", text)
        self.assertIn("证据不完整", text)
        self.assertEqual(diff.exit_code(2, 0, 1, 3, 4), 4)

    def test_diff_missing_key_vs_missing_contract_field(self):
        rows = collector.collect(fixture(self.root))
        for table in schema.TABLES:
            with self.subTest(table=table):
                partial = [r for r in rows if r["table"] != table]
                self.assertEqual(diff.compare(rows, partial).code, 2)
        broken = copy.deepcopy(rows)
        del broken[0]["unit"]
        self.assertEqual(diff.compare(rows, broken).code, 3)
        self.assertEqual(diff.compare([], []).code, 2)
        self.assertEqual(diff.compare(rows, [dict(r, device_id="other") for r in rows]).code, 4)

    def test_restarts_oom_counter_reset_and_new_boot(self):
        rows = collector.collect(fixture(self.root))
        for key, subject, value, code in (("service.start_ticks", "system_server", 132, 1),
                                         ("service.pid", "surfaceflinger", 28, 1),
                                         ("memory.oom_kill", "cgroup", 1, 1),
                                         ("memory.current_bytes", "cgroup", 301111, 0),
                                         ("network.validated", "network", False, 1),
                                         ("network.transports", "network", ["ETHERNET"], 1),
                                         ("battery.updates_stopped", "battery", True, 1),
                                         ("battery.level_pct", "battery", 57, 0)):
            changed = copy.deepcopy(rows)
            find(changed, key, subject)["value"] = value
            with self.subTest(key=key):
                self.assertEqual(diff.compare(rows, changed).code, code)
        find(rows, "memory.oom_kill")["value"] = 23
        self.assertEqual(diff.compare(rows, rows).code, 0)
        new = copy.deepcopy(rows)
        find(new, "memory.oom_kill")["value"] = 7
        self.assertEqual(diff.compare(rows, new).code, 2)
        find(new, "service.pid")["value"] = 999
        self.assertEqual(diff.compare(rows, [dict(r, boot_id="boot-2") for r in new]).code, 2)

    def test_transient_restart_and_explicit_fail(self):
        row = one()
        samples = [row, dict(row, seq=2, value=200), dict(row, seq=3)]
        self.assertEqual(diff.compare([row], samples).code, 1)
        failure = dict(row, key="fault.crash", table="fault", status="FAIL", reason="crash")
        self.assertEqual(diff.compare([row], [failure]).code, 1)
        self.assertEqual(diff.compare([row], [dict(row, unit="bytes")]).code, 3)
