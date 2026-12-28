#!/system/bin/sh
# Run after init, vold and SettingsProvider are ready. Never force-reset ro.*
# or print a serial number. A property match is not device attestation.
set -eu

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

usage() {
    printf 'usage: %s [--dry-run | --apply]\n' "$0" >&2
    exit 2
}

targets() {
    "$1" ro.serialno "$serial"
    "$1" ro.boot.serialno "$serial"
    "$1" ro.boot.verifiedbootstate green
    "$1" ro.boot.flash.locked 1
    "$1" ro.boot.vbmeta.device_state locked
    "$1" ro.crypto.state encrypted
}

preview() {
    printf 'dry-run: %s=%s\n' "$1" "$2"
}

[ "$#" -le 1 ] || usage
device_name='Xiaomi 14'
case ${1---dry-run} in
    --dry-run)
        serial='<existing serial>'
        targets preview
        printf 'dry-run: settings put global device_name "%s"\n' "$device_name"
        exit 0
        ;;
    --apply) ;;
    *) usage ;;
esac

# Only import a missing boot field if the bootloader supplied that exact value.
boot_matches() {
    [ -r /proc/bootconfig ] || return 1
    found=0
    while read -r key equals value rest; do
        [ "$key" = "androidboot.${1#ro.boot.}" ] || continue
        [ "$equals" = '=' ] && [ -z "$rest" ] && [ "$found" = 0 ] || return 1
        [ "$value" = "\"$2\"" ] || [ "$value" = "$2" ] || return 1
        found=1
    done < /proc/bootconfig
    [ "$found" = 1 ]
}

sync_prop() {
    current=$(getprop "$1") || fail "cannot read $1"
    [ "$current" != "$2" ] || return 0
    [ -z "$current" ] || fail "conflicting read-only property: $1"
    case "$1" in
        ro.serialno|ro.boot.serialno) ;;  # reuse the other nonempty value
        ro.boot.*) boot_matches "$1" "$2" || fail "missing boot evidence: $1" ;;
        ro.crypto.state)
            [ "$(getprop ro.crypto.type)" = file ] &&
                [ "$(getprop ro.crypto.metadata.enabled)" = true ] ||
                fail "missing encryption evidence: $1"
            ;;
    esac
    command -v setprop >/dev/null || fail 'setprop unavailable'
    [ "$phase" = apply ] || return 0
    setprop "$1" "$2" 2>/dev/null || fail "cannot set $1"
    [ "$(getprop "$1")" = "$2" ] || fail "readback failed: $1"
}

serial=$(getprop ro.boot.serialno) || fail 'cannot read ro.boot.serialno'
if [ -z "$serial" ]; then
    serial=$(getprop ro.serialno) || fail 'cannot read ro.serialno'
fi
case "$serial" in
    ''|unknown|null|*[!a-zA-Z0-9_.-]*) fail 'missing or invalid source serial' ;;
esac

# Check all prerequisites before the first write. Recheck each value on apply.
phase=check
targets sync_prop
previous=$(settings get global device_name) || fail 'SettingsProvider unavailable'
phase=apply
targets sync_prop
if [ "$previous" != "$device_name" ]; then
    settings put global device_name "$device_name" || fail 'cannot set device_name'
    [ "$(settings get global device_name)" = "$device_name" ] || fail 'device_name readback failed'
fi
