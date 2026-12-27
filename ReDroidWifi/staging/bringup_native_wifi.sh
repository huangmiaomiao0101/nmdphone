#!/usr/bin/env bash
# One lock, one G1/G3 session. Docker already owns global IPv4 forwarding.
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$here/stage_g3_ap_network.sh"

usage() {
    echo "Usage: bash bringup_native_wifi.sh [--dry-run|--status|--apply|--rollback] [--container NAME] [--adb-port PORT] [--ssid SSID]"
}
fail() { echo "Native Wi-Fi: $1" >&2; exit "${2:-1}"; }
ssid=ReDroid-Lab
subnet=192.168.247.0/24
forwarding=/proc/sys/net/ipv4/ip_forward
comment_module=/sys/module/xt_comment
snapshot_mode=management-peer

default_uplink() {
    local dev
    dev=$(ip -4 -o route show default | awk '$1=="default" {for(i=2;i<NF;i++) if ($i=="dev") print $(i+1)}') ||
        return 1
    [[ $dev =~ ^[a-zA-Z0-9_.-]{1,15}$ && $dev != lo && $dev != g1ap0 && $dev != docker0 ]] ||
        return 1
    printf '%s\n' "$dev"
}

# Store the exact egress and a fresh rule tag with the module, PHY and AP
# identities. Never reconstruct deletion criteria from a changed default route.
native_owner() {
    local record current
    [[ -f $state/native && ! -L $state/native && ! -L $session ]] || return 1
    record=$(<"$state/native")
    read -r tag uplink <<<"$record" || return 1
    [[ $tag =~ ^redroid-[a-f0-9]{32}$ && $uplink =~ ^[a-zA-Z0-9_.-]{1,15}$ ]] &&
        current=$(ap_token) && [[ $record == "$tag $uplink"$'\n'"$current" ]]
}

