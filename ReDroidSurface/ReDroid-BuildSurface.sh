#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
units=(surface android status unified unified_egl)
for u in "${units[@]}"; do
  g++ -std=c++17 -fsyntax-only "$u.cpp"
done
if [[ "${1:-}" == --check ]]; then echo "C++ syntax OK"; exit; fi
lib="${NMD_LIBDIR:?Set NMD_LIBDIR to an absolute directory of ABI-matched Android x86_64 libraries}"
[[ "$lib" == /* ]] || exit 2
mkdir -p build
build() {
  local src=$1 soname=$2
  shift 2
  g++ -std=c++17 -O2 -shared -fPIC -nostdlib -fno-exceptions -fno-rtti \
    -Wl,-z,defs,-z,now,-z,relro,-z,max-page-size=16384,-soname,"$soname" \
    "$src.cpp" "$@" "$lib/libdl.so" -o "build/$soname"
}
build surface libmaowindow.so "$lib"/{libgui,libndk_translation,libnativewindow,libyuv,libc,liblog}.so
build android libmaoandroid.so
build status libshopandroid.so "$lib"/{libndk_translation,liblog}.so
build unified libmaoandroid.unified.so
build unified_egl libmaoegl.so
