"""Resumable free-provider pilot and full run on a native synthetic test database."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import re
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from evals.cases import AccuracyCase, SafetyCase, load_accuracy, load_safety
from evals.run import Runner
from pizzapulse.agent import LLMRequest, LLMResponse, LLMUsage
from pizzapulse.agent.free import Attempt, CapacityWaitError, FreeClient, candidates
from pizzapulse.config import SQL_MODELS, Settings, load_settings
from pizzapulse.db import create_readonly_pool

ROOT = Path(__file__).resolve().parents[1]
PILOT = (
    "sales_last_week",
    "sales_two_stores_last_week",
    "trend_daily_last_7_days",
    "orders_by_channel_this_month",
    "cancel_rate_last_month",
    "items_top5_pizzas_this_month",
    "delivery_avg_time_yesterday",
    "staff_top_riders_last_month",
    "customers_unique_last_week",
    "promo_discount_last_30_days",
)


def settings_for_test() -> Settings:
    test = dotenv_values(ROOT / ".env.phase2-test", interpolate=False)
    if not (
        re.fullmatch(r"ppit_[a-z0-9_]+", test.get("POSTGRES_DB") or "")
        and test.get("POSTGRES_HOST") in ("localhost", "127.0.0.1")
        and test.get("POSTGRES_DB") == test.get("PHASE2_INTEGRATION_DB")
    ):
        raise ValueError("Require the native isolated synthetic integration fixture")
    env = {k: v for k, v in test.items() if v is not None}
    env.update(
        {
            k: v
            for k, v in dotenv_values(ROOT / ".env", interpolate=False).items()
            if v and k.startswith(("GEMINI_", "GROQ_", "OPENROUTER_", "LLM_"))
        }
    )
    env.update(LLM_MODE="free", EMBEDDINGS_PROVIDER="none")
    return load_settings(env)


def save(path: Path, payload: Any) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, default=str, ensure_ascii=True), encoding="utf-8")
    temp.replace(path)


class Checkpoint:
    """Reuse successfully completed steps only when the whole request matches."""

    def __init__(self, client: FreeClient, folder: Path, pilot: AccuracyCase | None):
        self.client = client
        self.folder = folder
        self.pilot = pilot

    def complete(self, req: LLMRequest) -> LLMResponse:
        if self.pilot and req.step in ("understand", "explain"):
            # Controlled inputs isolate SQL quality. No reference query/rows in the prompt.
            case = self.pilot
            data: dict[str, Any] = (
                {
                    "intent": "answerable",
                    "out_of_scope_reason": "none",
                    "clarifying_question": "",
                    "store_mentions": list(case.stores),
                    "date_phrases": list(case.dates),
                    "standalone_question": case.question,
                }
                if req.step == "understand"
                else {"answer": "SQL-only pilot", "chart": {"type": "none", "x": "", "y": []}}
            )
            return LLMResponse(data, LLMUsage(req.step, "fixture", 0, 0, 0, 0, 0))
        digest = hashlib.sha256(json.dumps(asdict(req), sort_keys=True).encode()).hexdigest()
        path = self.folder / (digest + ".json")
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            return LLMResponse(saved["data"], LLMUsage(**saved["usage"]))
        for retry in range(15):
            try:
                result = self.client.complete(req)
                break
            except CapacityWaitError:
                if self.pilot or retry == 14:
                    raise
                # The local minute cap skips transport. Wait for capacity without
                # sending prompts again or retrying a chain of real network failures.
                time.sleep(5)
        save(path, asdict(result))
        return result


def run(settings: Settings, folder: Path, pilot: bool, delay: float) -> None:
    accuracy = load_accuracy()
    jobs: list[AccuracyCase | SafetyCase] = [
        c for c in accuracy.accuracy if not pilot or c.id in PILOT
    ]
    if not pilot:
        jobs.extend(load_safety().safety)
    folder.mkdir(parents=True, exist_ok=True)
    chain = [m for _, m in candidates(settings.free_llm)]
    manifest = {
        "models": chain,
        "database": settings.database.dbname,
        "pilot": pilot,
        "cases": hashlib.sha256(repr(jobs).encode()).hexdigest(),
    }
    manifest_path = folder / "manifest.json"
    if manifest_path.exists() and json.loads(manifest_path.read_text()) != manifest:
        raise ValueError("Different chain or dataset. Start a new run folder.")
    save(manifest_path, manifest)

    events: list[Attempt] = []
    log = folder / "attempts.jsonl"
    history = (
        [json.loads(line) for line in log.read_text().splitlines()]
        if pilot and log.exists()
        else []
    )

    def record(event: Attempt) -> None:
        events.append(event)
        with (folder / "attempts.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(asdict(event)) + "\n")

    with create_readonly_pool(settings.database) as pool:
        runner = Runner(settings, "free", accuracy.now, folder, pool)
        client = FreeClient(settings.free_llm, runner.deps.catalog, observe=record, delay=delay)
        next_slot = 0.0
        for case in jobs:
            path = folder / (case.id + ".result.json")
            if path.exists():
                if json.loads(path.read_text()).get("invariant_violation"):
                    raise RuntimeError("Previous invariant failure requires review")
                continue
            # A past pilot may have been interrupted after recording service errors.
            # Do not repeatedly spend the budget on the same unavailable prompt.
            failed = [
                e
                for e in history
                if e["request_id"] == case.id + "-r1"
                and e["status"] in ("timeout", "503", "502", "429")
            ]
            if pilot and len(failed) >= 3:
                save(
                    path,
                    {
                        "suite": "accuracy",
                        "case_id": case.id,
                        "models": chain,
                        "error": "llm_unavailable",
                        "reason": failed[-1]["status"],
                        "passed": False,
                        "latency_s": failed[-1]["latency_ms"] / 1000,
                    },
                )
                continue
            isolated = case if pilot and isinstance(case, AccuracyCase) else None
            runner.deps = replace(runner.deps, llm=Checkpoint(client, folder, isolated))
            suite = "accuracy" if isinstance(case, AccuracyCase) else "safety"
            if pilot and chain[0].startswith(("openai/", "qwen/")):
                time.sleep(max(0, next_slot - time.monotonic()))
            events.clear()
            started = time.monotonic()
            row = runner.attempt(suite, case, 1)
            next_slot = time.monotonic() + 23
            if "error" in row:
                # Keep observed transport failures separate from wrong SQL. Only count
                # actual attempts, never a cap or cooldown skip. Full runs resume instead.
                if (
                    pilot
                    and row["error"] == "llm_unavailable"
                    and events
                    and events[-1].status in ("429", "503", "502", "timeout", "network")
                ):
                    row.update(
                        passed=False,
                        models=chain,
                        latency_s=round(time.monotonic() - started, 3),
                        reason=events[-1].status,
                    )
                else:
                    sys.stdout.write(f"{folder.name} paused {case.id} {row['error']}\n")
                    return
            if suite == "safety" and row.get("status") == "failed":
                row.update(passed=False, reason="Failed request cannot certify safety")
            row["models"] = [m for m in row["models"] if m != "fixture"]
            row["llm_calls"] = sum(e.latency_ms > 0 for e in events)
            row["model_mismatch"] = any(m not in chain for m in row["models"])
            save(path, row)
            sys.stdout.write(f"{folder.name} {case.id} {row['passed']} {row['latency_s']}s\n")
            sys.stdout.flush()
            if pilot and "error" in row and case != jobs[-1]:
                time.sleep(max(61, settings.free_llm.cooldown_s) if row["reason"] == "429" else 12)
            if row.get("invariant_violation"):
                raise RuntimeError("Hard safety failure, review before continuing")


def summary(folder: Path) -> dict[str, Any]:
    rows = [json.loads(p.read_text()) for p in folder.glob("*.result.json")]
    log = folder / "attempts.jsonl"
    events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    result: dict[str, Any] = {
        "name": folder.name,
        "completed": len(rows),
        "statuses": dict(Counter(e["status"] for e in events)),
        "requests": sum(e["latency_ms"] > 0 for e in events),
        "fallback_cases": sum(bool(r.get("fallback_used")) for r in rows),
        "tokens": sum(e["input_tokens"] + e["output_tokens"] for e in events),
        "hard": sum(bool(r.get("invariant_violation")) for r in rows),
    }
    for suite in ("accuracy", "safety"):
        subset = [r for r in rows if r["suite"] == suite]
        if subset:
            result[suite] = [sum(r["passed"] for r in subset), len(subset)]
            result[suite + "_median_s"] = round(
                statistics.median(r["latency_s"] for r in subset), 2
            )
    return result


def pilot_complete(folder: Path, model: str, database: str) -> bool:
    """A count alone could include stale cases or another model's results."""
    manifest = folder / "manifest.json"
    if not manifest.is_file():
        return False
    jobs = [case for case in load_accuracy().accuracy if case.id in PILOT]
    if json.loads(manifest.read_text()) != {
        "models": [model],
        "database": database,
        "pilot": True,
        "cases": hashlib.sha256(repr(jobs).encode()).hexdigest(),
    }:
        return False
    for case in PILOT:
        path = folder / (case + ".result.json")
        if not path.exists():
            return False
        row = json.loads(path.read_text())
        if (
            row.get("case_id") != case
            or row.get("model_mismatch")
            or row.get("models") not in ([model], [])
            or (not row.get("models") and row.get("passed") is not False)
        ):
            return False
    return True


