# Launch checklist: hosted hub with Google sign-in

Action items to put a Koine hub online so people connect in two clicks
(Claude → paste URL → *Continue with Google*). Replace `koine.example.com` with your domain.
Tick the boxes as you go (edit this file on GitHub).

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

## 3. Anthropic API key (console.anthropic.com)

- [ ] Create an API key for the hub.
- [ ] Set a monthly spend limit.

## 4. Start the hub (on the server)

- [ ] Get the code and the settings file:
  ```bash
  git clone https://github.com/Kingliameus/KOINE && cd KOINE
  cp deploy/hub/.env.example deploy/hub/.env
  ```
- [ ] Fill in `deploy/hub/.env`: `KOINE_DOMAIN`, `KOINE_HUB_OPERATOR` (your name + email),
      `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `ANTHROPIC_API_KEY`. Leave Microsoft empty.
- [ ] Start it:
  ```bash
  docker compose -f deploy/hub/docker-compose.yml up -d
  ```
- [ ] Open `https://koine.example.com`: you see **Continue with Google**.
- [ ] Back up the `hub-data` volume regularly (user keys, `hub.sqlite`, `hub.secret`).

## 5. Connect and test

- [ ] Claude → Settings → Connectors → *Add custom connector* → name `Koine`, URL
      `https://koine.example.com/mcp` → *Add* → *Connect* → *Continue with Google*.
      Google shows "hasn't verified this app" while in testing: *Continue*, allow Gmail.
- [ ] Ask Claude: *"Use Koine to email <your other address> that the launch moved to Friday."*
      Check it arrives, ending with the one-click invite link.
- [ ] From a second test account: click the invite link, sign up, reply. The reply comes back
      as a sealed Koine packet (visible on `https://koine.example.com/app`).
- [ ] Optional: ChatGPT → developer mode → add a connector with the same URL.

## 6. Later

- [ ] Microsoft sign-in: Entra app registration (`DEPLOY.md` → *Hosted hub*), then set
      `MICROSOFT_CLIENT_ID/SECRET` and restart.
- [ ] Public launch beyond 100 test users: Google OAuth verification for the Gmail scopes
      (homepage, privacy policy, demo video, yearly third-party security assessment). Until
      then, testers sign in again every 7 days.
- [ ] Live benchmark with Claude (on your machine, from the repo):
  ```bash
  uv run python scripts/killgate.py --llm anthropic --workers 4 --out bench/live-anthropic.json
  ```
  Commit or share `bench/live-anthropic.json`.