rule() {
    local action=$1 table=$2 chain=$3 rc
    shift 3
    local cmd=(iptables -w 5 -t "$table") spec=("$chain" -m comment --comment "$tag" "$@")
    if "${cmd[@]}" -C "${spec[@]}" 2>/dev/null; then
        if [[ $action == remove ]]; then "${cmd[@]}" -D "${spec[@]}"; fi
    else
        rc=$?
        # A lock timeout or unreadable table is not evidence of absence.
        [[ $rc == 1 && $action != check ]] && "${cmd[@]}" -S "$chain" >/dev/null || return 1
        if [[ $action == ensure ]]; then
            "${cmd[@]}" -I "${spec[@]}" && "${cmd[@]}" -C "${spec[@]}"
        fi
    fi
}
ensure_comment_module() {
    local file
    [[ -d $comment_module ]] && return 0
    command -v modinfo >/dev/null || return 0
    file=$(modinfo -n xt_comment 2>/dev/null || :)
    if [[ $file == /* && -r $file ]]; then
        modprobe xt_comment || return 1
    fi
}
firewall() {
    local action=$1 eth_cidr _ mgmt_dev guest_ip
    local nat=(nat POSTROUTING -s "$subnet" -o "$uplink" -j MASQUERADE)
    local out=(filter FORWARD -s "$subnet" -i g1ap0 -o "$uplink" -j ACCEPT)
    local back=(filter FORWARD -d "$subnet" -i "$uplink" -o g1ap0 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT)
    local mgmt_drop=()
    if [[ -n ${baseline:-} ]] && read -r eth_cidr _ mgmt_dev _ <<<"$baseline"; then
        guest_ip=${eth_cidr%%/*}
        if [[ $guest_ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ && $mgmt_dev =~ ^[a-zA-Z0-9_.-]{1,15}$ && $mgmt_dev != g1ap0 ]]; then
            mgmt_drop=(filter FORWARD -s "$guest_ip/32" -i "$mgmt_dev" -j DROP)
        fi
    fi
    if [[ $action == remove ]]; then
        { (( ! ${#mgmt_drop[@]} )) || rule remove "${mgmt_drop[@]}"; } &&
            rule remove "${back[@]}" && rule remove "${out[@]}" && rule remove "${nat[@]}"
    else
        [[ $action != ensure ]] || ensure_comment_module || return 1
        rule "$action" "${nat[@]}" && rule "$action" "${out[@]}" && rule "$action" "${back[@]}" &&
            { (( ! ${#mgmt_drop[@]} )) || rule "$action" "${mgmt_drop[@]}"; }
    fi
}
demote_ethernet() {
    local eth_id i
    eth_id=$(local_docker exec "$cid" /system/bin/sh -c '
        /system/bin/dumpsys connectivity | /system/bin/awk "
        /^[ \t]*Active default network:[ \t]+/ { if (\$NF ~ /^[0-9]+\$/) id=\$NF; next }
        /^[ \t]*Network Requests:/ { exit }
        id && index(\$1, \"NetworkAgentInfo{network{\" id \"}\") == 1 {
            if (\$0 ~ /InterfaceName: eth0([ }]|$)/) print id
            exit
        }"
    ' 2>/dev/null || :)
    [[ $eth_id =~ ^[0-9]+$ ]] || return 0
    local_docker exec "$cid" service call connectivity 29 i32 1 i32 "$eth_id" i32 0 >/dev/null 2>&1 || true
    for ((i=0; i<10; ++i)); do
        if local_docker exec "$cid" /system/bin/sh -c '
            /system/bin/dumpsys connectivity | /system/bin/awk "
            /^[ \t]*Active default network:[ \t]+/ { if (\$NF ~ /^[0-9]+\$/) id=\$NF; next }
            /^[ \t]*Network Requests:/ { exit }
            id && index(\$1, \"NetworkAgentInfo{network{\" id \"}\") == 1 {
                exit (\$0 ~ /InterfaceName: wlan0([ }]|$)/ ? 0 : 1)
            }"
        ' 2>/dev/null; then
            return 0
        fi
        sleep 1
    done
    return 0
}

associated() {
    local bssid
    bssid=$(<"$net_class/g1ap0/address") && [[ $bssid =~ ^([0-9a-f]{2}:){5}[0-9a-f]{2}$ ]] &&
        net iw dev wlan0 link | awk -v mac="$bssid" -v id="$ssid" '
            $1=="Connected" && $2=="to" && $3==mac {ap=1}
            $1=="SSID:" && $2==id && NF==2 {ssid=1}
            END {exit !(ap && ssid)}' &&
        net ip -4 -o addr show dev wlan0 scope global |
            grep -Eq ' inet 192\.168\.247\.[2-9][0-9]/24( |$)'
}
connect_android() {
    local i passphrase
    passphrase=$(awk -F= '$1=="wpa_passphrase" {print $2}' "$conf")
    [[ $passphrase =~ ^[0-9a-f]{32}$ ]] || fail "invalid AP passphrase"
    unchanged
    local_docker exec "$cid" cmd wifi set-wifi-enabled enabled
    for ((i=0; i<20; ++i)); do
        if local_docker exec "$cid" cmd wifi status | grep -Eqi '^Wi-?Fi is enabled'; then break; fi
        unchanged
        sleep 1
    done
    (( i < 20 )) || fail "Android Wi-Fi did not enable"
    unchanged
    # Keep the passphrase out of host argv and logs.
    local_docker exec -i "$cid" sh -c '
        IFS= read -r key
        settings put global wifi_always_requested 1 >/dev/null 2>&1 || true
        exec cmd wifi connect-network "$1" wpa2 "$key"
    ' wifi "$ssid" <<<"$passphrase" >/dev/null 2>&1 || fail "Android Wi-Fi connection request failed" "$?"
    for ((i=0; i<30; ++i)); do
        unchanged
        if associated; then return 0; fi
        if (( i == 10 )); then
            local_docker exec -i "$cid" sh -c '
                IFS= read -r key && exec cmd wifi connect-network "$1" wpa2 "$key"
            ' wifi "$ssid" <<<"$passphrase" >/dev/null 2>&1 || true
        fi
        sleep 1
    done
    fail "Android association or DHCP timed out"
}

management_rule() {
    local action=$1 eth_cidr guest_ip mgmt_peer matches
    (( ! stopped )) || return 0
    read -r eth_cidr mgmt_peer _ <<<"$baseline" || return 1
    guest_ip=${eth_cidr%%/*}
    [[ $guest_ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ && $mgmt_peer =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
    local spec=(pref 100 from "$guest_ip/32" to "$mgmt_peer/32" lookup main)
    # A pre-existing matching policy is usable, but is never ours to remove.
    [[ ! -e $state/management || $(<"$state/management") == "$guest_ip $mgmt_peer" ]] || return 1
    matches=$(net ip -4 rule show | awk -v src="$guest_ip" -v dst="$mgmt_peer" '
        $1=="100:" && $2=="from" && $3==src && $4=="to" && $5==dst &&
        $6=="lookup" && $7=="main" && NF==7 {n++}
        END {print n+0}') || return 1
    [[ $matches == 0 || $matches == 1 ]] || return 1
    if [[ $action == check ]]; then
        [[ $matches == 1 ]]
    elif [[ $action == ensure && $matches == 0 ]]; then
        net ip -4 rule add "${spec[@]}" || return 1
        printf '%s %s\n' "$guest_ip" "$mgmt_peer" > "$state/management"
    elif [[ $action == remove && -f $state/management && $matches == 1 ]]; then
        net ip -4 rule del "${spec[@]}" || return 1
        rm -f -- "$state/management"
    fi
}

native_rollback() {
    local saved_mgmt=
    native_owner && { [[ ! -e $session ]] || owned_session; } || return 1
    if [[ -f $session/baseline ]]; then baseline=$(<"$session/baseline"); fi
    firewall remove || return 1
    if [[ -e $session ]]; then
        baseline=$(<"$session/baseline")
        [[ ! -f $state/management ]] || saved_mgmt=$baseline
        undo || return 1
    fi
    baseline=$(<"$state/baseline")
    stop_ap && release_radios || {
        echo "G1: rollback incomplete or management changed, retaining $state for inspection" >&2
        return 1
    }
    if [[ -n $saved_mgmt ]]; then
        baseline=$saved_mgmt
        management_rule remove || return 1
        baseline=$(<"$state/baseline")
    fi
    management_ok || {
        echo "G1: rollback incomplete or management changed, retaining $state for inspection" >&2
        return 1
    }
    rm -f -- "$conf" "$pidfile" "$state"/{target,adb,baseline,module,phys,ap,moving,native,management} &&
        rmdir "$state"
}
native_failure() {
    local rc=$?
    trap - EXIT
    trap '' HUP TERM INT
    echo "Native Wi-Fi: apply failed, rolling back" >&2
    if [[ -e $state/native ]]; then
        native_rollback || echo "Native Wi-Fi: incomplete rollback, retaining $state" >&2
    else
        rollback || echo "Native Wi-Fi: incomplete G1 rollback" >&2
    fi
    exit "$rc"
}
arm_rollback() {
    trap native_failure EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
}
finish_connection() {
    native_owner && owned_session && healthy || fail "G1/G3 or management changed"
    firewall ensure
    management_rule ensure
    if ! associated; then connect_android; fi
    demote_ethernet
    native_owner && owned_session && healthy && firewall check && management_rule check && associated ||
        fail "native Wi-Fi health check failed"
    trap - EXIT INT TERM HUP
    echo "Native Wi-Fi: connected to $ssid on wlan0, eth0 and $adb preserved"
}

main() {
    local planned native_status=1
    ssid=ReDroid-Lab
    parse_args "$@"
    if [[ $mode == --status ]]; then
        [[ -e $state || -L $state ]] || fail "no owned session" 2
    else
        echo "Native Wi-Fi $mode container=$container preserve eth0 and $adb"
    fi
    if [[ $mode == --rollback && ! -e $state && ! -L $state ]]; then
        echo "Native Wi-Fi: no owned session"
        return
    fi
    preflight
    network_preflight
    command -v iptables >/dev/null || fail "missing iptables" 4
    if [[ $mode != --dry-run || -e $state ]]; then lock_state; fi
    if [[ $mode != --rollback ]]; then
        command -v dig >/dev/null || fail "missing dig" 4
        [[ $(<"$forwarding") == 1 ]] || fail "host IPv4 forwarding is disabled" 4
        planned=$(default_uplink) || fail "need one unambiguous IPv4 uplink" 4
    fi
    if [[ -e $state || -L $state ]]; then
        resume_target
        native_owner || fail "unsafe or foreign session" 4
        if (( ! ssid_set )) && [[ -f $conf ]]; then
            ssid=$(awk -F= '$1=="ssid" {print $2}' "$conf")
        fi
        if [[ $mode == --rollback ]]; then
            native_rollback || fail "rollback incomplete, retaining $state"
            echo "Native Wi-Fi: rollback complete"
            return
        fi
        [[ $uplink == "$planned" ]] && owned_session || fail "session drift, rollback required" 4
        baseline=$(<"$session/baseline")
        if ! healthy; then
            [[ $mode != --status ]] || fail "AP, DHCP/DNS or management check failed"
            fail "G1/G3 drift, rollback required" 4
        fi
        if firewall check && management_rule check && associated; then
            echo "Native Wi-Fi: already healthy"
            return
        fi
        [[ $mode != --status ]] || fail "rules or association check failed"
        if [[ $mode == --dry-run ]]; then
            echo "Native Wi-Fi: plan only, repair session rules or association"
            return
        fi
        arm_rollback
        finish_connection
        return
    fi
    [[ $mode != --rollback ]] || return 0
    [[ $mode != --status ]] || fail "no owned session" 2
    pin_target
    check_free
    baseline=$(snapshot "$snapshot_mode") || fail "cannot verify eth0, host routes or $adb" 4
    observe >/dev/null || fail "unsafe AP subnet or management route" 4
    dns_config | dnsmasq --test --conf-file=- || fail "invalid dnsmasq configuration" 4
    if [[ $mode == --dry-run ]]; then
        management_ok
        echo "Native Wi-Fi: plan only, G1 radios=2, G3 $address DHCP/DNS, NAT/FORWARD via $planned, Android Wi-Fi"
        return
    fi
    tag=redroid-$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
    [[ $tag =~ ^redroid-[a-f0-9]{32}$ ]] || fail "cannot generate firewall owner"
    apply "$ssid"
    arm_rollback
    owner=$(ap_token) || fail "cannot verify owned AP"
    printf '%s %s\n%s\n' "$tag" "$planned" "$owner" > "$state/native"
    prepare_network
    # Isolate G3's EXIT trap while keeping the same open lock and pinned netns.
    (stage_network)
    finish_connection
}

if [[ ${BASH_SOURCE[0]:-$0} == "$0" ]]; then
    main "$@"
fi
