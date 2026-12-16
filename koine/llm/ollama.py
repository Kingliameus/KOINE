"""OllamaProvider — M3. Interface stub only in this build."""

from __future__ import annotations

import os

from .base import LLMProvider, LLMRequest


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self, model: str | None = None, host: str | None = None) -> None:
        self.model = model or os.environ.get("KOINE_LLM_MODEL")
        self.host = host or os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")

    def complete(self, req: LLMRequest) -> str:
        raise NotImplementedError("OllamaProvider lands in M3 (set KOINE_LLM=mock)")
