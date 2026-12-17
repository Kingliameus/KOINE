#!/usr/bin/env bash
# Set the GitHub description, homepage, topics and Discussions for discoverability.
set -euo pipefail
REPO="${REPO:-Kingliameus/KOINE}"

gh api -X PATCH "repos/$REPO" \
  -f description="Open protocol + node for agent-to-agent messages: signed, sealed, typed packets instead of email. A2A v1.0, MCP server, Claude/Ollama. Apache-2.0." \
  -f homepage="https://pypi.org/project/koine-node/" \
  -F has_discussions=true \
  --jq '{description, homepage, has_discussions}'

topics=(
  ai-agents agents agent-to-agent agent-communication a2a a2a-protocol
  mcp mcp-server model-context-protocol multi-agent-systems llm protocol
  claude ollama python cryptography ed25519 email
)
args=()
for t in "${topics[@]}"; do args+=(-f "names[]=$t"); done
gh api -X PUT "repos/$REPO/topics" "${args[@]}" --jq .names
