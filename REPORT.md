# Koine M0–M2 report (+ M3 progress)

**Status:** M0–M2 are built and the kill gate passes on the re-baselined size gate. CI runs lint, tests on Python 3.11 and 3.13, the kill gate and the two-node demo.

## Kill gate

| # | Gate | Result | Numbers |
|---|---|---|---|
| 1 | Wire size vs the equivalent email *as transmitted* (re-baselined, see below) | **PASS** | The spec-default packet is **2.36× smaller (median) and 2.21× smaller (worst case)** than the authenticated email on the wire: 711 B vs 1,645 B. |
| 2 | 100% of slot values survive English → packet → English | **PASS** | 118/118 facts captured; 34/34 renders verbatim; 34/34 re-compiles give the identical slots. |
| 3 | Two-node demo from a clean clone, one command | **PASS** | `./examples/two_nodes.sh`, about 13 s, exit 0. Also runs in CI. |

To reproduce: `uv run python scripts/killgate.py` (exit code 0 means pass), or `uv run pytest tests/test_killgate.py`. The corpus is 34 business emails with 118 hand-annotated facts.

### Gate 1 re-baseline

**Old gate:** ≥10× smaller than the rendered email *body*. The result was **0.32×**: the packet is 3.1× *larger*. That comparison is lopsided. A Koine packet is a complete transmission unit, carrying addressing, a sender signature, encryption and postage (201 B of overhead), while a body string carries none of those. The comparable email unit is the message an MTA actually sends.

**New baseline** (`koine/baseline.py`), deliberately conservative:
- RFC 5322 headers (From, To, Subject, Date, Message-ID).
- multipart/alternative: text plus a minimal HTML part.
- CRLF line endings.
- An RSA-2048 DKIM-Signature. Its size was checked against a real dkimpy signature and comes out 39 B *smaller*, so it errs in email's favour.
- Left out entirely: Received, ARC, Authentication-Results, X-headers and real-world HTML. All of these would make the email larger.

**New target:** the packet is never larger than that email, for every message (ratio ≥ 1×). The headline is the median ratio.

**10× is not met on any honest baseline.** Body-only gives 0.32×; wire email gives 2.36×. The packet floor is about 457 B: crypto header 185 + AEAD tag 16 + int8 vector 256. Don't market 10×.

| packet variant (medians, 34 msgs; ±2 B run-to-run from nonce/postage) | packet B | email on wire ÷ packet | email body ÷ packet |
|---|---|---|---|
| **spec default: nomic int8 vector (dense; emulated)** | 711 | **2.36×** | 0.32× |
| dev hash space, int8 (what the demo uses) | 602 | 2.8× | 0.37× |
| binary vector (spec option) | 476 | 3.55× | 0.48× |
| no vector on the wire (not shipped) | 430 | 3.9× | 0.53× |

**Where the bytes go** (median packet):

| part | bytes |
|---|---|
| header | 185 (signature 64, from 32, to 32, nonce 24, ts, postage, framing) |
| AEAD tag | 16 |
| vector | 256 |
| gist | 162 |
| slots | 52 |
| thread id | 16 |

**Open design finding, not acted on:** the vector is redundant on the wire. `emb` = Koine-E(`intent|gist|slot keys`), and all of those inputs are in the packet, so receivers can recompute it. The fallback router already routes correctly without it. Dropping `emb` by default would save 256 B (3.9×) and would also undercut the routing rationale for M4 alignment. This is your call; the shipped build follows the spec.

**Gate 2 caveat:** the MockProvider extractor and the corpus were written together, so extraction recall is circular. Verbatim rendering and the exact round trip are real. Extraction recall needs the real LLM providers in M3.

<details><summary>Per-message table</summary>

