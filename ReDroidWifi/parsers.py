"""Extract current state only. Never emit free-form dump text, SSIDs or addresses."""

from dataclasses import dataclass
import ipaddress
import re
from typing import Optional, Tuple


@dataclass
class Wifi:
    enabled: Optional[bool]
    associated: Optional[bool]
    ip_failed: bool
    obtaining: bool
    has_ip: Optional[bool]


@dataclass
class Network:
    net_id: int
    transports: Optional[Tuple[str, ...]]
    interface: Optional[str]
    validated: Optional[bool]
    dns_count: Optional[int]
    has_ip: Optional[bool]
    defaults: Optional[tuple]

    def has(self, transport):
        return transport in (self.transports or ())


@dataclass
class Connectivity:
    known: bool
    default_id: Optional[int]
    networks: dict
    unscoped_wifi: bool = False

    @property
    def default(self):
        return self.networks.get(self.default_id)


def _first(regex, text):
    match = re.search(regex, text, re.I | re.M)
    return match.group(1) if match else None


def parse_wifi(text):
    # StateMachine logs also contain origState, destState and old DHCP failures.
    current = "\n".join(line.strip() for line in text.splitlines()
                        if not re.match(r"\s*(?:rec\[|\d\d-\d\d\s|\d{4}-\d\d-\d\d|"
                                        r"history\b|logrec\b|last\w*\s*[:=])", line, re.I))
    states = re.findall(r"^(?:(?:curState|mCurrentState|current state|state|mState)\s*[:=]\s*"
                        r"(?:\S+\$)?|(?:ClientModeImpl|WifiController)\s*[:=]\s*)?"
                        r"(DisabledState|EnabledState|StaDisabledState|StaEnabledState|"
                        r"DisconnectedState|ConnectedState|L[23]ConnectedState|"
                        r"ObtainingIpState|IpClientFailedState|DisconnectingState)\b",
                        current.lower(), re.I | re.M)
    # A controller-level EnabledState commonly precedes the STA's own state.
    state = next((s for s in states if s not in ("enabledstate", "staenabledstate")),
                 states[0] if states else "")
    flag = _first(r"^(?:wi-?fi is\s+|(?:m?WifiState|isWifiEnabled\(\)|wifi\.enabled)"
                  r"\s*[:=]\s*(?:WIFI_STATE_)?)(enabled|disabled|true|false|3|1)\b", current)
    supplicant = _first(r"^(?:m?WifiInfo\b.*?\b)?(?:m?Supplicant\s*state|wifi\.associated)"
                        r"\s*[:=]\s*(\w+)", current)
    supplicant = (supplicant or "").upper()
    if state in ("disabledstate", "stadisabledstate") or (flag or "").lower() in ("disabled", "1", "false"):
        enabled = False
    else:
        enabled = True if flag or state else None
    obtaining = state in ("obtainingipstate", "l2connectedstate")
    if supplicant in ("COMPLETED", "ASSOCIATED", "TRUE"):
        associated = True
    elif supplicant in ("DISCONNECTED", "INACTIVE", "SCANNING", "INTERFACE_DISABLED", "FALSE"):
        associated = False
    elif state in ("connectedstate", "l3connectedstate", "ipclientfailedstate") or obtaining:
        associated = True
    elif enabled is False or state in ("disconnectedstate", "disconnectingstate"):
        associated = False
    else:
        associated = None
    if associated and enabled is None:
        enabled = True
    failed = state == "ipclientfailedstate" or bool(re.search(
        r"^(?:(?:m?Dhcp(?:Results?|State)?|Ip(?:Client|Provisioning)?(?:State)?)"
        r"\s*[:= ]+\s*(?:FAIL(?:ED|URE)?|TIMEOUT|LOST)\b|"
        r"(?:DHCP_FAILURE|IP_CONFIGURATION_LOST|CMD_IP_CONFIGURATION_LOST)\b)", current, re.I | re.M))
    link = _first(r"^mLinkProperties\b(.*)$", current)
    has_ip = _has_ip(link or "")
    if has_ip is None and re.search(r"^m?DhcpResults?\s*[:= ]+\s*null\b", current, re.I | re.M):
        has_ip = False
    return Wifi(enabled, associated, failed, obtaining, has_ip)


def _addresses(raw):
    if raw is None:
        return None
    addresses = set()
    for token in re.split(r"[,\s]+", raw.strip()):
        if not token:
            continue
        try:
            ip = ipaddress.ip_address(token.lstrip("/").split("/")[0].split("%")[0])
        except ValueError:
            return None  # redacted or unrecognized representation
        if not (ip.is_unspecified or ip.is_multicast or ip.is_loopback):
            addresses.add(ip)
    return addresses


def _has_ip(lp):
    ips = _addresses(_first(r"\bLinkAddresses\s*[:=]\s*\[([^\]]*)\]", lp))
    return None if ips is None else any(not ip.is_link_local for ip in ips)


def _gateway(text):
    if text:
        try:
            ip = ipaddress.ip_address(text.split("%")[0])
            if not ip.is_unspecified:
                return str(ip)
        except ValueError:
            pass
    return None


def _lp_defaults(routes):
    if routes is None:
        return None
    defaults = []
    for route in routes.split(","):
        match = re.search(r"(0\.0\.0\.0/0|::/0|(?:0:){7}0/0|default)\s+"
                          r"(?:(?:->|via)\s+([0-9a-f:.%]+)\s*)?(?:dev\s+)?([\w.-]+)?",
                          route, re.I)
        if match and not re.search(r"\b(?:unreachable|throw)\b", route):
            prefix, via, iface = match.groups()
            defaults.append((6 if ":" in prefix or ":" in (via or "") else 4,
                             _gateway(via), iface))
    return tuple(defaults)


