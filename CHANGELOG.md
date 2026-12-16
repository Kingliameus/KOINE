# Changelog

## M0 — identity, packet codec, crypto
- `identity`: Ed25519 keys, `did:key` (z6Mk…) encode/decode, X25519 derivation, 0600 key files (refused on load if group/other readable), secret-free reprs.
- `slots`: 8 typed slot kinds with pydantic models, compact CBOR array wire form, canonical `display()`.
- `packet`: §4.1 envelope + §4.2 payload as canonical CBOR with integer keys; slot-name codebook; zstd when smaller; strict decode (exact key set, canonical re-encode check).
- `crypto`: suite `koine-v1` — Ed25519 sig over keys 0–6, XChaCha20-Poly1305 seal keyed from X25519+BLAKE2b with header AAD, hashcash postage bound to (from, to, ts, nonce).
- Tests: round-trip, every-byte tamper, forged sender, wrong recipient, postage, key-file mode, no secrets in logs.
