"""The hosted hub: sign in with Google or Microsoft, get a Koine node, connect your AI.

/                    sign-in
/app                 your node: address, email status, connector URL, inbox, approvals
/mcp                 MCP connector (OAuth 2.1; Claude / ChatGPT add it by URL)
/u/<id>/...          each user's public Koine endpoint (inbox, blobs, A2A, .well-known)
/oauth/consent       approve an AI app's access
/privacy             what this hub reads, stores and sends
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import time
from html import escape
from typing import Any
from urllib.parse import quote

import httpx
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route

from .. import __version__
from ..llm.base import LLMProvider, get_provider
from ..transport.base import Transport
from .config import HubConfig
from .db import HubDB
from .oauth import SCOPE, HubOAuthProvider, client_label
from .oidc import OIDC, OIDCError, google, microsoft
from .tenants import Tenants

log = logging.getLogger("koine.hub")
SESSION, LOGIN = "koine_session", "koine_login"
SESSION_TTL_S = 30 * 24 * 3600
LOGIN_TTL_S = 600
PRE = "koine_pre"  # binds a connect page to the browser that saw it
EXPIRED = "<h1>This request expired</h1><p>Start again from your app.</p>"
MAIL_NOTE = (
    "<p class=small>Google or Microsoft will ask to let Koine send and read mail, so your "
    "assistant can write from your own address. Only Koine messages are read. You can say no "
    "and still use the connector.</p>"
)


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Signer:
    """HMAC-signed, expiring cookie values (purpose-bound)."""

    def __init__(self, secret: bytes) -> None:
        self._key = hashlib.blake2b(secret, digest_size=32, person=b"koine-hub-cookie").digest()

    def _mac(self, msg: str) -> str:
        return _b64u(hmac.new(self._key, msg.encode(), hashlib.sha256).digest())

    def sign(self, purpose: str, data: dict[str, Any], ttl_s: int) -> str:
        body = _b64u(json.dumps({**data, "_p": purpose, "_e": int(time.time()) + ttl_s}).encode())
        return f"{body}.{self._mac(body)}"

    def verify(self, purpose: str, value: str | None) -> dict[str, Any] | None:
        if not value or value.count(".") != 1:
            return None
        body, mac = value.split(".")
        if not hmac.compare_digest(mac, self._mac(body)):
            return None
        try:
            d = json.loads(_unb64u(body))
        except ValueError:
            return None
        if d.get("_p") != purpose or int(d.get("_e", 0)) < time.time():
            return None
        return d

    def csrf(self, session: str, form: str) -> str:
        return self._mac(f"csrf|{form}|{session}")[:32]


# --- HTML ---------------------------------------------------------------------------
CSS = """:root{color-scheme:light dark;--fg:#111;--bg:#fff;--mute:#6b6b6b;--line:#e3e3e3}
@media (prefers-color-scheme:dark){:root{--fg:#ededed;--bg:#0c0c0c;--mute:#9a9a9a;--line:#2a2a2a}}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 ui-sans-serif,system-ui,-apple-system,
sans-serif;color:var(--fg);background:var(--bg)}main{max-width:620px;margin:0 auto;
padding:56px 20px}h1{font-size:30px;letter-spacing:-.02em;margin:0 0 6px}h2{font-size:13px;
text-transform:uppercase;letter-spacing:.1em;color:var(--mute);margin:40px 0 10px}
p{margin:8px 0}.mute{color:var(--mute)}.small{font-size:14px}.card{border:1px solid var(--line);
border-radius:10px;padding:14px 16px;margin:10px 0}.btn{display:block;width:100%;padding:12px;
border:1px solid var(--fg);border-radius:8px;background:var(--fg);color:var(--bg);font:inherit;
text-align:center;text-decoration:none;cursor:pointer;margin:10px 0}.btn.ghost{background:none;
color:var(--fg)}.inline{display:inline;width:auto;padding:4px 12px;margin:0}
code,.mono{font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all}
.copy{display:flex;gap:8px}.copy input{flex:1;min-width:0;padding:10px;border:1px solid
var(--line);border-radius:8px;background:none;color:inherit;font:13px ui-monospace,monospace}
.copy button{width:auto;margin:0}ol{padding-left:20px}li{margin:6px 0}a{color:inherit}
summary{cursor:pointer;margin:12px 0}footer{margin-top:56px;font-size:14px;color:var(--mute)}
.row{display:flex;justify-content:space-between;gap:12px;align-items:baseline}"""

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


def page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (
        f"<!doctype html><html lang=en><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title><style>{CSS}</style><main>{body}"
        f"<footer><a href='/privacy'>Privacy</a> · Koine {__version__} · "
        f"<a href='https://github.com/Kingliameus/KOINE'>Source</a></footer></main></html>"
    )
    return HTMLResponse(doc, status_code=status, headers=HEADERS)


def copybox(value: str) -> str:
    v = escape(value)
    return (
        f"<div class=copy><input readonly value='{v}' onclick='this.select()'>"
        "<button type=button class='btn ghost' onclick=\"navigator.clipboard.writeText("
        "this.previousElementSibling.value);this.textContent='Copied'\">Copy</button></div>"
    )


def safe_next(n: str | None) -> str:
    return n if n and n.startswith("/") and not n.startswith("//") and "\\" not in n else "/app"


# --- app ----------------------------------------------------------------------------
class Hub:
    def __init__(
        self,
        cfg: HubConfig,
        *,
        http: httpx.Client | None = None,
        provider: LLMProvider | None = None,
        transport: Transport | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = HubDB(cfg.data / "hub.sqlite", cfg.secret)
        idps = {}
        if cfg.google:
            idps["google"] = google(cfg.google.client_id, cfg.google.client_secret)
        if cfg.microsoft:
            m = cfg.microsoft
            idps["microsoft"] = microsoft(m.client_id, m.client_secret, m.tenant)
        self.oidc = OIDC(idps, http)
        self.signer = Signer(cfg.secret)
        self.tenants = Tenants(
            cfg, self.db, self.oidc, provider or get_provider(cfg.llm), transport, http
        )
        self.oauth = HubOAuthProvider(self.db, cfg.base_url, cfg.mcp_url)

    # --- sessions ----------------------------------------------------------------
    def user(self, request: Request) -> Any:
        d = self.signer.verify("session", request.cookies.get(SESSION))
        return self.db.user(d["uid"]) if d else None

    def csrf_ok(self, request: Request, form: str, token: str) -> bool:
        session = request.cookies.get(SESSION, "")
        return bool(session) and hmac.compare_digest(self.signer.csrf(session, form), token or "")

    def _cookie(self, resp: Response, name: str, value: str, ttl: int) -> None:
        resp.set_cookie(name, value, max_age=ttl, httponly=True, samesite="lax",
                        secure=self.cfg.secure_cookies, path="/")  # fmt: skip

    def _form(self, request: Request, form: str) -> str:
        tok = self.signer.csrf(request.cookies.get(SESSION, ""), form)
        return f"<input type=hidden name=csrf value='{tok}'>"

    # --- pages -------------------------------------------------------------------
    def _signin(self, query: str = "") -> str:
        return "".join(
            f"<a class=btn href='/login/{n}{query}'>Continue with {escape(i.label)}</a>"
            for n, i in self.oidc.idps.items()
        )

    def home(self, request: Request) -> Response:
        nxt = safe_next(request.query_params.get("next"))
        if self.user(request) is not None:
            return RedirectResponse(nxt, 303)
        if not self.oidc.idps:
            return page("Koine", "<h1>Koine</h1><p>No sign-in provider is configured.</p>", 503)
        q = "" if nxt == "/app" else f"?next={quote(nxt, safe='')}"
        notes = {
            "deleted": "Your account was deleted.",
            "mail": "You got an email written with Koine. Get it for your own AI assistant: "
            "sign in once and you're set.",
        }
        key = "deleted" if "deleted" in request.query_params else request.query_params.get("from")
        note = f"<p class=card>{notes[key]}</p>" if key in notes else ""
        return page(
            "Koine",
            f"{note}<h1>Koine</h1><p class=mute>Let your AI assistant email people exactly. "
            "It writes plain English; the other person's assistant reads the same facts, "
            "not a guess.</p><h2>Use Claude or ChatGPT?</h2><p>Add this as a connector. "
            "You sign in once and Koine works from your email.</p>"
            f"{copybox(self.cfg.mcp_url)}<p class='small mute'>Claude: Settings → Connectors "
            "→ Add custom connector. ChatGPT: developer mode → add a connector.</p>"
            f"<h2>Or start here</h2>{self._signin(q)}{MAIL_NOTE}",
        )

    def login(self, request: Request) -> Response:
        name = request.path_params["idp"]
        idp = self.oidc.idps.get(name)
        if idp is None:
            return page("Not found", "<h1>Unknown sign-in provider</h1>", 404)
        url, st = self.oidc.start(idp, f"{self.cfg.base_url}/callback/{name}")
        data = {**st, "idp": name, "next": safe_next(request.query_params.get("next"))}
        rid = request.query_params.get("consent", "")
        if rid:  # signing in from a connect page: approve that app once signed in
            data["next"] = f"/oauth/consent?req={quote(rid, safe='')}"
            pre = request.cookies.get(PRE, "")
            t = request.query_params.get("t", "")
            if pre and hmac.compare_digest(self.signer.csrf(pre, "consent:" + rid), t):
                data["approve"] = rid  # only from this browser's own connect page
        resp = RedirectResponse(url, 303)
        self._cookie(resp, LOGIN, self.signer.sign("login", data, LOGIN_TTL_S), LOGIN_TTL_S)
        return resp

    def callback(self, request: Request) -> Response:
        name = request.path_params["idp"]
        st = self.signer.verify("login", request.cookies.get(LOGIN))
        q = request.query_params
        fail = "<h1>Sign-in didn't finish</h1><p>{}</p><a class=btn href='/'>Try again</a>"
        if q.get("error"):
            return page("Sign-in", fail.format("The sign-in was cancelled."), 400)
        idp = self.oidc.idps.get(name)
        if (
            idp is None or st is None or st.get("idp") != name
            or not hmac.compare_digest(str(st.get("state", "")), q.get("state", ""))
        ):  # fmt: skip
            msg = "The sign-in link expired. Please start again."
            return page("Sign-in", fail.format(msg), 400)
        redirect = f"{self.cfg.base_url}/callback/{name}"
        try:
            who = self.oidc.finish(idp, q.get("code", ""), redirect, st)
        except OIDCError as e:
            return page("Sign-in", fail.format(escape(str(e))), 400)
        if not self.cfg.domain_allowed(who.email):
            return page("Sign-in", fail.format("This hub is limited to its organisation."), 403)
        uid, created = self.db.upsert_user(name, who.sub, who.email, who.name, who.mail_ok)
        if who.mail_ok and who.access:
            self.db.put_mail_tokens(uid, who.refresh, who.access, who.expires_ms)
        self.tenants.provision(uid, who.name)
        self.tenants.evict(uid)  # mailbox state may have changed
        log.info("hub login: %s account (%s)", idp.label, "new" if created else "returning")
        target = safe_next(st.get("next"))
        if st.get("approve"):
            url = self.oauth.approve(str(st["approve"]), uid)
            if url is not None:
                log.info("hub: MCP client authorised at sign-in")
                target = url
        resp = RedirectResponse(target, 303)
        resp.delete_cookie(PRE, path="/")
        self._cookie(resp, SESSION, self.signer.sign("session", {"uid": uid}, SESSION_TTL_S),
                     SESSION_TTL_S)  # fmt: skip
        resp.delete_cookie(LOGIN, path="/")
        return resp

    def logout(self, request: Request) -> Response:
        resp = RedirectResponse("/", 303)
        resp.delete_cookie(SESSION, path="/")
        return resp

    def dashboard(self, request: Request) -> Response:
        user = self.user(request)
        if user is None:
            return RedirectResponse("/", 303)
        node = self.tenants.node(user["id"])
        provider = {"google": "Gmail", "microsoft": "Outlook"}.get(user["idp"], "email")
        apps = [
            (cid, (json.loads(info).get("client_name") or "An app")[:80])
            for cid, info in self.db.user_clients(user["id"])
        ]
        done, todo = "<b>✓</b>", "<b class=mute>○</b>"
        mail = (
            f"{done} Email on: Koine mail goes out from {escape(user['email'])} ({provider}) "
            "and replies come back by themselves."
            if user["mail"]
            else f"{todo} Email off. <a href='/login/{escape(user['idp'])}'>Turn it on</a>: "
            f"sign in again and allow {provider} access."
        )
        connected = (
            "".join(
                f"<div class=row><span>{done} Connected: {escape(name)}</span>"
                f"<form method=post action='/app/disconnect'>{self._form(request, 'disconnect')}"
                f"<input type=hidden name=client value='{escape(cid)}'>"
                f"<button class='btn ghost inline'>Disconnect</button></form></div>"
                for cid, name in apps
            )
            or f"<p>{todo} Connect your AI assistant (below).</p>"
        )
        url = self.cfg.mcp_url
        howto = (
            f"{copybox(url)}<ol class=small>"
            "<li><b>Claude</b>: Settings → Connectors → Add custom connector → paste the URL "
            "→ Connect.</li>"
            "<li><b>ChatGPT</b>: turn on developer mode, add a connector with this URL.</li>"
            f"<li><b>Claude Code</b>: <code>claude mcp add --transport http koine "
            f"{escape(url)}</code></li></ol>"
        )
        connect = (
            f"<details><summary class=small>Connect another app</summary>{howto}</details>"
            if apps
            else f"<h2>Connect your AI</h2>{howto}"
        )
        inbox = node.store.inbox()[-10:][::-1]
        rows = (
            "".join(
                f"<div class=card><div class=row><b>{escape(self._peer(node, r['peer']))}</b>"
                f"<span class='mute small'>{escape(r['intent'] or '')}</span></div>"
                f"<p class=small>{escape((r['body'] or '')[:280])}</p></div>"
                for r in inbox
            )
            or "<p class=mute>Nothing yet.</p>"
        )
        drafts = "".join(
            f"<div class=card><div class=row><b>To {escape(self._peer(node, d['peer']))}</b>"
            f"<form method=post action='/app/approve'>{self._form(request, 'approve')}"
            f"<input type=hidden name=draft value='{escape(d['id'])}'>"
            f"<button class='btn inline'>Send</button></form></div>"
            f"<p class=small>{escape(json.loads(d['payload']).get('gist', ''))}</p></div>"
            for d in node.store.drafts()
        )
        approvals = f"<h2>Waiting for your OK</h2>{drafts}" if drafts else ""
        return page(
            "Koine",
            f"<div class=row><h1>Koine</h1><a class=small href='/logout'>Sign out</a></div>"
            f"<p>{done} Signed in as {escape(user['email'])}</p><p>{mail}</p>{connected}"
            f"{connect}<p class=small>Then just ask your assistant: “email sam@example.com "
            "that the launch moved to Friday”.</p>"
            f"{approvals}<h2>Recent messages</h2>{rows}"
            f"<h2>Advanced</h2><p class=small>Agents can also reach you directly at</p>"
            f"{copybox(node.config.endpoint)}<p class='small mute mono'>{escape(node.did)}</p>"
            f"<form method=post action='/app/delete' onsubmit=\"return confirm("
            f"'Delete your Koine account, keys and messages?')\">{self._form(request, 'delete')}"
            f"<button class='btn ghost'>Delete account</button></form>",
        )

    async def disconnect(self, request: Request) -> Response:
        user = self.user(request)
        form = await request.form()
        if user is None or not self.csrf_ok(request, "disconnect", str(form.get("csrf", ""))):
            return page("Error", "<h1>Session expired</h1><a href='/app'>Back</a>", 400)
        self.db.revoke_client(user["id"], str(form.get("client", "")))
        return RedirectResponse("/app", 303)

    @staticmethod
    def _peer(node: Any, ref: str) -> str:
        c = node.store.contact_by_ref(ref)
        return c.name if c else ref[:24]

    async def approve(self, request: Request) -> Response:
        user = self.user(request)
        form = await request.form()
        if user is None or not self.csrf_ok(request, "approve", str(form.get("csrf", ""))):
            return page("Error", "<h1>Session expired</h1><a href='/app'>Back</a>", 400)
        node = await run_in_threadpool(self.tenants.node, user["id"])
        try:
            await run_in_threadpool(node.approve, str(form.get("draft", "")))
        except (KeyError, ValueError) as e:
            return page("Error", f"<h1>Couldn't send</h1><p>{escape(str(e))}</p>", 400)
        return RedirectResponse("/app", 303)

    async def delete(self, request: Request) -> Response:
        user = self.user(request)
        form = await request.form()
        if user is None or not self.csrf_ok(request, "delete", str(form.get("csrf", ""))):
            return page("Error", "<h1>Session expired</h1><a href='/app'>Back</a>", 400)
        uid = user["id"]
        refresh, _, _ = self.db.mail_tokens(uid)
        if refresh and user["idp"] in self.oidc.idps:
            await run_in_threadpool(self.oidc.revoke, self.oidc.idps[user["idp"]], refresh)
        await run_in_threadpool(self.tenants.delete, uid)
        self.db.delete_user(uid)
        log.info("hub account deleted")
        resp = RedirectResponse("/?deleted=1", 303)
        resp.delete_cookie(SESSION, path="/")
        return resp

    def consent(self, request: Request) -> Response:
        rid = request.query_params.get("req", "")
        got = self.oauth.pending(rid)
        if got is None:
            return page("Expired", EXPIRED, 400)
        user = self.user(request)
        lab = client_label(got[0])
        if user is None:  # one step: signing in here is the approval
            pre = request.cookies.get(PRE) or secrets.token_urlsafe(16)
            q = f"?consent={quote(rid, safe='')}&t={self.signer.csrf(pre, 'consent:' + rid)}"
            resp = page(
                "Connect",
                f"<h1>Connect {escape(lab['name'])} to Koine</h1><p>Sign in to let "
                f"{escape(lab['name'])} send and read Koine messages from your email.</p>"
                f"<p class='small mute'>Returns to: {escape(lab['redirect'])}</p>"
                f"{self._signin(q)}{MAIL_NOTE}",
            )
            self._cookie(resp, PRE, pre, LOGIN_TTL_S)
            return resp
        return page(
            "Allow access",
            f"<h1>Allow {escape(lab['name'])}?</h1><p>It will be able to send and read Koine "
            f"messages as <b>{escape(user['email'])}</b>.</p><p class='small mute'>Returns to: "
            f"{escape(lab['redirect'])}</p><form method=post action='/oauth/consent'>"
            f"{self._form(request, 'consent:' + rid)}<input type=hidden name=req "
            f"value='{escape(rid)}'><button class=btn name=decision value=allow>Allow</button>"
            f"<button class='btn ghost' name=decision value=deny>Cancel</button></form>",
        )

    async def consent_post(self, request: Request) -> Response:
        form = await request.form()
        rid = str(form.get("req", ""))
        user = self.user(request)
        if user is None or not self.csrf_ok(request, "consent:" + rid, str(form.get("csrf", ""))):
            return page("Error", "<h1>Session expired</h1><p>Start again from your app.</p>", 400)
        if form.get("decision") == "allow":
            url = self.oauth.approve(rid, user["id"])
            log.info("hub: MCP client authorised")
        else:
            url = self.oauth.deny(rid)
        if url is None:
            return page("Expired", EXPIRED, 400)
        return RedirectResponse(url, 303)

    def privacy(self, request: Request) -> Response:
        llm = self.cfg.llm
        proc = (
            "<li>Message text you send or receive is processed by the hub's language model "
            f"provider (<code>{escape(llm)}</code>) to turn it into typed facts and back into "
            "English.</li>"
            if llm not in ("mock", "none")
            else "<li>Your own AI assistant (Claude, ChatGPT) turns your messages into typed "
            "facts; this hub runs no language model on your text.</li>"
        )
        return page(
            "Privacy",
            f"<h1>Privacy</h1><p>This hub is run by {escape(self.cfg.operator)}.</p>"
            "<h2>What it reads</h2><ul>"
            "<li>From sign-in: your name, email address and account id.</li>"
            "<li>With mail access (Gmail or Outlook): it lists your inbox from the last 7 days "
            "and downloads only messages that carry a Koine header. Other mail is never "
            "downloaded or stored.</li></ul>"
            "<h2>What it sends</h2><ul><li>Only messages you or your assistant ask it to send, "
            "plus replies you approved or allowed.</li></ul>"
            f"<h2>What it stores</h2><ul><li>Your Koine node: its signing key, contacts and "
            f"the Koine messages you sent and received.</li><li>Mail access tokens, encrypted."
            f"</li>{proc}</ul><h2>Deleting</h2><p>Delete account (on your page) removes your node, "
            "keys, messages and tokens, and revokes Google access. You can also revoke access "
            "from your Google or Microsoft account settings at any time.</p>"
            "<p class=small>Use of information received from Google APIs adheres to the Google "
            "API Services User Data Policy, including the Limited Use requirements. Data is "
            "not sold, used for ads, or used to train models.</p>",
        )


class TenantRouter:
    """/u/<id>/... → that user's node app (inbox, blobs, A2A, .well-known)."""

    def __init__(self, tenants: Tenants) -> None:
        self.tenants = tenants

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        uid = scope.get("path_params", {}).get("uid", "")
        try:
            app = await run_in_threadpool(self.tenants.app, uid)
        except (KeyError, ValueError):
            await JSONResponse({"error": "no such node"}, 404)(scope, receive, send)
            return
        await app(scope, receive, send)


def create_hub_app(cfg: HubConfig, **hub_kw: Any) -> Starlette:
    from mcp.server.auth.middleware.auth_context import get_access_token
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions

    from ..mcp_server import http_app

    hub = Hub(cfg, **hub_kw)

    def resolve() -> Any:
        tok = get_access_token()
        if tok is None or not tok.subject:
            raise PermissionError("not signed in")
        return hub.tenants.node(tok.subject)

    auth = AuthSettings(
        issuer_url=cfg.base_url,
        resource_server_url=cfg.mcp_url,
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
        ),
        revocation_options=RevocationOptions(enabled=True),
        required_scopes=[SCOPE],
        validate_token_resource=True,
    )
    mcp_app, srv = http_app(resolve, auth=auth, auth_server_provider=hub.oauth)

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> Any:
        async def mail_loop() -> None:
            while True:
                await asyncio.sleep(cfg.mail_poll_s)
                try:
                    n = await run_in_threadpool(hub.tenants.sync_all)
                    if n:
                        log.info("hub mail sync: %d packet(s)", n)
                    await run_in_threadpool(hub.db.gc)
                except Exception as e:  # noqa: BLE001 - keep polling
                    log.warning("hub mail sync failed: %s", type(e).__name__)

        task = asyncio.create_task(mail_loop()) if cfg.mail_poll_s > 0 else None
        try:
            async with srv.session_manager.run():
                yield
        finally:
            if task:
                task.cancel()

    def health(_: Request) -> Response:
        return JSONResponse({"ok": True, "software": f"koine-hub/{__version__}"})

    app = Starlette(
        routes=[
            Route("/", hub.home),
            Route("/login/{idp}", hub.login),
            Route("/callback/{idp}", hub.callback),
            Route("/logout", hub.logout),
            Route("/app", hub.dashboard),
            Route("/app/approve", hub.approve, methods=["POST"]),
            Route("/app/delete", hub.delete, methods=["POST"]),
            Route("/app/disconnect", hub.disconnect, methods=["POST"]),
            Route("/oauth/consent", hub.consent),
            Route("/oauth/consent", hub.consent_post, methods=["POST"]),
            Route("/privacy", hub.privacy),
            Route("/healthz", health),
            Mount("/u/{uid}", app=TenantRouter(hub.tenants)),
            Mount("/", app=mcp_app),
        ],
        lifespan=lifespan,
    )
    app.state.hub = hub
    return app
