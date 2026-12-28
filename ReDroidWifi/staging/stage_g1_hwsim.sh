#!/usr/bin/env bash
# G1 only. No route/address changes, DHCP, bridge, NAT or Android service commands.
set -euo pipefail
export LC_ALL=C
umask 077

usage() {
    echo "Usage: bash stage_g1_hwsim.sh [--dry-run|--apply|--rollback] [--container NAME] [--adb-port PORT]"
}
fail() { echo "G1: $1" >&2; exit "${2:-1}"; }

parse_args() {
    local named=0 port_set=0
    ssid_set=0
    mode=
    container=nmdphone
    adb_port=16558
    while (($#)); do
        case "$1" in
            --dry-run|--apply|--rollback)
                [[ -z $mode ]] || fail "choose exactly one mode" 4
                mode=$1 ;;
            --status)
                [[ -z $mode && ${native_status:-0} == 1 ]] || fail "unexpected mode" 4
                mode=$1 ;;
            --container)
                (( ! named )) || fail "duplicate container name" 4
                named=1
                shift
                [[ ${1:-} =~ ^[a-z][a-z0-9]{0,31}$ ]] || fail "invalid container name" 4
                container=$1 ;;
            --adb-port)
                (( ! port_set )) || fail "duplicate ADB port" 4
                port_set=1
                shift
                [[ ${1:-} =~ ^[1-9][0-9]{3,4}$ ]] && (( 1024 <= $1 && $1 <= 65535 )) ||
                    fail "invalid ADB port" 4
                adb_port=$1 ;;
            --ssid)
                (( ${native_status:-0} == 1 && ! ssid_set )) || fail "unexpected or duplicate SSID" 4
                ssid_set=1
                shift
                [[ ${1:-} =~ ^[A-Za-z0-9_.-]{1,32}$ ]] || fail "invalid SSID" 4
                ssid=$1 ;;
            -h|--help) usage; exit 0 ;;
            *) usage >&2; exit 4 ;;
        esac
        shift
    done
    mode=${mode:---dry-run}
    adb=127.0.0.1:$adb_port
}

base=/run/redroid-wifi-g1
state=$base/session
module=/sys/module/mac80211_hwsim
radios=/sys/class/mac80211_hwsim
wireless=/sys/class/ieee80211
net_class=/sys/class/net
conf=$state/hostapd.conf
pidfile=$state/hostapd.pid
ap_mac=c4:6e:1f:4b:92:18
sta_mac=50:ec:50:7b:34:2c
stopped=0
snapshot_mode=full
native_status=0

preflight() {
    local tool bad=0 release file abi
    local tools=(docker nsenter ip ss iw awk grep stat readlink flock rmmod sleep mkdir rm rmdir cat timeout)
    if [[ $mode == --apply || $mode == --dry-run ]]; then
        tools+=(modprobe modinfo hostapd od tr)
        command -v dnsmasq >/dev/null || echo "G1: dnsmasq missing (G3 only, optional here)" >&2
        release=$(uname -r)
        file=$(modinfo -n mac80211_hwsim 2>/dev/null || :)
        if [[ $file != "/lib/modules/$release/"* || ! -r $file ||
              ! $file =~ /mac80211_hwsim\.ko(\.(gz|xz|zst))?$ ]]; then
            echo "G1: mac80211_hwsim.ko unavailable for $release" >&2
            bad=1
        else
            abi=$(modinfo -F vermagic "$file") || abi=
            if [[ ${abi%% *} != "$release" ]]; then
                echo "G1: mac80211_hwsim.ko vermagic mismatch" >&2
                bad=1
            fi
        fi
    fi
    for tool in "${tools[@]}"; do
        if ! command -v "$tool" >/dev/null; then
            echo "G1: missing command: $tool" >&2
            bad=1
        fi
    done
    ((bad == 0)) || fail "prerequisites missing, no changes" 4
}

