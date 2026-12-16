# Koine M0–M2 report

**Status:** M0, M1, M2 built. 107 tests green (`uv run pytest`). `./examples/two_nodes.sh` works from a clean clone. Stopped after M2 as directed.

## Kill gate

| # | Gate | Result | Numbers |
|---|---|---|---|
| 1 | Median wire bytes ≥10× smaller than the rendered English email | **FAIL** | Packet is **3.1× larger** than the email body: median 711 B (canonical dense int8 vector) vs 225 B rendered email. |
| 2 | 100% of slot values survive English → packet → English | **PASS** (with caveat) | 118/118 annotated facts captured; 34/34 renders contain every slot verbatim; 34/34 re-compiles give the identical slot multiset. |
| 3 | Two-node demo from a clean clone, one command | **PASS** | `./examples/two_nodes.sh`: about 13 s, exit 0. |

Corpus: 34 business emails, 118 hand-annotated facts (`tests/corpus/corpus.toml`). To reproduce: `uv run python scripts/killgate.py`.

### Gate 1 in detail (medians over 34 messages)

| packet variant | wire B | rendered email (225 B) ÷ wire | minimal MIME email (1,058 B) ÷ wire |
|---|---|---|---|
| spec default, nomic int8 (dense, emulated with random bytes) | 711 | 0.32× | 1.50× |
| dev hash space, int8 (sparse, so zstd shrinks it) | 602 | 0.38× | 1.78× |
| binary vector (32 B) | 478 | 0.48× | 2.28× |
| no vector on the wire | 430 | 0.53× | — |
| *estimate:* session-compressed header + no vector | 276 | 0.85× | — |

The MIME email is `text/plain` plus an HTML alternative with minimal headers: no DKIM, ARC or Received chain. Real SMTP messages are larger, but I did not measure that.

**Where the bytes go** (median packet): envelope header 185 B (sig 64, from 32, to 32, nonce 24, ts, postage, framing), AEAD tag 16, vector 256, gist 162, slots 52, thread id 16.

**Why 10× can't be reached against the email body.** The fixed crypto header plus the int8 vector come to about 457 B, which is already 2× the median email body. Hitting 10× would need packets of about 22 B, and the Ed25519 signature alone is 64 B. Even with the header compressed and no vector, the gist dominates: from the mock compiler it is 72% of the rendered email's size. A real LLM gist would be shorter, but it is lossy by design.

**Finding: the vector is redundant on the wire.** §5 defines `emb` = Koine-E(`intent|gist|slot keys`), and all of those inputs travel in the same packet. Any receiver can recompute the vector, and a receiver with a different encoder can simply embed the gist with its own model. That is what the fallback router already does: `test_unknown_emb_id_falls_back` routes correctly. So, as specified, the 256 B vector carries zero information. It would only earn its bytes by embedding content that is *not* in the packet (for example the full original text), and §5's own leakage warning applies to exactly that case. This also weakens the case for M4 alignment when it comes to routing.

**Decision needed (Will):**
1. Re-scope gate 1 against a different baseline: either full SMTP on the wire (we are 1.5–2.3× smaller even against minimal MIME), or receiver-side LLM tokens (the agent reads about 52 B of typed slots instead of parsing prose).
2. Change the protocol: drop `emb` from the wire by default (−256 B), compress the header per session (about −150 B), and cap the gist at around 80 chars.
3. Accept that the thesis is fidelity, routing and automation, not bytes.

Doing (2) alone lands at about 1× versus the body, so it doesn't rescue the 10× target.

**Gate 2 caveat:** the MockProvider extractor and the corpus were written together, so extraction recall is circular. What is *not* circular: rendering keeps every slot verbatim (verified, with retry and template fallback), and the English → packet → English → packet round trip is exact. Real extraction recall needs the real LLM providers in M3.

<details><summary>Per-message table</summary>

