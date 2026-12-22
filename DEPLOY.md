# Deploying Koine

A node is one process with one identity (`node.key`, mode 0600) and one SQLite store.
Peers reach it over HTTPS. There is no central server, so each client runs its own node, or you host one node per client.

| What | How |
|---|---|
| Package | `pip install koine-node` (import `koine`, CLI `koine`). Published from a tag by `release.yml` |
| Image | `ghcr.io/kingliameus/koine-node:<version>` (non-root, `/data` volume, port 7420) |
| TLS | Caddy in `deploy/docker-compose.yml` (automatic Let's Encrypt) |
| Hub | `deploy/hub/docker-compose.yml`: multi-user, sign-in with Google/Microsoft ([below](#hosted-hub)) |
| GPU | Not needed. Over MCP the user's own assistant fills packets (no LLM on the node); otherwise the LLM runs on the Anthropic API. The optional nomic encoder (137M) runs on CPU. A GPU only helps a self-hosted LLM via Ollama |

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
`koine_send` also takes an email address (`subject` optional); `koine_check_mail` syncs now.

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

## 6. Email

Any node can use the owner's mailbox as a carrier (see README, *Koine over email*):

```bash
koine mail setup --address you@gmail.com --provider gmail   # or icloud | fastmail | custom
koine mail sync ; koine mail peers
```
Gmail and iCloud need an app password (2-step verification on). The password is stored in
`mail.json` (mode 0600) unless you pass `--no-store-password` and set `KOINE_MAIL_PASSWORD`.
`koine serve` syncs every `mail_poll_s` seconds (config, default 60).

## 7. Remote MCP connector (one node)

```bash
koine mcp-token          # creates mcp.token (0600) and prints the `claude mcp add` line
koine serve              # now also serves https://<node>/mcp behind that bearer token
```
For connectors that need OAuth sign-in (Claude and ChatGPT web apps), use the hub.

## Hosted hub

One service, many users. Each user signs in with Google or Microsoft and gets their own node
(own key) at `https://<hub>/u/<id>`, Gmail or Outlook as the mailbox, and one connector URL
`https://<hub>/mcp` that Claude and ChatGPT add by URL (OAuth 2.1, dynamic client registration).

Signup is the connect step: a user pastes `https://<hub>/mcp` into Claude, clicks Connect, then
*Continue with Google*. The account, node and mailbox are created and Claude is approved in the
same pass. Emails sent through the hub end with `Get it in one click: https://<hub>/?from=mail`.

Beginner step-by-step guide (server, Google and Microsoft apps, first connect, payments, public launch): [`docs/LAUNCH.md`](docs/LAUNCH.md).

```bash
cp deploy/hub/.env.example deploy/hub/.env      # domain, operator, sign-in apps, LLM key
docker compose -f deploy/hub/docker-compose.yml up -d
```
Without Docker: `pip install "koine-node[hub,anthropic]"`, set the env below, run
`koine hub serve --host 127.0.0.1 --port 8000` behind a TLS proxy.

**Google** (Google Cloud console):
1. APIs & Services → enable the **Gmail API**.
2. OAuth consent screen: app name, support email, privacy policy `https://<hub>/privacy`;
   scopes `openid`, `email`, `profile`, `gmail.send`, `gmail.readonly`.
3. Credentials → OAuth client ID → *Web application*; redirect URI
   `https://<hub>/callback/google`. Put the ID and secret in `GOOGLE_CLIENT_ID/SECRET`.

`gmail.readonly` is a restricted scope. While the app is in *Testing*, only listed test users
(up to 100) can sign in and their refresh tokens expire after 7 days. Going public needs
Google's verification and a yearly third-party security assessment. A Workspace org can mark
the app *Internal* and skip both (team hubs).

**Microsoft** (Entra admin center → App registrations → New):
1. Supported accounts: *any organizational directory and personal Microsoft accounts*
   (or your org only, then set `MICROSOFT_TENANT` to its tenant ID).
2. Redirect URI (Web): `https://<hub>/callback/microsoft`.
3. Certificates & secrets → new client secret. API permissions → Microsoft Graph, delegated:
   `openid`, `email`, `profile`, `offline_access`, `User.Read`, `Mail.Send`, `Mail.Read`.
4. Put the IDs in `MICROSOFT_CLIENT_ID/SECRET`. Publisher verification avoids the
   "unverified" warning for users outside your org.

| Env | Default | |
|---|---|---|
| `KOINE_HUB_URL` | (required) | public origin, https |
| `KOINE_HUB_DATA` | `~/.koine-hub` (`/data` in compose) | `hub.sqlite`, `hub.secret`, `users/<id>/` nodes |
| `KOINE_HUB_SECRET` | generated into the data dir | signs sessions, seals mail tokens; keep it stable |
| `KOINE_HUB_OPERATOR` | | your name + contact, shown on `/privacy` |
| `KOINE_HUB_LLM` | `none` | `none`: users' own Claude/ChatGPT fill packets, the hub makes no API calls. `anthropic`: the hub also compiles plain-text sends (one key, billed to you) |
| `KOINE_HUB_ALLOWED_DOMAINS` | | e.g. `acme.com`: only these emails may sign up |
| `KOINE_HUB_MAIL_POLL_S` | `120` | mailbox sync interval, 0 = off |

**Back up the data volume** (user keys, `hub.sqlite`, `hub.secret`). The hub is one process
with SQLite: scale it up, not out. Users delete their account (node, keys, messages, tokens)
from their page.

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
| `KOINE_MAIL_PASSWORD` | | mailbox app password (instead of storing it in `mail.json`) |

## Releasing (owner)

1. On PyPI, add a trusted publisher for project `koine-node`: repo `Kingliameus/KOINE`, workflow
   `release.yml`, environment `pypi`.
2. Bump `version` in `pyproject.toml` and `koine/__init__.py`, then publish a GitHub release with a new tag `vX.Y.Z` on `main` (or `git tag vX.Y.Z && git push origin vX.Y.Z`).
   Tests run, then the wheel goes to PyPI and the image to GHCR.