# Bind all observations to the local daemon and pin its netns for nsenter.
local_docker() { timeout 10 docker --host unix:///var/run/docker.sock "$@"; }
inspect_target() {
    local_docker container inspect -f \
        '{{.Id}} {{.Name}} {{.State.Pid}} {{.State.Running}} {{.HostConfig.NetworkMode}}' "$container"
}
identity() {
    local row id name pid running network ns
    row=$(inspect_target) || return 1
    read -r id name pid running network <<<"$row"
    [[ $id =~ ^[0-9a-f]{64}$ && $name == "/$container" && $running == true &&
       $pid =~ ^[1-9][0-9]*$ && $network != host && $network != container:* ]] || return 1
    ns=$(readlink "/proc/$pid/ns/net") || return 1
    [[ $ns != "$(readlink /proc/self/ns/net)" ]] || return 1
    printf '%s %s %s %s\n' "$container" "$id" "$pid" "$ns"
}
net() { nsenter --net="/proc/$$/fd/8" -- "$@"; }

host_defaults() {
    local host4 host6
    host4=$(ip -4 -o route show table all | awk '$1=="default"') || return 1
    host6=$(ip -6 -o route show table all | awk '$1=="default"') || return 1
    printf 'v4=%s\nv6=%s\n' "$host4" "$host6"
}
defaults_unchanged() {
    local routes
    routes=$(host_defaults) && [[ $baseline == *$'\n'"$routes" ]]
}
snapshot() {
    local current mapping routes addr listen inner ipv4
    current=$(identity) && [[ $current == "$target" ]] || return 1
    mapping=$(local_docker port "$cid" 5555/tcp) && [[ $mapping == "$adb" ]] || return 1
    listen=$(ss -H -4 -ltn "sport = :$adb_port" | awk '{print $4}') || return 1
    [[ $listen == "$adb" ]] || return 1
    addr=$(net ip -4 -o addr show dev eth0 scope global | awk '$3=="inet" {print $4}') || return 1
    ipv4=${addr%%/*}
    [[ -n $ipv4 ]] || return 1
    inner=$(net ss -H -ltn 'sport = :5555' | awk '{print $4}') || return 1
    case "$inner" in
        '*:5555'|'[::]:5555'|'0.0.0.0:5555'|"$ipv4:5555") ;;
        *) return 1 ;;
    esac
    routes=$(net ip -4 -o route show table all | awk '/ dev eth0( |$)/') || return 1
    [[ -n $routes && $routes != *linkdown* ]] || return 1
    # G3 checks the concrete management peer. Android can own the business default.
    if [[ ${1:-} == management-peer ]]; then
        routes=$(awk '$1!="default"' <<<"$routes") || return 1
        [[ -n $routes ]] || return 1
    else
        grep -q '^default ' <<<"$routes" || return 1
    fi
    printf '%s\n' "$current" "$mapping" "$listen" "$inner" "$addr" "$routes"
    host_defaults
}
management_ok() {
    local now
    if ((stopped)); then defaults_unchanged; return; fi
    if ! now=$(snapshot "$snapshot_mode") || [[ $now != "$baseline" ]]; then
        echo "G1: container, eth0, $adb or host default routes changed/unavailable" >&2
        return 1
    fi
    echo "G1: eth0, $adb and host defaults unchanged"
}

# CONFIG_VIRT_WIFI can register one parentless wiphy even with no netdev.
# Never claim it. Any attached device (including a dangling link) is busy.
check_free() {
    local dev phy host_listing='' idle=0
    [[ ! -e $state && ! -L $state && ! -e $module && ! -L $module ]] ||
        fail "active session or existing hwsim module" 4
    for dev in "$net_class"/{wlan0,wlan1,g1ap0,hwsim0} "$net_class"/*/phy80211; do
        [[ ! -e $dev && ! -L $dev ]] || fail "host device already exists: $dev" 4
    done
    for phy in "$wireless"/phy*; do
        [[ -e $phy || -L $phy ]] || continue
        [[ $idle == 0 && -d $phy && ! -e $phy/device && ! -L $phy/device ]] ||
            fail "host PHY already exists: $phy" 4
        idle=1
    done
    host_listing=$(iw dev) || fail "cannot inspect host wireless devices" 4
    [[ -z $host_listing || $host_listing =~ ^phy#[0-9]+$ ]] || fail "host wireless interface already exists" 4
    check_target_free
}
check_target_free() {
    local links phys
    links=$(net ip -o link show) && phys=$(net iw phy) || fail "cannot inspect target netns" 4
    if grep -Eq '^[0-9]+: (wlan0|wlan1|g1ap0|hwsim0)[:@]' <<<"$links" || [[ -n $phys ]]; then
        fail "target wireless device already exists" 4
    fi
}

# Include every radio in the cookie, so a later third-party radio blocks unload.
module_cookie() {
    local devices=("$radios"/hwsim*)
    [[ ${#devices[@]} == 2 && -d $radios/hwsim0 && -d $radios/hwsim1 ]] || return 1
    stat -Lc '%d:%i' "$module" "${devices[@]}" && cat "$net_class/hwsim0/ifindex"
}
owned_module() {
    local cookie
    [[ -s $state/module && ! -L $state/module ]] && cookie=$(module_cookie) && [[ $cookie == "$(<"$state/module")" ]]
}

on_phy() {
    local dev=$1 index=$2
    shift 2
    "$@" iw dev "$dev" info | awk -v n="$index" '$1=="wiphy" && $2==n {ok=1} END {exit !ok}'
}
host_phy() {
    local parent=$radios/hwsim$1 phy=$2 index=$3
    [[ $parent/ieee80211/$phy -ef $wireless/$phy && $wireless/$phy/device -ef $parent &&
        $(<"$wireless/$phy/index") == "$index" ]]
}
host_interface() {
    local dev=$1 phy=$2 index=$3
    [[ $net_class/$dev/phy80211 -ef $wireless/$phy && ! -e $net_class/$dev/master ]] &&
        on_phy "$dev" "$index"
}
discover_radio() {
    local parent=$radios/hwsim$1 phy index dev
    local phys=("$parent"/ieee80211/phy*) devices=("$parent"/net/*)
    [[ ${#phys[@]} == 1 && ${#devices[@]} == 1 ]] || return 1
    phy=${phys[0]##*/}
    dev=${devices[0]##*/}
    [[ $phy =~ ^phy[0-9]+$ && $dev =~ ^[a-zA-Z0-9_.-]+$ &&
       $dev != eth0 && $dev != lo && $dev != g1ap0 && $dev != hwsim0 &&
       ${devices[0]} -ef $net_class/$dev ]] || return 1
    index=$(<"${phys[0]}/index") && [[ $index =~ ^[0-9]+$ ]] &&
        host_phy "$1" "$phy" "$index" && host_interface "$dev" "$phy" "$index" || return 1
    printf '%s %s %s\n' "$phy" "$index" "$dev"
}
# Original names are evidence only. Never source the file or execute names read from it.
read_phys() {
    local record
    [[ -f $state/phys && ! -L $state/phys ]] || return 1
    record=$(<"$state/phys")
    read -r ap_phy ap_index ap_dev sta_phy sta_index sta_dev <<<"$record" || return 1
    [[ $record == "$ap_phy $ap_index $ap_dev $sta_phy $sta_index $sta_dev" &&
        $ap_phy =~ ^phy[0-9]+$ && $sta_phy =~ ^phy[0-9]+$ && $ap_phy != "$sta_phy" &&
        $ap_index =~ ^[0-9]+$ && $sta_index =~ ^[0-9]+$ && $ap_index != "$sta_index" &&
        $ap_dev =~ ^[a-zA-Z0-9_.-]+$ && $sta_dev =~ ^[a-zA-Z0-9_.-]+$ && $ap_dev != "$sta_dev" ]]
}
target_sta() {
    # nsenter -n shares the host sysfs mount. Resolve by netlink index here.
    net iw "phy#$sta_index" info | awk -v p="$sta_phy" '$1=="Wiphy" && $2==p {ok=1} END {exit !ok}' &&
        on_phy wlan0 "$sta_index" net
}
ap_identity() {
    local pid=$1
    [[ $pid =~ ^[1-9][0-9]*$ && /proc/$pid/exe -ef $(command -v hostapd) ]] &&
        grep -Fxzq -- "$conf" "/proc/$pid/cmdline" &&
        awk '{print $1, $22}' "/proc/$pid/stat"
}
stop_ap() {
    local pid token i
    [[ -f $state/ap || -s $pidfile ]] || return 0
    if [[ -s $state/ap ]]; then
        read -r pid _ < "$state/ap" || return 1
    else
        read -r pid < "$pidfile" || return 1
    fi
    [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
    [[ -d /proc/$pid ]] || return 0
    token=$(ap_identity "$pid") && [[ -n $token ]] || return 1
    [[ ! -f $state/ap || $token == "$(<"$state/ap")" ]] || return 1
    kill -TERM "$pid" || return 1
    for ((i=0; i<50; ++i)); do
        [[ -d /proc/$pid ]] || return 0
        sleep 0.1
    done
    echo "G1: hostapd did not exit" >&2
    return 1
}

release_radios() {
    [[ -e $module ]] || return 0
    owned_module || { echo "G1: hwsim ownership uncertain, refusing unload" >&2; return 1; }
    if [[ -f $state/moving ]]; then
        read_phys && host_phy 0 "$ap_phy" "$ap_index" &&
            host_interface g1ap0 "$ap_phy" "$ap_index" || return 1
        # A destroyed netns either returns its radio to the initial namespace or
        # detaches it until module unload; reject any foreign host PHY on that name.
        if ! host_phy 1 "$sta_phy" "$sta_index"; then
            if (( stopped )); then
                [[ ! -e $wireless/$sta_phy && ! -L $wireless/$sta_phy ]] || return 1
            else
                [[ $(identity) == "$target" ]] && target_sta || return 1
                net ip link set dev wlan0 down || return 1
                net iw "phy#$sta_index" set netns "$$" || return 1
                host_phy 1 "$sta_phy" "$sta_index" || return 1
            fi
        fi
    fi
    owned_module && rmmod mac80211_hwsim && [[ ! -e $module ]]
}
rollback() {
    local failed=0
    stop_ap && release_radios || failed=1
    management_ok || failed=1
    if ((failed)); then
        echo "G1: rollback incomplete or management changed, retaining $state for inspection" >&2
        return 1
    fi
    rm -f -- "$conf" "$pidfile" "$state"/{target,adb,baseline,module,phys,ap,moving,native,management} &&
        rmdir "$state"
}
on_failure() {
    local rc=$?
    trap - EXIT
    trap '' INT TERM HUP
    echo "G1: apply interrupted or failed, rolling back" >&2
    rollback || echo "G1: review rollback diagnostics" >&2
    exit "$rc"
}

# Probe just our isolated AP before and after moving the complete STA PHY.
check_ap() {
    local i
    on_phy wlan0 "$sta_index" "$@" || return 1
    "$@" ip link set dev wlan0 up || return 1
    for ((i=0; i<5; ++i)); do
        if "$@" timeout 8 iw dev wlan0 scan freq 2412 flush ssid "$ssid" |
            awk -v id="$ssid" '$1=="SSID:" && $2==id {seen=1} END {exit !seen}'; then
            "$@" ip link set dev wlan0 down
            return
        fi
        sleep 0.4
    done
    echo "G1: test SSID not visible" >&2
    return 1
}

apply() {
    local i pid ssid=${1:-redroid-g1-$$} passphrase ap sta
    mkdir "$state"
    trap on_failure EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
    printf '%s\n' "$target" > "$state/target"
    printf '%s\n' "$adb" > "$state/adb"
    printf '%s\n' "$baseline" > "$state/baseline"
    management_ok
    modprobe --first-time --ignore-install mac80211_hwsim radios=2
    module_cookie > "$state/module"
    ap=$(discover_radio 0) && sta=$(discover_radio 1) || fail "cannot identify fresh hwsim radios"
    printf '%s %s\n' "$ap" "$sta" > "$state/phys"
    read_phys || fail "ambiguous hwsim PHYs"
    management_ok
    ip link set dev "$ap_dev" name g1ap0
    if [[ $sta_dev != wlan0 ]]; then ip link set dev "$sta_dev" name wlan0; fi
    ip link set dev g1ap0 address "$ap_mac"
    ip link set dev wlan0 address "$sta_mac"
    host_interface g1ap0 "$ap_phy" "$ap_index" && host_interface wlan0 "$sta_phy" "$sta_index" ||
        fail "radio mapping changed during rename"
    # Android's WPA2 shell command takes a passphrase, not a raw 256-bit PSK.
    passphrase=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
    [[ $passphrase =~ ^[0-9a-f]{32}$ ]] || fail "cannot create temporary passphrase"
    cat > "$conf" <<EOF
interface=g1ap0
driver=nl80211
ssid=$ssid
hw_mode=g
channel=1
ieee80211n=1
wmm_enabled=1
ap_isolate=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_passphrase=$passphrase
EOF
    hostapd -B -P "$pidfile" "$conf" 8<&- 9<&-
    # Daemonization can return before the child finishes writing its PID.
    for ((i=0; i<50; ++i)); do
        if [[ -s $pidfile ]] && read -r pid < "$pidfile"; then break; fi
        sleep 0.1
    done
    [[ -n ${pid:-} ]] || fail "hostapd PID unavailable"
    ap_identity "$pid" > "$state/ap" || fail "cannot identify test hostapd"
    check_ap
    management_ok
    owned_module && host_phy 1 "$sta_phy" "$sta_index" && host_interface wlan0 "$sta_phy" "$sta_index" ||
        fail "radio ownership changed"
    check_target_free
    [[ $(identity) == "$target" ]] || fail "target changed before migration"
    : > "$state/moving"
    iw "phy#$sta_index" set netns name "/proc/$$/fd/8"
    management_ok
    target_sta || fail "migrated STA identity changed"
    check_ap net
    [[ $(ap_identity "$pid") == "$(<"$state/ap")" ]] || fail "test AP exited"
    management_ok
    trap - EXIT INT TERM HUP
    echo "G1 staged: $ssid on $ap_phy/g1ap0, $sta_phy/wlan0 in $container (down)."
}

private_dir() {
    [[ -d $1 && ! -L $1 && $(stat -c '%u:%a' "$1") == 0:700 ]]
}
lock_state() {
    (( EUID == 0 )) || fail "root required" 4
    if [[ $mode == --apply && ! -e $base ]]; then mkdir -m 700 "$base"; fi
    private_dir "$base" || fail "unsafe or missing state directory" 4
    exec 9<"$base"
    flock -n 9 || fail "another G1/G3 operation is running" 4
}
pin_target() {
    stopped=0
    target=$(identity) || fail "local Docker target unavailable or not isolated" 4
    read -r _ cid target_pid netns <<<"$target"
    [[ $(local_docker exec "$cid" getprop ro.boot.maord) == "$container" ]] ||
        fail "Android target marker mismatch" 4
    exec 8<"/proc/$target_pid/ns/net" || fail "cannot pin target netns" 4
    [[ $(readlink "/proc/$$/fd/8") == "$netns" ]] || fail "target netns changed" 4
}

# Only a positive Docker observation of the same stopped container permits
# host-only cleanup. A failed inspection or a replacement is never sufficient.
resume_target() {
    local saved row id name pid running network f
    private_dir "$state" || fail "unsafe session directory" 4
    for f in "$state"/{target,adb,baseline,phys,module,ap,moving,native,management,hostapd.conf,hostapd.pid}; do
        [[ ! -L $f && ( ! -e $f || -f $f ) ]] || fail "unsafe G1 session" 4
    done
    [[ -s $state/target && -s $state/baseline ]] || fail "missing session identity" 4
    [[ -s $state/adb && $(<"$state/adb") == "$adb" ]] || fail "different session ADB endpoint" 4
    saved=$(<"$state/target")
    [[ ${saved%% *} == "$container" ]] || fail "different G1 target" 4
    row=$(inspect_target) || fail "cannot inspect saved target" 4
    read -r id name pid running network <<<"$row"
    if [[ $mode == --rollback && $running == false && $pid == 0 &&
          $name == "/$container" && $id =~ ^[0-9a-f]{64}$ && $saved == "$container $id "* ]]; then
        stopped=1
        target=$saved
        cid=$id
        echo "G1: same container stopped, checking host resources only"
    else
        pin_target
        [[ $saved == "$target" ]] || fail "session identity mismatch" 4
    fi
}

main() {
    parse_args "$@"
    echo "G1 $mode container=$container preserve eth0 and $adb"
    preflight
    if [[ $mode == --rollback && ! -e $state && ! -L $state ]]; then
        echo "G1: no owned session"
        return
    fi
    if [[ $mode != --dry-run ]]; then lock_state; fi

    if [[ $mode == --rollback ]]; then
        resume_target
        [[ ! -e $state/native ]] || fail "use bringup_native_wifi.sh --rollback" 4
        [[ ! -e $state/g3 && ! -L $state/g3 ]] || fail "roll back G3 before releasing the AP" 4
        baseline=$(<"$state/baseline")
        rollback
        echo "G1: rollback complete"
    else
        pin_target
        baseline=$(snapshot) || fail "cannot latch eth0 default, host routes or $adb -> 5555" 4
        check_free
        if [[ $mode == --dry-run ]]; then
            echo "G1: plan only: load radios=2, discover AP/STA, verify AP, move STA and recheck management"
            management_ok
        else
            apply
        fi
    fi
}

if [[ ${BASH_SOURCE[0]:-$0} == "$0" ]]; then
    main "$@"
fi
