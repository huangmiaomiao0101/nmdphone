#!/usr/bin/env bash
# Offline overlay only. The Python transaction uses verify_supplicant_bundle.py
# in-process so the bytes that passed verification are the bytes we publish.
set -euo pipefail
umask 077
export LC_ALL=C

usage() {
    cat <<'EOF'
Usage: bash stage_g2_supplicant.sh [--dry-run|--apply] --bundle-dir DIR
         [--system-libs FILE] [--stage-dir DIR] [--container NAME]
       bash stage_g2_supplicant.sh --rollback [--stage-dir DIR] [--container NAME]
Defaults: dry-run, DIR/system-libs.txt in the bundle, /var/lib/redroid-wifi-g2, nmdphone.
Use a dedicated private staging directory. Its NAME child is the offline image overlay.
EOF
}
invalid() { echo "G2: $1" >&2; exit 4; }

main() {
    local mode= container= bundle= libs= stage= here
    while (($#)); do
        case "$1" in
            --dry-run|--apply|--rollback)
                [[ -z $mode ]] || invalid "choose exactly one mode"
                mode=$1 ;;
            --bundle-dir|--system-libs|--stage-dir|--staging-dir|--container)
                [[ -n ${2:-} && $2 != -* ]] || invalid "missing value for $1"
                case "$1" in
                    --bundle-dir) [[ -z $bundle ]] || invalid "duplicate bundle"; bundle=$2 ;;
                    --system-libs) [[ -z $libs ]] || invalid "duplicate inventory"; libs=$2 ;;
                    --container) [[ -z $container ]] || invalid "duplicate container"; container=$2 ;;
                    *) [[ -z $stage ]] || invalid "duplicate staging directory"; stage=$2 ;;
                esac
                shift ;;
            -h|--help) usage; return ;;
            *) invalid "unknown argument" ;;
        esac
        shift
    done
    if [[ $mode == --rollback ]]; then
        [[ -z $bundle && -z $libs ]] || invalid "rollback takes no bundle or inventory"
    else
        [[ -n $bundle ]] || invalid "--bundle-dir is required"
    fi
    [[ ${container:-nmdphone} =~ ^[a-z][a-z0-9]{0,31}$ ]] || invalid "invalid container"
    command -v python3 >/dev/null || invalid "python3 required"
    here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    exec python3 -B "$here/supplicant_overlay.py" "${mode:---dry-run}" "${container:-nmdphone}" \
        "${stage:-/var/lib/redroid-wifi-g2}" "$bundle" "${libs:-$bundle/system-libs.txt}"
}

if [[ ${BASH_SOURCE[0]:-$0} == "$0" ]]; then
    main "$@"
fi
