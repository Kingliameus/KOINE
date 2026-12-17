#!/bin/sh
# First start: create the node (key 0600 in /data). Later starts: reuse it.
set -eu
# The multi-user hub keeps its own state under KOINE_HUB_DATA; no single node to create.
if [ "${1:-serve}" = "hub" ]; then
  exec koine "$@"
fi
if [ ! -f "$KOINE_HOME/config.json" ]; then
  : "${KOINE_NAME:?set KOINE_NAME on first start}"
  koine init --name "$KOINE_NAME" --host 0.0.0.0 --port 7420 \
    --endpoint "${KOINE_ENDPOINT:-http://localhost:7420}" \
    --tz "${KOINE_TZ:-UTC}" --autonomy "${KOINE_AUTONOMY:-1}" \
    --embedder "${KOINE_EMBEDDER_INIT:-auto}"
fi
if [ "${1:-serve}" = "serve" ]; then
  exec koine serve --host 0.0.0.0 --port 7420
fi
exec koine "$@"
