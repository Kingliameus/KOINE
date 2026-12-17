"""OAuth 2.1 authorization server for the hub's MCP connector (Claude, ChatGPT, ...).

The MCP SDK serves the endpoints (metadata, /register, /authorize, /token, /revoke) and
checks PKCE and redirect URIs; this provider stores state and sends /authorize to the
hub's consent page, where the signed-in user approves the client. Tokens are opaque,
random, stored hashed, bound to the hub's /mcp resource; refresh tokens rotate.
"""

from __future__ import annotations

import secrets
import time
from typing import Any

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .db import HubDB, now_ms

SCOPE = "koine"
ACCESS_TTL_S = 3600
REFRESH_TTL_S = 30 * 24 * 3600
CODE_TTL_S = 300
PENDING_TTL_S = 600
MAX_CLIENTS_INFO = 16 * 1024


Provider = OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]


class HubOAuthProvider(Provider):
    def __init__(self, db: HubDB, base_url: str, resource: str) -> None:
        self.db, self.base_url, self.resource = db, base_url, resource

    # --- clients (dynamic registration) --------------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = self.db.client(client_id)
        return OAuthClientInformationFull.model_validate_json(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        info = client_info.model_dump_json(exclude_none=True)
        if len(info) > MAX_CLIENTS_INFO:
            raise RegistrationError("invalid_client_metadata", "client metadata too large")
        self.db.put_client(client_info.client_id, info)

    # --- authorize -> consent page -------------------------------------------------
    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        rid = self.db.put_pending(client.client_id, params.model_dump_json(), PENDING_TTL_S * 1000)
        return f"{self.base_url}/oauth/consent?req={rid}"

    def pending(self, rid: str) -> tuple[OAuthClientInformationFull, AuthorizationParams] | None:
        row = self.db.pending(rid)
        if row is None:
            return None
        info = self.db.client(row["client_id"])
        if info is None:
            return None
        return (
            OAuthClientInformationFull.model_validate_json(info),
            AuthorizationParams.model_validate_json(row["params"]),
        )

    def approve(self, rid: str, user_id: str) -> str | None:
        """Consent given: the client's redirect URL carrying a one-time code."""
        row = self.db.take_pending(rid)
        if row is None:
            return None
        p = AuthorizationParams.model_validate_json(row["params"])
        code = secrets.token_urlsafe(32)
        self.db.put_code(
            code,
            {
                "client_id": row["client_id"],
                "scopes": p.scopes or [SCOPE],
                "code_challenge": p.code_challenge,
                "redirect_uri": str(p.redirect_uri),
                "redirect_uri_provided_explicitly": p.redirect_uri_provided_explicitly,
                "resource": self.resource,  # the only resource this AS serves
                "subject": user_id,
            },
            CODE_TTL_S * 1000,
        )
        return construct_redirect_uri(str(p.redirect_uri), code=code, state=p.state)

    def deny(self, rid: str) -> str | None:
        row = self.db.take_pending(rid)
        if row is None:
            return None
        p = AuthorizationParams.model_validate_json(row["params"])
        return construct_redirect_uri(
            str(p.redirect_uri), error="access_denied", error_description="declined", state=p.state
        )

    # --- codes and tokens ----------------------------------------------------------
    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        d = self.db.code(authorization_code)
        if d is None or d["client_id"] != client.client_id:
            return None
        return AuthorizationCode(code=authorization_code, expires_at=time.time() + 1, **d)

    def _issue(self, client_id: str, uid: str, scopes: list[str], resource: str | None,
               grant_id: str) -> OAuthToken:  # fmt: skip
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        t = now_ms()
        self.db.put_token(access, "access", client_id, uid, scopes, resource, grant_id,
                          t + ACCESS_TTL_S * 1000)  # fmt: skip
        self.db.put_token(refresh, "refresh", client_id, uid, scopes, resource, grant_id,
                          t + REFRESH_TTL_S * 1000)  # fmt: skip
        return OAuthToken(
            access_token=access,
            expires_in=ACCESS_TTL_S,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if not self.db.take_code(authorization_code.code):  # replayed or raced
            raise TokenError("invalid_grant", "authorization code already used")
        return self._issue(
            client.client_id,
            authorization_code.subject or "",
            authorization_code.scopes,
            authorization_code.resource,
            secrets.token_hex(12),
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        row = self.db.token(refresh_token, "refresh")
        if row is None or row["client_id"] != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_ms"] // 1000,
            resource=row["resource"],
            subject=row["user_id"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        row = self.db.token(refresh_token.token, "refresh")
        if row is None or not self.db.take_token(refresh_token.token, "refresh"):
            raise TokenError("invalid_grant", "refresh token already used")
        return self._issue(
            client.client_id,
            row["user_id"],
            scopes or refresh_token.scopes,
            row["resource"],
            row["grant_id"],
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = self.db.token(token, "access")
        if row is None or self.db.user(row["user_id"]) is None:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"].split(),
            expires_at=row["expires_ms"] // 1000,
            resource=row["resource"],
            subject=row["user_id"],
        )

    async def revoke_token(self, token: Any) -> None:
        for kind in ("access", "refresh"):
            row = self.db.token(token.token, kind)
            if row is not None:
                self.db.revoke_grant(row["grant_id"])


def client_label(client: OAuthClientInformationFull) -> dict[str, str]:
    """What the consent page shows: the client's self-declared name and where it redirects."""
    from urllib.parse import urlparse

    hosts = sorted({urlparse(str(u)).netloc or str(u) for u in client.redirect_uris or []})
    return {"name": (client.client_name or "An app")[:80], "redirect": ", ".join(hosts)[:200]}
