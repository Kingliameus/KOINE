# Koine

Agent-to-agent semantic packets: signed, sealed, compact. A Koine node compiles English
into a packet (intent + typed slots + gist + embedding), seals it to the recipient, and the
recipient's node verifies, routes and renders it. Spec: v0.2 handoff. Build status: M0–M2.

```bash
uv sync
uv run pytest                    # 107 tests, no network or API key needed
./examples/two_nodes.sh          # two daemons: meeting request → scheduler → auto-counter
uv run python scripts/killgate.py   # kill-gate numbers over tests/corpus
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
```

## Layout
| module | role |
|---|---|
| `identity.py` | Ed25519 keys, `did:key`, X25519 derivation, 0600 key files |
| `slots.py`, `packet.py` | typed slots; CBOR int-key envelope + payload codec |
| `crypto.py` | sign/verify, seal/open (XChaCha20-Poly1305), hashcash postage |
| `embed.py`, `registry.json` | Koine-E spaces, int8/binary quantisation |
| `llm/` | `LLMProvider`; `MockProvider` (default, offline); Anthropic/Ollama stubs (M3) |
| `compiler.py`, `render.py` | English → packet, packet → English (verbatim slot check) |
| `interpreter.py`, `router.py`, `handlers/` | verify → gate → decode → route → risk gate |
| `store.py`, `node.py`, `cli.py` | SQLite, FastAPI daemon, typer CLI |
| `transport/` | HTTP (built); WS/relay stubs |

Env: `KOINE_HOME`, `KOINE_LLM` (`mock`), `KOINE_EMBEDDER` (`auto|nomic|hash|…-binary`).
Canonical encoder: `uv sync --extra nomic` then `KOINE_EMBEDDER=nomic`.

See `REPORT.md` for kill-gate results and spec deviations.
