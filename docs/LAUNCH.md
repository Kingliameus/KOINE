# Launch guide (beginner friendly)

This guide puts a Koine hub online. When it's done, anyone can add Koine to Claude or ChatGPT
in two clicks and send email through it. You do the setup once.

- **Time:** about 2 hours for Part A, spread over a day (DNS can take a while).
- **Cost:** a small server (about $5–12 a month) and a domain (about $10–15 a year). No AI
  bill: each user's own Claude or ChatGPT subscription does the language work.
- **Order:** Part A launches free to up to 100 testers. Part B gets payments ready. Part C is
  the public launch. You can stop after Part A and test for as long as you like.

Tick the boxes as you go: open this file on GitHub and click the pencil icon to edit it.

## Before you start

- [ ] Open a **notes file** on your computer. You'll collect these values in it:

  | Value | You get it in |
  |---|---|
  | Server IP address and password | Step 2 |
  | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Step 4 |
  | `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET` | Step 5 |
  | `ANTHROPIC_API_KEY` (optional, usually skipped) | Step 6 |

- [ ] Secrets, keys and passwords go only in that notes file (or a password manager) and in
      the server's settings file. Never paste them into GitHub, email or a chat.
- [ ] Wherever this guide says `koine.example.com`, type **your own** hub address instead (for
      example `koine.yourcompany.com`). Wherever it says `example.com`, type your domain.
      Wherever it says `203.0.113.10`, type your server's IP address.

Words used:

- **Server:** a computer you rent online. It runs the hub day and night.
- **Domain:** your web address, such as `yourcompany.com`.
- **DNS record:** a setting at your domain company that points an address at your server.
- **Terminal:** the app where you type commands. Mac: *Terminal*. Windows: *PowerShell*.

---

# Part A: Launch free to testers

## Step 0. Publish the release (5 min)

This builds the newest version of the hub, the one with two-click signup.

- [ ] **1.** Go to `https://github.com/Kingliameus/KOINE`.
- [ ] **2.** On the right side, click **Releases**, then **Draft a new release**.
- [ ] **3.** Click **Choose a tag**, type `v0.4.1`, then click **Create new tag: v0.4.1 on
      publish**.
- [ ] **4.** Check that **Target** says `main`.
- [ ] **5.** In **Release title**, type `v0.4.1`. Click **Generate release notes**.
- [ ] **6.** Click **Publish release**.
- [ ] **7.** Click the **Actions** tab at the top. Wait until the *Release* run shows a green
      check (about 10 minutes).

**You should see:** a green check next to the *Release* run for v0.4.1.

## Step 1. Get a domain (10 min, skip if you have one)

- [ ] **1.** Buy a domain at any domain company (Cloudflare, Namecheap, Porkbun, GoDaddy...).
- [ ] **2.** Choose the hub's address, for example `koine.yourcompany.com`. It's free: you
      only buy `yourcompany.com`.

## Step 2. Rent a server (10 min)

Any company that rents servers works (DigitalOcean, Hetzner, Vultr, Linode...).

- [ ] **1.** Create an account and click **Create server** (it may be called *Droplet*,
      *Instance* or *VPS*).
- [ ] **2.** Choose:
  - Operating system: **Ubuntu 24.04 LTS**
  - Size: **2 GB RAM** (1 GB also works)
  - Region: the one closest to your users
  - Login: **Password** is simplest. Make up a long one and save it in your notes. (*SSH
    key* is safer if you already know how.)
- [ ] **3.** Click **Create** and wait a minute.
- [ ] **4.** Copy the server's **IPv4 address** (it looks like `203.0.113.10`) into your notes.
- [ ] **5.** If the company has a **Firewall** setting, allow ports **22**, **80** and **443**.

**You should see:** the server listed as *Running*, with its IP address.

## Step 3. Point your address at the server (5 min, then wait)

- [ ] **1.** Log in where you bought the domain and open **DNS** (may be called *Manage DNS*
      or *DNS records*).
- [ ] **2.** Click **Add record** and fill in:

  | Field | Type this |
  |---|---|
  | Type | `A` |
  | Name / Host | `koine` (the part before your domain) |
  | Value / Points to / IPv4 | your server IP from Step 2 |
  | TTL | leave as is |

