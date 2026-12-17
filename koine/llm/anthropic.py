"""AnthropicProvider: compile/render through the Claude Messages API.

Env: ANTHROPIC_API_KEY (or an `ant auth login` profile), KOINE_LLM_MODEL
(default claude-opus-5-5), KOINE_LLM_EFFORT (default: medium for compile, low for
render), KOINE_LLM_FALLBACKS=0 to turn off server-side refusal fallbacks.
"""

from __future__ import annotations

import os
from typing import Any

from .base import LLMError, LLMProvider, LLMRequest

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept server-side `fallbacks: "default"`.
FALLBACK_MODELS = {
    "claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1",
    "claude-sonnet-5-5",
}  # fmt: skip
DEFAULT_EFFORT = {"compile": "medium", "render": "low"}
MAX_TOKENS = 16000


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(
        self,
        model: str | None = None,
        effort: str | None = None,
        fallbacks: bool | None = None,
        client: Any = None,
    ) -> None:
        self.model = model or os.environ.get("KOINE_LLM_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.environ.get("KOINE_LLM_EFFORT")
        if fallbacks is None:
            fallbacks = os.environ.get("KOINE_LLM_FALLBACKS", "1") != "0"
        self.fallbacks = fallbacks and self.model in FALLBACK_MODELS
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:
                raise LLMError("install the anthropic extra: uv sync --extra anthropic") from e
            self._client = anthropic.Anthropic()
        return self._client

    def request_kwargs(self, req: LLMRequest) -> dict[str, Any]:
        output_config: dict[str, Any] = {"effort": self.effort or DEFAULT_EFFORT[req.task]}
        if req.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        kw: dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": req.system,
            "messages": [{"role": "user", "content": req.prompt}],
            "output_config": output_config,
        }
        if self.fallbacks:
            kw["betas"] = [FALLBACK_BETA]
            kw["fallbacks"] = "default"
        return kw

    def complete(self, req: LLMRequest) -> str:
        kw = self.request_kwargs(req)
        try:
            api = self.client.beta.messages if self.fallbacks else self.client.messages
            resp = api.create(**kw)
        except LLMError:
            raise
        except Exception as e:  # SDK errors carry no secrets; keep the type for the log
            raise LLMError(f"anthropic: {type(e).__name__}: {e}") from e
        if resp.stop_reason == "refusal":
            raise LLMError("anthropic: model declined the request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("anthropic: output hit max_tokens")
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        if not text.strip():
            raise LLMError("anthropic: empty response")
        return text
