# Launch checklist: hosted hub, then paid teams

Action items to put a Koine hub online so people connect in two clicks
(Claude → paste URL → *Continue with Google* or *Microsoft*). Replace `koine.example.com` with
your domain. Tick the boxes as you go (edit this file on GitHub).

Order: **A** launch free to testers (steps 0–6), **B** set up payments while billing is built
(step 7), **C** public launch (step 8). A needs no billing: Google caps testing at 100 users.

## 0. Release

- [ ] Publish **v0.4.1**: GitHub → Releases → *Draft a new release* → tag `v0.4.1` (*Create new
      tag on publish*, target `main`) → *Publish release*. This puts the two-click signup on
      PyPI and in the Docker image.

## 1. Server and domain

- [ ] Rent a small server that runs Docker (1–2 GB RAM is enough).
- [ ] DNS: add an **A record** `koine.example.com` → the server's IP.
- [ ] Open ports **80** and **443** (HTTPS certificates are automatic).

## 2. Google sign-in and Gmail (console.cloud.google.com)

- [ ] Create a project named `Koine`.
- [ ] APIs & Services → Library → enable the **Gmail API**.
- [ ] **OAuth consent screen**:
  - [ ] User type **External** (or **Internal** if only your Google Workspace company uses it:
        no Google review needed then).
  - [ ] App name `Koine`, support email, developer contact email.
  - [ ] Privacy policy URL `https://koine.example.com/privacy`; add `example.com` under
        authorized domains if asked.
  - [ ] Scopes: `openid`, `email`, `profile`, `.../auth/gmail.send`, `.../auth/gmail.readonly`.
  - [ ] **Test users**: add your Gmail and every tester (up to 100).
- [ ] Credentials → *Create credentials* → **OAuth client ID** → *Web application*:
  - [ ] Authorized redirect URI: `https://koine.example.com/callback/google`
  - [ ] Save the **Client ID** and **Client secret** in a password manager.

## 3. Microsoft sign-in and Outlook (entra.microsoft.com)

Needs a Microsoft account with an Entra directory (a free Azure account creates one).

- [ ] App registrations → **New registration**: name `Koine`, supported accounts *Accounts in
      any organizational directory and personal Microsoft accounts*.
- [ ] Redirect URI: platform **Web**, `https://koine.example.com/callback/microsoft`.
- [ ] Copy the **Application (client) ID** from *Overview*.
- [ ] Certificates & secrets → **New client secret** → copy the **Value** (not the Secret ID).
      It expires (max 24 months): add a calendar reminder to rotate it.
- [ ] API permissions → *Add* → Microsoft Graph → **Delegated**: `openid`, `email`, `profile`,
      `offline_access`, `User.Read`, `Mail.Send`, `Mail.Read`.

## 4. Anthropic API key (console.anthropic.com)

- [ ] Create an API key for the hub.
- [ ] Set a monthly spend limit.

## 5. Start the hub (on the server)

- [ ] Get the code and the settings file:
  ```bash
  git clone https://github.com/Kingliameus/KOINE && cd KOINE
  cp deploy/hub/.env.example deploy/hub/.env
  ```
- [ ] Fill in `deploy/hub/.env`: `KOINE_DOMAIN`, `KOINE_HUB_OPERATOR` (your name + email),
      `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `MICROSOFT_CLIENT_ID`,
      `MICROSOFT_CLIENT_SECRET` (keep `MICROSOFT_TENANT=common`), `ANTHROPIC_API_KEY`.
- [ ] Start it:
  ```bash
  docker compose -f deploy/hub/docker-compose.yml up -d
  ```
- [ ] Open `https://koine.example.com`: you see **Continue with Google** and **Continue with
      Microsoft**. After any `.env` change, run the same `up -d` command again.
- [ ] Back up the `hub-data` volume regularly (user keys, `hub.sqlite`, `hub.secret`).

## 6. Connect and test

- [ ] Claude → Settings → Connectors → *Add custom connector* → name `Koine`, URL
      `https://koine.example.com/mcp` → *Add* → *Connect* → *Continue with Google*.
      Google shows "hasn't verified this app" while in testing: *Continue*, allow Gmail.
- [ ] Ask Claude: *"Use Koine to email <your other address> that the launch moved to Friday."*
      Check it arrives, ending with the one-click invite link.
- [ ] From a second test account: click the invite link, sign up, reply. The reply comes back
      as a sealed Koine packet (visible on `https://koine.example.com/app`).
- [ ] Repeat the connect with a Microsoft (Outlook/Hotmail) account.
- [ ] Optional: ChatGPT → developer mode → add a connector with the same URL.

## 7. Payments (while team billing is being built)

Free for individuals, paid **Team** plan for groups. The hub's billing pages and Stripe wiring
are not built yet; these are the parts only you can do.

- [ ] Stripe account (stripe.com): business details, bank account, turn on **Stripe Tax**.
- [ ] Decide prices: free monthly message quota, Team price per seat per month.
- [ ] Terms of Service: have counsel review them together with `/privacy`.
- [ ] Watch real Anthropic spend per message in the Console before fixing the free quota.
- [ ] Choose the hub model (`KOINE_LLM_MODEL`): cost vs quality is your call.
- [ ] When billing ships: add the Stripe keys to `.env` (exact names will be in `DEPLOY.md`).

## 8. Public launch

- [ ] Google OAuth verification for the Gmail scopes (homepage, privacy policy, terms, demo
      video, yearly third-party security assessment). Until then: 100 test users, sign-in again
      every 7 days.
- [ ] Microsoft **publisher verification** (Microsoft AI Cloud Partner Program ID + your
      domain). Without it, many work/school tenants block users from consenting; personal
      Outlook accounts still work.
- [ ] Live benchmark with Claude (on your machine, from the repo):
  ```bash
  uv run python scripts/killgate.py --llm anthropic --workers 4 --out bench/live-anthropic.json
  ```
  Commit or share `bench/live-anthropic.json`.
