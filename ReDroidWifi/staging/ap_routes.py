"""Read-only G3 route checks on iproute2 and Docker JSON snapshots."""

from ipaddress import IPv4Address, IPv4Interface, IPv4Network, ip_network
import json
import sys


def check(ok, message):
    if not ok:
        raise ValueError(message)


def validate(cidr, bridge, addresses, outward, back, host, guest):
    ap = IPv4Interface(cidr).network
    pools = [ip_network(p["Subnet"]) for p in bridge]
    check(any(p.version == 4 for p in pools) and not any(ap.overlaps(p) for p in pools if p.version == 4),
          "Docker bridge subnet unavailable or overlaps AP")
    [nic] = addresses
    [addr] = nic["addr_info"]
    eth = IPv4Interface(f"{addr['local']}/{addr['prefixlen']}")
    check(nic["ifname"] == "eth0" and "UP" in nic["flags"] and not eth.network.overlaps(ap),
          "WIFI_ON_MANAGEMENT_INTERFACE")
    [to_guest], [to_host] = outward, back
    peer = IPv4Address(to_guest["prefsrc"])
    check(peer in eth.network and peer != eth.ip and to_guest["dst"] == str(eth.ip)
          and to_guest["dev"] != "g1ap0" and to_host["dev"] == "eth0"
          and to_host["dst"] == str(peer) and "gateway" not in to_host and "gateway" not in to_guest
          and not any(flag in r.get("flags", []) for flag in ("linkdown", "dead") for r in (to_guest, to_host)),
          "ADB_ETH0_ROUTE_LOST")
    for routes, allowed, management, remote in ((host, "g1ap0", to_guest["dev"], eth.ip),
                                                 (guest, "wlan0", "eth0", peer)):
        direct = False
        for route in routes:
            if route.get("type") == "throw":
                continue
            dest = route.get("dst", "default")
            dev = route.get("dev")
            if dest in ("default", "0.0.0.0/0"):
                check(dev != "g1ap0", "AP must not be a host default")
                continue
            network = IPv4Network(dest, strict=False)
            if (dev == management and remote in network and "gateway" not in route
                    and route.get("type", "unicast") == "unicast"
                    and not {"dead", "linkdown"}.intersection(route.get("flags", []))):
                direct = True
            if network.overlaps(ap):
                check(dev == allowed and network.subnet_of(ap),
                      "WIFI_ON_MANAGEMENT_INTERFACE" if dev == "eth0" else "AP route overlap")
            if dev == allowed:
                check(not network.overlaps(eth.network), "ADB_ETH0_ROUTE_LOST")
        check(direct, "ADB_ETH0_ROUTE_LOST")
    return f"{eth} {peer} {to_guest['dev']}"


if __name__ == "__main__":
    try:
        print(validate(sys.argv[1], *map(json.loads, sys.argv[2:])))
    except (ValueError, TypeError, KeyError) as exc:
        print("G3: unsafe or incomplete route data:", exc, file=sys.stderr)
        sys.exit(4)
