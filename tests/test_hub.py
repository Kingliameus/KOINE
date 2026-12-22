"""Hosted hub: sign-in (fake Google/Microsoft IdP), per-user nodes, MCP OAuth, isolation."""

from __future__ import annotations

import base64
import email
import email.policy
import hashlib
import json
import re
import secrets
import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

pytest.importorskip("mcp")
from starlette.testclient import TestClient  # noqa: E402

from koine.hub import HubConfig, create_hub_app  # noqa: E402
from koine.hub.config import IdPCreds  # noqa: E402
from koine.node import Node  # noqa: E402
from koine.transport.base import SendResult, Transport  # noqa: E402

BASE = "http://localhost:8000"
CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
MS = "https://login.microsoftonline.com/common/oauth2/v2.0"
TID = "72f988bf-86f1-41af-91ab-2d7cd011db47"


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class FakeIdP:
    """Google + Microsoft token/JWKS endpoints, Graph /me and the Gmail API, in-process."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.codes: dict[str, dict] = {}
        self.calls: list[httpx.Request] = []
        self.gmail_sent: list[dict] = []
        self.n = 0
        self.refresh_fails = False

    def jwks(self) -> dict:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [{**jwk, "kid": "k1", "alg": "RS256", "use": "sig"}]}

    def grant(self, auth_url: str, **user) -> dict:
        """What the user's browser brings back from the IdP: code + state."""
        q = {k: v[0] for k, v in parse_qs(urlparse(auth_url).query).items()}
        code = secrets.token_urlsafe(8)
        self.codes[code] = {"q": q, **user}
        return {"code": code, "state": q["state"]}

    def id_token(self, c: dict, idp: str) -> str:
        q = c["q"]
        claims = {
            "sub": c["sub"], "aud": q["client_id"], "iat": int(time.time()),
            "exp": int(time.time()) + 600, "nonce": c.get("nonce", q["nonce"]),
            "email": c["email"], "name": c.get("name", "Test User"),
        }  # fmt: skip
        if idp == "google":
            claims |= {"iss": "https://accounts.google.com", "email_verified": True}
        else:
            claims |= {"iss": f"https://login.microsoftonline.com/{TID}/v2.0", "tid": TID}
        key = self.other if c.get("bad_key") else self.key
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        url = str(req.url).split("?")[0]
        if url in ("https://www.googleapis.com/oauth2/v3/certs", "https://login.microsoftonline.com/common/discovery/v2.0/keys"):  # fmt: skip # noqa: E501
            return httpx.Response(200, json=self.jwks())
        if url in (GOOGLE_TOKEN, f"{MS}/token"):
            idp = "google" if url == GOOGLE_TOKEN else "microsoft"
            f = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
            self.n += 1
            if f["grant_type"] == "refresh_token":
                if self.refresh_fails:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={"access_token": f"acc-{self.n}",
                                                 "expires_in": 3600})  # fmt: skip
            c = self.codes.pop(f["code"], None)
            if c is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            challenge = _b64u(hashlib.sha256(f["code_verifier"].encode()).digest())
            assert challenge == c["q"]["code_challenge"]
            assert f["redirect_uri"] == c["q"]["redirect_uri"]
            scope = c.get("scope", c["q"]["scope"])
            return httpx.Response(200, json={
                "access_token": f"acc-{self.n}", "refresh_token": f"ref-{self.n}",
                "expires_in": 3600, "scope": scope, "id_token": self.id_token(c, idp),
            })  # fmt: skip
        if url == "https://graph.microsoft.com/v1.0/me":
            return httpx.Response(200, json={"mail": "Bob@Contoso.example"})
        if url.endswith("/gmail/v1/users/me/messages/send"):
            self.gmail_sent.append(
                {"auth": req.headers["authorization"], "raw": json.loads(req.content)["raw"]}
            )
            return httpx.Response(200, json={"id": "m1"})
        if url.endswith("/gmail/v1/users/me/messages"):
            return httpx.Response(200, json={"messages": []})
        if url == "https://oauth2.googleapis.com/revoke":
            return httpx.Response(200)
        return httpx.Response(404)


