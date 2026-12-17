"""A2A binding (A2A spec v1.0, checked against a2aproject/A2A v1.0.1, a2a.proto).

A Koine envelope rides as one A2A `Part` in a JSON-RPC `SendMessage` call:
    {"raw": base64(envelope), "mediaType": "application/koine+cbor", "filename": "packet.koine"}
The envelope stays sealed and signed end to end; A2A is only the carrier.

Server side: POST /a2a/v1 (JSON-RPC 2.0) and GET /.well-known/agent-card.json.
Client side: A2ATransport, chosen for contact endpoints written `a2a+https://host/a2a/v1`.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from typing import TYPE_CHECKING, Any

import httpx

from . import __version__
from .packet import MAX_WIRE
from .transport.base import MEDIA_TYPE, SendResult, Transport
from .transport.http import BLOB_MEDIA_TYPE

MAX_BLOB_WIRE = 16 * 1024 * 1024 + 4096  # mirrors blobs.MAX_BLOB_WIRE
_LIMITS = {MEDIA_TYPE: MAX_WIRE, BLOB_MEDIA_TYPE: MAX_BLOB_WIRE}
MAX_REQUEST = (MAX_BLOB_WIRE * 4) // 3 + 65536

if TYPE_CHECKING:
    from .node import Node

A2A_VERSION = "1.0"
A2A_PATH = "/a2a/v1"
CARD_PATH = "/.well-known/agent-card.json"
EXTENSION_URI = "urn:koine:a2a-envelope:v1"
SCHEME = "a2a+"

# JSON-RPC 2.0 + A2A error codes (spec §5.4 table)
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
CONTENT_TYPE_NOT_SUPPORTED = -32005
VERSION_NOT_SUPPORTED = -32009


class A2AError(Exception):
    def __init__(self, code: int, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def envelope_part(wire: bytes, media: str = MEDIA_TYPE) -> dict[str, Any]:
    return {
        "raw": base64.b64encode(wire).decode("ascii"),
        "mediaType": media,
        "filename": "packet.koine" if media == MEDIA_TYPE else "context.koineblob",
    }


def envelope_from_message(message: Any) -> tuple[str, bytes]:
    """(media type, bytes) of the first Koine part: an envelope or a context blob."""
    if not isinstance(message, dict) or not isinstance(message.get("parts"), list):
        raise A2AError(INVALID_PARAMS, "params.message.parts is required")
    for part in message["parts"]:
        if not isinstance(part, dict) or "raw" not in part:
            continue
        media = part.get("mediaType")
        if media not in _LIMITS:
            continue
        raw = part["raw"]
        if not isinstance(raw, str) or len(raw) > (_LIMITS[media] * 4) // 3 + 4:
            raise A2AError(INVALID_PARAMS, "part too large or not a string")
        try:
            return media, base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise A2AError(INVALID_PARAMS, "raw is not valid base64") from None
    raise A2AError(
        CONTENT_TYPE_NOT_SUPPORTED, f"this agent accepts only {MEDIA_TYPE} / {BLOB_MEDIA_TYPE}"
    )


def check_version(header: str | None) -> None:
    # Spec §3.2.6: an empty header means 0.3; agents match on Major.Minor.
    v = (header or "0.3").strip()
    if ".".join(v.split(".")[:2]) != A2A_VERSION:
        raise A2AError(
            VERSION_NOT_SUPPORTED, f"A2A-Version {v} not supported", {"supported": [A2A_VERSION]}
        )


def agent_card(node: Node) -> dict[str, Any]:
    base = node.config.endpoint.rstrip("/")
    return {
        "name": node.config.name,
        "description": "Koine node: sealed, signed semantic packets between agents.",
        "supportedInterfaces": [
            {"url": base + A2A_PATH, "protocolBinding": "JSONRPC", "protocolVersion": A2A_VERSION}
        ],
        "version": __version__,
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "extensions": [
                {
                    "uri": EXTENSION_URI,
                    "description": f"Parts of mediaType {MEDIA_TYPE} carry a Koine envelope.",
                    "required": True,
                    "params": {
                        "did": node.did,
                        "koine": base + "/.well-known/koine.json",
                        "emb_ids": [node.config.emb_id],
                        "postage_bits": node.config.min_postage_unknown,
                    },
                }
            ],
        },
        "defaultInputModes": [MEDIA_TYPE, BLOB_MEDIA_TYPE],
        "defaultOutputModes": ["application/json"],
        "skills": [
            {
                "id": "koine-inbox",
                "name": "Koine inbox",
                "description": "Accepts a sealed Koine envelope (or a context blob), verifies "
                "it, routes it to a handler and returns the receipt.",
                "tags": ["koine", "messaging", "scheduling"],
                "inputModes": [MEDIA_TYPE, BLOB_MEDIA_TYPE],
                "outputModes": ["application/json"],
            }
        ],
    }


def error_response(
    rid: Any, code: int, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}


def parse_call(body: Any, version_header: str | None) -> tuple[Any, str, bytes]:
    """Validate a JSON-RPC SendMessage call; return (request id, media type, bytes)."""
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
        raise A2AError(INVALID_REQUEST, "not a JSON-RPC 2.0 request")
    if body["method"] != "SendMessage":
        raise A2AError(METHOD_NOT_FOUND, f"method {body['method']!r} not supported")
    check_version(version_header)
    params = body.get("params")
    if not isinstance(params, dict):
        raise A2AError(INVALID_PARAMS, "params must be a SendMessageRequest object")
    media, data = envelope_from_message(params.get("message"))
    return body.get("id"), media, data


def receipt(rid: Any, res: dict[str, Any], context: str | None = None) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "result": {
            "message": {
                "messageId": str(uuid.uuid4()),
                "contextId": context or res["id"],
                "role": "ROLE_AGENT",
                "parts": [{"data": res, "mediaType": "application/json"}],
            }
        },
    }


def a2a_url(endpoint: str) -> str:
    return endpoint[len(SCHEME) :] if endpoint.startswith(SCHEME) else endpoint


class A2ATransport(Transport):
    """Send a Koine envelope to any A2A v1.0 JSON-RPC agent that accepts it."""

    def __init__(self, timeout: float = 5.0, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(timeout=timeout)

    def send(self, endpoint: str, wire: bytes) -> SendResult:
        return self._call(endpoint, envelope_part(wire))

    def send_blob(self, endpoint: str, wire: bytes) -> SendResult:
        return self._call(endpoint, envelope_part(wire, BLOB_MEDIA_TYPE), timeout=60.0)

    def _call(
        self, endpoint: str, part: dict[str, Any], timeout: float | None = None
    ) -> SendResult:
        call = {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": str(uuid.uuid4()),
                    "role": "ROLE_USER",
                    "parts": [part],
                    "extensions": [EXTENSION_URI],
                },
                "configuration": {"acceptedOutputModes": ["application/json"]},
            },
        }
        headers = {
            "content-type": "application/json",
            "A2A-Version": A2A_VERSION,
            "A2A-Extensions": EXTENSION_URI,
        }
        try:
            r = self._client.post(
                a2a_url(endpoint), json=call, headers=headers,
                timeout=timeout or self._client.timeout,
            )  # fmt: skip
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            return SendResult(False, 0, {"error": type(e).__name__})
        if "error" in body:
            err = body["error"] or {}
            status = (err.get("data") or {}).get("koine_status", 400)
            return SendResult(False, status, {"error": err.get("message"), "code": err.get("code")})
        result = body.get("result") or {}
        if "message" in result:
            for part in result["message"].get("parts", []):
                if isinstance(part.get("data"), dict):
                    return SendResult(True, 202, part["data"])
            return SendResult(True, 202, {})
        if "task" in result:
            task = result["task"]
            return SendResult(True, 202, {"task": task.get("id"), "state": task.get("status")})
        return SendResult(False, r.status_code, {"error": "empty A2A result"})


def discover_did(endpoint: str, timeout: float = 3.0) -> tuple[str | None, str | None]:
    """(did, name) advertised by an A2A agent card's Koine extension."""
    url = a2a_url(endpoint)
    origin = "/".join(url.split("/")[:3])
    card = httpx.get(origin + CARD_PATH, timeout=timeout).json()
    for ext in card.get("capabilities", {}).get("extensions", []):
        if ext.get("uri") == EXTENSION_URI:
            return (ext.get("params") or {}).get("did"), card.get("name")
    return None, card.get("name")


class AutoTransport(Transport):
    """Pick the carrier from the contact endpoint: `a2a+http(s)://…` → A2A, else native HTTP."""

    def __init__(self, timeout: float = 5.0) -> None:
        from .transport.http import HttpTransport

        self.native = HttpTransport(timeout)
        self.a2a = A2ATransport(timeout)

    def _pick(self, endpoint: str) -> Transport:
        return self.a2a if endpoint.startswith(SCHEME) else self.native

    def send(self, endpoint: str, wire: bytes) -> SendResult:
        return self._pick(endpoint).send(endpoint, wire)

    def send_blob(self, endpoint: str, wire: bytes) -> SendResult:
        return self._pick(endpoint).send_blob(endpoint, wire)