- [ ] **3.** On **Cloudflare** only: set *Proxy status* to **DNS only** (grey cloud).
- [ ] **4.** Click **Save**.
- [ ] **5.** Wait 5–30 minutes. Then open your Terminal and type:

  ```bash
  nslookup koine.example.com
  ```

**You should see:** your server's IP address in the answer. If not, wait longer and try
again. Do Steps 4–6 while you wait.

## Step 4. Google sign-in and Gmail (20 min)

This lets people sign in with Google and send email from their Gmail.

**4a. Create a project**

- [ ] **1.** Go to `https://console.cloud.google.com` and sign in with your Google account.
- [ ] **2.** At the top, click the **project picker** (next to the Google Cloud logo) → **New
      project**. Name it `Koine` → **Create**.
- [ ] **3.** Make sure the picker now shows **Koine**.

**4b. Turn on Gmail**

- [ ] **4.** In the search bar at the top, type `Gmail API` and click the result.
- [ ] **5.** Click **Enable**.

**4c. The consent screen** (what people see when they sign in)

- [ ] **6.** Menu (☰, top left) → **APIs & Services** → **OAuth consent screen** → **Get
      started**.
- [ ] **7.** *App information*: App name `Koine`, User support email: your email → **Next**.
- [ ] **8.** *Audience*: choose **External** → **Next**. (Choose **Internal** only if every
      user is in your own Google Workspace company. Then Google never has to review the app.)
- [ ] **9.** *Contact information*: your email → **Next**. Tick the agreement → **Continue** →
      **Create**.
- [ ] **10.** Left menu → **Branding**. Fill in:
  - Application home page: `https://koine.example.com`
  - Application privacy policy link: `https://koine.example.com/privacy`
  - Authorized domains → **Add domain** → `example.com` (your domain, without `koine.`)

  Then click **Save**.
- [ ] **11.** Left menu → **Data Access** → **Add or remove scopes**.
  - In the list, tick `openid`, `.../auth/userinfo.email` and `.../auth/userinfo.profile`.
  - Scroll down to **Manually add scopes**, paste these two lines, click **Add to table**:

    ```text
    https://www.googleapis.com/auth/gmail.send
    https://www.googleapis.com/auth/gmail.readonly
    ```

  - Click **Update**, then **Save**.
- [ ] **12.** Left menu → **Audience** → under **Test users** click **Add users**. Type your
      own Gmail address and each tester's address → **Save**. (Up to 100. Only these people
      can sign in with Google until Part C.)

**4d. The keys**

- [ ] **13.** Left menu → **Clients** → **Create client**.
- [ ] **14.** Application type: **Web application**. Name: `Koine hub`.
- [ ] **15.** Under **Authorized redirect URIs**, click **Add URI** and paste (with your
      address):

  ```text
  https://koine.example.com/callback/google
  ```

- [ ] **16.** Click **Create**.
- [ ] **17.** Copy the **Client ID** and the **Client secret** into your notes **now**. Google
      may not show the secret again. (Lost it? Add a new secret on the same client.)

**You should see:** a client named *Koine hub* under **Clients**.

The Google screens change from time to time. If a button has moved, search the page for the
same words.

## Step 5. Microsoft sign-in and Outlook (15 min, optional)

This lets people sign in with Microsoft and send from Outlook, Hotmail or a work account. You
can skip it now and come back later.

- [ ] **1.** Go to `https://entra.microsoft.com` and sign in with a Microsoft account. If it
      says you have no directory or no access, first create a free Azure account at
      `https://azure.microsoft.com/free` (it asks for a card to check who you are), then come
      back.
- [ ] **2.** In the search bar at the top, type `App registrations` and open it.
- [ ] **3.** Click **+ New registration** and fill in:
  - Name: `Koine`
  - Supported account types: **Accounts in any organizational directory ... and personal
    Microsoft accounts**
  - Redirect URI: choose **Web**, then paste:

    ```text
    https://koine.example.com/callback/microsoft
    ```

  Then click **Register**.
