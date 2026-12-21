#!/usr/bin/env bash
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REPOSITORY:-} == Xassemblianist/cppwrf-data ]]
cd "$GITHUB_WORKSPACE"
case "$1" in
  pack)
    [[ $(df -B1 --output=avail . | tail -1) -ge 13958643712 ]] || { echo 'Need 13 GiB'; exit 1; }
    mkdir parts work
    gh release download data-v1 -R "$GITHUB_REPOSITORY" -p SHA256SUMS -D work
    python3 -I ci/v05/pack_v05.py pack
    ;;
  publish)
    [[ ${PUBLISH:-} == true && ${GITHUB_EVENT_NAME:-} == workflow_dispatch ]]
    python3 -I ci/v05/pack_v05.py publish
    ;;
  *) exit 2 ;;
esac
