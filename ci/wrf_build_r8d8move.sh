#!/usr/bin/env bash
# r8d8dmmove: WRF v4.8.0 dmpar (configure option 34, MPICH) with preset moves (nesting 2: -DMOVE_NESTS), -r8 and
# -fdefault-double-8 (as wrf_build.sh's r8d8: Thompson's DOUBLE PRECISION stays 8 bytes), for moving-nest references
# of schemes proven against r8d8. The dmpar recipe of wrf_build_dm.sh in its own file so that the cache keys of the
# serial and wrf_build_dm.sh flavors stay valid.
set -euo pipefail
flavor=$1 dest=$2
[ "$flavor" = r8d8dmmove ] || { echo "unknown flavor for this recipe: $flavor" >&2; exit 2; }
recipe=$(mktemp)
trap 'rm -f "$recipe"' EXIT
sed -e 's/libnetcdff-dev /libnetcdff-dev mpich libmpich-dev /' \
    -e "s/^printf .* | \.\/configure -r8 >/printf '%s\\\\n%s\\\\n' 34 2 | .\/configure -r8 >/" \
    -e 's/^\[ "\$FLAVOR" = r8d8 \] \&\& sed/[ "$FLAVOR" = r8d8dmmove ] \&\& sed/' \
    "$(dirname "$0")/wrf_build.sh" > "$recipe"
grep -Fq "34 2 | ./configure -r8 >" "$recipe"
grep -Fq 'mpich libmpich-dev' "$recipe"
grep -Fq '[ "$FLAVOR" = r8d8dmmove ] && sed' "$recipe"
bash "$recipe" "$flavor" "$dest"
config=$dest/configure.wrf
grep -q -- '-DDM_PARALLEL' "$config"
if grep -q -- '-DSTUBMPI' "$config"; then exit 1; fi
grep -Eq "^RWORDSIZE[[:space:]]*=[[:space:]]*8([[:space:]]|$)" "$config"
grep -Eq '^PROMOTION[[:space:]]*=.*-fdefault-real-8 -fdefault-double-8' "$config"
grep -q -- '-DMOVE_NESTS' "$config"
if grep -q -- '-DVORTEX_CENTER' "$config"; then exit 1; fi
