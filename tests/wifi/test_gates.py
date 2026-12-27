import unittest
from unittest.mock import Mock, patch

from ReDroidWifi.inventory import LAYERS, WrongDevice, analyze, collect_readonly
from ReDroidWifi.plan import REQUIRED, gate_report
from test_state import fixture


class InventoryTests(unittest.TestCase):
    def test_g0_baseline_missing_vs_unknown(self):
        report = analyze()
        self.assertEqual(len(LAYERS), 5)
        self.assertEqual(set(report["layers"]), set(LAYERS))
        self.assertEqual(report["snapshot"]["kernel"], {
            "release": "sample-kernel",
            "CONFIG_CFG80211": "y", "CONFIG_MAC80211": "y",
            "CONFIG_VIRT_WIFI": "y", "CONFIG_MAC80211_HWSIM": "m"})
        for name in ("wifi_apex", "tethering_apex", "wificond", "wifi_feature"):
            self.assertIs(report["snapshot"]["image"][name], True)
        for name in ("wifi_hal", "wpa_supplicant", "hostapd"):
            self.assertIn("image." + name, report["missing"])
        self.assertIn("vintf.supplicant_hal", report["unknown"])
        self.assertNotIn("vintf.supplicant_hal", report["missing"])
        self.assertIsNone(analyze({})["snapshot"]["image"]["wifi_apex"])
        self.assertEqual(gate_report(through="G0")["exit_code"], 2)

    def test_reject_non_boolean_and_unknown_fields(self):
        for data in ({"image": {"wifi_hal": 1}}, {"init": {}}, {"services": {"wifid": False}}):
            with self.assertRaises(ValueError):
                analyze(data)

    def test_live_identity_guard_before_read(self):
        for identity, error in (("other", WrongDevice), (None, OSError)):
            read = Mock(return_value=identity)
            with self.assertRaises(error):
                collect_readonly(read)
            read.assert_called_once_with("getprop", "ro.boot.maord")

    @patch("ReDroidWifi.inventory._docker")
    def test_live_pins_custom_container_id(self, docker):
        cid = "d" * 64
        docker.side_effect = lambda *args: {
            "container": f"{cid} /lab true\n",
            "getprop": "lab\n",
        }.get(args[2] if args[0] == "exec" else args[0])
        collect_readonly(container="lab")
        self.assertEqual(docker.call_args_list[0].args[-1], "lab")
        self.assertGreater(len(docker.call_args_list), 2)
        for call in docker.call_args_list[1:]:
            self.assertEqual(call.args[:2], ("exec", cid))
        for target in (None, f"{cid} /foreign true", f"{cid} /lab false"):
            docker.reset_mock()
            docker.side_effect = None
            docker.return_value = target
            with self.assertRaises(WrongDevice):
                collect_readonly(container="lab")
            docker.assert_called_once()

    def test_simulated_readonly_collection(self):
        def read(*args):
            outputs = {
                "getprop": "nmdphone", "uname": "6.18", "zcat": "CONFIG_MAC80211_HWSIM=m",
                "service": "0 wifi: []\n1 android.hardware.wifi.supplicant.ISupplicant/default: []",
                "iw": None, "ip": "1: eth0@if2: <UP>\n2: wlan0: <UP>",
            }
            if args[0] == "ls":
                return "com.android.wifi\ncom.android.tethering" if args[-1] == "/apex" else "android.hardware.wifi.xml"
            if args[0] == "find":
                if "*.rc" in args:
                    return "# service unused /vendor/bin/hw/hostapd\nservice supp /vendor/bin/hw/wpa_supplicant -g"
                if "*.xml" in args:
                    return ('<manifest><hal format="aidl"><name>android.hardware.wifi.supplicant</name>'
                            '<fqname>ISupplicant/default</fqname></hal></manifest>')
                return "/system/bin/wificond\n/vendor/bin/hw/wpa_supplicant"
            return outputs[args[0]]

        report = analyze(collect_readonly(read))
        self.assertTrue(report["snapshot"]["image"]["wifi_feature"])
        self.assertTrue(report["snapshot"]["image"]["wpa_supplicant"])
        self.assertTrue(report["snapshot"]["services"]["supplicant_hal"])
        self.assertTrue(report["snapshot"]["vintf"]["supplicant_hal"])
        self.assertTrue(report["snapshot"]["init_rc"]["wpa_supplicant"])
        self.assertIn("init_rc.hostapd", report["missing"])
        self.assertIn("interfaces.nl80211", report["unknown"])