def _network(net_id, block):
    # Stop before network requests nested below a NetworkAgentInfo. These are
    # desired capabilities, not declarations of the agent's actual transports.
    block = re.split(r"(?im)^\s*(?:Requests?:|NetworkRequest\b|Satisfied requests:)", block)[0]
    lp = re.split(r"\bStacked\s*:", block, maxsplit=1, flags=re.I)[0]
    iface = _first(r"\bInterfaceName\s*[:=]\s*([\w.-]+)", lp)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,15}", iface or "") or iface.lower() in ("null", "none"):
        iface = None
    dns = _addresses(_first(r"\bDns(?:Addresses|Servers)\s*[:=]\s*\[([^\]]*)\]", lp))
    defaults = _lp_defaults(_first(r"\bRoutes\s*[:=]\s*\[([^\]]*)\]", lp))
    nc = re.split(r"\b(?:nc\s*\{|NetworkCapabilities\s*[:=])", block, maxsplit=1, flags=re.I)[-1]
    nc = re.split(r"\b(?:TransportInfo|UnderlyingNetworks|Underlying networks)\s*:", nc,
                  maxsplit=1, flags=re.I)[0]
    types = _first(r"\bTransports?\s*[:=]\s*\[?([A-Z0-9_]+(?:\s*[|,&]\s*[A-Z0-9_]+)*)", nc)
    if types:
        types = re.split(r"\s*[|,&]\s*", types.upper())
    else:
        types = re.findall(r"\bTRANSPORT_([A-Z0-9_]+)\b", nc.upper())
    known = set("WIFI ETHERNET CELLULAR BLUETOOTH VPN LOWPAN WIFI_AWARE USB THREAD SATELLITE TEST".split())
    types = {t.replace("TRANSPORT_", "") for t in types}
    transports = tuple(sorted(types)) if types and types <= known else None
    validation = _first(r"\b(?:isValidated|validated|lastValidated)\s*[:=]\s*(true|false)\b", block)
    if validation:
        validated = validation.lower() == "true"
    elif re.search(r"\b(?:NET_CAPABILITY_)?VALIDATED\b", nc):
        validated = True
    else:
        validated = False if re.search(r"\bCapabilities\s*:", nc, re.I) else None
    return Network(net_id, transports, iface, validated, None if dns is None else len(dns),
                   _has_ip(lp), defaults)


_DEFAULT = (r"^\s*(?:Active default network|Default network(?: id)?|mDefaultNetwork|"
            r"default_net_id)\s*[:=]\s*(?:network\{|\[)?(\d+|none|null|-1)\b")
_AGENT = re.compile(r"^[ \t]*(?:NetworkAgentInfo\b|network\{\d+\}|netId\s*[:= ]\s*\d+)", re.I | re.M)


def parse_connectivity(text):
    text = re.split(r"(?im)^\s*(?:Status for known UIDs|Network Requests|Network Offers|"
                    r"Network Request History|Network Transition WakeLock|Historical Networks|"
                    r"Network Logs|Default network events)\s*:", text)[0]
    default = _first(_DEFAULT, text)
    default_id = int(default) if default and default.isdecimal() else None
    current = re.split(r"(?im)^\s*Current Networks:\s*$", text, maxsplit=1)[-1]
    agents = list(_AGENT.finditer(current))
    blocks = [current[m.start():n.start() if n else None]
              for m, n in zip(agents, agents[1:] + [None])]
    networks = {}
    for block in blocks:
        key = _first(r"(?:\bnetwork\{|\bnetId\s*[:= ]\s*|NetworkAgentInfo\{\s*|"
                     r"NetworkAgentInfo\s*\[[^\]\n]*? - )(\d+)\b", block)
        if key:
            networks[int(key)] = _network(int(key), block)
    # A compact dump may include only the default's LP/NC and no agent header.
    if not blocks and re.search(r"InterfaceName|Transports?:|TRANSPORT_", current, re.I):
        agent = _network(default_id, current)
        if default_id is None:
            return Connectivity(default is not None, None, {}, agent.has("WIFI") and not agent.has("VPN"))
        networks[default_id] = agent
    return Connectivity(default is not None, default_id, networks)


@dataclass
class Routes:
    defaults: tuple
    management: Optional[bool]
    observed: bool


def parse_routes(text, adb_peer=None):
    """Keep all routing tables. A management prefix must actually cover the peer if given."""
    peer = ipaddress.ip_address(adb_peer) if adb_peer is not None else None
    defaults = []
    prefixes = []
    observed = False
    for line in text.splitlines():
        cols = line.split()
        if not cols or "dev" not in cols or cols[-1] == "dev":
            continue
        dev = cols[cols.index("dev") + 1].split("@")[0]
        down = "linkdown" in cols or "dead" in cols
        if cols[0] in ("default", "0.0.0.0/0", "::/0"):
            via = _first(r"\bvia\s+(\S+)", line)
            version = 6 if ":" in (via or cols[0]) or "pref" in cols else 4
            observed = True
            if not down:
                defaults.append((version, _gateway(via), dev))
            continue
        try:
            prefix = ipaddress.ip_network(cols[0], strict=False)
        except ValueError:
            continue
        observed = True
        if prefix.prefixlen and (peer is None or peer in prefix):
            prefixes.append((prefix.prefixlen, dev == "eth0" and not down))
    if peer and prefixes:
        best = max(length for length, _ in prefixes)
        prefixes = [(n, ok) for n, ok in prefixes if n == best]
    management = any(ok for _, ok in prefixes) if observed else None
    return Routes(tuple(defaults), management, observed)
