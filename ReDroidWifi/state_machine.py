"""One M0 capability stream plus out-of-band cross-layer diagnostics."""

from datetime import datetime, timezone
import re
from uuid import uuid4

from . import aggregate, status_code, worst_exit
from .inventory import validate_keys
from .parsers import parse_wifi, parse_connectivity, parse_routes


def _check_routes(net, routes, report):
    if not routes.observed or not net.interface:
        report("ROUTE_UNKNOWN", "UNKNOWN")
        return
    candidates = [r for r in routes.defaults if r[2] == net.interface]
    if not candidates:
        report("DEFAULT_ROUTE_MISMATCH" if routes.defaults else "DEFAULT_ROUTE_MISSING",
               "FAIL", "network.interface")
    elif net.defaults == ():
        report("LP_DEFAULT_MISSING", "FAIL", "network.interface")
    elif net.defaults:
        for version, via, dev in net.defaults:
            if (dev and dev != net.interface) or (version, via, net.interface) not in candidates:
                report("LP_ROUTE_MISMATCH", "FAIL", "network.interface")
                break


def _check(wifi, conn, routes):
    net = conn.default
    diagnostics = []

    def report(code, status="FAIL", *keys):
        diagnostics.append({"code": code, "status": status, "keys": list(keys)})

    physical = [n for n in conn.networks.values() if n.has("WIFI") and not n.has("VPN")]
    if (physical or conn.unscoped_wifi) and wifi.enabled is False:
        report("WIFI_DISABLED_WITH_TRANSPORT", "FAIL", "wifi.enabled",
               *(["network.transports"] if net in physical else []))
    elif physical and wifi.associated is False:
        report("WIFI_UNASSOCIATED_WITH_TRANSPORT", "FAIL", "wifi.associated")
    if wifi.enabled is False and wifi.associated:
        report("WIFI_DISABLED_BUT_ASSOCIATED", "FAIL", "wifi.associated")
    if wifi.associated:
        addresses = [n.has_ip for n in physical if n.has_ip is not None]
        has_ip = any(addresses) if addresses else wifi.has_ip
        if wifi.ip_failed or (has_ip is False and not wifi.obtaining):
            report("WIFI_IP_FAILED", "FAIL", "wifi.associated")
        elif not physical or wifi.obtaining:
            report("WIFI_IP_PENDING", "UNKNOWN")
        elif has_ip is None:
            report("WIFI_IP_UNKNOWN", "UNKNOWN")
    if not conn.known:
        report("DEFAULT_UNKNOWN", "UNKNOWN")
    elif conn.default_id is not None and net is None:
        report("DEFAULT_AGENT_MISSING", "UNKNOWN")
    if net:
        if net in physical and net.interface == "eth0":
            report("WIFI_ON_MANAGEMENT_INTERFACE", "FAIL", "network.interface")
        # A VPN can be split tunnel and can inherit DNS and underlying transports.
        # Its Android policy route is not required to be a Linux main-table default.
        if net.transports and not net.has("VPN"):
            if net.dns_count == 0:
                report("DNS_MISSING", "FAIL", "network.dns_count")
            _check_routes(net, routes, report)
    if routes.management is False:
        report("ADB_ETH0_ROUTE_LOST")
    elif routes.management is None:
        report("ADB_ETH0_UNKNOWN", "UNKNOWN")
    return diagnostics


def _phase(wifi, conn, diagnostics):
    if any(d["code"] == "WIFI_IP_FAILED" for d in diagnostics):
        return "IP_FAILED"
    if wifi.enabled is False:
        return "DISABLED"
    if wifi.associated is False:
        return "DISCONNECTED"
    if wifi.associated is None:
        return "UNKNOWN"
    if any(d["code"] in ("WIFI_IP_PENDING", "WIFI_IP_UNKNOWN") for d in diagnostics):
        return "PROVISIONING"
    if conn.default and conn.default.has("WIFI") and not conn.default.has("VPN"):
        return "VALIDATED" if conn.default.validated else "CONNECTED"
    return "ASSOCIATED"


