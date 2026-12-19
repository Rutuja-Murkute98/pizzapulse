import json
import socket
import ssl
from unittest.mock import Mock

import pytest

from pizzapulse.config import load_free_llm_settings
from scripts import check_llm_keys as cli


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    for name in (
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODELS",
        "LLM_PROVIDER_ORDER",
        "LLM_REQUEST_TIMEOUT_SECONDS",
        "LLM_DAILY_REQUEST_CAP",
        "LLM_MAX_RETRIES",
        "LLM_COOLDOWN_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    connection = Mock()
    monkeypatch.setattr(cli, "HTTPSConnection", connection)

    def invoke(env, *responses, verbose=True):
        (tmp_path / ".env").write_text(env, encoding="utf-8")
        conn = connection.return_value
        conn.getresponse.side_effect = [
            Mock(
                status=code,
                read=Mock(
                    return_value=(
                        payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                    )
                ),
            )
            for code, payload in responses
        ]
        code = cli.main(["--verbose"] if verbose else [])
        out, err = capsys.readouterr()
        assert "test-secret" not in out + err and "authorization" not in (out + err).lower()
        return code, out, conn.request.call_args_list

    return invoke


def test_empty_keys_skip_without_connections(run):
    code, out, requests = run("GEMINI_API_KEY=\nGROQ_API_KEY=  \n")
    assert code == 1 and not requests
    assert out.count("SKIPPED (key not set)") == 3


def test_one_request_per_provider_and_free_discovery(run):
    chat = {"choices": [{"message": {"content": "OK"}}]}
    code, out, requests = run(
        "LLM_PROVIDER_ORDER=gemini,groq,openrouter\nGEMINI_API_KEY=test-secret\n"
        "GROQ_API_KEY=test-secret\nOPENROUTER_API_KEY=test-secret",
        (
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-flash-lite-latest",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]},
                ]
            },
        ),
        (200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}),
        (200, {"data": [{"id": "openai/gpt-oss-20b"}]}),
        (200, chat),
        (
            200,
            {
                "data": [
                    {"id": "paid"},
                    {"id": "image:free", "architecture": {"output_modalities": ["image"]}},
                    {"id": "liquid/lfm-3-1.7b:free"},
                    {"id": "usable:free"},
                ]
            },
        ),
        (200, chat),
    )
    assert code == 0 and out.count("PASS") == 3
    assert [call.args[0] for call in requests] == ["GET", "POST", "GET", "POST", "GET", "POST"]
    assert not any("test-secret" in call.args[1] for call in requests)
    assert "Authorization" not in requests[4].kwargs["headers"]
    assert json.loads(requests[-1].kwargs["body"])["model"] == "usable:free"
    assert all(
        "Reply with OK" in call.kwargs["body"] for call in requests if call.args[0] == "POST"
    )


@pytest.mark.parametrize(
    ("status", "reason"),
    [(400, "invalid key"), (401, "invalid key"), (429, "quota"), (503, "HTTP 503")],
)
def test_failures_are_safe_and_continue(run, status, reason):
    code, out, requests = run(
        "GROQ_API_KEY=test-secret\nOPENROUTER_API_KEY=test-secret\nOPENROUTER_MODELS=first:free,second:free",
        (status, {"error": "test-secret" + (" API_KEY_INVALID" if status == 400 else "")}),
        (200, {"data": [{"id": "first:free"}, {"id": "second:free"}]}),
        (200, {"choices": [{"message": {"content": "OK"}}]}),
    )
    assert code == 0 and "Groq: FAIL" in out and reason in out and "OpenRouter: PASS" in out
    assert len(requests) == 3 and json.loads(requests[-1].kwargs["body"])["model"] == "first:free"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (socket.gaierror, "DNS"),
        (ConnectionRefusedError, "connection error"),
        (TimeoutError, "network timeout"),
        (ssl.SSLCertVerificationError, "certificate"),
        (ssl.SSLError, "TLS handshake"),
    ],
)
def test_network_error_never_prints_exception(run, monkeypatch, error, expected):
    monkeypatch.setattr(cli, "HTTPSConnection", Mock(side_effect=error("test-secret")))
    code, out, _ = run("GROQ_API_KEY=test-secret")
    assert code == 1 and expected in out and "HTTP none" in out


def test_refuse_paid_models(run):
    code, out, requests = run(
        "OPENROUTER_API_KEY=test-secret\nOPENROUTER_MODELS=paid", (200, {"data": [{"id": "paid"}]})
    )
    assert code == 1 and "no :free model" in out and len(requests) == 1


