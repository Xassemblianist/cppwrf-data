#!/usr/bin/env bash
# WRF v4.8.0 with ci/patches/shinhong_tke_2376.patch only (wrf-model/WRF PR 2376, in v4.8.1: the Shin-Hong PBL's
# input TKE from TKE_PBL): r8shfix as wrf_build.sh's r8 (-r8), r4shfix as wrf_build_r4.sh's r4 (WRF's default
# real*4). Patch(1) skips the leading comment lines of the patch file. In its own file so that the r8 / r4 cache keys
# stay.
set -euo pipefail
flavor=$1 dest=$2
case $flavor in
  r8shfix) base=r8 cfg='| ./configure -r8 >' ;;
  r4shfix) base=r4 cfg='| ./configure >' ;;
  *) echo "unknown flavor for this recipe: $flavor" >&2; exit 2 ;;
esac
patchfile=$(cd "$(dirname "$0")" && pwd)/patches/shinhong_tke_2376.patch
recipe=$(mktemp)
trap 'rm -f "$recipe"' EXIT
sed -e "s#^cd \"\$DEST\"\$#cd \"\$DEST\" \&\& patch -p1 < $patchfile#" -e "s#| ./configure -r8 >#$cfg#" \
  "$(dirname "$0")/wrf_build.sh" > "$recipe"
grep -Fq "patch -p1 < $patchfile" "$recipe"
grep -Fq "printf '32\\n1\\n' $cfg configure.out" "$recipe"
bash "$recipe" "$base" "$dest"
grep -q 'tke_hv(i,k) = tke(i,k,j)' "$dest/phys/module_bl_shinhong.F"
grep -q 'el_hv(i,k) = el(i,k,j)' "$dest/phys/module_bl_shinhong.F"
