"""OllamaProvider: compile/render with a local model (no API key, no data leaves the box).

Env: OLLAMA_HOST (default http://127.0.0.1:11434), KOINE_LLM_MODEL (default llama3.1:8b).
Uses Ollama's structured outputs (`format` = JSON schema) for compile.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from .base import LLMError, LLMProvider, LLMRequest

DEFAULT_MODEL = "llama3.1:8b"


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(
        self,
        model: str | None = None,
        host: str | None = None,
        client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.model = model or os.environ.get("KOINE_LLM_MODEL") or DEFAULT_MODEL
        self.host = (host or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
        self._client = client or httpx.Client(timeout=timeout)

    def request_body(self, req: LLMRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.prompt},
            ],
            "stream": False,
            "options": {"temperature": 0},
        }
        if req.json_schema is not None:
            body["format"] = req.json_schema
        return body

    def complete(self, req: LLMRequest) -> str:
        try:
            r = self._client.post(f"{self.host}/api/chat", json=self.request_body(req))
            r.raise_for_status()
            text = r.json()["message"]["content"]
        except (httpx.HTTPError, KeyError, ValueError) as e:
            raise LLMError(f"ollama: {type(e).__name__}: {e}") from e
        if not isinstance(text, str) or not text.strip():
            raise LLMError("ollama: empty response")
        return text