class ClientTransport(Transport):
    """Outbound node traffic → the hub under test (or a no-op elsewhere)."""

    def __init__(self) -> None:
        self.client: TestClient | None = None

    def _post(self, url: str, wire: bytes, media: str) -> SendResult:
        if self.client is None or not url.startswith(BASE):
            return SendResult(False, 0, {"error": "unreachable"})
        r = self.client.post(url[len(BASE) :], content=wire, headers={"content-type": media})
        return SendResult(r.status_code < 300, r.status_code, r.json())

    def send(self, endpoint: str, wire: bytes) -> SendResult:
        return self._post(endpoint.rstrip("/") + "/koine/v1/inbox", wire, "application/koine+cbor")

    def send_blob(self, endpoint: str, wire: bytes) -> SendResult:
        return self._post(endpoint.rstrip("/") + "/koine/v1/blob", wire,
                          "application/koine-blob+cbor")  # fmt: skip


# What the user's own Claude fills in: the hub runs no language model by default.
PK = {"intent": "inform", "gist": "Launch update."}


def mail_args(text: str) -> dict:
    return {"to": "sam@example.org", "text": text, "packet": PK}


@pytest.fixture
def hub(tmp_path):
    idp = FakeIdP()
    http = httpx.Client(transport=httpx.MockTransport(idp.handler))
    cfg = HubConfig(
        base_url=BASE,
        data=tmp_path / "hub",
        secret=b"s" * 32,
        google=IdPCreds("gid", "gsecret"),
        microsoft=IdPCreds("mid", "msecret"),
        mail_poll_s=0,
    )
    cfg.data.mkdir()
    transport = ClientTransport()
    app = create_hub_app(cfg, http=http, transport=transport)
    with TestClient(app, follow_redirects=False) as c:
        transport.client = c
        c.idp, c.hub, c.cfg = idp, app.state.hub, cfg
        yield c


def login(c: TestClient, idp: str = "google", **user) -> TestClient:
    user.setdefault("sub", "u-" + secrets.token_hex(4))
    user.setdefault("email", "alice@example.com")
    r = c.get(f"/login/{idp}", params={"next": user.pop("next", "/app")})
    assert r.status_code == 303
    back = c.idp.grant(r.headers["location"], **user)
    return c.get(f"/callback/{idp}", params=back)


def uid_of(c: TestClient) -> str:
    return c.hub.signer.verify("session", c.cookies.get("koine_session"))["uid"]


def mcp_token(c: TestClient) -> str:
    """Full connector flow: register → authorize → consent → token."""
    reg = c.post("/register", json={
        "redirect_uris": [CLAUDE_CB], "client_name": "Claude",
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
    })  # fmt: skip
    assert reg.status_code == 201, reg.text
    cid = reg.json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    challenge = _b64u(hashlib.sha256(verifier.encode()).digest())
    r = c.get("/authorize", params={
        "response_type": "code", "client_id": cid, "redirect_uri": CLAUDE_CB, "state": "st8",
        "code_challenge": challenge, "code_challenge_method": "S256", "resource": f"{BASE}/mcp",
    })  # fmt: skip
    assert r.status_code == 302, r.text
    consent = urlparse(r.headers["location"])
    assert consent.path == "/oauth/consent"
    page = c.get(f"/oauth/consent?{consent.query}")
    assert page.status_code == 200 and "Allow Claude?" in page.text
    csrf = re.search(r"name=csrf value='([^']+)'", page.text).group(1)
    rid = parse_qs(consent.query)["req"][0]
    r = c.post("/oauth/consent", data={"req": rid, "csrf": csrf, "decision": "allow"})
    assert r.status_code == 303
    back = urlparse(r.headers["location"])
    assert back.netloc == "claude.ai"
    q = {k: v[0] for k, v in parse_qs(back.query).items()}
    assert q["state"] == "st8"
    tok = c.post("/token", data={
        "grant_type": "authorization_code", "code": q["code"], "redirect_uri": CLAUDE_CB,
        "client_id": cid, "code_verifier": verifier, "resource": f"{BASE}/mcp",
    })  # fmt: skip
    assert tok.status_code == 200, tok.text
    # the code is single use
    again = c.post("/token", data={
        "grant_type": "authorization_code", "code": q["code"], "redirect_uri": CLAUDE_CB,
        "client_id": cid, "code_verifier": verifier,
    })  # fmt: skip
    assert again.status_code == 400
    c.last_client_id = cid
    return tok.json()


