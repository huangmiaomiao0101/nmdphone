"""G0 evidence. A missing component (False) differs from an unobserved one (None)."""

import re
import subprocess
from copy import deepcopy
from xml.etree import ElementTree

from . import aggregate

LAYERS = {
    "image": ("wifi_apex", "tethering_apex", "wificond", "wifi_feature",
              "wifi_hal", "wpa_supplicant", "hostapd"),
    "services": ("wifi", "wificond", "wifi_hal", "supplicant_hal", "hostapd_hal"),
    "interfaces": ("eth0", "wlan0", "nl80211"),
    "vintf": ("wifi_hal", "supplicant_hal", "hostapd_hal"),
    "init_rc": ("wifi_hal", "wpa_supplicant", "hostapd"),
}
CONFIG = ("CONFIG_CFG80211", "CONFIG_MAC80211", "CONFIG_VIRT_WIFI",
          "CONFIG_MAC80211_HWSIM")
# Intentionally incomplete synthetic example. It says nothing about the local machine.
EXAMPLE = {
    "kernel": {"release": "sample-kernel",
               **dict(zip(CONFIG, ("y", "y", "y", "m")))},
    "image": {"wifi_apex": True, "tethering_apex": True, "wificond": True,
              "wifi_feature": True, "wifi_hal": False, "wpa_supplicant": False,
              "hostapd": False},
    "services": {"wifi_hal": False, "supplicant_hal": False, "hostapd_hal": False},
}
AIDL = {"wifi_hal": ("android.hardware.wifi", "IWifi"),
        "supplicant_hal": ("android.hardware.wifi.supplicant", "ISupplicant"),
        "hostapd_hal": ("android.hardware.wifi.hostapd", "IHostapd")}


def validate_keys(data, keys, name):
    if not isinstance(data, dict) or data.keys() - set(keys):
        raise ValueError("invalid object or unexpected fields in " + name)


def analyze(data=None):
    """Normalize a snapshot without filling any gaps from another source."""
    data = deepcopy(EXAMPLE if data is None else data)
    validate_keys(data, (*LAYERS, "kernel"), "inventory")
    kernel = data.get("kernel", {})
    validate_keys(kernel, (*CONFIG, "release"), "kernel")
    if any(kernel.get(k) not in (None, "m", "y", "n") for k in CONFIG):
        raise ValueError("expected y, m, n or null for kernel config")
    if kernel.get("release") is not None and not isinstance(kernel["release"], str):
        raise ValueError("invalid kernel release")

    snapshot = {"kernel": kernel}
    missing, unknown = [], []
    layers = {}
    for name, fields in LAYERS.items():
        layer = data.get(name, {})
        validate_keys(layer, fields, name)
        snapshot[name] = {key: layer.get(key) for key in fields}
        for key, value in snapshot[name].items():
            if value is None:
                unknown.append(name + "." + key)
            elif type(value) is not bool:
                raise ValueError("expected boolean or null for " + name + "." + key)
            elif not value:
                missing.append(name + "." + key)
        layers[name] = "UNKNOWN" if None in snapshot[name].values() else "PASS"
    for key in ("release", *CONFIG):
        if not kernel.get(key):
            unknown.append("kernel." + key)
        elif kernel[key] == "n":
            missing.append("kernel." + key)
    # G0 is a census, not a requirement to install e.g. an Android SoftAP.
    return {"snapshot": snapshot, "layers": layers, "missing": missing,
            "unknown": unknown, "status": "UNKNOWN" if unknown else aggregate(layers.values())}


class WrongDevice(Exception):
    """No evidence may be taken from a different target."""


