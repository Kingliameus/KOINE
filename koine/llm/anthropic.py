"""AnthropicProvider — M3. Interface stub only in this build."""

from __future__ import annotations

import os

from .base import LLMProvider, LLMRequest


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or os.environ.get("KOINE_LLM_MODEL")

    def complete(self, req: LLMRequest) -> str:
        raise NotImplementedError("AnthropicProvider lands in M3 (set KOINE_LLM=mock)")
