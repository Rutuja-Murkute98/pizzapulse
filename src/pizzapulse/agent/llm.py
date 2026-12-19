"""The one place that talks to the Claude API (ADR-0003).

The free adapters in free.py share the same request and usage types.
Agent nodes build an ``LLMRequest`` and call ``LLMClient.complete``. ``ClaudeClient`` handles
Claude requests. Tests use a fake with the same interface.

Each request is laid out for prompt caching: the large, stable semantic context and the step's
instructions go in the system prompt with cache breakpoints; everything that changes per
question goes in the user message. Responses use structured outputs (a JSON schema), and every
``stop_reason`` is checked before the content is read.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

import anthropic

from pizzapulse.config import LLMSettings

logger = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept server-side refusal fallbacks (`fallbacks: "default"`). Claude Haiku 5.5 has
# none, so requests to it go to the plain endpoint; a refusal there becomes LLMRefusalError.
SERVER_FALLBACK_MODELS = frozenset(
    {
        "claude-fable-5-2",
        "claude-fable-5-1",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5-5",
    }
)


class LLMError(Exception):
    """The LLM step failed (misconfiguration, bad output, ...)."""


class LLMUnavailableError(LLMError):
    """The API could not be reached or was overloaded, after the SDK's own retries."""


class LLMRefusalError(LLMError):
    """Claude declined the request (stop_reason "refusal")."""

    def __init__(self, category: str | None) -> None:
        super().__init__(f"model declined the request (category={category})")
        self.category = category


class LLMOutputError(LLMError):
    """The response could not be used (truncated or not the expected JSON)."""


@dataclass(frozen=True)
class LLMRequest:
    """One structured-output call."""

    step: str
    instructions: str  # the step's prompt file (stable)
    user: str  # everything that varies per question
    schema: dict[str, Any]
    static_context: str = ""  # semantic layer text (stable, shared by steps)
    effort: str = "medium"
    max_tokens: int = 8000
    request_id: str = ""
    previous_sql: tuple[str, ...] = ()


@dataclass(frozen=True)
class LLMUsage:
    """Token and latency accounting for one call (logged and returned to the caller)."""

    step: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    latency_ms: float
    fallback_used: bool = False
    provider: str = ""
    fallbacks: int = 0
    attempts: int = 1


@dataclass(frozen=True)
class LLMResponse:
    """Parsed JSON object plus usage."""

    data: dict[str, Any]
    usage: LLMUsage


class LLMClient(Protocol):
    """What the agent needs from an LLM."""

    def complete(self, request: LLMRequest) -> LLMResponse:
        """Run one structured-output call."""
        ...


class ClaudeClient:
    """``LLMClient`` backed by the Anthropic SDK. The API key comes from the environment."""

    def __init__(self, settings: LLMSettings, client: Any | None = None) -> None:
        self._settings = settings
        self._client = client or anthropic.Anthropic(
            timeout=settings.timeout_s, max_retries=settings.max_retries
        )

    def build_params(self, request: LLMRequest) -> dict[str, Any]:
        """Request parameters for the Messages API (separate so tests can inspect it)."""
        system: list[dict[str, Any]] = []
        if request.static_context:
            system.append(
                {
                    "type": "text",
                    "text": request.static_context,
                    "cache_control": {"type": "ephemeral"},
                }
            )
        system.append(
            {"type": "text", "text": request.instructions, "cache_control": {"type": "ephemeral"}}
        )
        model = self._settings.model_for(request.step)
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": request.user}],
            "output_config": {
                "effort": request.effort,
                "format": {"type": "json_schema", "schema": request.schema},
            },
        }
        if self._settings.refusal_fallbacks and model in SERVER_FALLBACK_MODELS:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        return params

    def _send(self, params: dict[str, Any]) -> Any:
        create = (
            self._client.beta.messages.create if "betas" in params else self._client.messages.create
        )
        try:
            return create(**params)
        except anthropic.RateLimitError as exc:
            raise LLMUnavailableError("the Claude API is rate-limiting requests") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500:
                raise LLMUnavailableError(f"the Claude API returned {exc.status_code}") from exc
            logger.error("Claude API rejected the request: %s %s", exc.status_code, exc.message)
            raise LLMError(f"the Claude API rejected the request ({exc.status_code})") from exc
        except anthropic.APIConnectionError as exc:  # includes timeouts
            raise LLMUnavailableError("could not reach the Claude API") from exc

    def complete(self, request: LLMRequest) -> LLMResponse:
        """Send the request, check the stop reason and parse the JSON answer."""
        started = time.perf_counter()
        response = self._send(self.build_params(request))
        latency_ms = round((time.perf_counter() - started) * 1000, 1)

        if response.stop_reason == "refusal":
            category = getattr(getattr(response, "stop_details", None), "category", None)
            raise LLMRefusalError(category)
        if response.stop_reason == "max_tokens":
            raise LLMOutputError(f"{request.step}: response was cut off at max_tokens")
        text = next((b.text for b in response.content if getattr(b, "type", "") == "text"), None)
        if text is None:
            raise LLMOutputError(f"{request.step}: response had no text block")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"{request.step}: response was not valid JSON") from exc
        if not isinstance(data, dict):
            raise LLMOutputError(f"{request.step}: expected a JSON object")

        u = response.usage
        iterations = getattr(u, "iterations", None) or []
        usage = LLMUsage(
            step=request.step,
            model=str(getattr(response, "model", self._settings.model_for(request.step))),
            input_tokens=int(u.input_tokens or 0),
            output_tokens=int(u.output_tokens or 0),
            cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
            cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
            latency_ms=latency_ms,
            fallback_used=any(getattr(i, "type", "") == "fallback_message" for i in iterations),
        )
        logger.info(
            "llm step=%s model=%s in=%d out=%d cache_read=%d cache_write=%d ms=%.0f request_id=%s",
            usage.step,
            usage.model,
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
            latency_ms,
            getattr(response, "_request_id", None),
        )
        return LLMResponse(data=data, usage=usage)
