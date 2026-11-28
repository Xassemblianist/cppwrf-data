#!/usr/bin/env bash
# dmpar real*4 without nest moves (configure 34, nesting 1): as wrf_build_dm.sh, in its own file so the existing
# dmpar cache keys stay unchanged.
set -euo pipefail
flavor=$1 dest=$2
[ "$flavor" = r4dm ] || { echo "unknown flavor for this recipe: $flavor" >&2; exit 2; }
recipe=$(mktemp)
trap 'rm -f "$recipe"' EXIT
sed -e 's/libnetcdff-dev /libnetcdff-dev mpich libmpich-dev /' \
    -e "s/^printf .* | \.\/configure -r8 >/printf '%s\\\\n%s\\\\n' 34 1 | .\/configure >/" \
    "$(dirname "$0")/wrf_build.sh" > "$recipe"
grep -Fq "34 1 | ./configure >" "$recipe"
grep -Fq 'mpich libmpich-dev' "$recipe"
bash "$recipe" "$flavor" "$dest"
config=$dest/configure.wrf
grep -q -- '-DDM_PARALLEL' "$config"
if grep -q -- '-DSTUBMPI' "$config"; then exit 1; fi
grep -Eq "^RWORDSIZE[[:space:]]*=[[:space:]]*4([[:space:]]|$)" "$config"
if grep -q -- '-DMOVE_NESTS' "$config"; then exit 1; fi
