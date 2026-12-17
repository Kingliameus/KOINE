# Deploying Koine

A node is one process with one identity (`node.key`, mode 0600) and one SQLite store.
Peers reach it over HTTPS. There is no central server, so each client runs its own node, or you host one node per client.

| What | How |
|---|---|
| Package | `pip install koine-node` (import `koine`, CLI `koine`). Published from a tag by `release.yml` |
| Image | `ghcr.io/kingliameus/koine-node:<version>` (non-root, `/data` volume, port 7420) |
| TLS | Caddy in `deploy/docker-compose.yml` (automatic Let's Encrypt) |
| GPU | Not needed. The LLM runs on the Anthropic API; the optional nomic encoder (137M) runs on CPU. A GPU only helps a self-hosted LLM via Ollama |

## 1. One node on a VPS (TLS included)

DNS: point `koine.example.com` at the server, then:

```bash
git clone https://github.com/Kingliameus/KOINE && cd KOINE
cp deploy/.env.example deploy/.env    # set KOINE_DOMAIN, KOINE_NAME, ANTHROPIC_API_KEY
docker compose -f deploy/docker-compose.yml up -d
docker compose -f deploy/docker-compose.yml exec koine koine whoami
```

On first start the node creates its key in the `koine-data` volume. **Back up that volume**: the key is the identity, and losing it means a new DID.
Card for A2A clients: `https://koine.example.com/.well-known/agent-card.json`.

## 2. Hosting several clients

Run one container per client, each with its own volume and subdomain (`acme.koine.yourco.com`).
Never share a key between clients. Add one site block per client to the Caddyfile, or put each client behind its own compose project. Per-client limits live in each node's `config.json` (`rate_per_min`, `min_postage_unknown`, `autonomy`).

## 3. Self-host without Docker

```bash
pip install "koine-node[anthropic,mcp]"
koine init --name "Acme" --host 127.0.0.1 --port 7420 --endpoint https://koine.acme.com --tz America/Chicago
koine serve   # put a TLS reverse proxy in front (Caddy, nginx); body limit >= 24 MB for blobs
```

## 4. Connect agents

**Claude Code (MCP):**
```bash
claude mcp add koine -- koine --home ~/.koine mcp
```
Tools: `koine_send` (contact or `@group`, `thread`, `context`), `koine_inbox`, `koine_thread`,
`koine_put_context` / `koine_get_context`, `koine_contacts`, `koine_drafts`, `koine_approve`.
Run `koine serve` alongside it so the node can receive. Both processes share the store.

**A2A agents (spec v1.0):** JSON-RPC `SendMessage` at `https://host/a2a/v1` with header
`A2A-Version: 1.0`, carrying one part `{"raw": base64(envelope), "mediaType": "application/koine+cbor"}`
(or `application/koine-blob+cbor` for context). To reach a Koine peer over A2A, store its endpoint as
`a2a+https://host/a2a/v1`.

## 5. Dev teams

```bash
koine group create core Bob Carol                 # everyone needs each other as contacts
koine send @core "Phase 2 starts Monday 9am CT." --attach plan.md
koine share spec.md --to @core                    # push context now, reference it later
koine blob list ; koine blob get <sha>
```
Each member gets one sealed copy of a blob. Later messages carry only its 32-byte hash.
In the test thread (10 messages, 3 people, 14 KB plan), Koine sent **34× fewer bytes than email**.

## Configuration

| Env | Default | |
|---|---|---|
| `KOINE_HOME` | `~/.koine` (`/data` in the image) | node directory |
| `KOINE_LLM` | `mock` | `anthropic` or `ollama` for real compile/render |
| `KOINE_LLM_MODEL` | `claude-opus-5-5` / `llama3.1:8b` | |
| `KOINE_LLM_EFFORT` | medium (compile), low (render) | Anthropic effort |
| `KOINE_LLM_FALLBACKS` | `1` | server-side refusal fallback on supported Claude models |
| `ANTHROPIC_API_KEY` | | or an `ant auth login` profile on a workstation |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | |
| `KOINE_EMBEDDER` | `auto` | `nomic` needs the `nomic` extra (CPU is fine) |

## Releasing (owner)

1. On PyPI, add a trusted publisher for project `koine-node`: repo `Kingliameus/KOINE`, workflow
   `release.yml`, environment `pypi`.
2. Choose a license and add `LICENSE` before the first public release.
3. Bump `version` in `pyproject.toml` and `koine/__init__.py`, then `git tag v0.3.0 && git push origin v0.3.0`.
   Tests run, then the wheel goes to PyPI and the image to GHCR.
