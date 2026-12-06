#!/usr/bin/env bash
# fetch_data.sh DEST TAR,TAR,... : the data tars from the release assets (parts of at most 2 GiB, SHA256SUMS), each
# part checked, unpacked into DEST in the given order (a later tar replaces an earlier one's files). The next tar's
# parts download while one is unpacked. Lines "TAR name bytes download_s unpack_s" go to $LOG (default data.txt),
# failures as "DATA_FAILED ..." to setup.out. A release whose SHA256SUMS lists LAYOUT (data-v2) is in the packs layout:
# the names are packs (TARS of plan.py --layout packs), fetched several at once (below).
# The tars of a release that is not in the packs layout may also be in the releases of DATA_EXTRA_TAGS (a GitHub
# release holds at most 1000 assets: data-v1 is full, later tars go to the next tar release): each asset comes from
# the first release (DATA_TAG, then DATA_EXTRA_TAGS in order) whose SHA256SUMS lists it; an extra release that does not
# exist (yet) is left out ("RELEASE <tag> absent" in $LOG).
#   DATA_REPO (Xassemblianist/cppwrf-data), DATA_TAG (data-v1), DATA_EXTRA_TAGS (comma list, default data-v3; empty:
#   none), PARTS (a scratch directory, default DEST/../parts), DATA_URL_BASE (the releases' URL, default
#   https://github.com/$DATA_REPO/releases/download: a mirror, tests)
set -uo pipefail
DEST=$1 LIST=$2
REPO=${DATA_REPO:-Xassemblianist/cppwrf-data} TAG=${DATA_TAG:-data-v1} EXTRA=${DATA_EXTRA_TAGS-data-v3}
P=${PARTS:-$(dirname "$DEST")/parts} LOG=${LOG:-data.txt} SETUP=${SETUP:-setup.out}
UB=${DATA_URL_BASE:-https://github.com/$REPO/releases/download}
URL=$UB/$TAG
mkdir -p "$DEST" "$P"
: > "$P/ASSETS"  # NAME BASE-URL: the release of each asset (none listed: URL)
get() {  # get NAME: one asset with retries, from its release
  local i base
  base=$(awk -v n="$1" '$1 == n {print $2; exit}' "$P/ASSETS")
  for i in 1 2 3 4 5; do
    curl -fsSL --retry 3 --connect-timeout 30 -o "$P/$1.tmp" "${base:-$URL}/$1" && mv "$P/$1.tmp" "$P/$1" && return 0
    sleep $((10 * i))
  done
  return 1
}
export -f get; export P URL
get SHA256SUMS || { echo "DATA_FAILED SHA256SUMS of $REPO $TAG" >> "$SETUP"; exit 1; }
if ! grep -qE '  LAYOUT$' "$P/SHA256SUMS" && [ -n "$EXTRA" ]; then
  # the extra tar releases: their assets that the releases before do not have, with their release's URL
  awk -v u="$URL" '{print $2, u}' "$P/SHA256SUMS" > "$P/ASSETS"
  for x in ${EXTRA//,/ }; do
    xu=$UB/$x
    if curl -fsSL --retry 3 --connect-timeout 30 -o "$P/SHA256SUMS.$x" "$xu/SHA256SUMS" 2> /dev/null; then
      awk 'NR == FNR {have[$1]; next} !($2 in have)' "$P/ASSETS" "$P/SHA256SUMS.$x" > "$P/SHA256SUMS.$x.new"
      awk -v u="$xu" '{print $2, u}' "$P/SHA256SUMS.$x.new" >> "$P/ASSETS"
      cat "$P/SHA256SUMS.$x.new" >> "$P/SHA256SUMS"
      echo "RELEASE $x $(wc -l < "$P/SHA256SUMS.$x.new") assets" >> "$LOG"
      rm -f "$P/SHA256SUMS.$x" "$P/SHA256SUMS.$x.new"
    else
      echo "RELEASE $x absent" >> "$LOG"
    fi
  done
fi
if grep -qE '  LAYOUT$' "$P/SHA256SUMS"; then
  # the packs layout (data-v2, ci/repack/layout.py): each file in exactly one pack, so the packs unpack in any order;
  # $FETCH_JOBS (default 8) packs at once, each streamed from its parts (checked, ci/fetch_pack.py) into tar
  HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
  pack() {
    local t=$1
    # shellcheck disable=SC2046
    if python3 "$HERE/fetch_pack.py" "$URL" "$P/$t.stat" $(grep -E "  ${t//./\\.}\.part[0-9]+$" "$P/SHA256SUMS" |
         sort -k2 | awk '{print $2, $1}') | tar xf - -C "$DEST" && [ -s "$P/$t.stat" ]; then
      echo "TAR $t $(cut -d' ' -f1 "$P/$t.stat") $(cut -d' ' -f2 "$P/$t.stat") 0" >> "$LOG"
    else echo "DATA_FAILED $t (download, sha256 or unpack)" >> "$SETUP"; return 1; fi
  }
  export -f pack; export HERE DEST LOG SETUP
  t0=$SECONDS
  tr , '\n' <<< "$LIST" | grep . | xargs -P "${FETCH_JOBS:-8}" -I{} bash -c 'pack "$1"' _ {}
  st=$?
  echo "PACKS $(tr , '\n' <<< "$LIST" | grep -c .) $((SECONDS - t0))" >> "$LOG"
  exit $((st != 0))
fi
download() {  # download TAR: its parts, 4 at a time, checked; TAR.ok or TAR.failed
  local t=$1 t0=$SECONDS
  grep -E "  ${t//./\\.}\.part[0-9]+$" "$P/SHA256SUMS" > "$P/$t.sums"
  [ -s "$P/$t.sums" ] || { touch "$P/$t.failed"; return; }
  awk '{print $2}' "$P/$t.sums" | xargs -P 4 -I{} bash -c 'get "$1"' _ {} &&
    (cd "$P" && sha256sum -c --quiet "$t.sums") && echo $((SECONDS - t0)) > "$P/$t.ok" || touch "$P/$t.failed"
}
IFS=, read -ra TARS <<< "$LIST"
bad=0 n=${#TARS[@]}
[ "$n" -gt 0 ] && download "${TARS[0]}" &
for ((i = 0; i < n; i++)); do
  t=${TARS[$i]}
  wait  # this tar's download
  [ $((i + 1)) -lt "$n" ] && download "${TARS[$((i + 1))]}" &
  if [ -e "$P/$t.ok" ]; then
    t0=$SECONDS
    # shellcheck disable=SC2046
    if cat $(awk '{print "'"$P"'/" $2}' "$P/$t.sums") | tar xf - -C "$DEST"; then
      echo "TAR $t $(awk '{print $2}' "$P/$t.sums" | (cd "$P" && xargs stat -c %s) | awk '{s += $1} END {print s}') $(cat "$P/$t.ok") $((SECONDS - t0))" >> "$LOG"
    else echo "DATA_FAILED $t (unpack)" >> "$SETUP"; bad=1; fi
    (cd "$P" && awk '{print $2}' "$t.sums" | xargs rm -f)
  else echo "DATA_FAILED $t (download or sha256)" >> "$SETUP"; bad=1; fi
done
wait
# TAR.links (small tars of relative links, listed in SHA256SUMS): links that the re-pack had to leave out (they
# pointed into the reference machine's home), unpacked after every tar of the list, as the original tar's links were
# the last word on Colab (v05_files_data.tar came last there)
for t in "${TARS[@]}"; do
  grep -qE "  ${t//./\\.}\.links$" "$P/SHA256SUMS" || continue
  if get "$t.links" && (cd "$P" && grep -E "  ${t//./\\.}\.links$" SHA256SUMS | sha256sum -c --quiet -) &&
     tar xf "$P/$t.links" -C "$DEST"; then echo "LINKS $t.links" >> "$LOG"; rm -f "$P/$t.links"
  else echo "DATA_FAILED $t.links" >> "$SETUP"; bad=1; fi
done
exit $bad
