#!/usr/bin/env bash
# Idempotent virtual capacitive touchscreen lifecycle helper for ReDroid 16.
# Creates a kernel /dev/uinput MT Type B device ("fts_ts") on WSL2 and exposes
# the matching evdev node inside the target container without chmod/chown race.
set -euo pipefail

MODE=""
CONTAINER=""
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_C="${SCRIPT_DIR}/touch_uinput.c"

usage() {
    cat <<'EOF' >&2
Usage: touch_lifecycle.sh (--apply | --rollback | --status) --container <name>
EOF
    exit 2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --apply|--rollback|--status)
            [[ -z "$MODE" ]] || usage
            MODE="$1"
            shift
            ;;
        --container)
            [[ $# -ge 2 ]] || usage
            CONTAINER="$2"
            shift 2
            ;;
        -h|--help)
            usage
            ;;
        *)
            usage
            ;;
    esac
done

[[ -n "$MODE" && -n "$CONTAINER" ]] || usage
if [[ ! "$CONTAINER" =~ ^[a-z][a-z0-9]{0,31}$ ]]; then
    echo "Invalid container name: ${CONTAINER}" >&2
    exit 4
fi

STATE_DIR="/run/nmdphone-touch-${CONTAINER}"
BIN="${STATE_DIR}/touch_uinput"
SOCK="${STATE_DIR}/touch.sock"
READY="${STATE_DIR}/ready.env"

read_ready() {
    [[ -f "$READY" ]] || return 1
    EVENT=""
    MAJOR=""
    MINOR=""
    WIDTH=""
    HEIGHT=""
    PID=""
    while IFS='=' read -r k v; do
        case "$k" in
            EVENT) EVENT="$v" ;;
            MAJOR) MAJOR="$v" ;;
            MINOR) MINOR="$v" ;;
            WIDTH) WIDTH="$v" ;;
            HEIGHT) HEIGHT="$v" ;;
            PID) PID="$v" ;;
        esac
    done < "$READY"
    [[ -n "$EVENT" && -n "$MAJOR" && -n "$MINOR" && -n "$PID" ]]
}

container_running() {
    [[ "$(docker inspect -f '{{.State.Status}}' "$CONTAINER" 2>/dev/null || true)" == "running" ]]
}

daemon_healthy() {
    read_ready || return 1
    [[ -d "/proc/${PID}" && -S "$SOCK" && -x "$BIN" ]] || return 1
    "$BIN" --send "$SOCK" PING >/dev/null 2>&1
}

container_has_touch() {
    container_running || return 1
    docker exec "$CONTAINER" /system/bin/sh -c \
        'dumpsys input 2>/dev/null | grep -Eq "Device [0-9]+: fts_ts$"'
}

link_container_event() {
    local ev="$1" maj="$2" min="$3"
    # Create inode outside /dev/input, chown root:input (1004), then hard-link
    # into /dev/input so EventHub inotify IN_CREATE never races root:root mode.
    docker exec "$CONTAINER" /system/bin/sh -c "
        set -e
        mkdir -p /dev/input
        rm -f '/dev/input/${ev}' /dev/.nmd_ts_tmp
        mknod -m 660 /dev/.nmd_ts_tmp c '${maj}' '${min}'
        chown 0:1004 /dev/.nmd_ts_tmp
        ln /dev/.nmd_ts_tmp '/dev/input/${ev}'
        rm -f /dev/.nmd_ts_tmp
    "
}

unlink_container_event() {
    local ev="$1"
    if container_running && [[ "$ev" =~ ^event[0-9]+$ ]]; then
        docker exec "$CONTAINER" /system/bin/sh -c "rm -f '/dev/input/${ev}' /dev/.nmd_ts_tmp" >/dev/null 2>&1 || true
    fi
}

do_rollback() {
    if read_ready; then
        unlink_container_event "$EVENT"
        if [[ -x "$BIN" && -S "$SOCK" ]]; then
            "$BIN" --send "$SOCK" QUIT >/dev/null 2>&1 || true
        fi
        if [[ -n "$PID" && -d "/proc/${PID}" ]]; then
            kill "$PID" 2>/dev/null || true
            for _ in 1 2 3 4 5 6 7 8 9 10; do
                [[ ! -d "/proc/${PID}" ]] && break
                sleep 0.1
            done
            kill -9 "$PID" 2>/dev/null || true
        fi
    fi
    rm -rf "$STATE_DIR"
}

do_status() {
    if ! read_ready; then
        exit 2
    fi
    if ! daemon_healthy; then
        exit 1
    fi
    if ! container_running; then
        exit 1
    fi
    if ! docker exec "$CONTAINER" test -c "/dev/input/${EVENT}" 2>/dev/null; then
        exit 1
    fi
    if ! container_has_touch; then
        exit 1
    fi
    exit 0
}

do_apply() {
    if ! container_running; then
        echo "Container not running: ${CONTAINER}" >&2
        exit 4
    fi
    if [[ ! -f "$SRC_C" ]]; then
        echo "Missing source: ${SRC_C}" >&2
        exit 4
    fi

    if daemon_healthy && docker exec "$CONTAINER" test -c "/dev/input/${EVENT}" 2>/dev/null && container_has_touch; then
        exit 0
    fi

    do_rollback

    modprobe evdev 2>/dev/null || true
    modprobe uinput 2>/dev/null || true
    if [[ ! -c /dev/uinput ]]; then
        echo "Missing /dev/uinput after modprobe" >&2
        exit 4
    fi

    local dims width=540 height=1200
    dims="$(docker exec "$CONTAINER" /system/bin/sh -c 'wm size 2>/dev/null' | grep -oE '[0-9]+x[0-9]+' | tail -n 1 || true)"
    if [[ "$dims" =~ ^([0-9]+)x([0-9]+)$ ]]; then
        width="${BASH_REMATCH[1]}"
        height="${BASH_REMATCH[2]}"
    fi

    mkdir -p "$STATE_DIR"
    chmod 700 "$STATE_DIR"
    gcc -O2 -Wall -Wextra -Werror -std=c11 "$SRC_C" -o "$BIN"

    nohup "$BIN" --width "$width" --height "$height" --sock "$SOCK" --ready-file "$READY" \
        </dev/null >/dev/null 2>"${STATE_DIR}/daemon.log" &

    local ready_ok=0
    for _ in $(seq 1 40); do
        if read_ready && [[ -S "$SOCK" ]]; then
            ready_ok=1
            break
        fi
        sleep 0.1
    done
    if [[ "$ready_ok" -ne 1 ]]; then
        cat "${STATE_DIR}/daemon.log" >&2 || true
        do_rollback
        exit 1
    fi

    link_container_event "$EVENT" "$MAJOR" "$MINOR"

    local attached=0
    for _ in $(seq 1 30); do
        if container_has_touch; then
            attached=1
            break
        fi
        sleep 0.15
    done
    if [[ "$attached" -ne 1 ]]; then
        echo "EventHub did not attach fts_ts on /dev/input/${EVENT}" >&2
        do_rollback
        exit 1
    fi
}

case "$MODE" in
    --apply) do_apply ;;
    --rollback) do_rollback ;;
    --status) do_status ;;
esac
