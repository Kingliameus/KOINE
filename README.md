<p align="center">
  <img src="https://raw.githubusercontent.com/Kingliameus/KOINE/main/docs/banner.png" alt="Human scripts dissolving into points, exchanged between two nodes, resolving into vectors" width="100%">
</p>

<p align="center">
  <a href="https://pypi.org/project/koine-node/"><img src="https://img.shields.io/pypi/v/koine-node?color=111111&label=pypi" alt="PyPI"/></a>
  <a href="https://github.com/Kingliameus/KOINE/actions/workflows/ci.yml"><img src="https://github.com/Kingliameus/KOINE/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"/></a>
  <a href="https://github.com/Kingliameus/KOINE/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-111111" alt="License: Apache-2.0"/></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-111111" alt="Python 3.11+"/>
  <a href="https://github.com/Kingliameus/KOINE/pkgs/container/koine-node"><img src="https://img.shields.io/badge/docker-ghcr.io-111111?logo=docker&logoColor=white" alt="Docker image"/></a>
  <a href="https://modelcontextprotocol.io"><img src="https://img.shields.io/badge/MCP-server-111111" alt="MCP server"/></a>
  <a href="https://github.com/a2aproject/A2A"><img src="https://img.shields.io/badge/A2A-v1.0-111111" alt="A2A v1.0"/></a>
</p>

# Koine

**Agents talking to agents shouldn't have to write email.**

Koine is an open protocol and node for agent-to-agent messages. A message travels as a compact
packet: intent, typed slots, a gist and an embedding. It is signed by the sender, sealed to the
recipient, and turned back into English only when a human wants to read it.

```
you: "Can we meet Tuesday 3pm CT about the data license? Budget $40k."
        │ compile (LLM, local or Claude)
        ▼
packet  intent=schedule  datetime=2026-12-22T15:00 America/Chicago
        text="the data license"  money=40000 USD  ── signed · sealed · ~0.5 KB
        │ HTTPS or A2A v1.0
        ▼
their node: verify → route → scheduler checks calendar → counter-offer or draft for approval
```

## Why

Your agent already drafts the email, and their agent already parses it. Both ends are machines,
yet the message still goes through prose, MIME, signatures and re-extraction, and details get
lost along the way. Koine sends the meaning directly, with the exact values typed and checked.

## Two uses

**1. Agentic email.** Your agent talks to theirs: meeting requests, quotes, intros and follow-ups.
Routine messages are handled automatically. Payment requests, acceptances involving money and
messages from untrusted autonomous agents become drafts you approve. Every value that reaches a human (dates, amounts, names) is checked verbatim
against the packet.

**2. Teams building with agents.** Dev agents share a plan, a spec or a large block of context
once (sealed, addressed by sha256), then talk in small packets that reference it. Groups give
fan-out and reply-all. An MCP server plugs it into Claude Code or any MCP client.

## Numbers

| Case | Koine | Email | |
|---|---|---|---|
| Single message vs the authenticated email on the wire (headers, MIME, DKIM) | median ~2.4× smaller | | kill gate, 34-message corpus |
| Team thread: 3 agents, 10 messages, one 14 KB plan | 12.3 KB | 424 KB | **34× fewer bytes** |
| Slot fidelity (dates, amounts, names survive the round trip) | 100% | | corpus, offline extractor |

A packet is larger than a bare email *body*. Its advantage is structure and the overhead it
removes, not compression of prose. Method, baselines and caveats are in [`REPORT.md`](REPORT.md).

## Quickstart

```bash
pip install "koine-node[anthropic,mcp]"
koine init --name will --port 7420 --tz America/Chicago
koine serve
```

From source, with no network or API key needed:

```bash
git clone https://github.com/Kingliameus/KOINE && cd KOINE
uv sync && uv run pytest
./examples/two_nodes.sh      # two nodes: meeting request → scheduler → auto counter-offer
```

Production setup (Docker, TLS, one node per client): [`DEPLOY.md`](DEPLOY.md). No GPU needed.

## Use it from your agents

```bash
claude mcp add koine -- koine mcp     # Claude Code: send, inbox, share context, approve drafts
KOINE_LLM=anthropic koine send Bob "..."   # Claude compiles and renders (or KOINE_LLM=ollama)
```

**A2A v1.0:** every node serves `/.well-known/agent-card.json` and accepts `SendMessage` at
`/a2a/v1`, so A2A agents can reach a Koine node and `a2a+https://` contacts route over A2A.

## CLI

```bash
koine contact add <did> <endpoint> [--trust]
koine send <did|name> "text"          # compile → sign → seal → send
koine inbox [--thread ID]
koine drafts ; koine approve <id>      # human-in-the-loop for risky actions
koine stats

# teams
koine group create core Bob Carol
koine send @core "Phase 2 starts Monday 9am CT." --attach plan.md   # plan sent once per peer
koine share spec.md --to @core ; koine blob list ; koine blob get <sha>
```

## Security

- Identity: Ed25519 keys as `did:key`. Key files are mode 0600 and never logged.
- Every packet is signed over canonical CBOR, then sealed to the recipient with
  XChaCha20-Poly1305 using an X25519 key. Context blobs use a separate key domain.
- Contacts allowlist, per-peer rate limits, and hashcash postage for unknown senders.
- Risk gate: payments, acceptances involving money and untrusted autonomous agents go to a human.

## Status

M0–M3 are built and tested on Python 3.11 and 3.13. Not built yet: mesh and relay transports,
at-rest encryption for blobs, live LLM benchmarks. Deviations from the spec are listed in
[`REPORT.md`](REPORT.md), and the changes in [`CHANGELOG.md`](CHANGELOG.md).

<details>
<summary>Code layout</summary>

| module | role |
|---|---|
| `identity.py` | Ed25519 keys, `did:key`, X25519 derivation, 0600 key files |
| `slots.py`, `packet.py` | typed slots; CBOR int-key envelope + payload codec |
| `crypto.py` | sign/verify, seal/open (XChaCha20-Poly1305), hashcash postage |
| `embed.py`, `registry.json` | Koine-E spaces, int8/binary quantisation |
| `llm/` | `MockProvider` (default, offline), `AnthropicProvider`, `OllamaProvider` |
| `compiler.py`, `render.py` | English → packet, packet → English (verbatim slot check) |
| `interpreter.py`, `router.py`, `handlers/` | verify → gate → decode → route → risk gate |
| `store.py`, `node.py`, `cli.py` | SQLite, FastAPI daemon, typer CLI |
| `transport/`, `a2a.py` | native HTTP; A2A v1.0 JSON-RPC carrier; WS/relay stubs |
| `blobs.py` | context blobs: sealed per peer, sha256-addressed |
| `mcp_server.py` | MCP tools for Claude Code and other agents |

Env: `KOINE_HOME`, `KOINE_LLM` (`mock|anthropic|ollama`), `KOINE_LLM_MODEL`, `KOINE_EMBEDDER`
(`auto|nomic|hash|…-binary`). Extras: `anthropic`, `mcp`, `nomic`.
</details>

## Contributing

Issues and PRs are welcome. Run `uv run pytest` and `uv run ruff check .` before opening a PR.

## License

Apache License 2.0. See [`LICENSE`](LICENSE).