| id | intent | facts | rt | int8 (hash) | int8 (dense) | binary | no emb | est. compact | original | rendered | MIME |
|---|---|---|---|---|---|---|---|---|---|---|---|
| sched-01 | schedule | 3/3 | ✓ | 464 | 602 | 378 | 339 | 162 | 88 | 151 | 877 |
| sched-02 | schedule | 3/3 | ✓ | 678 | 774 | 525 | 481 | 339 | 316 | 318 | 1258 |
| sched-03 | counter | 4/4 | ✓ | 602 | 698 | 457 | 417 | 265 | 191 | 235 | 1081 |
| sched-04 | accept | 3/3 | ✓ | 500 | 618 | 394 | 355 | 178 | 126 | 147 | 902 |
| sched-05 | inform | 4/4 | ✓ | 601 | 713 | 479 | 431 | 273 | 235 | 221 | 1052 |
| pay-01 | pay_request | 4/4 | ✓ | 660 | 760 | 519 | 474 | 320 | 302 | 274 | 1150 |
| pay-02 | pay_confirm | 4/4 | ✓ | 593 | 700 | 477 | 429 | 260 | 178 | 210 | 1024 |
| pay-03 | pay_request | 3/3 | ✓ | 638 | 725 | 492 | 442 | 285 | 256 | 248 | 1098 |
| prop-01 | propose | 6/6 | ✓ | 680 | 781 | 536 | 491 | 351 | 283 | 273 | 1156 |
| prop-02 | counter | 5/5 | ✓ | 628 | 724 | 489 | 448 | 308 | 264 | 241 | 1083 |
| accept-01 | accept | 6/6 | ✓ | 618 | 720 | 488 | 441 | 281 | 176 | 206 | 1024 |
| decline-01 | decline | 1/1 | ✓ | 601 | 709 | 467 | 419 | 278 | 249 | 263 | 1141 |
| intro-01 | intro | 1/1 | ✓ | 651 | 753 | 498 | 453 | 321 | 283 | 304 | 1226 |
| q-01 | question | 1/1 | ✓ | 578 | 680 | 444 | 400 | 247 | 207 | 224 | 1055 |
| req-01 | request | 2/2 | ✓ | 578 | 682 | 442 | 404 | 243 | 195 | 218 | 1045 |
| follow-01 | follow_up | 2/2 | ✓ | 575 | 676 | 443 | 401 | 237 | 186 | 212 | 1033 |
| ack-01 | ack | 1/1 | ✓ | 444 | 573 | 349 | 310 | 133 | 96 | 114 | 823 |
| inform-01 | inform | 6/6 | ✓ | 617 | 739 | 499 | 450 | 305 | 241 | 235 | 1086 |
| inform-02 | inform | 4/4 | ✓ | 607 | 731 | 491 | 441 | 295 | 220 | 225 | 1060 |
| sched-06 | counter | 3/3 | ✓ | 524 | 639 | 412 | 376 | 206 | 166 | 185 | 968 |
| pay-04 | pay_request | 4/4 | ✓ | 598 | 696 | 472 | 425 | 256 | 190 | 216 | 1044 |
| q-02 | question | 3/3 | ✓ | 599 | 703 | 460 | 419 | 263 | 195 | 222 | 1051 |
| inform-03 | inform | 2/2 | ✓ | 545 | 647 | 417 | 379 | 207 | 177 | 194 | 996 |
| sched-07 | schedule | 3/3 | ✓ | 621 | 730 | 488 | 443 | 298 | 286 | 268 | 1153 |
| legal-01 | request | 4/4 | ✓ | 675 | 776 | 528 | 486 | 359 | 321 | 309 | 1237 |
| pay-05 | request | 3/3 | ✓ | 537 | 653 | 428 | 389 | 213 | 162 | 174 | 954 |
| hr-01 | propose | 6/6 | ✓ | 684 | 791 | 540 | 497 | 352 | 267 | 272 | 1158 |
| inform-04 | inform | 5/5 | ✓ | 659 | 767 | 527 | 484 | 333 | 233 | 263 | 1138 |
| q-03 | schedule | 3/3 | ✓ | 532 | 643 | 408 | 371 | 203 | 145 | 183 | 965 |
| counter-03 | counter | 5/5 | ✓ | 624 | 726 | 491 | 444 | 292 | 212 | 245 | 1116 |
| ack-02 | ack | 3/3 | ✓ | 543 | 652 | 427 | 389 | 212 | 160 | 170 | 950 |
| sched-08 | schedule | 2/2 | ✓ | 630 | 737 | 494 | 442 | 297 | 275 | 283 | 1175 |
| inform-05 | inform | 4/4 | ✓ | 546 | 660 | 434 | 395 | 220 | 126 | 169 | 945 |
| prop-03 | propose | 5/5 | ✓ | 648 | 743 | 508 | 457 | 303 | 271 | 241 | 1100 |
</details>

