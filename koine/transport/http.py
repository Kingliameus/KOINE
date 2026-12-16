"""Native HTTP transport: POST {endpoint}/koine/v1/inbox with the raw envelope bytes."""

from __future__ import annotations

import httpx

from .base import MEDIA_TYPE, SendResult, Transport

INBOX_PATH = "/koine/v1/inbox"


class HttpTransport(Transport):
    def __init__(self, timeout: float = 5.0) -> None:
        self._client = httpx.Client(timeout=timeout)

    def send(self, endpoint: str, wire: bytes) -> SendResult:
        url = endpoint.rstrip("/") + INBOX_PATH
        try:
            r = self._client.post(url, content=wire, headers={"content-type": MEDIA_TYPE})
        except httpx.HTTPError as e:
            return SendResult(False, 0, {"error": type(e).__name__})
        try:
            detail = r.json()
        except ValueError:
            detail = {}
        return SendResult(r.status_code < 300, r.status_code, detail)