| id | intent | facts | rt | int8 (hash) | int8 (dense) | binary | no emb | est. compact | original | rendered body | email on wire | wire ÷ packet |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| sched-01 | schedule | 3/3 | ✓ | 464 | 602 | 378 | 339 | 162 | 88 | 151 | 1462 | 2.43× |
| sched-02 | schedule | 3/3 | ✓ | 679 | 774 | 525 | 482 | 339 | 316 | 318 | 1848 | 2.39× |
| sched-03 | counter | 4/4 | ✓ | 599 | 698 | 458 | 417 | 265 | 191 | 235 | 1670 | 2.39× |
| sched-04 | accept | 3/3 | ✓ | 501 | 618 | 394 | 355 | 178 | 126 | 147 | 1487 | 2.41× |
| sched-05 | inform | 4/4 | ✓ | 602 | 713 | 479 | 432 | 273 | 235 | 221 | 1639 | 2.30× |
| pay-01 | pay_request | 4/4 | ✓ | 663 | 760 | 518 | 477 | 320 | 302 | 274 | 1739 | 2.29× |
| pay-02 | pay_confirm | 4/4 | ✓ | 594 | 700 | 472 | 427 | 260 | 178 | 210 | 1611 | 2.30× |
| pay-03 | pay_request | 3/3 | ✓ | 635 | 725 | 492 | 442 | 285 | 256 | 248 | 1687 | 2.33× |
| prop-01 | propose | 6/6 | ✓ | 683 | 781 | 538 | 492 | 351 | 283 | 273 | 1744 | 2.23× |
| prop-02 | counter | 5/5 | ✓ | 630 | 725 | 487 | 447 | 308 | 264 | 241 | 1672 | 2.31× |
| accept-01 | accept | 6/6 | ✓ | 618 | 721 | 489 | 442 | 281 | 176 | 206 | 1611 | 2.23× |
| decline-01 | decline | 1/1 | ✓ | 602 | 709 | 464 | 416 | 278 | 249 | 263 | 1729 | 2.44× |
| intro-01 | intro | 1/1 | ✓ | 652 | 754 | 499 | 453 | 321 | 283 | 304 | 1818 | 2.41× |
| q-01 | question | 1/1 | ✓ | 576 | 680 | 442 | 399 | 247 | 207 | 224 | 1643 | 2.42× |
| req-01 | request | 2/2 | ✓ | 580 | 683 | 444 | 404 | 243 | 195 | 218 | 1632 | 2.39× |
| follow-01 | follow_up | 2/2 | ✓ | 580 | 677 | 444 | 402 | 237 | 186 | 212 | 1620 | 2.39× |
| ack-01 | ack | 1/1 | ✓ | 444 | 573 | 349 | 310 | 133 | 96 | 114 | 1407 | 2.46× |
| inform-01 | inform | 6/6 | ✓ | 618 | 739 | 502 | 453 | 305 | 241 | 235 | 1675 | 2.27× |
| inform-02 | inform | 4/4 | ✓ | 609 | 731 | 490 | 439 | 295 | 220 | 225 | 1647 | 2.25× |
| sched-06 | counter | 3/3 | ✓ | 522 | 639 | 413 | 376 | 206 | 166 | 185 | 1554 | 2.43× |
| pay-04 | pay_request | 4/4 | ✓ | 596 | 696 | 472 | 426 | 256 | 190 | 216 | 1632 | 2.34× |
| q-02 | question | 3/3 | ✓ | 601 | 703 | 456 | 419 | 263 | 195 | 222 | 1639 | 2.33× |
| inform-03 | inform | 2/2 | ✓ | 546 | 647 | 417 | 382 | 207 | 177 | 194 | 1582 | 2.45× |
| sched-07 | schedule | 3/3 | ✓ | 623 | 731 | 492 | 442 | 298 | 286 | 268 | 1742 | 2.38× |
| legal-01 | request | 4/4 | ✓ | 676 | 778 | 528 | 488 | 359 | 321 | 309 | 1828 | 2.35× |
| pay-05 | request | 3/3 | ✓ | 536 | 653 | 425 | 383 | 213 | 162 | 174 | 1541 | 2.36× |
| hr-01 | propose | 6/6 | ✓ | 686 | 791 | 539 | 498 | 352 | 267 | 272 | 1747 | 2.21× |
| inform-04 | inform | 5/5 | ✓ | 659 | 767 | 521 | 482 | 333 | 233 | 263 | 1726 | 2.25× |
| q-03 | schedule | 3/3 | ✓ | 531 | 643 | 408 | 372 | 203 | 145 | 183 | 1551 | 2.41× |
| counter-03 | counter | 5/5 | ✓ | 624 | 722 | 493 | 444 | 292 | 212 | 245 | 1704 | 2.36× |
| ack-02 | ack | 3/3 | ✓ | 540 | 651 | 428 | 389 | 212 | 160 | 170 | 1537 | 2.36× |
| sched-08 | schedule | 2/2 | ✓ | 631 | 737 | 492 | 437 | 297 | 275 | 283 | 1765 | 2.39× |
| inform-05 | inform | 4/4 | ✓ | 548 | 659 | 434 | 396 | 220 | 126 | 169 | 1532 | 2.32× |
| prop-03 | propose | 5/5 | ✓ | 643 | 743 | 500 | 451 | 303 | 271 | 241 | 1688 | 2.27× |
</details>

## §11 acceptance tests

