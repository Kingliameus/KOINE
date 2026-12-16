#!/usr/bin/env bash
# Two-node Koine demo (M2): Alice asks Bob for a meeting; Bob's node routes it to the
# scheduler, finds the slot busy and auto-counters; Alice's inbox shows the rendered email.
# Usage: examples/two_nodes.sh          (needs only `uv`; no network/API key at runtime)
set -euo pipefail
cd "$(dirname "$0")/.."

PORT_A="${KOINE_PORT_A:-7420}"
PORT_B="${KOINE_PORT_B:-7421}"
export KOINE_LLM=mock KOINE_EMBEDDER="${KOINE_EMBEDDER:-hash}"

command -v uv >/dev/null || { echo "error: uv is required (https://docs.astral.sh/uv/)"; exit 1; }
uv sync -q
KOINE="$(pwd)/.venv/bin/koine"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/koine-demo.XXXXXX")"
A="$WORK/alice"; B="$WORK/bob"; PIDS=()
cleanup() { for p in "${PIDS[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null || true; done; rm -rf "$WORK"; }
trap cleanup EXIT

step() { printf '\n\033[1m▶ %s\033[0m\n' "$*"; }
wait_http() { for _ in $(seq 1 100); do curl -fs "$1" >/dev/null 2>&1 && return 0; sleep 0.1; done
              echo "timeout waiting for $1"; return 1; }

step "init nodes"
"$KOINE" --home "$A" init --name Alice --port "$PORT_A" --tz America/Chicago
"$KOINE" --home "$B" init --name Bob --port "$PORT_B" --tz America/Chicago

step "Bob's calendar: busy Tuesdays 14:00-16:00 CT (board meeting)"
cat > "$B/availability.json" <<JSON
{
  "tz": "America/Chicago",
  "working_hours": {"mon": ["09:00","17:00"], "tue": ["09:00","17:00"], "wed": ["09:00","17:00"],
                    "thu": ["09:00","17:00"], "fri": ["09:00","17:00"]},
  "weekly_busy": [{"day": "tue", "start": "14:00", "end": "16:00", "label": "Board meeting"}],
  "busy": [],
  "default_duration_min": 30
}
JSON
cat "$B/availability.json"

step "start daemons"
"$KOINE" --home "$A" serve > "$WORK/alice.log" 2>&1 & PIDS+=($!)
"$KOINE" --home "$B" serve > "$WORK/bob.log" 2>&1 & PIDS+=($!)
wait_http "http://127.0.0.1:$PORT_A/koine/v1/health"
wait_http "http://127.0.0.1:$PORT_B/koine/v1/health"
curl -s "http://127.0.0.1:$PORT_B/.well-known/koine.json"; echo

step "exchange contacts (trusted both ways)"
ADID="$("$KOINE" --home "$A" whoami)"; BDID="$("$KOINE" --home "$B" whoami)"
"$KOINE" --home "$A" contact add "$BDID" "http://127.0.0.1:$PORT_B" --trust
"$KOINE" --home "$B" contact add "$ADID" "http://127.0.0.1:$PORT_A" --trust

step "Alice -> Bob"
MSG='Can we meet Tuesday 3pm CT about the TAI data license? Budget $40k.'
echo "  \"$MSG\""
"$KOINE" --home "$A" send Bob "$MSG" --show

step "waiting for Bob's auto-counter to reach Alice"
for _ in $(seq 1 100); do
  "$KOINE" --home "$A" inbox --json | grep -q '"intent": "counter"' && break; sleep 0.1
done
"$KOINE" --home "$A" inbox --json | grep -q '"intent": "counter"' \
  || { echo "FAIL: no counter in Alice's inbox"; cat "$WORK"/*.log; exit 1; }

step "Bob's node (routing decision)"
"$KOINE" --home "$B" inbox

step "Alice's inbox (rendered from the packet)"
"$KOINE" --home "$A" inbox

step "Alice's agent drafted an accept; held for her approval"
"$KOINE" --home "$A" drafts
DRAFT="$("$KOINE" --home "$A" drafts --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')"
"$KOINE" --home "$A" approve "$DRAFT"
for _ in $(seq 1 100); do
  "$KOINE" --home "$B" inbox --json | grep -q '"intent": "accept"' && break; sleep 0.1
done

step "Bob's node books the meeting"
"$KOINE" --home "$B" inbox --thread "$("$KOINE" --home "$B" inbox --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[-1]["thread"])')" | tail -8
python3 -c 'import json,sys; print("  bob busy:", json.load(open(sys.argv[1]))["busy"])' "$B/availability.json"

step "stats"
echo "[Alice]"; "$KOINE" --home "$A" stats
echo "[Bob]";   "$KOINE" --home "$B" stats

printf '\n\033[1;32m✔ demo complete\033[0m\n'
