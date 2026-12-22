# Changelog

## Unreleased
- Docs: architecture diagram (`docs/architecture.svg`, light/dark) in the README; beginner launch guide (`docs/LAUNCH.md`: server, Google, Microsoft, Anthropic, connect, payments, public launch).

## 0.4.1 — one-step signup, no API key
- No API key needed: `koine_send` takes `packet` (intent, slots, gist) filled by the calling
  assistant, so a Claude or ChatGPT subscription does the language work and the node makes no
  LLM call. New provider `none` (`KOINE_LLM=none`): plain-text sends are refused with a hint to
  fill `packet`; received packets render by the deterministic template. Hubs default to it
  (`KOINE_HUB_LLM=none`). `koine_inbox` rows include the typed `slots` and `gist`.
- Hub: signup is the connect step. Paste the hub's `/mcp` URL into Claude or ChatGPT, click Connect, then *Continue with Google/Microsoft*: account, node, mailbox and the app's approval happen in one pass. The approval is bound to the browser that saw the connect page, so a forwarded sign-in link still needs an explicit *Allow*.
- Hub: emails end with "Get it in one click: {hub}/?from=mail"; the landing page greets people who arrive from one and leads with the connector URL.
- Hub dashboard: a ✓ checklist (signed in, email, connected apps), *Disconnect* per app.
- `NodeConfig.mail_footer_link`: signup link in the email footer (two short lines, no quoted-printable wrap of the link).

## 0.4.0 — email, remote connector, hosted hub
- **Koine over email** (`mail.py`): a signed `Koine:` discovery header (address, DID, endpoint; must match `From`), sealed `koine.cbor` packets and `.koineblob` context as attachments, trust-on-first-use address→key binding with conflict flagging, a 7-day email replay window. Mailboxes: IMAP/SMTP (app passwords; presets for Gmail, iCloud, Fastmail), Gmail API, Microsoft Graph. Non-Koine recipients get a normal email with a one-line footer.
- Node: `send_text`/`koine send` accept email addresses; replies go back on the carrier they came on; direct delivery falls back to email when a contact has one; `sync_mail` + a background poller in `koine serve`.
- CLI: `koine mail setup|sync|peers`, `koine send --subject`, `koine mcp-token`, `koine hub serve`.
- **Remote MCP**: `koine serve` serves `/mcp` (streamable HTTP, stateless) behind the owner's bearer token. Remote servers never read server-side paths. New tools/args: `koine_check_mail`, `koine_send(subject=…)`, contacts show email.
- **Hosted hub** (`koine/hub`, extra `hub`): sign in with Google or Microsoft (OIDC + PKCE, ID tokens verified against JWKS), one node per user at `/u/<id>`, Gmail/Outlook as the mailbox (tokens sealed at rest, refreshed on demand, turned off when revoked), an OAuth 2.1 authorization server for the `/mcp` connector (dynamic registration, consent page, hashed tokens bound to `/mcp`, rotating refresh tokens, revocation), dashboard, approvals, account deletion, privacy page, optional email-domain allowlist. Deploy: `deploy/hub/`.
- `scripts/killgate.py --llm anthropic|ollama`: runs the kill gate through a real model, with `--workers`, `--limit`, live progress, a per-message issue list and `--out` JSON. A failed compile or render call becomes a failed row instead of stopping the run.

## 0.3.1 — release fixes
- `release.yml`: the `pypi` job now keeps `contents: read` (its job-level `id-token: write` had dropped it, so checkout failed on a private repo).
- CI: the localhost latency test takes its budget from `KOINE_LATENCY_BUDGET_MS` (250 ms on shared runners; the default stays 50 ms).
- README rewritten as the project landing page, with a banner (`docs/banner.png`) and a GitHub social preview (`docs/social-preview.png`).

