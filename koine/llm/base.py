"""LLM boundary (spec §7). Providers turn a request into text (JSON when a schema is given)."""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class LLMRequest:
    task: Literal["compile", "render"]
    system: str
    prompt: str
    json_schema: dict[str, Any] | None = None
    # Structured inputs. Real providers only read `system`/`prompt`; MockProvider
    # reads these so it can be deterministic without parsing its own prompt.
    context: dict[str, Any] = field(default_factory=dict)


class LLMError(Exception):
    """Provider failed (network, refusal, truncation). Message carries no prompt text."""


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    def complete(self, req: LLMRequest) -> str: ...


def get_provider(name: str | None = None) -> LLMProvider:
    """`KOINE_LLM` = mock (default) | anthropic | ollama."""
    name = (name or os.environ.get("KOINE_LLM") or "mock").lower()
    if name == "mock":
        from .mock import MockProvider

        return MockProvider()
    if name == "anthropic":
        from .anthropic import AnthropicProvider

        return AnthropicProvider()
    if name == "ollama":
        from .ollama import OllamaProvider

        return OllamaProvider()
    raise ValueError(f"unknown LLM provider {name!r}")
