"""Tests for the Claude wrapper (pizzapulse.agent.llm) using a fake SDK client - no API calls."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from pizzapulse.agent.llm import (
    FALLBACK_BETA,
    ClaudeClient,
    LLMError,
    LLMOutputError,
    LLMRefusalError,
    LLMRequest,
    LLMUnavailableError,
)
from pizzapulse.agent.schemas import SQL_SCHEMA
from pizzapulse.config import LLMSettings

SETTINGS = LLMSettings(
    model="claude-sonnet-5-5",
    timeout_s=30,
    max_retries=2,
    refusal_fallbacks=True,
    explain_row_limit=50,
)
REQUEST = LLMRequest(
    step="generate_sql",
    instructions="INSTRUCTIONS",
    user="QUESTION",
    schema=SQL_SCHEMA,
    static_context="SCHEMA",
    effort="medium",
    max_tokens=16000,
)


def _response(
    payload: Any = None,
    *,
    stop: str = "end_turn",
    text: str | None = None,
    iterations: list[Any] | None = None,
    category: str | None = None,
) -> Any:
    body = text if text is not None else json.dumps(payload or {"sql": "SELECT 1"})
    return SimpleNamespace(
        stop_reason=stop,
        stop_details=SimpleNamespace(category=category) if stop == "refusal" else None,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=body),
        ],
        usage=SimpleNamespace(
            input_tokens=1200,
            output_tokens=80,
            cache_read_input_tokens=1000,
            cache_creation_input_tokens=0,
            iterations=iterations,
        ),
        model="claude-sonnet-5-5",
        _request_id="req_123",
    )


class FakeSDK:
    """Stands in for anthropic.Anthropic: records calls, returns or raises a scripted value."""

    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.messages = SimpleNamespace(create=lambda **kw: self._create("messages", kw))
        self.beta = SimpleNamespace(
            messages=SimpleNamespace(create=lambda **kw: self._create("beta", kw))
        )

    def _create(self, endpoint: str, kwargs: dict[str, Any]) -> Any:
        self.calls.append((endpoint, kwargs))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _status_error(cls: type, status: int) -> Exception:
    response = httpx2.Response(status, request=httpx2.Request("POST", "https://api.example"))
    return cls("boom", response=response, body=None)


def test_request_layout_for_caching_and_structured_output() -> None:
    params = ClaudeClient(SETTINGS, client=FakeSDK(None)).build_params(REQUEST)
    assert params["model"] == "claude-sonnet-5-5" and params["max_tokens"] == 16000
    # stable parts first, each ending in a cache breakpoint
    assert [b["text"] for b in params["system"]] == ["SCHEMA", "INSTRUCTIONS"]
    assert all(b["cache_control"] == {"type": "ephemeral"} for b in params["system"])
    # the volatile question is only in the user message
    assert params["messages"] == [{"role": "user", "content": "QUESTION"}]
    assert params["output_config"] == {
        "effort": "medium",
        "format": {"type": "json_schema", "schema": SQL_SCHEMA},
    }
    assert "thinking" not in params and "temperature" not in params
    assert params["betas"] == [FALLBACK_BETA] and params["fallbacks"] == "default"


def test_without_fallbacks_uses_the_plain_endpoint() -> None:
    sdk = FakeSDK(_response())
    settings = LLMSettings("claude-sonnet-5-5", 30, 2, False, 50)
    ClaudeClient(settings, client=sdk).complete(REQUEST)
    endpoint, kwargs = sdk.calls[0]
    assert endpoint == "messages" and "betas" not in kwargs and "fallbacks" not in kwargs


def test_explain_style_request_has_one_system_block() -> None:
    req = LLMRequest(step="explain", instructions="EXPLAIN", user="u", schema={})
    params = ClaudeClient(SETTINGS, client=FakeSDK(None)).build_params(req)
    assert [b["text"] for b in params["system"]] == ["EXPLAIN"]


def test_successful_call_parses_json_and_usage() -> None:
    sdk = FakeSDK(_response({"sql": "SELECT 1", "assumptions": [], "cannot_answer": ""}))
    out = ClaudeClient(SETTINGS, client=sdk).complete(REQUEST)
    assert out.data == {"sql": "SELECT 1", "assumptions": [], "cannot_answer": ""}
    assert (out.usage.step, out.usage.input_tokens, out.usage.output_tokens) == (
        "generate_sql",
        1200,
        80,
    )
    assert out.usage.cache_read_tokens == 1000 and not out.usage.fallback_used
    assert sdk.calls[0][0] == "beta"


def test_fallback_usage_is_reported() -> None:
    sdk = FakeSDK(_response(iterations=[SimpleNamespace(type="fallback_message")]))
    assert ClaudeClient(SETTINGS, client=sdk).complete(REQUEST).usage.fallback_used


def test_refusal_is_raised_with_category() -> None:
    sdk = FakeSDK(_response(stop="refusal", text="", category="cyber"))
    with pytest.raises(LLMRefusalError) as info:
        ClaudeClient(SETTINGS, client=sdk).complete(REQUEST)
    assert info.value.category == "cyber"


@pytest.mark.parametrize(
    ("outcome", "match"),
    [
        (_response(stop="max_tokens"), "cut off"),
        (_response(text="not json"), "not valid JSON"),
        (_response(text="[1, 2]"), "JSON object"),
    ],
)
def test_unusable_output(outcome: Any, match: str) -> None:
    with pytest.raises(LLMOutputError, match=match):
        ClaudeClient(SETTINGS, client=FakeSDK(outcome)).complete(REQUEST)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_status_error(anthropic.RateLimitError, 429), LLMUnavailableError),
        (_status_error(anthropic.InternalServerError, 500), LLMUnavailableError),
        (_status_error(anthropic.APIStatusError, 529), LLMUnavailableError),
        (
            anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.example")),
            LLMUnavailableError,
        ),
        (_status_error(anthropic.BadRequestError, 400), LLMError),
        (_status_error(anthropic.AuthenticationError, 401), LLMError),
    ],
)
def test_api_errors_are_mapped(error: Exception, expected: type) -> None:
    with pytest.raises(expected) as info:
        ClaudeClient(SETTINGS, client=FakeSDK(error)).complete(REQUEST)
    if expected is LLMError:
        assert not isinstance(info.value, LLMUnavailableError)


# ------------------------------------------------------------------ per-step model routing
ROUTED = LLMSettings(
    model="claude-sonnet-5-5",
    timeout_s=30,
    max_retries=2,
    refusal_fallbacks=True,
    explain_row_limit=50,
    fast_model="claude-haiku-5-5",
)


@pytest.mark.parametrize(
    ("step", "model"),
    [
        ("understand", "claude-haiku-5-5"),
        ("explain", "claude-haiku-5-5"),
        ("generate_sql", "claude-sonnet-5-5"),
        ("repair_sql", "claude-sonnet-5-5"),
    ],
)
def test_light_steps_use_the_fast_model(step: str, model: str) -> None:
    req = LLMRequest(step=step, instructions="I", user="u", schema={})
    assert ClaudeClient(ROUTED, client=FakeSDK(None)).build_params(req)["model"] == model


def test_without_fast_model_every_step_uses_the_main_model() -> None:
    req = LLMRequest(step="understand", instructions="I", user="u", schema={})
    assert ClaudeClient(SETTINGS, client=FakeSDK(None)).build_params(req)["model"] == (
        "claude-sonnet-5-5"
    )


def test_haiku_steps_skip_server_side_fallbacks() -> None:
    """Claude Haiku 5.5 has no server-side refusal fallback, so it gets the plain endpoint."""
    sdk = FakeSDK(_response())
    req = LLMRequest(step="explain", instructions="I", user="u", schema={})
    ClaudeClient(ROUTED, client=sdk).complete(req)
    endpoint, kwargs = sdk.calls[0]
    assert endpoint == "messages" and "betas" not in kwargs and "fallbacks" not in kwargs
    assert kwargs["model"] == "claude-haiku-5-5"


def test_sql_steps_keep_fallbacks_when_routed() -> None:
    sdk = FakeSDK(_response())
    ClaudeClient(ROUTED, client=sdk).complete(REQUEST)
    endpoint, kwargs = sdk.calls[0]
    assert endpoint == "beta" and kwargs["fallbacks"] == "default"