def _transition(previous, wifi, conn, had_connection):
    events = []
    if previous is None:
        return events
    old_wifi, old_conn = previous
    if old_conn.known and conn.known and old_conn.default_id != conn.default_id:
        if conn.default_id is None:
            events.append("DEFAULT_LOST")
        elif old_conn.default_id is None:
            events.append("DEFAULT_ACQUIRED")
        else:
            events.append("DEFAULT_SWITCH")
    if old_wifi.associated and wifi.associated is False:
        events.append("WIFI_DISCONNECTED")
    elif old_wifi.associated is False and wifi.associated:
        events.append("WIFI_RECONNECTED" if had_connection else "WIFI_ASSOCIATED")
    return events


def _values(wifi, conn):
    net = conn.default
    return {
        "wifi.enabled": wifi.enabled,
        "wifi.associated": wifi.associated,
        "network.default_net_id": conn.default_id,
        "network.transports": list(net.transports) if net and net.transports else None,
        "network.interface": net.interface if net else None,
        "network.validated": net.validated if net else None,
        "network.dns_count": net.dns_count if net else None,
    }


def _observation(key, value, conn, diagnostics):
    errors = [d["code"] for d in diagnostics if key in d["keys"] and d["status"] == "FAIL"]
    if errors:
        return "FAIL", ",".join(errors)
    if value is not None:
        return "PASS", None
    if key.startswith("network.") and conn.known and conn.default_id is None:
        return "NOT_APPLICABLE", "NO_DEFAULT_NETWORK"
    return "UNKNOWN", "MISSING_OR_UNPARSED"


def _validate_frame(frame):
    validate_keys(frame, ("wifi", "connectivity", "route", "adb_peer", "ts_ns", "captured_at"), "frame")
    if not all(isinstance(frame.get(k), str) for k in ("wifi", "connectivity", "route")):
        raise ValueError("wifi, connectivity and route texts required")
    ts = frame.get("ts_ns")
    if ts is not None and (type(ts) is not int or not 0 <= ts < 2**63):
        raise ValueError("invalid BOOTTIME")
    if "adb_peer" in frame and not isinstance(frame["adb_peer"], str):
        raise ValueError("invalid peer")
    if "captured_at" in frame:
        stamp = frame["captured_at"]
        if not isinstance(stamp, str) or not re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)", stamp):
            raise ValueError("expected UTC timestamp")
        datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S")


def check_state(frames, *, device_id="nmdphone", boot_id="unknown", adb_peer=None):
    """Frames in acquisition order from one boot. No host probes or inferred clock values."""
    if isinstance(frames, dict):
        frames = [frames]
    if not isinstance(frames, list) or not frames:
        raise ValueError("non-empty frame sequence required")
    for name in (device_id, boot_id):
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", name):
            raise ValueError("invalid device/boot label")
    run_id = str(uuid4())
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    records, samples = [], []
    previous, last_ts, had_connection = None, None, False
    for index, frame in enumerate(frames):
        _validate_frame(frame)
        ts = frame.get("ts_ns")
        if ts is not None:
            if last_ts is not None and ts <= last_ts:
                raise ValueError("non-increasing BOOTTIME")
            last_ts = ts
        wifi = parse_wifi(frame["wifi"])
        conn = parse_connectivity(frame["connectivity"])
        routes = parse_routes(frame["route"], adb_peer or frame.get("adb_peer"))
        diagnostics = _check(wifi, conn, routes)
        events = _transition(previous, wifi, conn, had_connection)
        values = _values(wifi, conn)
        statuses = [d["status"] for d in diagnostics]
        for key, value in values.items():
            status, reason = _observation(key, value, conn, diagnostics)
            statuses.append(status)
            records.append(dict(
                schema_version=1, table="capability", run_id=run_id, device_id=device_id,
                boot_id=boot_id, seq=len(records) + 1, source="android",
                captured_at=frame.get("captured_at", now),
                clock_domain="BOOTTIME" if ts is not None else "UNKNOWN", ts_ns=ts,
                subject=key.split(".")[0], key=key, value=value,
                unit="count" if key == "network.dns_count" else None,
                status=status, reason=reason, evidence_ref=None))
        samples.append({"index": index, "status": aggregate(statuses),
                        "phase": _phase(wifi, conn, diagnostics), "default_net_id": conn.default_id,
                        "eth0_management": routes.management, "events": events, "diagnostics": diagnostics})
        previous = wifi, conn
        had_connection |= wifi.associated is True
    return {"records": records, "samples": samples,
            "status": aggregate(s["status"] for s in samples),
            "exit_code": worst_exit(status_code(s["status"]) for s in samples)}
