"""Monotone evidence gates. This module describes decisions and never performs them."""

from . import aggregate, status_code, worst_exit
from .inventory import analyze, validate_keys
from .state_machine import check_state

REQUIRED = {
    "G0": (),
    "G1": ("module_abi", "two_phys", "same_netgroup", "netns_isolated",
           "ap_scan", "adb_reachable", "rollback_ready"),
    "G2": ("supplicant_abi", "vintf_compatible", "init_selinux", "sta_hal_ready",
           "native_framework", "android_scan", "associated"),
    "G3": ("dhcp", "dns_resolves", "policy_route", "adb_during_switch"),
    "G4": ("vpn_overlay", "disconnect_recovery", "adb_during_recovery"),
    "G5": ("cold_boot", "soak", "no_service_restarts", "rollback_rehearsed"),
}
ROLLBACK = {
    "G0": "Stop before staging. Complete the read-only census.",
    "G1": "Restore management access. Release only the test AP, radios and namespace.",
    "G2": "Revert the staged vendor image and init/VINTF configuration as one unit.",
    "G3": "Restore saved policy rules, routes and DNS, then recheck ADB.",
    "G4": "Stop fault injection and restore the last stable network configuration.",
    "G5": "Stop promotion and restore the verified pre-trial image and network snapshot.",
}
INCIDENTS = ("adb_lost", "management_leak", "boot_loop", "service_crash", "host_network_changed")


def _truth(value):
    if value is None:
        return "UNKNOWN"
    if type(value) is not bool:
        raise ValueError("evidence must be true, false or null")
    return "PASS" if value else "FAIL"


def _inventory_checks(snapshot, checks):
    kernel = snapshot["kernel"]
    g1 = {}
    for key in ("CONFIG_CFG80211", "CONFIG_MAC80211", "CONFIG_MAC80211_HWSIM"):
        value = kernel.get(key)
        g1[key] = None if value is None else value in ("y", "m")
    g1["interfaces.eth0"] = snapshot["interfaces"]["eth0"]
    g2 = {}
    for layer, keys in {
        "image": ("wifi_apex", "tethering_apex", "wificond", "wifi_feature", "wpa_supplicant"),
        "services": ("wifi", "wificond", "supplicant_hal"),
        "interfaces": ("wlan0", "nl80211"),
        "vintf": ("supplicant_hal",),
        "init_rc": ("wpa_supplicant",),
    }.items():
        for key in keys:
            g2[layer + "." + key] = snapshot[layer][key]
    # Vendor HAL can be absent for STA. A partially integrated provider is unsafe.
    vendor = [snapshot[layer]["wifi_hal"] for layer in ("image", "services", "vintf", "init_rc")]
    g2["vendor_hal_consistent"] = None if None in vendor else len(set(vendor)) == 1
    if not any(vendor):
        g2["sta_without_vendor_hal_verified"] = checks.get("sta_without_vendor_hal_verified")
    return g1, g2


def _frame_checks(frames):
    g3 = {"validated_wifi_default": None}
    g4 = {"switch_observed": None, "reconnect_observed": None, "sequence_consistent": None}
    if frames is None:
        return g3, g4, []
    result = check_state(frames)
    samples = result["samples"]
    final = samples[-1]
    g3["validated_wifi_default"] = (None if final["status"] == "UNKNOWN"
                                     else final["status"] == "PASS" and final["phase"] == "VALIDATED")
    if len(samples) > 1:
        events = {event for s in samples for event in s["events"]}
        g4["switch_observed"] = "DEFAULT_SWITCH" in events
        g4["reconnect_observed"] = "WIFI_RECONNECTED" in events
        g4["sequence_consistent"] = {"PASS": True, "FAIL": False}.get(result["status"])
    triggers = sorted({d["code"] for s in samples for d in s["diagnostics"] if d["status"] == "FAIL"})
    return g3, g4, triggers


def gate_report(data=None, through="G5"):
    """Evaluate only the requested prefix. A blocked successor cannot claim PASS."""
    data = {} if data is None else data
    validate_keys(data, ("inventory", "checks", "frames", "incidents"), "gate input")
    if through not in REQUIRED:
        raise ValueError("invalid gate")
    if "inventory" in data and not isinstance(data["inventory"], dict):
        raise ValueError("invalid inventory")
    inventory = analyze(data.get("inventory"))
    checks, incidents = data.get("checks", {}), data.get("incidents", {})
    validate_keys(checks, {"sta_without_vendor_hal_verified"}.union(*REQUIRED.values()), "checks")
    validate_keys(incidents, INCIDENTS, "incidents")
    for value in (*checks.values(), *incidents.values()):
        _truth(value)

    g1, g2 = _inventory_checks(inventory["snapshot"], checks)
    g3, g4, triggers = _frame_checks(data.get("frames"))
    triggers.extend(k for k, value in incidents.items() if value)
    extra = {"G1": g1, "G2": g2, "G3": g3, "G4": g4}
    gates = []
    blocked_by = None
    for name, fields in REQUIRED.items():
        facts = {k: _truth(checks.get(k)) for k in fields}
        facts.update({k: _truth(v) for k, v in extra.get(name, {}).items()})
        if name == "G0":
            facts = {"inventory_complete": inventory["status"]}
        failed = [key for key, value in facts.items() if value == "FAIL"]
        unknown = [key for key, value in facts.items() if value == "UNKNOWN"]
        status = aggregate(facts.values()) if blocked_by is None else "NOT_APPLICABLE"
        gates.append({"gate": name, "status": status, "blocked_by": blocked_by,
                      "failed": failed, "unknown": unknown, "rollback_if_failed": ROLLBACK[name]})
        if status == "FAIL":
            triggers.extend(name + "." + key for key in failed)
        if status != "PASS" and blocked_by is None:
            blocked_by = name
        if name == through:
            break
    status = "FAIL" if triggers else aggregate(g["status"] for g in gates)
    return {"through": through, "status": status, "gates": gates,
            "missing": inventory["missing"], "unobserved": inventory["unknown"],
            "first_blocker": blocked_by, "rollback_required": bool(triggers),
            "rollback_reasons": triggers, "advance": status == "PASS",
            "exit_code": worst_exit([status_code(status)] + [status_code(g["status"]) for g in gates])}