## 0.3.0 — M3 progress: real LLMs, A2A, dev-team features, deploy
- `llm/anthropic.py`: Claude via the Messages API (default `claude-opus-5-5`), structured JSON output, effort per task, refusal fallback, `LLMError` on refusal/truncation. `llm/ollama.py`: local models via `/api/chat` with JSON-schema `format`.
- `compiler.api_schema()`: a structured-output-safe schema (slot list instead of a typed map); `CompilerOutput` accepts both forms. The system prompt is tightened for real models.
- `a2a.py`: A2A v1.0 binding (JSON-RPC `SendMessage`, agent card, error codes, `A2A-Version`), `A2ATransport`, `AutoTransport` (`a2a+https://` endpoints).
- `blobs.py`: context blobs (sealed per peer, domain-separated key, signed, zstd, sha256-addressed, deduped per peer); `POST /koine/v1/blob`, also over A2A.
- Groups: `GroupRef` (payload key 11), `create_group`/`send_group`, reply-all, spoofing ignored, no auto-ack on broadcasts.
- `mcp_server.py` + `koine mcp`: MCP tools for Claude Code and other agents.
- CLI: `share`, `blob list|get`, `group create|list`, `send @group --attach`, `serve --host/--port`.
- Stats/baseline: email counts attachments; `ratio_total_vs_email_wire` includes blob bytes.
- Packaging: distribution `koine-node` 0.3.0; Dockerfile (non-root, `/data`), `deploy/` compose with Caddy TLS, `release.yml` (PyPI trusted publishing + GHCR), CI builds the image; `DEPLOY.md`.
- License: Apache-2.0 (`LICENSE`, PEP 639 `license`/`license-files` in `pyproject.toml`).

## M0 — identity, packet codec, crypto
- `identity`: Ed25519 keys, `did:key` (z6Mk…) encode/decode, X25519 derivation, 0600 key files (refused on load if group/other readable), secret-free reprs.
- `slots`: 8 typed slot kinds with pydantic models, compact CBOR array wire form, canonical `display()`.
- `packet`: §4.1 envelope + §4.2 payload as canonical CBOR with integer keys; slot-name codebook; zstd when smaller; strict decode (exact key set, canonical re-encode check).
- `crypto`: suite `koine-v1` — Ed25519 sig over keys 0–6, XChaCha20-Poly1305 seal keyed from X25519+BLAKE2b with header AAD, hashcash postage bound to (from, to, ts, nonce).
- Tests: round-trip, every-byte tamper, forged sender, wrong recipient, postage, key-file mode, no secrets in logs.

## M1 — embeddings, compiler, renderer (MockProvider)
- `embed`: `Embedder` interface; canonical `NomicEmbedder` (lazy, cached, Matryoshka 768→256, optional extra `koine[nomic]`) and offline `HashEmbedder` (dev space 900/901); scale-free int8 (256 B) and binary (32 B) quantisation; `registry.json`.
- `llm`: `LLMProvider` + `LLMRequest`; deterministic `MockProvider` backed by a rule-based extractor (`llm/extract.py`); `AnthropicProvider`/`OllamaProvider` are M3 stubs.
- `compiler`: strict JSON schema → pydantic validation (one retry) → gist with `{slot}` refs → embedding of `intent|gist|slot keys`.
- `render`: verbatim check of every slot display string, one retry, template fallback.
- `bench`: corpus runner for the kill gate (wire bytes int8/binary vs original, rendered and MIME email).
- Corpus: 34 realistic business emails, 118 annotated facts (`tests/corpus/corpus.toml`).

## M2 — node daemon, HTTP transport, store, CLI
- `interpreter`: strict decode → version/addressee → Ed25519 → ±10 min window → postage (non-contacts) → replay cache → policy gate (blocked/quarantine) → unseal.
- `router`: handler registry, score = 0.6·intent + 0.4·cosine(emb, descriptors); fallback to local re-embedding of intent+gist for unknown/foreign `emb_id`; risk gate to `human_inbox`.
- `handlers`: `human_inbox`, `scheduler` (availability JSON, accept/counter/propose, booking, per-thread cap), `auto_ack`.
- `node`: FastAPI `POST /koine/v1/inbox`, `GET /.well-known/koine.json`; background dispatch + render; autonomy policy (auto-send vs held drafts); `approve`.
- `store`: SQLite (WAL) contacts, packets, threads, inbox, drafts, nonces; vectors never persisted.
- `cli`: init, serve, whoami, contact add/list/block, send, inbox, drafts, approve, stats.
- `transport`: HTTP; WS/relay stubs. `align.py` M4 stub.
- `examples/two_nodes.sh`, `scripts/killgate.py`, `REPORT.md`.

## Ship pass
- Kill gate 1 re-baselined: packet vs the equivalent email as transmitted (`koine/baseline.py`: RFC 5322 + MIME + RSA-2048 DKIM, CRLF; conservative). Spec-default packet: 2.36× smaller median, 2.21× worst case. Enforced by `tests/test_killgate.py` and `scripts/killgate.py` (non-zero exit on fail).
- `koine stats` / `koine send` report the email-on-wire ratio and the body ratio.
- Per-contact token-bucket rate limit (§6) → 429; HTTP body cap → 413.
- SQLite additive migration; config loader ignores unknown keys.
- Pinned nomic-embed-text-v1.5 revision; nomic code path tested with a fake model.
- CI: ruff, pytest on 3.11/3.13, kill gate, two-node demo.
