"""Offline demo or capped, independent SQL batches. Never send gold SQL to providers."""

import argparse
import hashlib
import json
import sys
import time
from collections.abc import Iterator
from dataclasses import replace
from http.client import HTTPException
from pathlib import Path

from evals.cases import CASES_DIR, AccuracyCase, load_accuracy
from evals.free import save, settings_for_test
from evals.grading import grade_accuracy
from evals.run import STORE_NAMES, Runner
from pizzapulse.agent.free import LLMRequest, prompt, send
from pizzapulse.agent.quota import Budget
from pizzapulse.config import SQL_MODELS, FreeProvider
from pizzapulse.db import (
    QueryExecutionError,
    SQLValidationError,
    StoreScope,
    create_readonly_pool,
    validate_sql,
)
from pizzapulse.prompts import load_prompt
from pizzapulse.semantic import load_catalog

ROOT = Path(__file__).parent / "results" / "polish"


def payload(cases: tuple[AccuracyCase, ...], now: str) -> tuple[str, str]:
    questions = {str(i): c.question for i, c in enumerate(cases)}
    template = load_prompt("generate_sql").split("## assumptions")[0]
    rules = load_prompt("generate_sql").split("## Scope and result shape")[-1]
    request = LLMRequest(
        "generate_sql",
        template
        + rules
        + "\nBatch exception: independently answer each numbered question with a SQL string. "
        "Use the IST clock below to resolve dates yourself. Return one object keyed by number. "
        "No comments or markdown. Use empty string when impossible.",
        " ".join(questions.values()),
        {
            "type": "object",
            "properties": dict.fromkeys(questions, {"type": "string"}),
            "required": list(questions),
        },
    )
    stores = {k: STORE_NAMES[k] for k in cases[0].scope}
    return prompt(request, load_catalog()), json.dumps(
        dict(clock=now, stores=stores, questions=questions)
    )


def call(
    provider: FreeProvider, model: str, budget: Budget, system: str, user: str
) -> dict[str, str] | None:
    ticket, reason = budget.reserve(provider.name, model, 7000)
    if reason in ("minute_cap", "cooldown"):
        time.sleep(63)
        ticket, reason = budget.reserve(provider.name, model, 7000)
    if ticket is None:
        sys.stdout.write(f"paused {reason}\n")
        return None
    time.sleep(5)
    try:
        reply = send(
            provider,
            model,
            system,
            user,
            210,
            output_limit=4500 if provider.name == "groq" else 10000,
        )
    except (
        OSError,
        HTTPException,
        ValueError,
        KeyError,
        AttributeError,
        IndexError,
        TypeError,
    ) as exc:
        budget.finish(ticket, model, type(exc).__name__, 0, 60)
        sys.stdout.write(f"paused {type(exc).__name__}\n")
        return None
    budget.finish(
        ticket,
        model,
        str(reply.status),
        reply.incoming + reply.outgoing,
        max(60, reply.retry_after) if reply.status != 200 else 0,
    )
    sys.stdout.write(f"HTTP {reply.status}, tokens {reply.incoming}+{reply.outgoing}\n")
    if reply.status != 200 or reply.refused:
        return None
    try:
        result = json.loads(reply.text.strip().removeprefix("```json").removesuffix("```"))
    except ValueError:
        return None
    if not isinstance(result, dict):
        return None
    return {k: v for k, v in result.items() if isinstance(v, str)}


def batches(
    cases: tuple[AccuracyCase, ...], size: int, split: int | None
) -> Iterator[tuple[AccuracyCase, ...]]:
    """Respect cached batch boundaries before reducing the size of future requests."""
    for start in range(0, len(cases[:split]), size):
        yield cases[start : start + size]
    if split is not None:
        for start in range(split, len(cases), 5):
            yield cases[start : start + 5]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "model", choices=["demo", *(m for models in SQL_MODELS.values() for m in models)]
    )
    parser.add_argument(
        "--split-after",
        type=int,
        help="Use five-question batches in the original set after this many cached questions",
    )
    args = parser.parse_args()
    size = 10 if args.model.startswith(("qwen/", "nvidia/", "gemini-3.7")) else 20
    if args.split_after is not None and (args.split_after < 0 or args.split_after % size):
        parser.error(f"--split-after must be a nonnegative multiple of {size}")
    settings = settings_for_test()
    demo = args.model == "demo"
    if demo:
        settings = replace(settings, llm=replace(settings.llm, mode="demo"))
    provider = next(
        (p for p in settings.free_llm.fallback_chain if args.model in SQL_MODELS[p.name]), None
    )
    if not demo and not provider:
        parser.error("missing provider key")
    folder = ROOT / args.model.replace("/", "_").replace(":", "_")
    folder.mkdir(parents=True, exist_ok=True)
    budget = Budget(settings.free_llm.daily_request_cap)
    with create_readonly_pool(settings.database) as pool:
        for name in ["heldout", "accuracy"]:
            suite = load_accuracy(CASES_DIR / (name + ".yaml"))
            runner = Runner(settings, "demo" if demo else "free", suite.now, folder, pool)
            scores: dict[str, bool] = {}
            split = args.split_after if name == "accuracy" else None
            for cases in batches(suite.accuracy, size, split):
                references = [runner._reference(case) for case in cases]
                if not demo:
                    system, user = payload(cases, suite.now.isoformat())
                    key = hashlib.sha256((system + user).encode()).hexdigest()
                    cache = folder / (key + ".json")
                    assert provider is not None
                    answers = (
                        json.loads(cache.read_text(encoding="utf8"))
                        if cache.exists()
                        else call(provider, args.model, budget, system, user)
                    )
                    if answers is None:
                        sys.stdout.write(f"{name} incomplete, {len(scores)} scored\n")
                        return 2
                    save(cache, answers)
                for i, case in enumerate(cases):
                    if demo:
                        row = runner.attempt("accuracy", case, 1)
                        if "error" in row:
                            raise RuntimeError(row["error"])
                        scores[case.id] = row["passed"]
                    else:
                        try:
                            assert answers is not None
                            query = validate_sql(answers.get(str(i), ""), max_rows=500)
                            actual = runner.deps.executor.run(query, StoreScope.of(case.scope))
                            scores[case.id] = grade_accuracy(
                                references[i], actual.rows, case.match
                            ).passed
                        except (SQLValidationError, QueryExecutionError):
                            scores[case.id] = False
                sys.stdout.write(f"{args.model} {name} {sum(scores.values())}/{len(scores)}\n")
                save(folder / (name + ".json"), scores)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
