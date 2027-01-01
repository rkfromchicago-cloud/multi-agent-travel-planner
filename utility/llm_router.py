"""LLM router: choose OpenAI or Claude with a feature flag.

Flag (env var, read on every get_llm() call):
    LLM_PROVIDER=openai      # default, keeps today's behaviour
    LLM_PROVIDER=anthropic   # route to Claude ("claude" works too)

Optional per-provider settings:
    OPENAI_CHAT_MODEL=gpt-4o-mini
    ANTHROPIC_CHAT_MODEL=claude-opus-5-5
    ANTHROPIC_EFFORT=medium          # low | medium | high | xhigh | max
    ANTHROPIC_MAX_TOKENS=16000
    ANTHROPIC_API_KEY=...

Usage:
    from utility.llm_router import get_llm
    llm = get_llm()                      # follows LLM_PROVIDER
    llm = get_llm(provider="anthropic")  # force Claude for one agent
    llm = get_llm(provider="openai", temperature=0)

Both providers return a LangChain BaseChatModel, so .invoke(), .bind_tools(),
.with_structured_output() and create_agent/create_deep_agent keep working.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel

logger = logging.getLogger(__name__)

Provider = Literal["openai", "anthropic"]

_ALIASES = {
    "openai": "openai",
    "gpt": "openai",
    "anthropic": "anthropic",
    "claude": "anthropic",
}

DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"


def current_provider(provider: str | None = None) -> Provider:
    """Resolve the provider from an explicit argument or the LLM_PROVIDER flag."""
    raw = (provider or os.getenv("LLM_PROVIDER", "openai")).strip().lower()
    try:
        return _ALIASES[raw]  # type: ignore[return-value]
    except KeyError:
        raise ValueError(
            f"Unknown LLM provider {raw!r}. Use one of: {sorted(set(_ALIASES))}"
        ) from None


def _build_openai(model: str | None, **overrides: Any) -> BaseChatModel:
    from langchain_openai import ChatOpenAI

    params: dict[str, Any] = {
        "model": model or os.getenv("OPENAI_CHAT_MODEL", DEFAULT_OPENAI_MODEL),
        "temperature": 0.2,
    }
    params.update(overrides)
    return ChatOpenAI(**params)


def _build_claude(model: str | None, **overrides: Any) -> BaseChatModel:
    from langchain_anthropic import ChatAnthropic

    class RoutedChatAnthropic(ChatAnthropic):
        """ChatAnthropic that uses native structured outputs by default.

        Current Claude models reject forced tool_choice, which LangChain's
        default `function_calling` structured-output method relies on, so
        `json_schema` (the API's output_config.format) is used instead.
        """

        def with_structured_output(self, schema, *, method="json_schema", **kwargs):
            return super().with_structured_output(schema, method=method, **kwargs)

    # Claude Opus 5.5 always thinks and rejects temperature/top_p/top_k;
    # drop any sampling overrides carried over from OpenAI-style callers.
    for key in ("temperature", "top_p", "top_k"):
        if overrides.pop(key, None) is not None:
            logger.debug("Ignoring %s for Claude: not supported on this model", key)

    params: dict[str, Any] = {
        "model": model or os.getenv("ANTHROPIC_CHAT_MODEL", DEFAULT_CLAUDE_MODEL),
        "max_tokens": int(os.getenv("ANTHROPIC_MAX_TOKENS", "16000")),
        # Effort is the reasoning-depth dial (Opus 5.5 defaults to medium).
        "reasoning_effort": os.getenv("ANTHROPIC_EFFORT", "medium"),
    }
    params.update(overrides)
    return RoutedChatAnthropic(**params)


_BUILDERS = {"openai": _build_openai, "anthropic": _build_claude}


def get_llm(
    provider: str | None = None,
    model: str | None = None,
    **overrides: Any,
) -> BaseChatModel:
    """Return a chat model for the chosen provider.

    provider:  "openai" | "anthropic"/"claude"; None means use LLM_PROVIDER.
    model:     model name override; None means use the provider's env default.
    overrides: extra constructor kwargs (e.g. temperature=0 for OpenAI,
               reasoning_effort="high" or max_tokens=32000 for Claude).
    """
    resolved = current_provider(provider)
    llm = _BUILDERS[resolved](model, **overrides)
    logger.info("LLM router -> %s (%s)", resolved, getattr(llm, "model_name", None) or getattr(llm, "model", None))
    return llm
