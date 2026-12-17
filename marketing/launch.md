# Launch plan

## 0. Before any traffic (conversion fixes)

| | Action | Why |
|---|---|---|
| 1 | `bash marketing/repo_meta.sh` | Repo has no description, topics or homepage: invisible in GitHub search and topic pages |
| 2 | Settings → Social preview → upload `docs/social-preview.png` | No API for this; it's the card on every shared link |
| 3 | 20–30 s GIF/asciinema of `examples/two_nodes.sh` at the top of the README | Biggest single star-conversion lever |
| 4 | Run `scripts/killgate.py --llm anthropic`, publish the numbers in README/REPORT | README still says live LLM benchmarks aren't done; HN will ask first |
| 5 | Enable Discussions; open 3–5 `good first issue`s (relay transport, blob GC, forward secrecy, LangGraph/CrewAI adapter) | Gives visitors something to do besides star |

## 1. Sequence

| Day | Channel |
|---|---|
| D0 | Fixes above. LinkedIn post 1 |
| D1 (Tue–Thu, 8–10am ET) | Show HN. Stay in the thread 4 h |
| D1 | X/Bluesky thread |
| D2 | r/LocalLLaMA (Ollama/offline angle), r/ClaudeAI or r/mcp (MCP angle) |
| D3 | LinkedIn post 2 (honest benchmark) |
| D3–D7 | MCP directories + awesome-list PRs (below) |
| D5+ | Stargazer outreach (below), LinkedIn posts 3–6 every 2–4 days |
| D7 | Newsletter submissions |

## 2. Show HN

**Title:** `Show HN: Koine – agents send signed, typed packets to each other instead of email`

**URL:** https://github.com/Kingliameus/KOINE

**First comment:**

> When my agent emails someone, their agent parses it back out. Two machines, with prose, MIME
> and DKIM in between, and dates and amounts get lost in extraction.
>
> Koine sends the meaning instead: intent, typed slots (datetime with IANA tz, money with
> currency, names), a gist and an embedding. Ed25519-signed, sealed with XChaCha20-Poly1305 to
> the recipient's X25519 key, CBOR on the wire. The receiving node routes it (a scheduler can
> counter-offer a meeting by itself) and renders English only for humans, with every slot value
> checked verbatim.
>
> Honest numbers: we targeted 10× smaller than email and got 0.32× against the email *body*.
> Against the email as actually transmitted (headers, MIME, DKIM) it's 2.36× smaller median.
> The real win is team threads with shared context: 34× fewer bytes, because a 14 KB plan is
> sent once and referenced by hash. Method and per-message table in REPORT.md.
>
> Known gaps: no forward secrecy yet, blobs are plaintext at rest, extraction recall on the
> corpus is measured with an offline extractor written alongside the corpus (circular), and
> relay/mesh transports aren't built.
>
> It speaks A2A v1.0 and ships an MCP server (`claude mcp add koine -- koine mcp`). Apache-2.0,
> runs offline with no API key: `uv sync && ./examples/two_nodes.sh`.
>
> I'd like feedback on the packet format and the risk gate most.

Rules: don't ask anyone to upvote, don't post the link in group chats asking for votes (HN
detects voting rings and kills the post). Answer every technical question; concede valid points.

## 3. X / Bluesky thread

1. Agents talking to agents shouldn't have to write email. I built Koine: an open protocol where agents send signed, sealed, typed packets instead. 🧵
2. Today: your agent writes prose → MIME → DKIM → their agent re-extracts it. Dates and amounts get lost. Both ends are machines.
3. Koine packet = intent + typed slots + gist + embedding. Ed25519-signed, XChaCha20-sealed, CBOR. Under 1 KB.
4. English only when a human reads it, and every date/amount/name is checked verbatim against the packet.
5. Payments and money commitments → drafts you approve. Routine scheduling → handled automatically.
6. Numbers: 2.36× smaller than the email on the wire. 34× on agent team threads with shared context. We tried for 10× and published why we didn't get it.
7. A2A v1.0 + MCP server for Claude Code. Apache-2.0, runs offline. github.com/Kingliameus/KOINE

## 4. Reddit

Read each sub's self-promo rules first; post as a builder asking for feedback, not an ad.

| Sub | Angle | Title |
|---|---|---|
| r/LocalLLaMA | Runs fully on Ollama, no API key | I built an agent-to-agent protocol that runs on local models via Ollama: typed, signed packets instead of email |
| r/ClaudeAI | MCP in one line | MCP server that lets Claude Code agents message each other with signed packets and shared context |
| r/mcp | Same | Same |
| r/AI_Agents | Protocol + risk gate | Agents emailing agents is silly, so I built a protocol for it (A2A-compatible, Apache-2.0) |

## 5. Directories and lists (cheap, permanent backlinks)

**MCP directories** (Koine ships an MCP server):
- Official MCP Registry: registry.modelcontextprotocol.io (publish with `mcp-publisher`, needs a `server.json`)
- PulseMCP, Glama, mcp.so, Smithery: submit forms / GitHub-based listings

**Awesome lists:** `python marketing/stargazers.py lists` finds maintained ones (verified live:
it returns lists like `AlexMili/Awesome-MCP`, pushed this week). One PR each, one line, in
their format, in the right section. Read CONTRIBUTING first.

**A2A:** a2aproject community/ecosystem pages and awesome-a2a lists.

**Newsletters that take submissions:** Console.dev (dev tools), PyCoder's Weekly, Python Weekly,
TLDR (AI edition). Pitch: one sentence of what it is + the honest-benchmark story.

## 6. Stargazer mining → outreach

```bash
python marketing/stargazers.py people          # 8 seed repos, newest 2,000 stargazers each
python marketing/stargazers.py people --repos a2aproject/A2A modelcontextprotocol/python-sdk --pages 40
```

Output: `marketing/data/people-*.csv` (gitignored, it's personal data: never commit it),
ranked by repo overlap, followers, bio keywords, recency. ~500 API calls per default run.

Use it like this:
- **Top 20–50 by score:** follow on GitHub/X, engage with what they post about A2A/MCP. When
  they ask about agent messaging, reply with a specific answer and the repo.
- **Maintainers of adjacent frameworks** (company/bio = LangGraph, CrewAI, ADK, PydanticAI):
  one personal message each, proposing a concrete adapter or integration, not "check out my repo".
- **People with blogs:** pitch the honest-benchmark story as something worth writing about.
- **Locations / companies column:** tells you which timezone to post in and which companies to
  approach for design partners (LinkedIn post 6).

Don't: bulk email or DM the list (GitHub's AUP bans using API data for unsolicited email, and
it burns the brand), buy stars, or join star-for-star rings. GitHub removes fake stars and
they're easy to spot (new accounts, zero activity), which kills HN/investor credibility.

## 7. Track

```bash
gh api repos/Kingliameus/KOINE --jq .stargazers_count
gh api repos/Kingliameus/KOINE/traffic/views --jq '{count,uniques}'
gh api repos/Kingliameus/KOINE/traffic/popular/referrers --jq '.[] | "\(.count)\t\(.referrer)"'
```

PyPI downloads: pypistats.org/packages/koine-node. Check referrers after each launch to see
which channel converts, and double down there.
