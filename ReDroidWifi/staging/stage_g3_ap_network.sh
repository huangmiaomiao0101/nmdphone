#!/usr/bin/env bash
# Only the G1-owned host AP. No forwarding, global resolver or policy changes.
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# Reuse the G1 parser, local Docker identity, pinned netns and management checks.
source "$here/stage_g1_hwsim.sh"

usage() {
    echo "Usage: bash stage_g3_ap_network.sh [--dry-run|--apply|--rollback] [--container NAME] [--adb-port PORT]"
}
fail() { echo "G3: $1" >&2; exit "${2:-1}"; }
session=$state/g3
config=$session/dnsmasq.conf
pid_file=$session/dnsmasq.pid
address=192.168.247.1/24
label=g1ap0

ap_token() {
    local index
    owned_module && read_phys && host_phy 0 "$ap_phy" "$ap_index" &&
        host_interface g1ap0 "$ap_phy" "$ap_index" || return 1
    index=$(cat "$net_class/g1ap0/ifindex") || return 1
    printf '%s %s\n%s\n' "$target" "$index" "$(<"$state/phys")"
    module_cookie
}
running_ap() {
    local pid
    read_phys && read -r pid _ < "$state/ap" && [[ $(ap_identity "$pid") == "$(<"$state/ap")" ]] &&
        iw dev g1ap0 info | grep -Eq '^[[:space:]]*type AP$' &&
        target_sta
}

observe() {
    local snap bridge addr guest_ip outward peer back host guest
    snap=$(snapshot management-peer) || return 1
    bridge=$(local_docker network inspect -f '{{json .IPAM.Config}}' bridge) || return 1
    addr=$(net ip -j -4 addr show dev eth0 scope global) || return 1
    guest_ip=$(python3 -B -c 'import json,sys; print(json.loads(sys.argv[1])[0]["addr_info"][0]["local"])' "$addr") || return 1
    outward=$(ip -j -4 route get "$guest_ip") || return 1
    peer=$(python3 -B -c 'import json,sys; print(json.loads(sys.argv[1])[0]["prefsrc"])' "$outward") || return 1
    back=$(net ip -j -4 route get "$peer" from "$guest_ip") || return 1
    host=$(ip -j -4 route show table all) || return 1
    guest=$(net ip -j -4 route show table all) || return 1
    python3 -B "$here/ap_routes.py" "$address" "$bridge" "$addr" "$outward" "$back" "$host" "$guest" || return 1
    printf '%s\n' "$snap"
}
unchanged() {
    local now
    if ((stopped)); then defaults_unchanged; return; fi
    now=$(observe) && [[ $now == "$baseline" ]] ||
        { echo "G3: ADB_ETH0_ROUTE_LOST or management drift ($adb)" >&2; return 1; }
}

