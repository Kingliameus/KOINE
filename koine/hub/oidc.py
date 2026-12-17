"""Sign in with Google / Microsoft (OIDC auth code + PKCE) and mailbox API tokens.

One consent covers sign-in and the mailbox: Gmail gmail.send + gmail.readonly, or Graph
Mail.Send + Mail.Read. A user may decline the mail scopes; sign-in still works, email off.
ID tokens are verified against the IdP's JWKS (signature, aud, iss, exp, nonce).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

MS_CONSUMER_TID = "9188040d-6c67-4c5b-b112-36a304b66dad"
GRAPH_ME = "https://graph.microsoft.com/v1.0/me"


class OIDCError(Exception):
    """Login failed; the message is safe to show (no tokens, no claims)."""


@dataclass(frozen=True)
class IdP:
    name: str
    label: str
    client_id: str
    client_secret: str
    authorize_url: str
    token_url: str
    jwks_url: str
    scopes: tuple[str, ...]
    mail_scopes: tuple[str, ...]
    auth_params: dict[str, str] = field(default_factory=dict)
    tenant: str = ""

    def check_issuer(self, claims: dict[str, Any]) -> None:
        iss = claims.get("iss", "")
        if self.name == "google":
            if iss not in ("https://accounts.google.com", "accounts.google.com"):
                raise OIDCError("unexpected issuer")
            return
        tid = str(claims.get("tid", ""))
        if iss != f"https://login.microsoftonline.com/{tid}/v2.0":
            raise OIDCError("unexpected issuer")
        t = self.tenant
        if (
            (t == "consumers" and tid != MS_CONSUMER_TID)
            or (t == "organizations" and tid == MS_CONSUMER_TID)
            or (t not in ("common", "consumers", "organizations") and tid != t)
        ):
            raise OIDCError("this account's directory is not allowed")


def google(client_id: str, client_secret: str) -> IdP:
    mail = (
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.readonly",
    )
    return IdP(
        name="google",
        label="Google",
        client_id=client_id,
        client_secret=client_secret,
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        jwks_url="https://www.googleapis.com/oauth2/v3/certs",
        scopes=("openid", "email", "profile", *mail),
        mail_scopes=mail,
        # offline + consent: a refresh token every time, so mail keeps syncing
        auth_params={"access_type": "offline", "prompt": "consent"},
    )


def microsoft(client_id: str, client_secret: str, tenant: str = "common") -> IdP:
    base = f"https://login.microsoftonline.com/{tenant}"
    mail = ("https://graph.microsoft.com/Mail.Send", "https://graph.microsoft.com/Mail.Read")
    return IdP(
        name="microsoft",
        label="Microsoft",
        client_id=client_id,
        client_secret=client_secret,
        authorize_url=f"{base}/oauth2/v2.0/authorize",
        token_url=f"{base}/oauth2/v2.0/token",
        jwks_url=f"{base}/discovery/v2.0/keys",
        scopes=(
            "openid",
            "email",
            "profile",
            "offline_access",
            "https://graph.microsoft.com/User.Read",
            *mail,
        ),  # fmt: skip
        mail_scopes=mail,
        auth_params={"prompt": "select_account"},
        tenant=tenant,
    )


@dataclass
class Login:
    sub: str
    email: str
    name: str
    mail_ok: bool
    access: str = field(repr=False, default="")
    refresh: str | None = field(repr=False, default=None)
    expires_ms: int = 0


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _granted(scope: str | None, wanted: tuple[str, ...]) -> bool:
    if scope is None:  # RFC 6749 §5.1: omitted means as requested
        return True
    got = {s.rsplit("/", 1)[-1].lower() for s in scope.split()}
    return all(w.rsplit("/", 1)[-1].lower() in got for w in wanted)


class OIDC:
    JWKS_TTL_S = 3600

    def __init__(self, idps: dict[str, IdP], http: httpx.Client | None = None) -> None:
        self.idps = idps
        self._http = http or httpx.Client(timeout=15)
        self._jwks: dict[str, tuple[float, dict[str, dict]]] = {}

    def start(self, idp: IdP, redirect_uri: str) -> tuple[str, dict[str, str]]:
        """(IdP URL, state to keep in the signed login cookie)."""
        st = {
            "state": secrets.token_urlsafe(24),
            "nonce": secrets.token_urlsafe(24),
            "verifier": secrets.token_urlsafe(48),
        }
        q = {
            "client_id": idp.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": " ".join(idp.scopes),
            "state": st["state"],
            "nonce": st["nonce"],
            "code_challenge": _b64u(hashlib.sha256(st["verifier"].encode()).digest()),
            "code_challenge_method": "S256",
            **idp.auth_params,
        }
        return f"{idp.authorize_url}?{urlencode(q)}", st

    def _post_token(self, idp: IdP, form: dict[str, str]) -> dict[str, Any]:
        form = {"client_id": idp.client_id, "client_secret": idp.client_secret, **form}
        try:
            r = self._http.post(idp.token_url, data=form, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise OIDCError(f"{idp.label} token request failed: {type(e).__name__}") from None
        if r.status_code != 200:
            err = ""
            with contextlib.suppress(ValueError, AttributeError):
                err = str(r.json().get("error", ""))[:64]
            raise OIDCError(f"{idp.label} rejected the token request ({err or r.status_code})")
        return r.json()

    def finish(self, idp: IdP, code: str, redirect_uri: str, st: dict[str, str]) -> Login:
        tok = self._post_token(
            idp,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": st["verifier"],
            },  # fmt: skip
        )
        if "id_token" not in tok:
            raise OIDCError(f"{idp.label} returned no id_token")
        claims = self.verify_id_token(idp, tok["id_token"], st["nonce"])
        if idp.name == "google" and claims.get("email_verified") is not True:
            raise OIDCError("Google account email is not verified")
        email = str(claims.get("email") or claims.get("preferred_username") or "")
        mail_ok = _granted(tok.get("scope"), idp.mail_scopes) and bool(tok.get("access_token"))
        if idp.name == "microsoft" and mail_ok:
            email = self._graph_address(tok["access_token"]) or email
        if "@" not in email:
            raise OIDCError(f"{idp.label} account has no email address")
        name = str(claims.get("name") or email.split("@")[0])[:80]
        return Login(
            sub=str(claims["sub"]),
            email=email.lower(),
            name=name,
            mail_ok=mail_ok,
            access=tok.get("access_token", ""),
            refresh=tok.get("refresh_token"),
            expires_ms=int((time.time() + int(tok.get("expires_in", 3600))) * 1000),
        )

    def refresh(self, idp: IdP, refresh_token: str) -> tuple[str, str | None, int]:
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        if idp.name == "microsoft":
            skip = ("openid", "email", "profile")
            form["scope"] = " ".join(s for s in idp.scopes if s not in skip)
        tok = self._post_token(idp, form)
        exp = int((time.time() + int(tok.get("expires_in", 3600))) * 1000)
        return tok["access_token"], tok.get("refresh_token"), exp

    def revoke(self, idp: IdP, token: str) -> None:
        """Best effort: Google revokes the grant; Microsoft has no per-token revoke."""
        if idp.name != "google":
            return
        with contextlib.suppress(httpx.HTTPError):
            self._http.post("https://oauth2.googleapis.com/revoke", data={"token": token})

    def _graph_address(self, access: str) -> str:
        try:
            r = self._http.get(
                GRAPH_ME,
                params={"$select": "mail,userPrincipalName"},
                headers={"Authorization": f"Bearer {access}"},
            )
            if r.status_code == 200:
                j = r.json()
                return str(j.get("mail") or j.get("userPrincipalName") or "")
        except (httpx.HTTPError, ValueError):
            pass
        return ""

    # --- ID token ------------------------------------------------------------------
    def _keys(self, url: str, force: bool = False) -> dict[str, dict]:
        got = self._jwks.get(url)
        if got and not force and time.time() - got[0] < self.JWKS_TTL_S:
            return got[1]
        if got and force and time.time() - got[0] < 60:  # unknown kid: refetch at most 1/min
            return got[1]
        try:
            keys = self._http.get(url).json().get("keys", [])
        except (httpx.HTTPError, ValueError):
            raise OIDCError("could not fetch the sign-in provider's keys") from None
        table = {k["kid"]: k for k in keys if k.get("kid")}
        self._jwks[url] = (time.time(), table)
        return table

    def verify_id_token(self, idp: IdP, token: str, nonce: str) -> dict[str, Any]:
        import jwt

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise OIDCError("malformed id_token") from None
        if header.get("alg") != "RS256":
            raise OIDCError("unexpected id_token algorithm")
        kid = header.get("kid", "")
        jwk = self._keys(idp.jwks_url).get(kid) or self._keys(idp.jwks_url, force=True).get(kid)
        if jwk is None:
            raise OIDCError("id_token signed with an unknown key")
        try:
            claims = jwt.decode(
                token,
                jwt.PyJWK(jwk, algorithm="RS256").key,
                algorithms=["RS256"],
                audience=idp.client_id,
                leeway=120,
                options={"verify_iss": False, "require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except jwt.PyJWTError as e:
            raise OIDCError(f"id_token rejected ({type(e).__name__})") from None
        idp.check_issuer(claims)
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OIDCError("id_token nonce mismatch")
        return claims
