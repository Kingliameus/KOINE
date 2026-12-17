"""Native HTTP transport: POST {endpoint}/koine/v1/inbox with the raw envelope bytes."""

from __future__ import annotations

import httpx

from .base import MEDIA_TYPE, SendResult, Transport

INBOX_PATH = "/koine/v1/inbox"
BLOB_PATH = "/koine/v1/blob"
BLOB_MEDIA_TYPE = "application/koine-blob+cbor"


class HttpTransport(Transport):
    def __init__(self, timeout: float = 5.0) -> None:
        self._client = httpx.Client(timeout=timeout)

    def send(self, endpoint: str, wire: bytes) -> SendResult:
        return self._post(endpoint.rstrip("/") + INBOX_PATH, wire, MEDIA_TYPE)

    def send_blob(self, endpoint: str, wire: bytes) -> SendResult:
        return self._post(endpoint.rstrip("/") + BLOB_PATH, wire, BLOB_MEDIA_TYPE, timeout=60.0)

    def _post(self, url: str, wire: bytes, media: str, timeout: float | None = None) -> SendResult:
        try:
            r = self._client.post(
                url, content=wire, headers={"content-type": media},
                timeout=timeout or self._client.timeout,
            )  # fmt: skip
        except httpx.HTTPError as e:
            return SendResult(False, 0, {"error": type(e).__name__})
        try:
            detail = r.json()
        except ValueError:
            detail = {}
        return SendResult(r.status_code < 300, r.status_code, detail)