def call(c: TestClient, token: str | None, tool: str, args: dict | None = None):
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args or {}}}  # fmt: skip
    return c.post("/mcp", json=body, headers=headers)


def result(r) -> dict:
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert not res.get("isError"), res
    return res["structuredContent"].get("result", res["structuredContent"])


def test_landing_and_privacy(hub):
    r = hub.get("/")
    assert "Continue with Google" in r.text and "Continue with Microsoft" in r.text
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "Limited Use" in hub.get("/privacy").text
    assert hub.get("/healthz").json()["ok"] is True
    assert hub.get("/app").status_code == 303  # signed out


def test_google_login_provisions_node_and_mail(hub):
    r = login(hub, email="Alice@Example.com")
    assert r.status_code == 303 and r.headers["location"] == "/app"
    uid = uid_of(hub)
    user = hub.hub.db.user(uid)
    assert user["email"] == "alice@example.com" and user["mail"] == 1
    node = hub.hub.tenants.node(uid)
    assert node.config.endpoint == f"{BASE}/u/{uid}"
    assert (hub.cfg.data / "users" / uid / "node.key").stat().st_mode & 0o077 == 0
    assert type(node.mailbox).__name__ == "GmailMailbox"
    page = hub.get("/app").text
    assert f"{BASE}/mcp" in page and "(Gmail)" in page and node.did in page
    # tokens are sealed at rest
    raw = hub.hub.db._one("SELECT refresh, access FROM mail_tokens WHERE user_id=?", (uid,))
    assert b"ref-" not in raw["refresh"] and b"acc-" not in raw["access"]
    # a second login is the same account
    login(hub, sub=user["sub"], email="alice@example.com")
    assert uid_of(hub) == uid and len(hub.hub.db.users()) == 1


def test_microsoft_login_uses_graph_address(hub):
    login(hub, "microsoft", email="b@contoso.example")
    user = hub.hub.db.user(uid_of(hub))
    assert user["idp"] == "microsoft" and user["email"] == "bob@contoso.example"
    assert type(hub.hub.tenants.node(user["id"]).mailbox).__name__ == "GraphMailbox"


def test_mail_scope_declined_still_signs_in(hub):
    login(hub, scope="openid email profile")
    user = hub.hub.db.user(uid_of(hub))
    assert user["mail"] == 0
    assert hub.hub.tenants.node(user["id"]).mailbox is None
    assert "Email off" in hub.get("/app").text


@pytest.mark.parametrize(
    "bad", [{"nonce": "wrong"}, {"bad_key": True}, {"state": "forged"}, {"no_cookie": True}]
)
def test_login_rejections(hub, bad):
    r = hub.get("/login/google")
    back = hub.idp.grant(r.headers["location"], sub="x", email="x@example.com",
                         **{k: v for k, v in bad.items() if k in ("nonce", "bad_key")})  # fmt: skip
    if "state" in bad:
        back["state"] = bad["state"]
    if "no_cookie" in bad:
        hub.cookies.clear()
    r = hub.get("/callback/google", params=back)
    assert r.status_code == 400
    assert "koine_session" not in hub.cookies
    assert not hub.hub.db.users()


def test_open_redirect_and_domain_allowlist(hub):
    r = login(hub, next="//evil.example/x")
    assert r.headers["location"] == "/app"
    hub.cookies.clear()
    hub.cfg.allowed_domains = ("acme.example",)
    assert login(hub, email="eve@other.example").status_code == 403
    assert login(hub, email="ann@acme.example").status_code == 303


def test_tampered_session_is_signed_out(hub):
    login(hub)
    v = hub.cookies.get("koine_session")
    hub.cookies.clear()
    hub.cookies.set("koine_session", v[:-2] + ("AA" if not v.endswith("AA") else "BB"))
    assert hub.get("/app").status_code == 303


