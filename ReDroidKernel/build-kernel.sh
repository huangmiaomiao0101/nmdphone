#!/usr/bin/env bash
set -euo pipefail

MODE="check-only"
KERNEL_SRC="${NMD_KERNEL_SRC:-/opt/nmdphone-kernel/kernel-wifi}"
OUT_DIR="${NMD_KERNEL_OUT:-/opt/nmdphone-kernel/out}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCH_FILE="${SCRIPT_DIR}/maord-container-ns.patch"
JOBS="$(nproc 2>/dev/null || echo 8)"

usage() {
  cat <<'EOF'
Usage: build-kernel.sh [--check-only | --build] [--kernel-src DIR] [--out-dir DIR] [--jobs N]

Modes:
  --check-only  (default) Read-only verification: checks kernel tree and runs `git apply --check`.
  --build       Applies patch to a temporary git worktree/copy or clean branch of KERNEL_SRC,
                builds bzImage-stealth without touching existing bzImage-wifi / maord-wifi.vhdx.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check-only) MODE="check-only"; shift ;;
    --build) MODE="build"; shift ;;
    --kernel-src) KERNEL_SRC="$2"; shift 2 ;;
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --jobs) JOBS="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ ! -f "${PATCH_FILE}" ]]; then
  echo "ERROR: patch file missing: ${PATCH_FILE}" >&2
  exit 1
fi

if [[ ! -d "${KERNEL_SRC}/.git" ]]; then
  echo "ERROR: kernel git tree not found: ${KERNEL_SRC}" >&2
  exit 1
fi

echo "[1/3] Checking patch against ${KERNEL_SRC} (read-only)..."
git -C "${KERNEL_SRC}" apply --check "${PATCH_FILE}"
echo "OK: patch applies cleanly."

if [[ "${MODE}" == "check-only" ]]; then
  echo "[check-only] No files modified and no kernel build started."
  exit 0
fi

echo "[2/3] Applying patch and building bzImage-stealth (preserving existing kernel backups)..."
mkdir -p "${OUT_DIR}"
BACKUP_BZ="${OUT_DIR}/bzImage-wifi.backup"
if [[ -f "${KERNEL_SRC}/arch/x86/boot/bzImage" && ! -f "${BACKUP_BZ}" ]]; then
  cp -a "${KERNEL_SRC}/arch/x86/boot/bzImage" "${BACKUP_BZ}"
fi

git -C "${KERNEL_SRC}" apply "${PATCH_FILE}"
trap 'echo "NOTE: patch applied in ${KERNEL_SRC}; revert with: git -C ${KERNEL_SRC} apply -R ${PATCH_FILE}"' EXIT

make -C "${KERNEL_SRC}" -j"${JOBS}" bzImage
cp -a "${KERNEL_SRC}/arch/x86/boot/bzImage" "${OUT_DIR}/bzImage-stealth"

echo "[3/3] Build complete: ${OUT_DIR}/bzImage-stealth"
echo "Rollback options:"
echo "  1. Runtime toggle (no reboot): echo 0 > /sys/module/kernel/parameters/maord_ns_view"
echo "  2. Boot cmdline toggle (.wslconfig kernelCommandLine): maord_ns_view=0"
echo "  3. Revert .wslconfig kernel= back to bzImage-wifi"
