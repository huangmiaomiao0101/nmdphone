import json
from pathlib import Path
import unittest
from uuid import UUID

from ReDroidWifi import STATUSES, worst_exit
from ReDroidWifi.state_machine import check_state

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / (name + ".json")).read_text(encoding="utf-8"))


def codes(result):
    return {d["code"] for s in result["samples"] for d in s["diagnostics"]}


def values(result):
    return {row["key"]: row["value"] for row in result["records"]}


class StateTests(unittest.TestCase):
    def test_split_brain(self):
        result = check_state(fixture("split"))
        self.assertEqual(result["exit_code"], 1)
        self.assertEqual(codes(result), {"WIFI_DISABLED_WITH_TRANSPORT", "WIFI_ON_MANAGEMENT_INTERFACE"})
        self.assertIs(values(result)["wifi.enabled"], False)
        self.assertEqual(values(result)["network.transports"], ["WIFI"])

    def test_dhcp_failure_without_default_network(self):
        result = check_state(fixture("dhcp"))
        self.assertEqual(result["samples"][0]["phase"], "IP_FAILED")
        self.assertIs(values(result)["wifi.associated"], True)
        self.assertEqual(codes(result), {"WIFI_IP_FAILED"})
        self.assertEqual(result["exit_code"], 1)

    def test_no_global_ip(self):
        for ips in ("", "fe80::8/64", "169.254.10.20/16", "0.0.0.0/0"):
            frame = fixture("sequence")[0]
            frame["connectivity"] = frame["connectivity"].replace("192.0.2.8/24", ips)
            self.assertIn("WIFI_IP_FAILED", codes(check_state(frame)))

    def test_provisioning_is_not_failure(self):
        frame = fixture("dhcp")
        frame["wifi"] = "Wi-Fi is enabled\ncurState=ObtainingIpState"
        result = check_state(frame)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(codes(result), {"WIFI_IP_PENDING"})

    def test_compact_split_does_not_invent_netid(self):
        frame = fixture("split")
        frame.update(wifi="DisabledState", connectivity="NetworkCapabilities: TRANSPORT_WIFI")
        result = check_state(frame)
        self.assertIn("WIFI_DISABLED_WITH_TRANSPORT", codes(result))
        self.assertIsNone(values(result)["network.default_net_id"])

    def test_wifi_link_properties_when_no_agent(self):
        frame = fixture("dhcp")
        frame["wifi"] = "curState=StaEnabledState\ncurState=L3ConnectedState\nmLinkProperties {LinkAddresses: []}"
        self.assertIn("WIFI_IP_FAILED", codes(check_state(frame)))
        frame["wifi"] = "mWifiInfo Supplicant state: COMPLETED\nmDhcpResults=null"
        self.assertIn("WIFI_IP_FAILED", codes(check_state(frame)))

    def test_zero_dns_on_default_only(self):
        result = check_state(fixture("dns"))
        self.assertEqual(codes(result), {"DNS_MISSING"})
        self.assertEqual(values(result)["network.dns_count"], 0)
        self.assertEqual(result["exit_code"], 1)

    def test_unreadable_dns_is_not_an_empty_list(self):
        frame = fixture("dns")
        frame["connectivity"] = frame["connectivity"].replace("DnsAddresses: []", "DnsAddresses: [<masked>]")
        result = check_state(frame)
        self.assertIsNone(values(result)["network.dns_count"])
        self.assertEqual(result["exit_code"], 2)
        self.assertNotIn("DNS_MISSING", codes(result))

    def test_route_next_hop_and_interface(self):
        self.assertEqual(codes(check_state(fixture("route"))), {"LP_ROUTE_MISMATCH"})
        frame = fixture("sequence")[0]
        frame["route"] = frame["route"].replace("dev wlan0", "dev eth1")
        self.assertIn("DEFAULT_ROUTE_MISMATCH", codes(check_state(frame)))
        frame["route"] = frame["route"].splitlines()[-1]
        self.assertIn("DEFAULT_ROUTE_MISSING", codes(check_state(frame)))

    def test_sequence(self):
        result = check_state(fixture("sequence"))
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual([s["default_net_id"] for s in result["samples"]], [101, 99, None, 104])
        self.assertEqual([s["events"] for s in result["samples"]],
                         [[], ["DEFAULT_SWITCH", "WIFI_DISCONNECTED"], ["DEFAULT_LOST"],
                          ["DEFAULT_ACQUIRED", "WIFI_RECONNECTED"]])
        self.assertTrue(all(r["status"] == "NOT_APPLICABLE" for r in result["records"][16:21]))

    def test_no_transition_across_unknown_sample(self):
        frame = fixture("sequence")[0]
        result = check_state([frame, dict(wifi="", connectivity="", route=""), fixture("sequence")[2]])
        self.assertEqual(result["exit_code"], 2)
        self.assertFalse(any(s["events"] for s in result["samples"]))

    def test_vpn_and_multiple_networks(self):
        result = check_state(fixture("vpn"))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(values(result)["network.transports"], ["VPN", "WIFI"])
        self.assertEqual(values(result)["network.interface"], "tun0")
        self.assertEqual(values(result)["network.dns_count"], 0)
        self.assertFalse(codes(result))
        frame = fixture("vpn")
        frame["connectivity"] = frame["connectivity"].replace("network: 120", "network: 101")
        self.assertEqual(check_state(frame)["status"], "PASS")

    def test_disabled_wifi_vpn_inheritance_vs_actual_agent(self):
        frame = fixture("vpn")
        frame["wifi"] = "curState=DisabledState"
        self.assertIn("WIFI_DISABLED_WITH_TRANSPORT", codes(check_state(frame)))
        frame["connectivity"] = frame["connectivity"].split("NetworkAgentInfo{network{101}")[0]
        self.assertEqual(check_state(frame)["status"], "PASS")

    def test_management_link_down_or_wrong_peer(self):
        result = check_state(fixture("adb"))
        self.assertEqual(codes(result), {"ADB_ETH0_ROUTE_LOST"})
        self.assertEqual(result["exit_code"], 1)
        frame = fixture("sequence")[0]
        self.assertIn("ADB_ETH0_ROUTE_LOST", codes(check_state(frame, adb_peer="10.0.0.1")))
        frame["route"] += "\n172.20.0.1 dev tun0"
        self.assertIn("ADB_ETH0_ROUTE_LOST", codes(check_state(frame)))

    def test_history_and_request_do_not_advertise_wifi(self):
        frame = fixture("sequence")[1]
        frame["wifi"] = "Wi-Fi is disabled\nrec[2]: origState=ConnectedState\ncurState=DisabledState"
        frame["connectivity"] += "\nNetworkAgentInfo{network{999} nc{[ Transports: WIFI ]}}"
        result = check_state(frame)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(values(result)["network.transports"], ["CELLULAR"])

    def test_missing_agent_never_borrows_secondary(self):
        frame = fixture("sequence")[0]
        frame["connectivity"] = frame["connectivity"].replace("network: 101", "network: 404")
        result = check_state(frame)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertIsNone(values(result)["network.interface"])

    def test_ipv6_and_multiline_agent(self):
        frame = fixture("sequence")[0]
        frame["connectivity"] = """Active default network: 12
Current Networks:
  NetworkAgentInfo{network{12}
    lp{{InterfaceName: wlan0 LinkAddresses: [2001:db8::1/64]
        DnsAddresses: [ /2001:db8::53 ] Routes: [::/0 -> fe80::1 wlan0]}}
    nc{[ Transports: WIFI Capabilities: INTERNET&NOT_VPN ]}}"""
        frame["route"] = "default via fe80::1 dev wlan0 proto ra pref medium\n172.20.0.1 dev eth0"
        result = check_state(frame)
        self.assertEqual(result["status"], "PASS")
        self.assertIs(values(result)["network.validated"], False)

    def test_m0_schema(self):
        rows = check_state(fixture("sequence"), boot_id="test-boot")["records"]
        self.assertEqual(len(rows), 28)
        self.assertEqual([r["seq"] for r in rows], list(range(1, 29)))
        self.assertEqual(len({UUID(r["run_id"]) for r in rows}), 1)
        keys = ("wifi.enabled", "wifi.associated", "network.default_net_id", "network.transports",
                "network.interface", "network.validated", "network.dns_count")
        for i, row in enumerate(rows):
            self.assertEqual(set(row), set("schema_version table run_id device_id boot_id seq source "
                                           "captured_at clock_domain ts_ns subject key value unit status "
                                           "reason evidence_ref".split()))
            self.assertEqual(row["key"], keys[i % 7])
            self.assertEqual(row["schema_version"], 1)
            self.assertEqual(row["table"], "capability")
            self.assertEqual(row["boot_id"], "test-boot")
            self.assertEqual(row["unit"], "count" if i % 7 == 6 else None)
            self.assertIn(row["status"], STATUSES)
            if row["status"] != "PASS":
                self.assertTrue(row["reason"])
            self.assertEqual(row["clock_domain"], "BOOTTIME")
        self.assertNotIn("192.0.2.", json.dumps(rows))

    def test_order_and_empty_sequence(self):
        with self.assertRaises(ValueError):
            check_state([])
        with self.assertRaises(ValueError):
            check_state(fixture("sequence")[::-1])
        with self.assertRaises(ValueError):
            check_state({"wifi": False, "connectivity": "", "route": ""})

    def test_priority(self):
        for i, code in enumerate((4, 3, 1, 2, 0)):
            self.assertEqual(worst_exit(reversed((4, 3, 1, 2, 0)[i:])), code)
        self.assertEqual(check_state([fixture("split"), {"wifi": "", "connectivity": "", "route": ""}])
                         ["exit_code"], 1)