def test_connector_oauth_flow_and_tools(hub):
    login(hub)
    uid = uid_of(hub)
    tok = mcp_token(hub)
    who = result(call(hub, tok["access_token"], "koine_whoami"))
    assert who["did"] == hub.hub.tenants.node(uid).did
    # no or bad token: 401 pointing at the protected-resource metadata
    r = call(hub, None, "koine_whoami")
    assert r.status_code == 401 and "resource_metadata" in r.headers["www-authenticate"]
    assert call(hub, "nope", "koine_whoami").status_code == 401
    meta = hub.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"].rstrip("/") == BASE and meta["registration_endpoint"]
    # remote: never reads server paths
    r = call(hub, tok["access_token"], "koine_put_context", {"path": "/etc/passwd"})
    assert r.json()["result"]["isError"] is True
    # refresh rotates; the old refresh token dies
    cid = hub.last_client_id
    new = hub.post("/token", data={"grant_type": "refresh_token", "client_id": cid,
                                   "refresh_token": tok["refresh_token"]})  # fmt: skip
    assert new.status_code == 200, new.text
    old = hub.post("/token", data={"grant_type": "refresh_token", "client_id": cid,
                                   "refresh_token": tok["refresh_token"]})  # fmt: skip
    assert old.status_code == 400
    assert result(call(hub, new.json()["access_token"], "koine_whoami"))["did"] == who["did"]
    # revoke kills the grant
    # (the SDK's revocation form wants client_secret present, even empty, for public clients)
    rv = hub.post("/revoke", data={"token": new.json()["access_token"], "client_id": cid,
                                   "client_secret": ""})  # fmt: skip
    assert rv.status_code == 200
    assert call(hub, new.json()["access_token"], "koine_whoami").status_code == 401


def test_consent_requires_login_and_csrf(hub):
    login(hub)
    reg = hub.post("/register", json={"redirect_uris": [CLAUDE_CB], "client_name": "X",
                                      "token_endpoint_auth_method": "none"}).json()  # fmt: skip
    ch = _b64u(hashlib.sha256(b"v" * 43).digest())
    r = hub.get("/authorize", params={"response_type": "code", "client_id": reg["client_id"],
                                      "redirect_uri": CLAUDE_CB, "code_challenge": ch,
                                      "code_challenge_method": "S256"})  # fmt: skip
    q = urlparse(r.headers["location"]).query
    rid = parse_qs(q)["req"][0]
    assert hub.post("/oauth/consent", data={"req": rid, "csrf": "x", "decision": "allow"}
                    ).status_code == 400  # fmt: skip
    session = hub.cookies.get("koine_session")
    hub.cookies.clear()
    r = hub.get(f"/oauth/consent?{q}")  # signed out: the connect page offers sign-in
    assert r.status_code == 200 and "Connect X to Koine" in r.text and "claude.ai" in r.text
    hub.cookies.set("koine_session", session)
    page = hub.get(f"/oauth/consent?{q}").text
    csrf = re.search(r"name=csrf value='([^']+)'", page).group(1)
    r = hub.post("/oauth/consent", data={"req": rid, "csrf": csrf, "decision": "deny"})
    assert "error=access_denied" in r.headers["location"]
    # a used request cannot be approved afterwards
    r = hub.post("/oauth/consent", data={"req": rid, "csrf": csrf, "decision": "allow"})
    assert r.status_code == 400