- [ ] **4.** On the **Overview** page, copy **Application (client) ID** into your notes as
      `MICROSOFT_CLIENT_ID`.
- [ ] **5.** Left menu → **Certificates & secrets** → **Client secrets** → **+ New client
      secret**. Description `koine hub`, Expires **24 months** → **Add**.
- [ ] **6.** Copy the **Value** column (not *Secret ID*) into your notes as
      `MICROSOFT_CLIENT_SECRET`. It's shown **only once**.
- [ ] **7.** Add a calendar reminder for 23 months from now: "Renew Koine Microsoft secret".
- [ ] **8.** Left menu → **API permissions** → **+ Add a permission** → **Microsoft Graph** →
      **Delegated permissions**. Use the search box and tick each one: `openid`, `email`,
      `profile`, `offline_access`, `Mail.Read`, `Mail.Send`. Then click **Add permissions**.
      (`User.Read` is already there. Leave it.)

**You should see:** 7 permissions under **API permissions**.

## Step 6. Anthropic API key (optional: skip it)

**You don't need this.** The hub runs no AI model of its own: when someone uses Koine from
Claude or ChatGPT, their own assistant turns the message into Koine's typed facts, on their own
subscription. So the hub costs you nothing per message.

Only get a key if you want the hub to also handle agents that send plain text alone. Then:

- [ ] **1.** Go to `https://console.anthropic.com` (it may open as `platform.claude.com`), sign
      in, add a card and some credits under **Settings** → **Billing**, and set a **monthly
      spend limit** under **Settings** → **Limits**.
- [ ] **2.** **Settings** → **API keys** → **Create key** → copy it (starts with `sk-ant-`) into
      your notes. It's shown only once.
- [ ] **3.** In Step 7 you'll also set `KOINE_HUB_LLM=anthropic`.

## Step 7. Start the hub on your server (15 min)

**7a. Log in to the server**

