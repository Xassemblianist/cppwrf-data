#!/usr/bin/env bash
# fetch_data.sh DEST TAR,TAR,... : the data tars from the release assets (parts of at most 2 GiB, SHA256SUMS), each
# part checked, unpacked into DEST in the given order (a later tar replaces an earlier one's files). A tar's parts
# download while it is unpacked, a few at a time, each deleted once read. Lines "TAR name bytes 0 seconds" go to $LOG
# (default data.txt). The first failure ends the script with 1, "DATA_FAILED ..." on stdout and in setup.out.
# A release whose SHA256SUMS lists LAYOUT (data-v2) is in the packs layout:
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
part() {  # part PART: one part, downloaded and checked: PART.ok or PART.failed
  if get "$1" && (cd "$P" && grep -E "  ${1//./\\.}$" SHA256SUMS | sha256sum -c --quiet - >&2); then touch "$P/$1.ok"
  else touch "$P/$1.failed"; fi
}
feed() {  # feed PART...: the parts on stdout in their order, at most $FETCH_AHEAD (default 4) of them on the disk, each
  # deleted once it is read: unpacking a tar takes its files' room and these parts', not the whole tar's a second time
  local a=("$@") n=$# i j=0
  for ((i = 0; i < n; i++)); do
    while [ "$j" -lt "$n" ] && [ "$j" -lt $((i + ${FETCH_AHEAD:-4})) ]; do part "${a[$j]}" > /dev/null & j=$((j + 1)); done
    while [ ! -e "$P/${a[$i]}.ok" ]; do
      [ ! -e "$P/${a[$i]}.failed" ] || { wait; echo "${a[$i]}: download or sha256" > "$P/why"; return 1; }
      sleep 0.2
    done
    stat -c %s "$P/${a[$i]}" >> "$P/sizes"
    cat "$P/${a[$i]}" || { wait; return 1; }
    rm -f "$P/${a[$i]}" "$P/${a[$i]}.ok"
  done
}
failed() {  # failed WHAT: the job has no use for a part of its data: stop here. The line goes to the job's log too, and
  # to $SETUP on a full disk as well (room kept since the start)
  rm -f "$P/reserve"
  echo "DATA_FAILED $1; free: $(df -h "$DEST" | awk 'NR == 2 {print $4}')" | tee -a "$SETUP"
  rm -f "$P"/*.part*
  exit 1
}
head -c 1048576 /dev/zero > "$P/reserve"
IFS=, read -ra TARS <<< "$LIST"
for t in "${TARS[@]}"; do
  t0=$SECONDS; : > "$P/sizes"
  mapfile -t parts < <(awk '{print $2}' "$P/SHA256SUMS" | grep -E "^${t//./\\.}\.part[0-9]+$" | sort)
  [ "${#parts[@]}" -gt 0 ] || failed "$t (not in SHA256SUMS)"
  feed "${parts[@]}" | tar xf - -C "$DEST"; st=("${PIPESTATUS[@]}")
  [ "${st[*]}" = "0 0" ] || failed "$t ($(cat "$P/why" 2> /dev/null || echo "unpack, tar's message is above"))"
  # the download runs while tar unpacks: its seconds are in the last column
  echo "TAR $t $(awk '{s += $1} END {printf "%.0f", s}' "$P/sizes") 0 $((SECONDS - t0))" >> "$LOG" || failed "$t (log)"
done
# TAR.links (small tars of relative links, listed in SHA256SUMS): links that the re-pack had to leave out (they
# pointed into the reference machine's home), unpacked after every tar of the list, as the original tar's links were
# the last word on Colab (v05_files_data.tar came last there)
for t in "${TARS[@]}"; do
  grep -qE "  ${t//./\\.}\.links$" "$P/SHA256SUMS" || continue
  if get "$t.links" && (cd "$P" && grep -E "  ${t//./\\.}\.links$" SHA256SUMS | sha256sum -c --quiet -) &&
     tar xf "$P/$t.links" -C "$DEST"; then echo "LINKS $t.links" >> "$LOG"; rm -f "$P/$t.links"
  else failed "$t.links"; fi
done
rm -f "$P/reserve"
