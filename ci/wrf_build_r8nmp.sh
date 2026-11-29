#!/usr/bin/env bash
# WRF v4.8.0 -r8 (as wrf_build.sh's r8) with ci/patches/noahmp_nest_integer_interp.patch: Registry/registry.noahmp's
# five INTEGER Noah-MP fields (cropcat, pgsxy, IRNUMSI, IRNUMMI, IRNUMFI) take the integer nest functions
# (interp_fcni / copy_fcni) instead of the REAL ones (interp_mask_field / copy_fcnm), which write 8-byte REALs into
# the 4-byte INTEGER arrays in a -r8 build (heap overflow in med_nest_initial: wrf.exe aborts with Noah-MP on nests).
# In its own file so that the r8 / r8d8 cache keys stay.
set -euo pipefail
flavor=$1 dest=$2
[ "$flavor" = r8nmp ] || { echo "unknown flavor for this recipe: $flavor" >&2; exit 2; }
patchfile=$(cd "$(dirname "$0")" && pwd)/patches/noahmp_nest_integer_interp.patch
recipe=$(mktemp)
trap 'rm -f "$recipe"' EXIT
sed -e "s#^cd \"\$DEST\"\$#cd \"\$DEST\" \&\& patch -p1 < $patchfile#" "$(dirname "$0")/wrf_build.sh" > "$recipe"
grep -Fq "patch -p1 < $patchfile" "$recipe"
bash "$recipe" r8 "$dest"
grep -q "interp_fcni)u=(copy_fcni)         \"cropcat\"" "$dest/Registry/registry.noahmp"
