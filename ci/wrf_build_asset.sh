#!/usr/bin/env bash
# Print the release asset and its build recipe. Keep existing serial cache keys.
set -euo pipefail
cd "$(dirname "$0")"
case $1 in
  r8|r8d8) recipe=wrf_build.sh; key=$(sha256sum "$recipe") ;;
  r4) recipe=wrf_build_r4.sh; key=$(cat wrf_build.sh "$recipe" | sha256sum) ;;
  r8dm|r8dmmove|r4dmmove) recipe=wrf_build_dm.sh; key=$(cat wrf_build.sh "$recipe" | sha256sum) ;;
  r4dm) recipe=wrf_build_r4dm.sh; key=$(cat wrf_build.sh "$recipe" | sha256sum) ;;
  r8nmp) recipe=wrf_build_r8nmp.sh; key=$(cat wrf_build.sh "$recipe" patches/noahmp_nest_integer_interp.patch | sha256sum) ;;
  r8shfix|r4shfix) recipe=wrf_build_shfix.sh; key=$(cat wrf_build.sh "$recipe" patches/shinhong_tke_2376.patch | sha256sum) ;;
  r8d8dmmove) recipe=wrf_build_r8d8move.sh; key=$(cat wrf_build.sh "$recipe" | sha256sum) ;;
  r8dmvortex|r4dmvortex) recipe=wrf_build_vortex.sh; key=$(cat wrf_build.sh "$recipe" | sha256sum) ;;
  *) echo "unknown WRF flavor: $1" >&2; exit 2 ;;
esac
printf 'wrf-4.8.0-%s-%s.tar.zst %s\n' "$1" "${key:0:12}" "$recipe"