- [ ] **1.** Open your Terminal and type (with your server's IP):

  ```bash
  ssh root@203.0.113.10
  ```

- [ ] **2.** The first time, it asks *Are you sure you want to continue connecting?* Type
      `yes` and press Enter.
- [ ] **3.** Type the server password from Step 2. **Nothing shows while you type.** That's
      normal. Press Enter.

**You should see:** a line ending in `#`. Everything you type now runs on the server.

(Can't log in? Most server companies have a **Console** button on the server's page. It opens
the same thing in your browser.)

**7b. Install the tools.** Copy each command, paste it, press Enter, and wait until it
finishes before the next one. To paste in the Terminal, right-click (Mac: Cmd+V).

- [ ] **4.** Install git:

  ```bash
  apt-get update && apt-get install -y git
  ```

- [ ] **5.** Install Docker:

  ```bash
  curl -fsSL https://get.docker.com | sh
  ```

**7c. Get Koine and fill in the settings**

- [ ] **6.** Download Koine:

  ```bash
  git clone https://github.com/Kingliameus/KOINE && cd KOINE
  ```

- [ ] **7.** Make your settings file:

  ```bash
  cp deploy/hub/.env.example deploy/hub/.env
  ```

- [ ] **8.** Open it in a simple text editor:

  ```bash
  nano deploy/hub/.env
  ```

  Move with the **arrow keys**. Fill in these lines (no spaces around `=`):

  | Line | Type after the `=` |
  |---|---|
  | `KOINE_DOMAIN=` | `koine.example.com` (no `https://`) |
  | `KOINE_HUB_OPERATOR=` | your name and email, e.g. `Jane Doe, jane@example.com` |
  | `GOOGLE_CLIENT_ID=` | from your notes |
  | `GOOGLE_CLIENT_SECRET=` | from your notes |
  | `MICROSOFT_CLIENT_ID=` | from your notes (leave empty if you skipped Step 5) |
  | `MICROSOFT_CLIENT_SECRET=` | from your notes (leave empty if you skipped Step 5) |
  | `ANTHROPIC_API_KEY=` | leave empty (unless you did Step 6) |

  Leave every other line as it is.
- [ ] **9.** Save and close: press **Ctrl+O**, then **Enter**, then **Ctrl+X**.

**7d. Start it**

- [ ] **10.** Make sure Step 3 worked first (`nslookup` shows your IP). Then start the hub:

  ```bash
  docker compose -f deploy/hub/docker-compose.yml up -d
  ```

  The first time, this downloads Koine (a few minutes).
- [ ] **11.** Check it's running:

  ```bash
  docker compose -f deploy/hub/docker-compose.yml ps
  ```

  **You should see:** `hub` with *(healthy)* and `caddy` with *Up*.
- [ ] **12.** In your browser, open `https://koine.example.com`. The first visit can take a
      minute while the padlock (HTTPS) is set up.

**You should see:** the Koine page with **Continue with Google** (and **Continue with
Microsoft** if you did Step 5).

## Step 8. Connect Claude and send a test email (10 min)

- [ ] **1.** Go to `https://claude.ai`. Click your name (bottom left) → **Settings** →
      **Connectors**.
- [ ] **2.** Click **Add custom connector**. Name: `Koine`. URL:

  ```text
  https://koine.example.com/mcp
  ```

  Click **Add**. (No *Add custom connector* button? Your Claude plan may not include custom
  connectors.)
- [ ] **3.** Click **Connect** next to Koine. A Koine window opens.
- [ ] **4.** Click **Continue with Google** and pick your account.
- [ ] **5.** Google says **"Google hasn't verified this app"**. That's expected while testing.
      Click **Continue** (on some screens: **Advanced** → **Go to Koine**).
- [ ] **6.** Tick the Gmail boxes → **Continue**. You land back in Claude, connected.
- [ ] **7.** Start a new chat and type: *"Use Koine to email (your other email address) that the
      launch moved to Friday."* If Claude asks to use Koine, click **Allow**.
- [ ] **8.** Open that other inbox.

**You should see:** the email, ending with a *Get it in one click* link. Your dashboard is at
`https://koine.example.com/app`.

- [ ] **9.** Optional, Microsoft: in Claude, disconnect Koine, connect again, and pick
      **Continue with Microsoft** this time.
- [ ] **10.** Optional, ChatGPT: **Settings** → **Apps & Connectors** → **Advanced** → turn on
      **Developer mode**, then create a connector with the same URL. The sign-in is the same.

## Step 9. Invite testers

- [ ] **1.** Google users: add each person's Gmail under **Test users** first (Step 4, item
      12). Microsoft users don't need this.
- [ ] **2.** Send them this:

  > In Claude: Settings → Connectors → Add custom connector → name `Koine`, URL
  > `https://koine.example.com/mcp` → Add → Connect → sign in.

  Or they click the *Get it in one click* link in any email you send through Koine.
- [ ] **3.** Tell Google testers they have to sign in again every 7 days while the app is in
      testing.

## If something goes wrong

| What you see | What to do |
|---|---|
| The page doesn't load | Wait 30 min for DNS (Step 3). On the server, run the `ps` command from Step 7, item 11. |
| "Not secure" or a certificate error | DNS wasn't ready when you started. Wait, then run the `up -d` command (Step 7, item 10) again. |
| Google: `redirect_uri_mismatch` | Typo in Step 4, item 15. It must be exactly `https://koine.example.com/callback/google`. |
| Google: "Access blocked" or "not a test user" | Add that email under **Test users** (Step 4, item 12). |
| Microsoft: `AADSTS50011` | Typo in the redirect URI in Step 5, item 3. |
| Microsoft: "Need admin approval" | That person's company blocks new apps. Use a personal Outlook account, or do Part C, Step 14. |
| Anything else | On the server, run the log command below and paste the output (it holds no keys) into a GitHub issue. |

Log command (on the server):

```bash
cd ~/KOINE && docker compose -f deploy/hub/docker-compose.yml logs --tail 50 hub
```

## Keeping it running

Log in to the server first (Step 7a), then type `cd ~/KOINE`.

- **After you change `deploy/hub/.env`**, restart:

  ```bash
  docker compose -f deploy/hub/docker-compose.yml up -d
  ```

- **Update to a new Koine release:**

  ```bash
  git pull && docker compose -f deploy/hub/docker-compose.yml pull && docker compose -f deploy/hub/docker-compose.yml up -d
  ```