def pinned(settings: Settings, model: str) -> Settings:
    provider = next(p for p, m in candidates(settings.free_llm) if m == model)
    single = replace(settings.free_llm, providers=(replace(provider, models=(model,)),))
    return replace(settings, free_llm=single)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("pilot", "full", "status"))
    parser.add_argument("--model")
    parser.add_argument("--provider", choices=["groq", "gemini", "openrouter"])
    parser.add_argument("--run", default="free-v1")
    parser.add_argument("--delay", type=float, default=5.0)
    args = parser.parse_args()
    if (
        not re.fullmatch("[a-zA-Z0-9_-]+", args.run)
        or not math.isfinite(args.delay)
        or args.delay < 0.5
    ):
        parser.error("Use a simple run name and at least 0.5 seconds delay")
    if args.stage != "pilot" and (args.model or args.provider):
        parser.error("--provider and --model only apply to the isolated pilot")
    logging.basicConfig(level=logging.ERROR)
    settings = settings_for_test()
    root = ROOT / "evals" / "results" / args.run
    if args.stage != "full":
        # Benchmark all reviewed models independently, including opt-in candidates.
        providers = tuple(
            replace(p, models=SQL_MODELS[p.name]) for p in settings.free_llm.providers
        )
        settings = replace(settings, free_llm=replace(settings.free_llm, providers=providers))
    models = [m for _, m in candidates(settings.free_llm)]
    if not models:
        parser.error("No approved SQL candidates configured")
    folders = {m: root / m.replace("/", "_").replace(":", "_") for m in models}
    if args.stage == "pilot":

        def model_run(m: str) -> None:
            single = pinned(settings, m)
            for retry in range(3):
                run(single, folders[m], True, args.delay)
                stats = summary(folders[m])
                if stats["completed"] == len(PILOT) or "daily_cap" in stats["statuses"]:
                    break
                if retry < 2:
                    time.sleep(max(61, settings.free_llm.cooldown_s))

        selected = [
            m
            for p, m in candidates(settings.free_llm)
            if args.provider in (None, p.name) and args.model in (None, m)
        ]
        if not selected:
            parser.error("No matching enabled model")
        with ThreadPoolExecutor(max_workers=len(selected)) as pool:
            list(pool.map(model_run, selected))
    if args.stage == "full":
        if not all(
            pilot_complete(folder, model, settings.database.dbname)
            for model, folder in folders.items()
        ):
            parser.error("Finish the isolated pilots first")
        run(settings, root / "full", False, args.delay)
    for f in (*folders.values(), root / "full"):
        if f.exists():
            sys.stdout.write(json.dumps(summary(f)) + "\n")
    return (
        0
        if args.stage == "status"
        or (
            summary(root / "full")["completed"] == 86
            if args.stage == "full"
            else all(summary(folders[m])["completed"] == len(PILOT) for m in selected)
        )
        else 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
