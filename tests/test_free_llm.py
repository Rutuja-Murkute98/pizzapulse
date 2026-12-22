"""Free-provider contract, quotas, repair affinity and resumable evaluations."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock

import pytest
from test_config import BASE

from evals.free import Checkpoint
from pizzapulse.agent import LLMRequest, build_agent_deps, free
from pizzapulse.agent.llm import LLMOutputError, LLMRefusalError, LLMUnavailableError
from pizzapulse.agent.quota import Budget
from pizzapulse.agent.schemas import SQL_SCHEMA
from pizzapulse.config import ConfigError, load_free_llm_settings, load_settings
from pizzapulse.semantic import load_catalog

KEYS = {key + "_API_KEY": "secret-value" for key in ("GEMINI", "GROQ", "OPENROUTER")}
SETTINGS = load_free_llm_settings(KEYS)
REQ = LLMRequest("generate_sql", "write SQL", "sales", SQL_SCHEMA, request_id="request")
VALID = json.dumps({"sql": "SELECT 1", "cannot_answer": "", "assumptions": []})
OK = free.Reply(200, VALID, 30, 5)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(free.time, "sleep", Mock())
    return free.FreeClient(SETTINGS, load_catalog(), budget=Budget(8, tmp_path / "limits.db"))


def test_mode_and_safe_order(tmp_path, monkeypatch):
    with pytest.raises(ConfigError, match="provider key"):
        load_settings({**BASE, "LLM_MODE": "free"})
    config = load_settings(
        {
            **BASE,
            **KEYS,
            "LLM_MODE": "free",
            "LLM_PROVIDER_ORDER": "openrouter,groq,gemini",
            "GROQ_MODEL": "openai/gpt-oss-120b",
            "OPENROUTER_MODELS": "paid,liquid/lfm-3-1.7b:free,prime-intellect/intellect-4:free",
        }
    )
    monkeypatch.setattr(free, "Budget", lambda _: Budget(5, tmp_path / "quota"))
    llm = build_agent_deps(config, Mock()).llm
    assert isinstance(llm, free.FreeClient)
    assert [m for _, m in llm.chain][:2] == [
        "prime-intellect/intellect-4:free",
        "openai/gpt-oss-120b",
    ]
    assert "secret-value" not in repr(config)


@pytest.mark.parametrize(
    "failure",
    [
        free.Reply(429),
        free.Reply(402),
        free.Reply(400, degraded=True),
        free.Reply(403),
        free.Reply(500),
        free.Reply(503),
        TimeoutError(),
        ConnectionError(),
    ],
)
def test_failure_moves_to_next_model_and_cools_down(client, monkeypatch, failure):
    events = []
    client.observe = events.append
    sender = Mock(side_effect=[failure, OK, OK])
    monkeypatch.setattr(free, "send", sender)
    result = client.complete(REQ)
    assert result.usage.attempts == 2
    assert result.usage.fallback_used and result.usage.fallbacks == 1
    assert (
        result.usage.provider == client.chain[1][0].name
        and result.usage.model == client.chain[1][1]
    )
    assert events[0].request_id == "request" and events[1].input_tokens == 30
    assert events[1].output_tokens == 5 and events[1].latency_ms >= 0
    free.time.sleep.assert_called_with(0.5)
    client.complete(REQ)
    assert events[2].status == "cooldown"
    assert sender.call_count == 3


def test_invalid_output_and_bounded_retries(client, monkeypatch):
    sender = Mock(return_value=free.Reply(200, "{}", 4, 2))
    monkeypatch.setattr(free, "send", sender)
    with pytest.raises(LLMOutputError):
        client.complete(REQ)
    assert sender.call_count == 3


def test_no_fallback_on_refusal(client, monkeypatch):
    sender = Mock(return_value=free.Reply(200, refused=True))
    monkeypatch.setattr(free, "send", sender)
    with pytest.raises(LLMRefusalError):
        client.complete(REQ)
    assert sender.call_count == 1


def test_repair_once_on_origin_then_rotate(client, monkeypatch):
    sender = Mock(return_value=OK)
    monkeypatch.setattr(free, "send", sender)
    author = client.chain[1][1]
    req = replace(REQ, step="repair_sql", previous_sql=(author,))
    assert client.complete(req).usage.model == author
    assert client.complete(replace(req, previous_sql=(author, author))).usage.model != author


def test_shared_rolling_cap_and_reset(tmp_path, monkeypatch):
    clock = [100000.0]
    monkeypatch.setattr(free.time, "time", lambda: clock[0])
    path = tmp_path / "quota"
    budgets = [Budget(3, path) for _ in range(8)]
    with ThreadPoolExecutor(4) as pool:
        tickets = list(pool.map(lambda b: b.reserve("groq", "m")[0], budgets))
    assert sum(bool(t) for t in tickets) == 3
    clock[0] += 86401
    assert budgets[0].reserve("groq", "m")[0]


def test_retry_after_and_exhaustion(client, monkeypatch):
    clock = [1.0]
    monkeypatch.setattr(free.time, "time", lambda: clock[0])
    client.chain = client.chain[:1]
    sender = Mock(side_effect=[free.Reply(429, retry_after=95), OK])
    monkeypatch.setattr(free, "send", sender)
    for moment in (1, 75):
        clock[0] = moment
        with pytest.raises(LLMUnavailableError):
            client.complete(REQ)
    clock[0] = 97
    assert client.complete(REQ).data["sql"] == "SELECT 1"


@pytest.mark.parametrize("provider", ["gemini", "openrouter", "groq"])
def test_wire_response_and_safe_urls(provider, monkeypatch):
    p = next(p for p in SETTINGS.providers if p.name == provider)
    model = free.SQL_MODELS[p.name][0]
    body = (
        {
            "candidates": [
                {"content": {"parts": [{"thought": True, "text": "ignore"}, {"text": VALID}]}}
            ],
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2},
        }
        if provider == "gemini"
        else {
            "choices": [{"message": {"content": [{"text": VALID}]}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }
    )
    conn = Mock()
    conn.getresponse.return_value = Mock(
        status=200,
        read=Mock(return_value=json.dumps(body).encode()),
        getheader=Mock(return_value=""),
    )
    monkeypatch.setattr(free, "HTTPSConnection", Mock(return_value=conn))
    reply = free.send(p, model, "rules", "sales", 15)
    assert reply == free.Reply(200, VALID, 3, 2)
    assert p.api_key not in repr(conn.request.call_args.args)
    conn.close.assert_called_once()


def test_checkpoint_reuses_success_only(client, monkeypatch, tmp_path):
    sender = Mock(return_value=OK)
    monkeypatch.setattr(free, "send", sender)
    first = Checkpoint(client, tmp_path, None).complete(REQ)
    assert Checkpoint(client, tmp_path, None).complete(REQ) == first
    assert sender.call_count == 1
    Checkpoint(client, tmp_path, None).complete(replace(REQ, user="different"))
    assert sender.call_count == 2
    assert all("secret-value" not in p.read_text() for p in tmp_path.glob("*.json"))


def test_rolling_token_reservations_do_not_oversubscribe(tmp_path, monkeypatch):
    clock = [100000.0]
    monkeypatch.setattr(free.time, "time", lambda: clock[0])
    budget = Budget(5, tmp_path / "cap")
    for _ in range(2):
        assert budget.reserve("groq", "first", 3800)[0]
    assert budget.reserve("groq", "first", 100)[1] == "minute_cap"
    assert budget.reserve("groq", "other", 3800)[0]
    clock[0] += 62
    assert budget.reserve("groq", "first", 3800)[0]


def test_router_cap_is_shared_across_models(tmp_path):
    budget = Budget(100, tmp_path / "cap")
    for i in range(40):
        assert budget.reserve("openrouter", str(i % 2))[0]
    assert budget.reserve("openrouter", "different")[1] == "daily_cap"
    assert budget.reserve("gemini", "other")[0]


def test_pilot_defaults_and_tiny_exclusion(client):
    assert [m for _, m in client.chain] == [
        "qwen/qwen3.8-27b",
        "openai/gpt-oss-20b",
        "openai/gpt-oss-120b",
        "nvidia/nemotron-3.5-super-vl:free",
        "gemini-3.7-flash",
    ]
    settings = load_free_llm_settings(
        {"OPENROUTER_API_KEY": "key", "OPENROUTER_MODELS": "liquid/lfm-3-1.7b:free"}
    )
    assert not free.candidates(settings)


def test_wait_for_capacity_before_sending(client, monkeypatch, tmp_path):
    client.chain = client.chain[:1]
    budget = Mock()
    budget.reserve.side_effect = [(None, "minute_cap"), (1, "")]
    client.budget = budget
    sender = Mock(return_value=OK)
    monkeypatch.setattr(free, "send", sender)
    assert Checkpoint(client, tmp_path, None).complete(REQ).data["sql"] == "SELECT 1"
    assert sender.call_count == 1
    free.time.sleep.assert_called_once_with(5)


def test_no_replay_after_wire_failure(client, monkeypatch, tmp_path):
    client.chain = client.chain[:2]
    budget = Mock()
    budget.reserve.side_effect = [(1, ""), (None, "cooldown")]
    client.budget = budget
    sender = Mock(return_value=free.Reply(503))
    monkeypatch.setattr(free, "send", sender)
    with pytest.raises(LLMUnavailableError) as info:
        Checkpoint(client, tmp_path, None).complete(REQ)
    assert not isinstance(info.value, free.CapacityWaitError)
    assert sender.call_count == 1
    assert not list(tmp_path.glob("*.json"))


def test_pilot_gate_binds_model_and_dataset(tmp_path):
    import hashlib

    from evals.free import PILOT, load_accuracy, pilot_complete, save

    jobs = [case for case in load_accuracy().accuracy if case.id in PILOT]
    save(
        tmp_path / "manifest.json",
        dict(
            models=["a"],
            database="test",
            pilot=True,
            cases=hashlib.sha256(repr(jobs).encode()).hexdigest(),
        ),
    )
    assert not pilot_complete(tmp_path, "a", "test")
    for case in PILOT:
        save(tmp_path / (case + ".result.json"), dict(case_id=case, models=["a"], passed=True))
    assert pilot_complete(tmp_path, "a", "test")
    assert not pilot_complete(tmp_path, "b", "test")
    assert not pilot_complete(tmp_path, "a", "other")
    save(tmp_path / (PILOT[0] + ".result.json"), dict(case_id="stale", models=["a"], passed=True))
    assert not pilot_complete(tmp_path, "a", "test")


def test_other_eval_entrypoint_blocks_unpaced_free(monkeypatch):
    from evals import run

    monkeypatch.setenv("LLM_MODE", "free")
    assert run.main([]) == 2


def test_paced_run_waits_before_using_scarce_provider(client, monkeypatch, tmp_path):
    client.delay = 5
    client.budget = Mock()
    client.budget.reserve.side_effect = [(None, "minute_cap")] * 3 + [(1, "")]
    sender = Mock(return_value=OK)
    monkeypatch.setattr(free, "send", sender)
    result = Checkpoint(client, tmp_path, None).complete(REQ)
    assert result.usage.provider == "groq"
    assert sender.call_count == 1
    assert free.time.sleep.call_count == 2


def test_real_error_crosses_provider_boundary(client, monkeypatch):
    client.delay = 5
    client.budget = Mock()
    client.budget.reserve.side_effect = [
        (1, ""),
        (None, "minute_cap"),
        (None, "minute_cap"),
        (2, ""),
    ]
    sender = Mock(side_effect=[TimeoutError(), OK])
    monkeypatch.setattr(free, "send", sender)
    assert client.complete(REQ).usage.provider == "openrouter"
    assert sender.call_count == 2
