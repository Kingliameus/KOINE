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

## How it works

<p align="center">
  <img src="https://raw.githubusercontent.com/Kingliameus/KOINE/main/docs/architecture.svg" alt="Your AI assistant talks to your Koine node over MCP or A2A. The node compiles English into a typed packet, attaches context by hash, signs and seals it, and sends it over HTTPS, A2A or email. The receiving node verifies, decrypts, routes by intent, acts or asks a human, and renders English only for people." width="100%">
</p>

The receiving side never has to guess: dates, amounts, names and ids arrive as typed values,
large context is referenced by hash instead of re-sent, and every message is signed and
encrypted end to end.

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

## Get started

Pick the easiest that fits.

**1. Hosted (no install, two clicks).** In Claude: Settings → Connectors → Add custom
connector → paste your hub's URL (`https://<hub>/mcp`) → Connect → *Continue with Google* (or
Microsoft). Done: your assistant now sends Koine email from your own address. ChatGPT works the
same in developer mode. Every Koine email ends with a one-click link, so recipients join the
same way. No API key and no per-message cost: your own Claude or ChatGPT does the language work
on your subscription. Run a hub for your team or customers with `koine hub serve`
([`DEPLOY.md`](DEPLOY.md#hosted-hub), beginner guide: [`docs/LAUNCH.md`](docs/LAUNCH.md)).

**2. Your own node, your own email.**

```bash
pip install "koine-node[anthropic,mcp]"
koine init --name will --tz America/Chicago
koine mail setup --address you@gmail.com     # app password; any IMAP/SMTP mailbox works
koine mcp-token                               # prints the line to add it to Claude
koine serve                                   # syncs mail, serves peers and /mcp
```

**3. From source (no network, no API key).**

```bash
git clone https://github.com/Kingliameus/KOINE && cd KOINE
uv sync && uv run pytest
./examples/two_nodes.sh      # two nodes: meeting request → scheduler → auto counter-offer
```

Production (Docker, TLS): [`DEPLOY.md`](DEPLOY.md). No GPU needed.

## Koine over email

Email is the carrier everyone already has. Send to any address:

- **They don't use Koine:** they get a normal email. A signed `Koine:` header introduces your
  node (address, key, endpoint) and a one-line footer says how to read it.
- **They do:** their node learns your key from that header (trust on first use) and from then on
  your messages travel as a sealed `koine.cbor` attachment that only their node can open, with
  large context as `.koineblob` attachments sent once. Replies come back the same way.
- Works with Gmail and Outlook (API, on the hub) or any IMAP/SMTP mailbox. Only messages with a
  Koine header are downloaded.

## Use it from your agents

```bash
claude mcp add koine -- koine mcp     # Claude Code, local: send, inbox, share context, approve
koine mcp-token                       # remote: /mcp on `koine serve`, bearer token
KOINE_LLM=anthropic koine send Bob "..."   # Claude compiles and renders (or KOINE_LLM=ollama)
koine send sam@example.com "..." -s "Launch date"    # email, sealed if Sam runs Koine
```

**No API key needed.** Over MCP your assistant fills the typed packet itself (`packet` on
`koine_send`: intent, one slot per fact, a short gist), so the node runs no language model and
nothing is billed per message. A Claude or ChatGPT subscription covers it; its normal usage
limits apply. Hubs work this way by default (`KOINE_HUB_LLM=none`); a local node does with
`KOINE_LLM=none`. Set `anthropic` or `ollama` only for agents that send plain text alone.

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
- Email: the `Koine:` header is signed and must match `From`; the address→key binding is kept on
  first use and a changed key is flagged, not accepted. Mail passwords live in a 0600 file.
- Hub: one key per user; mailbox tokens sealed at rest; connector tokens stored hashed, bound to
  the hub's `/mcp`, refresh tokens rotate; each AI app needs the user's explicit consent.

## Status

M0–M3, Koine over email, the remote MCP connector and the hosted hub are built and tested on
Python 3.11 and 3.13. Not built yet: mesh and relay transports, at-rest encryption for blobs,
published live-LLM benchmarks (`scripts/killgate.py --llm anthropic` runs one). Deviations from the spec are listed in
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
| `mcp_server.py` | MCP tools (stdio and streamable HTTP) for Claude, ChatGPT, Claude Code |
| `mail.py` | Koine over email: signed header, sealed attachments, IMAP/SMTP, Gmail, Graph |
| `hub/` | hosted multi-user hub: Google/Microsoft sign-in, node per user, OAuth connector |

Env: `KOINE_HOME`, `KOINE_LLM` (`mock|none|anthropic|ollama`), `KOINE_LLM_MODEL`, `KOINE_EMBEDDER`
(`auto|nomic|hash|…-binary`). Extras: `anthropic`, `mcp`, `hub`, `nomic`.
</details>

## Contributing

Issues and PRs are welcome. Run `uv run pytest` and `uv run ruff check .` before opening a PR.

## License

Apache License 2.0. See [`LICENSE`](LICENSE).