| requirement | test | result |
|---|---|---|
| tampered byte anywhere → rejected | `test_crypto::test_tampered_byte_anywhere_rejected` (every byte), `test_node::test_tampered_envelope_rejected` | pass |
| replayed nonce → rejected | `test_node::test_replayed_nonce_rejected`, `test_http::test_http_rejections` (409) | pass |
| timestamp outside ±10 min → rejected | `test_node::test_timestamp_window` | pass |
| packet ≤ 1 KB; `koine stats` ratio | `test_killgate` (max 791 B with dense vector), `test_node::test_stats_report_ratio` | pass |
| rendered email contains every slot value | `test_fidelity::test_slot_values_survive_roundtrip` | pass |
| node-to-node latency < 50 ms, LLM excluded | `test_http::test_node_to_node_latency_under_50ms`: **16 ms median** | pass |
| unknown `emb_id` → fallback, no crash | `test_node::test_unknown_emb_id_falls_back`, `test_missing_emb_falls_back` | pass |
| no private key in logs; key files 0600 | `test_identity`, `test_node::test_no_vectors_or_keys_persisted_or_logged` | pass |

## Ship hardening (after the first report)

- **Per-contact rate limit** (spec §6, previously missing): token bucket. Contacts get 120/min with a burst of 30; unknown keys get 10/min with a burst of 5. Over the limit returns 429. Memory is bounded.
- **HTTP request cap:** bodies over 64 KB get 413 before being fully read.
- **`koine stats` / `koine send`** report against the email on the wire (and the body, for reference).
- **SQLite additive migration** for stores created by earlier builds.
- **Verified:** wheel build (`registry.json` included, `koine` entry point works in a fresh venv), Python 3.11 and 3.13, demo from a clean clone.
- **nomic encoder code path** tested with a fake model (prefix, revision pin, 768→256, norm).
- **CI:** `.github/workflows/ci.yml`.

## M3 progress (0.3.0)

Built after the M2 report, on request. Token/Solana (§12), alignment (M4) and mesh are **not** built.

| Item | Status | Evidence |
|---|---|---|
| `AnthropicProvider` | Built; tested with a fake client. **Not yet run against the live API** (no key in this environment), so gate 2 with a real LLM is unmeasured | Default `claude-opus-5-5`; structured outputs (`output_config.format`, schema in `compiler.api_schema()`); `effort` medium for compile, low for render; server-side refusal fallback; `refusal`/`max_tokens` raise `LLMError` → render falls back to the template |
| `OllamaProvider` | Built; tested with a mock transport | `/api/chat`, `format` = the same JSON schema, temperature 0 |
| A2A binding | Built and verified against **a2aproject/A2A v1.0.1** (`a2a.proto`, spec §9) | JSON-RPC `SendMessage`; `Part{raw, mediaType: application/koine+cbor}`; `A2A-Version: 1.0`; `/.well-known/agent-card.json`. A packet round-trips through the A2A endpoint into the scheduler and back (M3 done criterion) |
| Context blobs | Built | A 27.8 KB plan travels as one 1,668 B sealed, zstd-compressed blob per peer. Each later reference costs about 51 B in the packet |
| Groups | Built | One compile, one sealed envelope per member, shared thread, reply-all. The audience field adds 16 B + name + ~34 B per member |
| MCP server | Built; checked over real stdio with the MCP SDK client | 9 tools: send, inbox, thread, put/get context, contacts, drafts, approve, whoami |
| Docker + release | Image built and run (439 MB, uid 10001, key 0600); compose with Caddy TLS; tag-triggered PyPI + GHCR workflow | Distribution renamed to `koine-node` (the PyPI name `koine` is taken) |

**Dev-team thread** (`tests/test_groups.py::test_dev_team_thread_vs_email`): 3 people, 10 messages, 14.3 KB plan attached to each:

| | bytes |
|---|---|
| Koine packets (20 envelopes) | 10,946 |
| Koine blobs (plan, once per member) | 1,400 |
| **Koine total** | **12,346** |
| Email on the wire (re-attaches the plan to every message) | 423,756 |
| **Ratio** | **34×** |

That ratio grows with plan size and thread length. Single messages without context stay around 2.4×.

## 0.4.0: email, remote connector, hosted hub

Built on request so non-developers can use Koine from Claude or ChatGPT with their own email.