def _docker(*args):
    result = subprocess.run(["docker", "--host", "unix:///var/run/docker.sock", *args], timeout=10,
                            stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if result.returncode:
        return None
    return result.stdout.decode("utf-8", errors="replace")


def _contains(output, pattern):
    return None if output is None else bool(re.search(pattern, output, re.M))


def _manifest(text):
    """AIDL device manifest only. Ignore matrix entries and XML comments."""
    found = set()
    if text is None:
        return {}
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    if len(re.findall(r"<manifest\b", text)) != text.count("</manifest>"):
        return {}
    try:
        for fragment in re.findall(r"<manifest\b.*?</manifest>", text, re.S):
            root = ElementTree.fromstring(fragment)
            for hal in root.findall("hal[@format='aidl']"):
                for key, (package, iface) in AIDL.items():
                    if hal.findtext("name") != package:
                        continue
                    if (iface + "/default" in [s.text for s in hal.findall("fqname")]
                            or any(i.findtext("name") == iface and i.findtext("instance") == "default"
                                   for i in hal.findall("interface"))):
                        found.add(key)
    except ElementTree.ParseError:
        return {}
    return {key: key in found for key in AIDL}


def collect_readonly(read=None, *, container="nmdphone"):
    """Explicit CLI opt-in only. Pin the ID before inspecting any Android state."""
    if not re.fullmatch(r"[a-z][a-z0-9]{0,31}", container):
        raise WrongDevice("invalid container name")
    if read is None:
        target = _docker("container", "inspect", "-f", "{{.Id}} {{.Name}} {{.State.Running}}", container)
        if not target or not re.fullmatch(r"[a-f0-9]{64} /" + container + " true", target.strip()):
            raise WrongDevice("local target unavailable")
        cid = target.split()[0]

        def read(*args):
            return _docker("exec", cid, *args)

    marker = read("getprop", "ro.boot.maord")
    if not marker or not marker.strip():
        raise OSError("device identity unavailable")
    if marker.strip() != container:
        raise WrongDevice("unexpected ro.boot.maord")

    kernel = {"release": (read("uname", "-r") or "").strip() or None}
    config = read("zcat", "/proc/config.gz")
    for key in CONFIG:
        match = re.search(r"^" + key + r"=([my])$", config or "", re.M)
        if match:
            kernel[key] = match[1]
        elif "# " + key + " is not set" in (config or ""):
            kernel[key] = "n"
    # ODM is optional in ReDroid. A missing directory must not discard the
    # vendor and system results in the same find invocation.
    odm = (read("ls", "-1", "/odm") or "").splitlines()
    odm_etc = (read("ls", "-1", "/odm/etc") or "").splitlines() if "etc" in odm else []
    bins = read("find", "/system/bin", "/vendor/bin", "/apex", *(["/odm/bin"] if "bin" in odm else []),
                "-name", "*wifi*", "-o", "-name", "wpa_supplicant", "-o", "-name", "hostapd")
    apex = read("ls", "-1", "/apex")
    permissions = read("ls", "-1", "/vendor/etc/permissions")
    image = {
        "wifi_apex": _contains(apex, r"^com\.android\.wifi$"),
        "tethering_apex": _contains(apex, r"^com\.android\.tethering$"),
        "wifi_feature": _contains(permissions, r"^android\.hardware\.wifi\.xml$"),
        "wifi_hal": _contains(bins, r"/bin/(?:hw/)?android\.hardware\.wifi[^/]*-service[^\n/]*$"),
        **{name: _contains(bins, r"/bin/(?:hw/)?" + name + "$")
           for name in ("wificond", "wpa_supplicant", "hostapd")},
    }
    listing = read("service", "list") or None
    services = {key: _contains(listing, r"\s" + re.escape(pkg + "." + iface + "/default") + r"[:\s]")
                for key, (pkg, iface) in AIDL.items()}
    services.update({key: _contains(listing, r"\s" + key + ":") for key in ("wifi", "wificond")})
    links = read("ip", "-o", "link", "show") or None
    interfaces = {key: _contains(links, r"^\d+:\s+" + key + r"[@:]") for key in ("eth0", "wlan0")}
    interfaces["nl80211"] = _contains(read("iw", "dev"), r"^\s*Interface\s+wlan0\s*$")
    xml = read("find", "/vendor/etc/vintf", *(["/odm/etc/vintf"] if "vintf" in odm_etc else []),
               "-name", "*.xml",
               "-exec", "cat", "{}", "+")
    rc = read("find", "/system/etc/init", "/vendor/etc/init",
              *(["/odm/etc/init"] if "init" in odm_etc else []),
              "-name", "*.rc", "-exec", "cat", "{}", "+")
    init = {key: _contains(rc, r"^\s*service\s+\S+\s+\S*/" + pattern + r"(?:\s|$)")
            for key, pattern in (("wifi_hal", r"android\.hardware\.wifi[^/\s]*-service\S*"),
                                 ("wpa_supplicant", "wpa_supplicant"), ("hostapd", "hostapd"))}
    return {"kernel": kernel, "image": image, "services": services,
            "interfaces": interfaces, "vintf": _manifest(xml), "init_rc": init}