class GateTests(unittest.TestCase):
    def test_g0_inventory_can_report_absence(self):
        data = fixture("gate-g2")
        data["inventory"]["image"]["wpa_supplicant"] = False
        self.assertTrue(gate_report(data, "G0")["advance"])
        del data["inventory"]["init_rc"]["hostapd"]
        report = gate_report(data)
        self.assertEqual(report["first_blocker"], "G0")
        self.assertFalse(report["advance"])
        self.assertEqual(report["gates"][2]["status"], "NOT_APPLICABLE")

    def test_g1_failure_blocks_g2(self):
        for name in REQUIRED["G1"]:
            data = fixture("gate-g2")
            data["checks"][name] = False
            report = gate_report(data, "G2")
            self.assertEqual(report["first_blocker"], "G1")
            self.assertEqual(report["gates"][-1]["blocked_by"], "G1")
            self.assertIn("G1." + name, report["rollback_reasons"])

    def test_g2_ready_missing_failed(self):
        data = fixture("gate-g2")
        report = gate_report(data, "G2")
        self.assertEqual(report["exit_code"], 0)
        self.assertIn("image.hostapd", report["missing"])
        for name in REQUIRED["G2"]:
            data = fixture("gate-g2")
            del data["checks"][name]
            report = gate_report(data, "G2")
            self.assertEqual(report["status"], "UNKNOWN")
            self.assertFalse(report["rollback_required"])
            data["checks"][name] = False
            report = gate_report(data, "G2")
            self.assertTrue(report["rollback_required"])
            self.assertEqual(report["first_blocker"], "G2")

    def test_g2_no_self_attestation_override(self):
        for layer, key in (("image", "wpa_supplicant"), ("services", "supplicant_hal"),
                           ("vintf", "supplicant_hal"), ("init_rc", "wpa_supplicant"),
                           ("interfaces", "nl80211"), ("services", "wifi_hal")):
            data = fixture("gate-g2")
            data["inventory"][layer][key] = False
            self.assertEqual(gate_report(data, "G2")["exit_code"], 1)

    def test_g2_sta_without_vendor_hal_needs_evidence(self):
        data = fixture("gate-g2")
        for layer in ("image", "vintf", "init_rc", "services"):
            data["inventory"][layer]["wifi_hal"] = False
        self.assertEqual(gate_report(data, "G2")["status"], "UNKNOWN")
        data["checks"]["sta_without_vendor_hal_verified"] = True
        self.assertTrue(gate_report(data, "G2")["advance"])

    def test_g3_to_g5_require_replayed_evidence_and_no_incidents(self):
        data = fixture("gate-g2")
        data["checks"].update({k: True for fields in REQUIRED.values() for k in fields})
        self.assertEqual(gate_report(data)["first_blocker"], "G3")
        data["frames"] = fixture("sequence")[0]
        self.assertEqual(gate_report(data)["first_blocker"], "G4")
        data["frames"] = fixture("sequence")
        self.assertTrue(gate_report(data)["advance"])
        data["incidents"] = {"adb_lost": True}
        report = gate_report(data)
        self.assertEqual(report["exit_code"], 1)
        self.assertFalse(report["advance"])
        self.assertIn("adb_lost", report["rollback_reasons"])
        data["frames"] = fixture("adb")
        self.assertIn("ADB_ETH0_ROUTE_LOST", gate_report(data)["rollback_reasons"])
