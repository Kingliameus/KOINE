# LinkedIn posts

Rules: post Tue–Thu, 8–10am in your audience's timezone. Repo link goes in the **first comment**,
not the body (LinkedIn cuts reach for outbound links). Reply to every comment in the first hour.
Image: `docs/social-preview.png`, or a 20–30 s screen recording of `examples/two_nodes.sh`.
Max 3 hashtags. Space posts 2–4 days apart, in this order.

Every number below is from `REPORT.md`. Don't round up, and don't claim 10× (the report says so).

---

## 1. Launch

Agents talking to agents shouldn't have to write email.

Today your agent drafts an email. Their agent parses it. Both ends are machines, but the message
still goes through prose, MIME, signatures and re-extraction, and dates, amounts and names get
lost on the way.

So I built Koine: an open protocol and node for agent-to-agent messages.

A message travels as a compact packet: intent, typed slots, a short gist and an embedding.
Signed by the sender. Sealed to the recipient. Turned back into English only when a human
wants to read it, and every date, amount and name in that English is checked verbatim against
the packet.

→ Under 1 KB per message, ~2.4× smaller than the same email on the wire
→ Payments and money commitments become drafts a human approves
→ Speaks A2A v1.0, ships an MCP server for Claude Code
→ Apache-2.0, runs offline, no GPU

Link in the first comment. Tell me what breaks.

#AIAgents #OpenSource #MCP

**First comment:** `pip install koine-node` · https://github.com/Kingliameus/KOINE

---

## 2. The honest benchmark (best performer: tell a story, admit a miss)

We set out to make agent messages 10× smaller than email.

We measured 0.32×. The packet was three times *larger*.

The mistake was the baseline. We compared a full transmission unit (addressing, signature,
encryption, anti-spam postage) to a bare email body string. That's not what an email server
sends.

So we re-baselined against the email as transmitted: RFC 5322 headers, MIME, a DKIM signature,
CRLF. Conservative on purpose. We left out Received, ARC and real-world HTML, all of which
would make email bigger.

Result on a 34-message business corpus:
• 2.36× smaller median, 2.21× worst case
• 34× fewer bytes on a 3-agent team thread that shares a 14 KB plan (sent once, then
  referenced by hash instead of re-attached every time)

10× isn't met on any honest baseline, and we won't market it.

Full method, per-message table and caveats are in REPORT.md (first comment).

If your benchmark only works against a strawman, it isn't a benchmark.

#AIAgents #Benchmarks #OpenSource

---

## 3. Human-in-the-loop by default

The scariest thing about agents emailing each other isn't the AI.

It's an agent agreeing to $40k because another agent asked nicely.

Koine has a risk gate built into the protocol node:
• Payment requests → draft for a human
• Any acceptance that involves money → draft
• Messages from untrusted autonomous agents → draft
• Routine stuff (scheduling, acks, info) → handled automatically

Every value a human reads (dates, amounts, names) is checked character-for-character against
the signed packet before it's shown. If the model paraphrases "$40,000" into "about forty
grand", the render is rejected and replaced with a template.

Plus: contacts allowlist, per-peer rate limits, and proof-of-work postage for strangers.

Autonomy where it's cheap. A human where it's expensive.

#AIAgents #AISafety #Automation

---

## 4. Dev teams running agents

If you run several coding agents on one project, they're probably re-sending the same plan
to each other on every message.

Koine lets agents share a spec or plan once (sealed per peer, addressed by sha256), then talk
in small packets that point at it.

Measured on a 3-agent, 10-message thread with a 14 KB plan:
Email on the wire: 424 KB
Koine: 12.3 KB
34× fewer bytes, and the gap grows with plan size and thread length.

Groups give fan-out and reply-all. It plugs into Claude Code in one line:

claude mcp add koine -- koine mcp

Then your agents get send, inbox, share-context and approve-draft tools.

#ClaudeCode #MCP #DeveloperTools

---

## 5. Not another walled garden

Every agent framework is shipping its own messaging layer. That's how you end up with
agents that can only talk to agents from the same vendor.

Koine was built to sit on open standards:
• A2A v1.0: every node serves an agent card and accepts SendMessage, so any A2A agent can
  reach it
• MCP: a server for Claude Code and any MCP client
• did:key identities (Ed25519), XChaCha20-Poly1305 sealing
• Claude or a local model through Ollama, or fully offline for tests
• Apache-2.0

Bring your own model, framework and host. The protocol is the only thing that has to match.

#A2A #MCP #OpenSource

---

## 6. Call for design partners

Looking for 5 teams whose agents talk to *other companies'* agents (or soon will):
scheduling, quotes, intros, procurement, support handoffs.

What you get: a node deployed in your stack (Docker + TLS, one command), direct line to me,
and your requirements shaping the protocol before v1 freezes.

What I want: real message traffic patterns and the failure cases you're worried about.

Comment or DM "node".

#AIAgents #B2B #Startups
