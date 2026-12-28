# Sourced by check_staging.py in a private directory containing fake sysfs.
[[ -f ./fixture && -d ./idle/phy0 ]] || exit 90
base=$PWD
state=$base/session
module=$base/module
radios=$base/radios
wireless=$base/idle
net_class=$base/empty
conf=$state/hostapd.conf
pidfile=$state/hostapd.pid
session=$state/g3
config=$session/dnsmasq.conf
pid_file=$session/dnsmasq.pid
forwarding=$base/forwarding
comment_module=$base/xt_comment
mkdir "$comment_module"
echo 1 > "$forwarding"
declare -A rules=()
printf -v docker_id '%064d' 1
docker_running=true
guest_index=4
wifi=off
listing=
events=$base/events
: > "$events"

unexpected() { echo "unexpected: $*" >&2; exit 91; }
preflight() { :; }
network_preflight() { :; }
lock_state() { :; }
private_dir() { [[ -d $1 && ! -L $1 ]]; }
docker() { unexpected docker; }
nsenter() { unexpected nsenter; }
kill() { unexpected kill; }
python3() { unexpected python; }
sleep() { :; }
readlink() { if [[ $1 == /proc/self/* ]]; then echo host; else echo guest; fi; }
pin_target() { stopped=0; cid=$docker_id; target=$(identity) || fail "cannot pin" 4; }
local_docker() {
    case "$*" in
        'container inspect '*)
            if [[ $docker_running == true ]]; then echo "$docker_id /$container 101 true bridge"
            else echo "$docker_id /$container 0 false bridge"; fi ;;
        "exec $cid cmd wifi set-wifi-enabled enabled")
            wifi=enabled; echo enable >> "$events" ;;
        "exec $cid cmd wifi status")
            [[ $wifi == enabled ]] && echo 'Wi-Fi is enabled' ;;
        "exec -i $cid sh -c "*"cmd wifi connect-network "*' wpa2 '*" wifi $ssid")
            local key
            read -r key
            [[ $key =~ ^[a-f0-9]{32}$ && $(<"$conf") == *"wpa_passphrase=$key"* ]] || exit 92
            echo connect >> "$events"
            [[ ${broken:-} != connect ]] || return 23
            wifi=connected ;;
        "exec $cid /system/bin/sh -c "*)
            if [[ ${eth_default:-0} == 1 ]]; then echo 100; else return 0; fi ;;
        "exec $cid service call connectivity 29 i32 1 i32 100 i32 0")
            eth_default=0; echo demote-eth >> "$events" ;;
        *) unexpected docker ;;
    esac
}
# The independent snapshot and route tests exercise the real ADB/eth0 checks.
host_defaults() { echo 'v4=default via 10.0.0.1 dev uplink'; echo 'v6='; }
snapshot() {
    [[ $docker_running == true && ${broken:-} != adb ]] || return 1
    echo "$target $adb eth0"
    host_defaults
}
observe() {
    [[ ${require_mgmt_on_undo:-0} != 1 || ${mgmt_rule:-0} == 1 ]] || return 1
    echo '172.17.0.2/16 172.17.0.1 docker0'
    snapshot management-peer
}
modinfo() {
    [[ $* == '-n xt_comment' ]] || unexpected modinfo "$@"
    printf '%s\n' "$base/fixture"
}
modprobe() {
    if [[ $* == xt_comment ]]; then
        mkdir "$comment_module"
        echo load-comment >> "$events"
        return
    fi
    [[ $* == '--first-time --ignore-install mac80211_hwsim radios=2' ]] || unexpected "$@"
    mkdir "$module"
    wireless=$base/all
    net_class=$base/fresh
    echo load >> "$events"
}
rmmod() {
    [[ $* == mac80211_hwsim && ( $wireless == "$base/all" || ( $docker_running == false && $wireless == "$base/moved" ) ) ]] ||
        unexpected "$@"
    rmdir "$module"
    echo unload >> "$events"
}
ip() {
    case "$*" in
        '-4 -o route show default') echo 'default via 10.0.0.1 dev uplink' ;;
        'link set dev wlAP name g1ap0') echo rename-ap >> "$events" ;;
        'link set dev wlSTA name wlan0') net_class=$base/renamed; echo rename-sta >> "$events" ;;
        "link set dev g1ap0 address $ap_mac")
            printf '%s\n' "$ap_mac" > "$net_class/g1ap0/address"
            echo mac-ap >> "$events" ;;
        "link set dev wlan0 address $sta_mac")
            printf '%s\n' "$sta_mac" > "$net_class/wlan0/address"
            echo mac-sta >> "$events" ;;
        'link set dev wlan0 up'|'link set dev wlan0 down') : ;;
        '-4 -o address show dev g1ap0')
            if [[ -f $base/address ]]; then echo "2: g1ap0 inet $address scope global $label\ valid_lft forever"; fi ;;
        '-4 address add 192.168.247.1/24 brd + dev g1ap0')
            : > "$base/address"; echo address-add >> "$events" ;;
        '-4 address del 192.168.247.1/24 dev g1ap0')
            rm "$base/address"; echo address-del >> "$events" ;;
        *) unexpected ip "$@" ;;
    esac
}
iw() {
    case "$*" in
        dev) echo "$listing" ;;
        'dev wlAP info'|'dev g1ap0 info') printf '    type AP\n    wiphy 3\n' ;;
        'dev wlSTA info'|'dev wlan0 info') echo '   wiphy 4' ;;
        "phy#4 set netns name /proc/$$/fd/8")
            wireless=$base/moved; echo move-4 >> "$events" ;;
        *) unexpected iw "$@" ;;
    esac
}
timeout() {
    [[ $* == "8 iw dev wlan0 scan freq 2412 flush ssid $ssid" ]] || unexpected timeout "$@"
    echo scan >> "$events"
    echo "SSID: $ssid"
}
net() {
    [[ $docker_running == true ]] || unexpected 'stopped netns'
    case "$*" in
        'ip -o link show') echo '2: eth0@if3: <UP>' ;;
        'iw phy') : ;;
        'iw phy#4 info') echo 'Wiphy phy4' ;;
        'iw dev wlan0 info') echo "    wiphy $guest_index" ;;
        'ip link set dev wlan0 up'|'ip link set dev wlan0 down') : ;;
        'timeout '*) "$@" ;;
        'iw dev wlan0 link')
            if [[ $wifi == connected ]]; then
                printf 'Connected to %s (on wlan0)\n    SSID: %s\n' "$(<"$net_class/g1ap0/address")" "$ssid"
            else echo 'Not connected.'; fi ;;
        'ip -4 -o addr show dev wlan0 scope global') echo '3: wlan0 inet 192.168.247.28/24' ;;
        'ip -4 rule show') [[ ${mgmt_rule:-0} == 1 ]] && echo '100:	from 172.17.0.2 to 172.17.0.1 lookup main' || true ;;
        'ip -4 rule add pref 100 from 172.17.0.2/32 to 172.17.0.1/32 lookup main') mgmt_rule=1 ;;
        'ip -4 rule del pref 100 from 172.17.0.2/32 to 172.17.0.1/32 lookup main') mgmt_rule=0 ;;
        "iw phy#4 set netns $$") wireless=$base/all; echo return-4 >> "$events" ;;
        *) unexpected net "$@" ;;
    esac
}
hostapd() {
    [[ $* == "-B -P $pidfile $conf" && $(<"$conf") == *"ssid=$ssid"* &&
       $(<"$conf") == *'ieee80211n=1'* && $(<"$conf") == *'wmm_enabled=1'* &&
       $(<"$conf") == *'wpa=2'* && $(<"$conf") == *'wpa_key_mgmt=WPA-PSK'* ]] || exit 93
    echo 66 > "$pidfile"
    echo ap-start >> "$events"
}
ap_identity() { [[ $1 == 66 ]] && echo '66 100'; }
stop_ap() { echo ap-stop >> "$events"; }
dnsmasq() {
    if [[ $* == '--test --conf-file=-' ]]; then cat >/dev/null; return; fi
    [[ $* == "--conf-file=$config" && $(<"$config") == *'resolv-file=/etc/resolv.conf'* &&
        $(<"$config") == *'except-interface=lo'* && $(<"$config") == *'bind-interfaces'* ]] || exit 94
    echo 77 > "$pid_file"
    echo dns-start >> "$events"
}
dns_token() { echo '77 100'; }
stop_dns() { echo dns-stop >> "$events"; }
ss() { echo 'UNCONN 0 0 192.168.247.1:53 0.0.0.0:* users:((dnsmasq,pid=77,fd=8))'; }
dig() { echo 192.168.247.1; }
iptables() {
    local op=$5 name
    [[ $1 == -w && $2 == 5 && $3 == -t ]] || unexpected "$@"
    [[ $op != -S ]] || return 0
    [[ ${7} == -m && ${8} == comment && ${9} == --comment && ${10} == "$tag" &&
        ${10} =~ ^redroid-[a-f0-9]{32}$ ]] || unexpected "missing session tag"
    case "$4 ${6} ${*:11}" in
        'nat POSTROUTING -s 192.168.247.0/24 -o uplink -j MASQUERADE') name=nat ;;
        'filter FORWARD -s 192.168.247.0/24 -i g1ap0 -o uplink -j ACCEPT') name=out ;;
        'filter FORWARD -d 192.168.247.0/24 -i uplink -o g1ap0 -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT') name=back ;;
        'filter FORWARD -s 172.17.0.2/32 -i docker0 -j DROP') name=eth ;;
        *) unexpected iptables "$@" ;;
    esac
    case "$op" in
        -C) [[ ${broken:-} != lock ]] || return 4; [[ ${rules[$name]:-} == present ]] ;;
        -I) [[ ${broken:-} != "$name" ]] || return 24
            [[ ! -v rules[$name] ]] || exit 96
            rules[$name]=present; echo "add-$name" >> "$events" ;;
        -D) [[ ${rules[$name]:-} == present ]] || exit 97
            unset 'rules[$name]'; echo "del-$name" >> "$events" ;;
        *) unexpected iptables "$@" ;;
    esac
}