- **Back up** (weekly is good). This saves every user's account and keys in one file:

  ```bash
  docker run --rm -v hub_hub-data:/data -v "$PWD":/backup alpine tar czf /backup/koine-hub-backup.tgz -C /data .
  ```

  Then, from a Terminal on **your own computer** (not the server), download it:

  ```bash
  scp root@203.0.113.10:KOINE/koine-hub-backup.tgz .
  ```

  The backup holds secrets. Keep it somewhere private.

---

# Part B: Get payments ready

Koine stays free for individuals. Teams pay. The billing pages are still being built; these
are the parts only you can do.

## Step 10. Stripe account (30 min)

- [ ] **1.** Go to `https://stripe.com` → **Start now**. Create the account and confirm your
      email.
- [ ] **2.** In the Stripe dashboard, follow **Activate payments** (or *Complete your
      profile*): business type, address, the bank account for payouts, ID check.
- [ ] **3.** **Settings** → **Tax** → turn on **Stripe Tax** and enter your business address.
- [ ] **4.** Stop here. Don't create keys yet. When billing ships, `DEPLOY.md` will list the
      exact keys to copy and where they go.

## Step 11. Pick your prices

- [ ] **1.** Your running cost is the server, not messages: users' own assistants do the AI
      work. So price on what teams get (shared workspace, admin, savings report, support),
      not on message volume.
- [ ] **2.** Decide two numbers: the **free messages per month** for individuals, and the
      **Team price per person per month**.

## Step 12. Terms of Service

- [ ] Have a lawyer write or review your **Terms of Service**, and check the hub's privacy page
      at `https://koine.example.com/privacy`.

---

# Part C: Public launch

## Step 13. Google review (takes weeks)

Needed to go past 100 testers and to end the 7-day sign-in. Reading Gmail is a *restricted*
Google permission, so this is the longest step.

- [ ] **1.** Google Cloud → **OAuth consent screen** → **Audience** → **Publish app** →
      **Confirm**.
- [ ] **2.** Open **Verification Center** and follow it. Google asks for:
  - your homepage and privacy policy on your domain (the hub has both)
  - a short **demo video** (unlisted YouTube is fine) showing the sign-in through Claude, the
    Google consent screen, and how Koine uses Gmail
  - one sentence per Gmail permission: *send the email the user asks for; read incoming Koine
    replies*
  - a yearly **third-party security assessment** (Google points you to approved companies; it
    can cost money)

## Step 14. Microsoft publisher verification (1 hour)

Without it, many companies' Microsoft accounts can't sign in. Personal Outlook accounts work
either way.

- [ ] **1.** Join the **Microsoft AI Cloud Partner Program** (free) at
      `https://partner.microsoft.com` and note your **Partner ID**.
- [ ] **2.** Entra → **App registrations** → **Koine** → **Branding & properties** →
      **Publisher domain**: verify your domain (follow the screen; adding a DNS record, like
      in Step 3, is the easiest way).
- [ ] **3.** Same page → **Publisher verification** → enter your Partner ID → **Verify and
      save**.

## Step 15. Live benchmark (optional, 15 min)

Measures Koine with the real Claude instead of the offline test model. Run it on your own
computer. It uses a little of your Anthropic credit.

- [ ] **1.** Install **uv**. Mac or Linux:

  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

  Windows (PowerShell):

  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

  Then close the Terminal and open a new one.
- [ ] **2.** Get the code and its tools:

  ```bash
  git clone https://github.com/Kingliameus/KOINE && cd KOINE && uv sync --extra anthropic
  ```

- [ ] **3.** Give it your key for this Terminal window only. Mac or Linux:

  ```bash
  export ANTHROPIC_API_KEY=sk-ant-...
  ```

  Windows (PowerShell):

  ```powershell
  $env:ANTHROPIC_API_KEY="sk-ant-..."
  ```

- [ ] **4.** Run it:

  ```bash
  uv run python scripts/killgate.py --llm anthropic --workers 4 --out bench/live-anthropic.json
  ```

- [ ] **5.** Share `bench/live-anthropic.json` (it holds no keys) in a GitHub issue.