## §11 acceptance tests

| requirement | test | result |
|---|---|---|
| tampered byte anywhere → rejected | `test_crypto::test_tampered_byte_anywhere_rejected` (every byte, 2 bit flips), `test_node::test_tampered_envelope_rejected` | pass |
| replayed nonce → rejected | `test_node::test_replayed_nonce_rejected`, `test_http::test_http_rejections` (HTTP 409) | pass |
| timestamp outside ±10 min → rejected | `test_node::test_timestamp_window` | pass |
| typical packet ≤ 1 KB; `koine stats` ratio | `test_fidelity` (all 34 ≤ 1 KB; max 791 B dense), `test_node::test_stats_report_ratio` | pass |
| rendered email contains every slot value | `test_fidelity::test_slot_values_survive_roundtrip` | pass |
| node-to-node latency < 50 ms, LLM excluded | `test_http::test_node_to_node_latency_under_50ms`: **16 ms median** (includes envelope build and 12-bit postage) | pass |
| unknown `emb_id` → intent+gist fallback, no crash | `test_node::test_unknown_emb_id_falls_back`, `test_missing_emb_falls_back` | pass |
| no private key in logs; key files 0600 | `test_identity` (mode, refuse 0644, repr, logs), `test_node::test_no_vectors_or_keys_persisted_or_logged` | pass |

## Spec deviations

1. **Default embedder is `koine-hash-v1` (emb_id 900), not nomic.** huggingface.co is blocked in the build environment and torch is heavy. The nomic path is implemented (`uv sync --extra nomic`, `KOINE_EMBEDDER=nomic`, Matryoshka layer-norm → 256 → int8) but **untested** against the real model. `registry.json` pins revision `e9b6763023c676ca8431644204f50c2b100d9aab` (HF `main`, last modified 2026-04-07).
2. **Gist uses `{slot}` references**, e.g. `Can we meet {when} about {topic}? Budget {budget}.`, so facts live only in slots.
3. **Compact slot wire form:** `[type, …]` arrays plus a v1 slot-name codebook (common names travel as ints). Datetimes go on the wire as `[unix_s, IANA tz]`; the JSON/LLM side stays ISO-8601 + tz.
4. **Seal** is XChaCha20-Poly1305 keyed from BLAKE2b(static X25519 DH ‖ from ‖ to), with AAD = [v, from, to, ts]. It has no forward secrecy; `crypto.py` is the swap point.
5. **Signature** covers `"koine-env-v1"` ‖ canonical CBOR(keys 0–6). Decode is strict: the key set must be exactly 0–7, and any non-canonical re-encode is rejected.
6. **Pulled forward from M3 in minimal form** (safe defaults): quarantine for unknown senders, the risk gate (`pay_request`, accept+money, auth=2 from an untrusted contact), postage enforcement (12 bits for non-contacts), the draft/approve flow, and an outbound autonomy policy. This provisionally answers open question 1: the default `autonomy=1` auto-sends low-risk replies (counter/ack/propose) to trusted contacts and holds commitments (accept) for approval.
7. **Scheduler:** in replies, `when` is the proposed time and `when2` the declined one. Auto-replies are capped at 3 per thread to prevent loops.
8. **`auto_ack`** also files the inform in the human inbox.
9. **Packet id** = SHA-256(wire)[:16], and `reply_to` uses it. Inbound rendering runs after the 202, keeping the receive path LLM-free.
10. **Extra CLI commands:** `whoami`, `drafts`, `contact list|block`.

## Known limits

- The MockProvider is a heuristic extractor. AnthropicProvider and OllamaProvider are stubs (M3).
- The demo and tests use the hash space; its routing similarity is weak, so routing is effectively intent-gated with vector tie-breaks.
- For agent-drafted outbound packets, "email bytes" in `koine stats` uses the template renderer.
- Not built, per directive: token/Solana, alignment (`align.py` stub), WS/relay (stubs), mesh, A2A binding, postage economics.