def test_fallback_order_and_secrets():
    assert not load_free_llm_settings({}).fallback_chain
    config = load_free_llm_settings(
        {
            "LLM_PROVIDER_ORDER": "groq,openrouter,gemini",
            "GROQ_API_KEY": "test-secret",
            "OPENROUTER_API_KEY": "  ",
            "GEMINI_API_KEY": "test-secret",
            "LLM_REQUEST_TIMEOUT_SECONDS": "15",
            "LLM_MAX_RETRIES": "1",
            "LLM_COOLDOWN_SECONDS": "5",
            "LLM_DAILY_REQUEST_CAP": "12",
        }
    )
    assert [p.name for p in config.fallback_chain] == ["groq", "gemini"]
    assert "test-secret" not in repr(config)
    assert (config.timeout_s, config.max_retries, config.cooldown_s, config.daily_request_cap) == (
        15,
        1,
        5,
        12,
    )


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "invalid key"),
        (403, "access denied"),
        (404, "wrong model"),
        (429, "quota"),
        (502, "server error"),
    ],
)
def test_detailed_http_errors(run, status, reason):
    code, out, _ = run(
        "GROQ_API_KEY=test-secret",
        (200, {"data": [{"id": "openai/gpt-oss-20b"}]}),
        (
            status,
            {
                "error": {
                    "type": "probe_error",
                    "message": "check test-secret Authorization: Bearer xyz-private",
                }
            },
        ),
    )
    assert code == 1 and reason in out and "probe_error" in out and "xyz-private" not in out
    assert f"HTTP {status}" in out and "model=openai/gpt-oss-20b" in out
    assert "https://api.groq.com/openai/v1/chat/completions" in out


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        {},
        {"choices": []},
        {"choices": [{"message": {"content": None, "reasoning": "OK"}, "finish_reason": "length"}]},
    ],
)
def test_malformed(run, body):
    code, out, _ = run(
        "OPENROUTER_API_KEY=test-secret", (200, {"data": [{"id": "test:free"}]}), (200, body)
    )
    assert code == 1 and "response shape" in out and "malformed reply" in out


@pytest.mark.parametrize(
    "choice",
    [
        {"text": "OK"},
        {"delta": {"content": "OK"}},
        {"message": {"content": [{"type": "text", "text": "OK."}]}},
    ],
)
def test_alternative_shapes(run, choice):
    code, out, _ = run(
        "OPENROUTER_API_KEY=test-secret",
        (200, {"data": [{"id": "test:free"}]}),
        (200, {"choices": [choice]}),
        verbose=False,
    )
    assert code == 0 and "body=" not in out


def test_privacy_error_and_truncation(run):
    code, out, _ = run(
        "OPENROUTER_API_KEY=test-secret",
        (200, {"data": [{"id": "test:free"}]}),
        (
            404,
            {
                "error": {
                    "message": "No endpoints matching your data policy " + "x" * 700 + "test-secret"
                }
            },
        ),
    )
    assert code == 1 and "settings/privacy" in out
    assert max(map(len, out.splitlines())) <= 506


def test_bad_key_echo_in_plain_text(run):
    code, out, _ = run(
        "GROQ_API_KEY=test-secret",
        (403, b"Forbidden: test-secret Authorization: Bearer xyz-private"),
    )
    assert code == 1 and "xyz-private" not in out


def test_upstream_limit_details_without_verbose(run):
    code, out, _ = run(
        "OPENROUTER_API_KEY=test-secret",
        (200, {"data": [{"id": "other:free"}, {"id": "nvidia/nemotron-3-ultra-550b-a55b:free"}]}),
        (
            429,
            {
                "error": {
                    "message": "Provider returned error",
                    "metadata": {
                        "limit_source": "upstream_provider_shared_pool",
                        "raw": "temporarily limited test-secret",
                    },
                }
            },
        ),
        verbose=False,
    )
    assert code == 1 and "upstream_provider_shared_pool" in out and "temporarily limited" in out
    assert "model=nvidia/nemotron-3-ultra-550b-a55b:free" in out and "privacy" not in out


def test_gemini_pagination_filters_methods(run):
    code, out, requests = run(
        "GEMINI_API_KEY=test-secret",
        (
            200,
            {
                "models": [
                    {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]}
                ],
                "nextPageToken": "page2",
            },
        ),
        (
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-flash-latest",
                        "supportedGenerationMethods": ["generateContent"],
                    }
                ]
            },
        ),
        (200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}),
        verbose=False,
    )
    assert code == 0 and "embed" not in out
    assert "pageToken=page2" in requests[1].args[1]
    assert requests[-1].args[1] == "/v1beta/models/gemini-flash-latest:generateContent"
