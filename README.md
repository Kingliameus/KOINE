# Koine

Agent-to-agent semantic packets: signed, sealed, compact. A Koine node compiles English
into a packet (intent + typed slots + gist + embedding), seals it to the recipient, and the
recipient's node verifies, routes and renders it. Spec: v0.2 handoff. Build status: M0–M2,
plus M3: real LLM providers, an A2A v1.0 binding, context blobs, groups, an MCP server, Docker.
Deploying: see `DEPLOY.md`.

```bash
uv sync
uv run pytest                    # no network or API key needed
./examples/two_nodes.sh          # two daemons: meeting request → scheduler → auto-counter
uv run python scripts/killgate.py   # kill gate over tests/corpus (exit 0 = pass)
```

## CLI
```bash
koine --home ~/.koine-will init --name will --port 7420 --tz America/Chicago
koine --home ~/.koine-will serve
koine contact add <did> <endpoint> [--trust]
koine send <did|name> "Can we meet Tuesday 3pm CT about the TAI data license? Budget $40k."
koine inbox [--thread ID]
koine drafts
koine approve <draft_id>
koine stats

# dev teams: shared context + fan-out
koine group create core Bob Carol
koine send @core "Phase 2 starts Monday 9am CT." --attach plan.md   # plan pushed once per peer
koine share spec.md --to @core ; koine blob list ; koine blob get <sha>

# agents
koine mcp                       # MCP server (stdio): claude mcp add koine -- koine mcp
KOINE_LLM=anthropic koine send Bob "..."   # Claude compiles/renders (default claude-opus-5-5)
```

## Layout
| module | role |
|---|---|
| `identity.py` | Ed25519 keys, `did:key`, X25519 derivation, 0600 key files |
| `slots.py`, `packet.py` | typed slots; CBOR int-key envelope + payload codec |
| `crypto.py` | sign/verify, seal/open (XChaCha20-Poly1305), hashcash postage |
| `embed.py`, `registry.json` | Koine-E spaces, int8/binary quantisation |
| `llm/` | `LLMProvider`; `MockProvider` (default, offline); `AnthropicProvider` (structured outputs); `OllamaProvider` |
| `compiler.py`, `render.py` | English → packet, packet → English (verbatim slot check) |
| `interpreter.py`, `router.py`, `handlers/` | verify → gate → decode → route → risk gate |
| `store.py`, `node.py`, `cli.py` | SQLite, FastAPI daemon, typer CLI |
| `transport/`, `a2a.py` | native HTTP; A2A v1.0 JSON-RPC carrier (`a2a+https://…`); WS/relay stubs |
| `blobs.py` | context blobs: sealed per peer, sha256-addressed, referenced from packets |
| `mcp_server.py` | MCP tools for Claude Code and other agents |

Env: `KOINE_HOME`, `KOINE_LLM` (`mock|anthropic|ollama`), `KOINE_LLM_MODEL`, `KOINE_EMBEDDER`
(`auto|nomic|hash|…-binary`). Extras: `anthropic`, `mcp`, `nomic`.
Canonical encoder: `uv sync --extra nomic` then `KOINE_EMBEDDER=nomic`.

Size claims: a packet is **~2.4× smaller than the equivalent authenticated email on the wire**
(headers + MIME + DKIM), but **larger than the bare email body**. With shared context the gap
grows: in a 10-message team thread about one plan, Koine sent **34× fewer bytes** than email,
which re-attaches the file every time. See `REPORT.md` for the kill gate, the baselines and the spec deviations.

## License

Apache License 2.0. See [`LICENSE`](LICENSE).