dns_config() {
    cat <<EOF
interface=g1ap0
except-interface=lo
except-interface=eth0
except-interface=docker0
bind-interfaces
listen-address=${address%/*}
no-hosts
resolv-file=/etc/resolv.conf
host-record=g3.test,${address%/*}
dhcp-range=192.168.247.20,192.168.247.99,255.255.255.0,15m
dhcp-option=option:router,${address%/*}
dhcp-option=option:dns-server,${address%/*}
dhcp-leasefile=$session/leases
pid-file=$pid_file
EOF
}
address_state() {
    local rows
    rows=$(ip -4 -o address show dev g1ap0) || return 1
    # ip -o may put a literal backslash immediately after the label.
    rows=${rows//\\/ }
    if [[ -z $rows ]]; then echo absent
    elif [[ $rows != *$'\n'* && " $rows " == *" inet $address "* && " $rows " == *" $label "* ]]; then
        echo owned
    else
        echo "G3: foreign address on AP" >&2
        return 1
    fi
}

# A PID file alone is never permission to signal a daemon.
dns_token() {
    local pid
    read -r pid < "$pid_file" && [[ $pid =~ ^[1-9][0-9]*$ &&
        /proc/$pid/exe -ef $(command -v dnsmasq) ]] &&
        grep -Fxzq -- "--conf-file=$config" "/proc/$pid/cmdline" &&
        awk '{print $1, $22}' "/proc/$pid/stat"
}
stop_dns() {
    local pid birth token
    if [[ ! -f $session/started ]]; then
        [[ ! -e $session/process && ! -e $pid_file ]]
        return
    fi
    if [[ -s $session/process ]]; then
        read -r pid birth < "$session/process" || return 1
        [[ $pid =~ ^[1-9][0-9]*$ && $birth =~ ^[0-9]+$ ]] || return 1
        [[ -d /proc/$pid ]] || return 0
    elif [[ ! -s $pid_file ]]; then
        return 0
    fi
    token=$(dns_token) || return 1
    [[ ! -s $session/process || $token == "$pid $birth" ]] || return 1
    # Pin the process before the final birth-time check (including PID reuse).
    python3 -B - "$token" <<'PY'
import os, select, signal, sys
pid, birth = map(int, sys.argv[1].split())
fd = os.pidfd_open(pid)
if int(open(f"/proc/{pid}/stat").read().split()[21]) != birth:
    sys.exit(1)
signal.pidfd_send_signal(fd, signal.SIGTERM)
if not select.select([fd], [], [], 5)[0]:
    sys.exit(1)
PY
}
healthy() {
    local token ports dns_ports
    running_ap && [[ -f $session/added && -f $session/started &&
        $(address_state) == owned && -s $session/process ]] || return 1
    token=$(dns_token) && [[ $token == "$(<"$session/process")" ]] || return 1
    ports=$(ss -4 -H -lunp 'sport = :67') || return 1
    dns_ports=$(ss -4 -H -lunp 'sport = :53' | awk -v pid="pid=${token%% *}," 'index($0,pid) {print $4}') || return 1
    [[ $ports == *"pid=${token%% *},"* && $dns_ports == "${address%/*}:53" ]] &&
        [[ $(dig +short +tries=1 +time=2 "@${address%/*}" g3.test. A) == "${address%/*}" ]] &&
        unchanged
}

owned_session() {
    local f current
    private_dir "$session" || return 1
    for f in "$session"/{owner,baseline,added,started,process,dnsmasq.conf,dnsmasq.pid,leases}; do
        [[ ! -L $f && ( ! -e $f || -f $f ) ]] || return 1
    done
    current=$(ap_token) && [[ -s $session/owner && $current == "$(<"$session/owner")" &&
        -s $session/baseline && -s $config && $(dns_config) == "$(<"$config")" ]]
}
undo() {
    local status
    owned_session && stop_dns || return 1
    status=$(address_state) || return 1
    if [[ $status == owned ]]; then
        [[ -f $session/added ]] && owned_session &&
            ip -4 address del "$address" dev g1ap0 || return 1
    fi
    [[ $(address_state) == absent ]] && unchanged || return 1
    rm -f -- "$session"/{owner,baseline,added,started,process,dnsmasq.conf,dnsmasq.pid,leases} &&
        rmdir "$session"
}
abort_g3() {
    local rc=$?
    trap - EXIT
    trap '' HUP TERM INT
    echo "G3: failed, rolling back owned resources" >&2
    undo || echo "G3: rollback incomplete, retaining $session" >&2
    exit "$rc"
}
stage_network() {
    local i token
    mkdir -m 700 "$session"
    printf '%s\n' "$owner" > "$session/owner"
    printf '%s\n' "$baseline" > "$session/baseline"
    dns_config > "$config"
    trap abort_g3 EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
    owned_session && unchanged && [[ $(address_state) == absent ]] || fail "preflight drift"
    ip -4 address add "$address" brd + dev g1ap0
    : > "$session/added"
    unchanged
    : > "$session/started"
    dnsmasq --conf-file="$config" 8<&- 9<&-
    for ((i=0; i<40; ++i)); do
        if [[ -s $pid_file ]] && token=$(dns_token); then
            printf '%s\n' "$token" > "$session/process"
            break
        fi
        sleep 0.1
    done
    owned_session && healthy || fail "DHCP/DNS or management validation failed"
    trap - EXIT INT TERM HUP
    echo "G3: staged on g1ap0, DHCP listener and g3.test verified"
}

network_preflight() {
    local tool
    for tool in python3 ip iw docker nsenter ss flock stat awk grep timeout readlink dnsmasq; do
        command -v "$tool" >/dev/null || fail "missing $tool" 4
    done
    python3 -B -c 'from os import pidfd_open; from signal import pidfd_send_signal' ||
        fail "Python pidfd support required for safe rollback" 4
}
lock_target() {
    network_preflight
    private_dir "$base" || fail "active G1 required" 4
    lock_state
    resume_target
    [[ ! -L $session ]] || fail "unsafe state" 4
    [[ $mode != --rollback || ! -e $state/native ]] || fail "use bringup_native_wifi.sh --rollback" 4
    owner=$(ap_token) || fail "WIFI_ON_MANAGEMENT_INTERFACE or foreign AP" 4
}
prepare_network() {
    command -v dig >/dev/null && running_ap || fail "need dig and active G1 AP/STA" 4
    [[ $(address_state) == absent ]] || fail "AP address busy" 4
    baseline=$(observe) || fail "ADB_ETH0_ROUTE_LOST or unsafe network" 4
    dns_config | dnsmasq --test --conf-file=- || fail "invalid dnsmasq configuration" 4
}
main() {
    parse_args "$@"
    echo "G3 $mode container=$container AP=g1ap0 $address preserve eth0 and $adb"
    if [[ $mode == --rollback && ! -e $session && ! -L $session ]]; then
        echo "G3: no owned session"
        return
    fi
    lock_target
    if [[ -e $session ]]; then
        owned_session || fail "unsafe or foreign session" 4
        baseline=$(<"$session/baseline")
        if [[ $mode == --rollback ]]; then
            undo || fail "rollback incomplete, retaining $session"
            echo "G3: rollback complete"
        else
            healthy || fail "session drift, rollback required"
            echo "G3: already staged"
        fi
        return
    fi
    [[ $mode != --rollback ]] || return 0
    prepare_network
    if [[ $mode == --dry-run ]]; then
        unchanged
        echo "G3: plan only, isolated DHCP and DNS on g1ap0"
    else
        stage_network
    fi
}

if [[ ${BASH_SOURCE[0]:-$0} == "$0" ]]; then
    main "$@"
fi