def _start_connect(c: TestClient) -> dict:
    """What Claude does after "Add custom connector": register + /authorize."""
    cid = c.post("/register", json={
        "redirect_uris": [CLAUDE_CB], "client_name": "Claude",
        "token_endpoint_auth_method": "none",
    }).json()["client_id"]  # fmt: skip
    verifier = secrets.token_urlsafe(48)
    r = c.get("/authorize", params={
        "response_type": "code", "client_id": cid, "redirect_uri": CLAUDE_CB, "state": "s1",
        "code_challenge": _b64u(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
    })  # fmt: skip
    loc = urlparse(r.headers["location"])
    return {"cid": cid, "verifier": verifier, "consent": f"{loc.path}?{loc.query}",
            "rid": parse_qs(loc.query)["req"][0]}  # fmt: skip


def test_one_step_connect_from_claude(hub):
    """Paste the URL in Claude → Continue with Google → back in Claude, connected."""
    flow = _start_connect(hub)
    page = hub.get(flow["consent"])
    assert page.status_code == 200 and "Connect Claude to Koine" in page.text
    link = re.search(r"href='(/login/google\?consent=[^']+)'", page.text).group(1)
    r = hub.get(link.replace("&amp;", "&"))
    back = hub.idp.grant(r.headers["location"], sub="new-user", email="new@example.com")
    r = hub.get("/callback/google", params=back)
    assert r.status_code == 303
    dest = urlparse(r.headers["location"])
    assert dest.netloc == "claude.ai", r.headers["location"]
    q = {k: v[0] for k, v in parse_qs(dest.query).items()}
    assert q["state"] == "s1"
    tok = hub.post("/token", data={
        "grant_type": "authorization_code", "code": q["code"], "redirect_uri": CLAUDE_CB,
        "client_id": flow["cid"], "code_verifier": flow["verifier"],
    })  # fmt: skip
    assert tok.status_code == 200
    who = result(call(hub, tok.json()["access_token"], "koine_whoami"))
    user = hub.hub.db.user_by_login("google", "new-user")
    assert who["did"] == hub.hub.tenants.node(user["id"]).did and user["mail"] == 1
    # the dashboard shows the connection and can cut it
    app = hub.get("/app").text
    assert "Connected: Claude" in app
    csrf = re.search(r"action='/app/disconnect'>.*?name=csrf value='([^']+)'", app, re.S)
    r = hub.post("/app/disconnect", data={"csrf": csrf.group(1), "client": flow["cid"]})
    assert r.status_code == 303
    assert call(hub, tok.json()["access_token"], "koine_whoami").status_code == 401
    assert "Connect your AI" in hub.get("/app").text


def test_connect_link_from_elsewhere_still_asks(hub):
    """A sign-in link carrying someone else's connect request never approves it silently."""
    flow = _start_connect(hub)
    hub.get(flow["consent"])  # the attacker's browser sees the page and its token
    link = f"/login/google?consent={flow['rid']}"
    hub.cookies.clear()  # the victim's browser: no connect-page cookie
    for extra in ("", "&t=forged"):
        r = hub.get(link + extra)
        back = hub.idp.grant(r.headers["location"], sub="victim", email="v@example.com")
        r = hub.get("/callback/google", params=back)
        assert r.headers["location"] == f"/oauth/consent?req={flow['rid']}"
        page = hub.get(r.headers["location"]).text
        assert "Allow Claude?" in page  # an explicit click is still needed
        hub.cookies.clear()


def test_email_footer_invites_recipients(hub):
    login(hub)
    tok = mcp_token(hub)["access_token"]
    result(call(hub, tok, "koine_send", {"to": "sam@example.org", "text": "Hi Sam.", "packet": PK}))
    raw = base64.urlsafe_b64decode(hub.idp.gmail_sent[-1]["raw"] + "==")
    body = email.message_from_bytes(raw, policy=email.policy.default).get_body(("plain",))
    assert f"Get it in one click: {BASE}/?from=mail" in body.get_content()
    hub.cookies.clear()
    assert "You got an email written with Koine" in hub.get("/?from=mail").text


def test_tenants_are_isolated(hub, tmp_path):
    login(hub, email="alice@example.com")
    a_uid, a_tok = uid_of(hub), mcp_token(hub)["access_token"]
    hub.cookies.clear()
    login(hub, "microsoft", email="bob@contoso.example")
    b_uid, b_tok = uid_of(hub), mcp_token(hub)["access_token"]
    assert a_uid != b_uid
    a = result(call(hub, a_tok, "koine_whoami"))
    b = result(call(hub, b_tok, "koine_whoami"))
    assert a["did"] != b["did"]
    assert a["endpoints"] == [f"{BASE}/u/{a_uid}"]
    # Bob's node is publicly reachable for peers: .well-known + inbox
    wk = hub.get(f"/u/{b_uid}/.well-known/koine.json").json()
    assert wk["did"] == b["did"]
    assert hub.get("/u/0000000000000000/.well-known/koine.json").status_code == 404
    assert hub.get("/u/../hub.sqlite").status_code == 404
    # an outside node writes to Bob over HTTP
    Node.init(tmp_path / "carol", "Carol", tz="America/Chicago")
    t = ClientTransport()
    t.client = hub
    carol = Node(tmp_path / "carol", transport=t)
    carol.add_contact(b["did"], wk["endpoints"][0], "Bob")
    out = carol.send_text("Bob", "Can we meet Tuesday at 3pm to review the Q3 budget?")
    assert out.result.ok, out.result
    bob = hub.hub.tenants.node(b_uid)
    assert any(r["intent"] for r in bob.store.inbox())
    assert not hub.hub.tenants.node(a_uid).store.inbox()
    # Bob's inbox through his connector, not Alice's
    assert result(call(hub, b_tok, "koine_inbox"))
    assert result(call(hub, a_tok, "koine_inbox")) == []


def test_send_email_through_gmail_and_refresh(hub):
    login(hub)
    uid = uid_of(hub)
    tok = mcp_token(hub)["access_token"]
    rows = result(call(hub, tok, "koine_send", mail_args("Launch moved to Friday.")))
    assert rows[0]["status"] == "emailed"
    sent = hub.idp.gmail_sent[-1]
    raw = base64.urlsafe_b64decode(sent["raw"] + "==")
    assert b"Koine: v=1" in raw and b"alice@example.com" in raw
    # expire the stored access token: the next send refreshes it first
    refresh, access, _ = hub.hub.db.mail_tokens(uid)
    hub.hub.db.put_mail_tokens(uid, None, access, 0)
    result(call(hub, tok, "koine_send", mail_args("One more thing.")))
    assert hub.idp.gmail_sent[-1]["auth"] != sent["auth"]
    assert hub.hub.db.mail_tokens(uid)[0] == refresh  # not rotated: kept
    # refresh revoked at Google: mail turns off, the tool says why
    hub.hub.db.put_mail_tokens(uid, None, access, 0)
    hub.idp.refresh_fails = True
    rows = result(call(hub, tok, "koine_send", mail_args("Hello?")))
    assert rows[0]["status"] == "failed" and "sign in" in json.dumps(rows)
    assert hub.hub.db.user(uid)["mail"] == 0


def test_delete_account(hub):
    login(hub)
    uid = uid_of(hub)
    tok = mcp_token(hub)["access_token"]
    page = hub.get("/app").text
    csrf = re.search(r"action='/app/delete'[^>]*>.*?name=csrf value='([^']+)'", page, re.S)
    assert hub.post("/app/delete", data={"csrf": "bad"}).status_code == 400
    r = hub.post("/app/delete", data={"csrf": csrf.group(1)})
    assert r.status_code == 303 and r.headers["location"] == "/?deleted=1"
    assert hub.hub.db.user(uid) is None
    assert not (hub.cfg.data / "users" / uid).exists()
    assert call(hub, tok, "koine_whoami").status_code == 401
    assert any(str(c.url).startswith("https://oauth2.googleapis.com/revoke")
               for c in hub.idp.calls)  # fmt: skip


def test_hub_config_from_env(tmp_path):
    env = {"KOINE_HUB_URL": "https://koine.example.com/", "KOINE_HUB_DATA": str(tmp_path / "d"),
           "GOOGLE_CLIENT_ID": "a", "GOOGLE_CLIENT_SECRET": "b",
           "KOINE_HUB_ALLOWED_DOMAINS": "Acme.com, x.org"}  # fmt: skip
    cfg = HubConfig.from_env(env)
    assert cfg.base_url == "https://koine.example.com" and cfg.mcp_url.endswith("/mcp")
    assert cfg.google and not cfg.microsoft and cfg.allowed_domains == ("acme.com", "x.org")
    assert (tmp_path / "d" / "hub.secret").stat().st_mode & 0o077 == 0
    assert HubConfig.from_env(env).secret == cfg.secret  # stable across restarts
    for bad in ("http://koine.example.com", "https://x.example/path", ""):
        with pytest.raises(ValueError):
            HubConfig.from_env({**env, "KOINE_HUB_URL": bad})


def test_hub_runs_no_llm_by_default(hub):
    """Claude/ChatGPT subscriptions do the language work: the hub never calls an API."""
    assert hub.cfg.llm == "none"
    login(hub)
    tok = mcp_token(hub)["access_token"]
    r = call(hub, tok, "koine_send", {"to": "sam@example.org", "text": "Hi Sam."})
    assert "fill `packet`" in r.text  # plain text alone: the tool says how to fix it
    rows = result(call(hub, tok, "koine_send", {
        "to": "sam@example.org", "text": "Launch is Friday at 10am, budget $40,000.",
        "packet": {"intent": "inform", "gist": "Launch is {when}, budget {amount}.", "slots": {
            "when": {"t": "datetime", "value": "2027-01-08T10:00", "tz": "America/Chicago"},
            "amount": {"t": "money", "amount": "40000", "ccy": "USD"}}}}))  # fmt: skip
    assert rows[0]["status"] == "emailed"
    hub.cookies.clear()
    assert "runs no language model" in hub.get("/privacy").text
