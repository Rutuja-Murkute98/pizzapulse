"""Free-tier adapters. One bounded chain per graph step, without SDK retries."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPSConnection
from typing import Any

from pydantic import BaseModel

from pizzapulse.agent.llm import (
    LLMOutputError,
    LLMRefusalError,
    LLMRequest,
    LLMResponse,
    LLMUnavailableError,
    LLMUsage,
)
from pizzapulse.agent.quota import Budget
from pizzapulse.agent.schemas import Explanation, SqlDraft, Understanding
from pizzapulse.config import SQL_MODELS, FreeLLMSettings, FreeProvider
from pizzapulse.semantic.catalog import Catalog
from pizzapulse.semantic.retrieval import detect_metrics, render_glossary

logger = logging.getLogger(__name__)
SCHEMAS: dict[str, type[BaseModel]] = {
    "understand": Understanding,
    "generate_sql": SqlDraft,
    "repair_sql": SqlDraft,
    "explain": Explanation,
}


@dataclass(frozen=True)
class Attempt:
    request_id: str
    step: str
    provider: str
    model: str
    status: str
    latency_ms: float
    input_tokens: int
    output_tokens: int
    fallback: int


@dataclass
class Reply:
    status: int
    text: str = ""
    incoming: int = 0
    outgoing: int = 0
    retry_after: float = 0
    refused: bool = False
    degraded: bool = False


def candidates(settings: FreeLLMSettings) -> list[tuple[FreeProvider, str]]:
    """Only reviewed SQL candidates. Unknown, tiny and paid router IDs fail closed."""
    return [
        (p, m)
        for p in settings.fallback_chain
        for m in dict.fromkeys(p.models or SQL_MODELS[p.name][:1])
        if m in SQL_MODELS[p.name]
    ]


def ordered(
    chain: list[tuple[FreeProvider, str]], req: LLMRequest
) -> list[tuple[FreeProvider, str]]:
    if req.step != "repair_sql" or not req.previous_sql:
        return chain
    # One repair by the author. If it failed validation too, move to the next author.
    last = req.previous_sql[-1]
    fresh = [pair for pair in chain if pair[1] not in req.previous_sql]
    if req.previous_sql.count(last) == 1:
        return [pair for pair in chain if pair[1] == last] + fresh
    return fresh


def prompt(req: LLMRequest, catalog: Catalog) -> str:
    """Keep the business rules but avoid resending long column docs at every step."""
    context = ""
    if req.step in ("generate_sql", "repair_sql"):
        schema = "\n".join(
            t.name + "(" + ", ".join(c.name for c in t.columns) + ")" for t in catalog.tables
        )
        question = req.user.rsplit("<question>", 1)[-1]
        keys = set(detect_metrics(question, catalog)) | {"revenue", "order_count", "aov"}
        metrics = "\n".join(m.key + ": " + m.sql() for m in catalog.metrics if m.key in keys)
        context = "\n".join([schema, *catalog.relationships, metrics, render_glossary(catalog)])
    elif req.step == "understand":
        context = "Available data: " + ", ".join(t.name for t in catalog.tables)
    return (
        context
        + "\n"
        + req.instructions
        + "\nReturn only a JSON object matching this schema:\n"
        + json.dumps(req.schema, separators=(",", ":"))
    )


def send(
    p: FreeProvider,
    model: str,
    system: str,
    user: str,
    timeout: int,
    *,
    output_limit: int | None = None,
) -> Reply:
    headers = {"Content-Type": "application/json"}
    body: dict[str, Any]
    if p.name == "gemini":
        host = "generativelanguage.googleapis.com"
        path = f"/v1beta/models/{model}:generateContent"
        headers["x-goog-api-key"] = p.api_key
        body = {
            "contents": [{"role": "user", "parts": [{"text": system + "\n\n" + user}]}],
            "generationConfig": {"temperature": 0, "maxOutputTokens": output_limit or 2048},
        }
        if not model.startswith("gemma-"):
            body["generationConfig"]["responseMimeType"] = "application/json"
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "LOW"}
    else:
        host, path = (
            ("api.groq.com", "/openai/v1/chat/completions")
            if p.name == "groq"
            else ("openrouter.ai", "/api/v1/chat/completions")
        )
        headers["Authorization"] = "Bearer " + p.api_key
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": output_limit or 1536,
            "temperature": 0,
        }
        if p.name == "openrouter" and output_limit:
            body.update(reasoning={"enabled": False}, response_format={"type": "json_object"})
        if p.name == "groq":
            body.update(reasoning_effort="low", response_format={"type": "json_object"})
    conn = HTTPSConnection(host, timeout=timeout)
    try:
        conn.request("POST", path, body=json.dumps(body), headers=headers)
        res = conn.getresponse()
        raw = res.read()
        retry = res.getheader("retry-after", "") or ""
        if res.status != 200:
            return Reply(
                res.status,
                degraded=(
                    p.name == "openrouter"
                    and res.status == 400
                    and b"degraded function cannot be invoked" in raw.lower()
                ),
                retry_after=float(retry) if re.fullmatch(r"\d+(?:\.\d+)?", retry) else 0,
            )
    finally:
        conn.close()
    data = json.loads(raw)
    if data.get("error"):
        code = int(data["error"].get("code") or 502)
        return Reply(
            code,
            degraded=p.name == "openrouter"
            and code == 400
            and b"degraded function cannot be invoked" in raw.lower(),
        )
    if p.name == "gemini":
        u = data.get("usageMetadata") or {}
        candidate = (data.get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(x.get("text", "") for x in parts if not x.get("thought"))
        refused = bool(data.get("promptFeedback", {}).get("blockReason")) or candidate.get(
            "finishReason"
        ) in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST")
        return Reply(
            200,
            text,
            u.get("promptTokenCount", 0),
            u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0),
            refused=refused,
        )
    u = data.get("usage") or {}
    choice = data["choices"][0]
    message = choice["message"]
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(x if isinstance(x, str) else x.get("text", "") for x in content)
    return Reply(
        200,
        content,
        u.get("prompt_tokens") or 0,
        u.get("completion_tokens") or 0,
        refused=bool(message.get("refusal")) or choice.get("finish_reason") == "content_filter",
    )


class CapacityWaitError(LLMUnavailableError):
    """All candidates skipped locally, at least one temporarily."""


class FreeClient:
    def __init__(
        self,
        settings: FreeLLMSettings,
        catalog: Catalog,
        *,
        budget: Budget | None = None,
        observe: Callable[[Attempt], None] | None = None,
        delay: float = 0,
    ):
        self.settings = settings
        self.catalog = catalog
        self.chain = candidates(settings)
        self.budget = budget or Budget(settings.daily_request_cap)
        self.observe = observe
        self.delay = delay
        if not self.chain:
            raise ValueError("No configured SQL model is on the approved free list")

    def complete(self, request: LLMRequest) -> LLMResponse:
        system = prompt(request, self.catalog)
        chain = ordered(self.chain, request)
        waiting = False
        attempts = 0
        incoming = outgoing = 0
        start = time.monotonic()
        malformed = False
        for index, (provider, model) in enumerate(chain):
            if attempts > self.settings.max_retries:
                break
            estimate = {
                "understand": 1350,
                "explain": 1750,
                "generate_sql": 3800,
                "repair_sql": 3200,
            }[request.step]
            ticket, status = self.budget.reserve(provider.name, model, estimate)
            # Preserve author affinity for repairs during short local pacing windows.
            if (
                self.delay
                and request.step == "repair_sql"
                and index == 0
                and status == "minute_cap"
            ):
                for _ in range(13):
                    time.sleep(5)
                    ticket, status = self.budget.reserve(provider.name, model, estimate)
                    if status != "minute_cap":
                        break
            # In a paced evaluation, let a short local window clear before
            # spending the smaller daily provider budgets. Real failures still
            # advance immediately to the next provider.
            if (
                self.delay
                and status == "minute_cap"
                and not attempts
                and index + 1 < len(chain)
                and chain[index + 1][0].name != provider.name
            ):
                raise CapacityWaitError("Waiting for a local token window")
            if ticket is None:
                if status in ("minute_cap", "cooldown"):
                    waiting = True
                if self.observe:
                    self.observe(
                        Attempt(
                            request.request_id,
                            request.step,
                            provider.name,
                            model,
                            status,
                            0,
                            0,
                            0,
                            index,
                        )
                    )
                continue
            if attempts or self.delay:
                time.sleep(max(self.delay, min(4, 0.5 * 2 ** (attempts - 1)) if attempts else 0))
            attempts += 1
            then = time.monotonic()
            reply = Reply(0)
            obj = None
            try:
                reply = send(provider, model, system, request.user, self.settings.timeout_s)
                status = str(reply.status)
                if reply.refused:
                    status = "refused"
                elif reply.status == 200:
                    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", reply.text, flags=re.I)
                    obj = SCHEMAS[request.step].model_validate_json(text).model_dump(mode="json")
            except TimeoutError:
                status = "timeout"
            except (OSError, HTTPException):
                status = "network"
            except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                status = "malformed"
                malformed = True
            took = round((time.monotonic() - then) * 1000, 1)
            incoming += reply.incoming
            outgoing += reply.outgoing
            cooldown = 0.0
            if (
                status in ("401", "402", "403", "404", "429", "timeout", "network")
                or reply.degraded
                or reply.status >= 500
            ):
                wait = self.settings.cooldown_s
                if reply.status >= 500 or status in ("timeout", "network"):
                    wait = min(wait, 10)
                cooldown = max(1, wait, reply.retry_after)
            self.budget.finish(ticket, model, status, reply.incoming + reply.outgoing, cooldown)
            event = Attempt(
                request.request_id,
                request.step,
                provider.name,
                model,
                status,
                took,
                reply.incoming,
                reply.outgoing,
                index,
            )
            logger.info("llm %s", event)
            if self.observe:
                self.observe(event)
            if reply.refused:
                raise LLMRefusalError("content_filter")
            if obj is not None:
                return LLMResponse(
                    obj,
                    LLMUsage(
                        request.step,
                        model,
                        incoming,
                        outgoing,
                        0,
                        0,
                        round((time.monotonic() - start) * 1000, 1),
                        fallback_used=index > 0,
                        provider=provider.name,
                        fallbacks=index,
                        attempts=attempts,
                    ),
                )
        if not attempts and waiting:
            raise CapacityWaitError("Local cooldown or minute cap")
        if malformed or not chain:
            raise LLMOutputError("No valid structured output or repair candidate")
        raise LLMUnavailableError("Free providers unavailable or capped")