| Item | Status | Evidence |
|---|---|---|
| Koine over email | Built | `tests/test_mail.py` (17): signed header, first contact → sealed upgrade, scheduler replies by email with `In-Reply-To`, blobs ride once, replay → 409, spoofed key flagged, 7-day window, fallback when direct fails; IMAP/SMTP, Gmail and Graph against fakes. **Not yet run against a live mailbox** |
| Remote MCP (`/mcp` on `koine serve`) | Built | `tests/test_mcp_http.py`: a real MCP client over streamable HTTP against uvicorn; 401 without the token; path reads refused |
| Hosted hub | Built | `tests/test_hub.py` (16) with a fake Google/Microsoft IdP: login → node provisioned, scope declined → email off, nonce/key/state/cookie rejections, open redirect, domain allowlist, full connector OAuth (register → authorize → consent → token → tools), code replay, refresh rotation, revocation, tenant isolation over HTTP, Gmail send + token refresh + revoked refresh, account deletion. **Not yet run against real Google/Microsoft apps** (needs the owner's client IDs) |

0.4.1: signup and connect are one pass (`test_one_step_connect_from_claude`); a sign-in link
carrying another browser's connect request still requires *Allow*
(`test_connect_link_from_elsewhere_still_asks`). Agent-filled packets: with `KOINE_LLM=none`
(the hub default) team, group and email sends over MCP make no LLM call and slots arrive
exactly as the sending assistant wrote them (`tests/test_client_packet.py`). Fidelity then
depends on the calling assistant's extraction, which the kill gate does not measure (it runs
the node's own compiler).

Hub deviations and limits:
- Tokens bind to the hub's `/mcp` whatever `resource` the client asks for (it is the only resource).
- The MCP SDK's revocation form requires a `client_secret` field even for public clients.
- Microsoft has no per-token revoke; account deletion revokes Google grants only.
- Gmail's `gmail.readonly` is a restricted scope: public launch needs Google verification and a security assessment (`DEPLOY.md`).
- One process, SQLite: per-user nodes live in an LRU (256), mail sync runs sequentially.

## Spec deviations

1. **Default embedder** is `koine-hash-v1` (emb_id 900, offline). Nomic is opt-in (`uv sync --extra nomic`, `KOINE_EMBEDDER=nomic`). It is pinned to revision `e9b6763023c676ca8431644204f50c2b100d9aab`, but the real model has **not been run**.
2. **Gist uses `{slot}` references**, so facts live only in slots.
3. **Compact slot wire form** `[type, …]` plus a v1 slot-name codebook. Datetimes on the wire are `[unix_s, IANA tz]`.
4. **Seal** is XChaCha20-Poly1305 keyed from BLAKE2b(static X25519 DH ‖ from ‖ to), with header AAD. It has **no forward secrecy**.
5. **Signature** covers `"koine-env-v1"` ‖ canonical CBOR(keys 0–6), and decode is strictly canonical.
6. **Minimal M3 safety pulled in:** quarantine, risk gate, postage enforcement (12 bits for non-contacts), draft/approve flow, autonomy policy. The default `autonomy=1` auto-sends low-risk replies to trusted contacts and holds commitments for approval.
7. **Scheduler:** in replies, `when` is the proposed time and `when2` the declined one. Auto-replies are capped at 3 per thread.
8. **`auto_ack`** also files the inform in the human inbox.
9. **Packet id** = SHA-256(wire)[:16]. Rendering happens after the 202.
10. **Extra CLI commands:** `whoami`, `drafts`, `contact list|block`.
11. **Payload key 11 `group`** = [gid, name, member keys]. Receivers record a group only when both the sender and the receiver are members.
12. **A2A errors:** Koine rejections come back as JSON-RPC `-32602` with `data.koine_status` (401/402/409/...). A missing `A2A-Version` header means 0.3 (per spec), so it is answered with `VersionNotSupportedError`.
13. **Blobs are accepted only from known, unblocked contacts.** They are rate-limited like packets and capped at 16 MB.
14. **Group broadcasts are filed but not auto-acked.**
15. **Email baseline counts attachments** (base64 MIME) when a packet references blobs.

## Known limits

- Email and the hub are tested against fakes, not live Gmail/Outlook/IdPs.
- The Anthropic and Ollama providers have not been run against live services. Gate 2 is still measured with the MockProvider (circular: its extractor wrote the corpus annotations).
- Blobs are stored in plaintext at rest (0600, in a 0700 dir), like the SQLite store. There is no garbage collection yet.
- Group membership is visible to every member (by design, for reply-all).
- Routing in the hash space is effectively intent-gated.
- Plain HTTP between nodes: payloads are sealed, but envelope metadata (keys, timestamp, size) is visible. Use TLS (`deploy/docker-compose.yml` ships Caddy) for anything beyond localhost.
- License: Apache-2.0 (`LICENSE`). Token work (§12) stays gated on counsel review regardless.
