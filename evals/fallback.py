"""Live synthetic SQL failover drill. Never change credentials or reset the ledger."""

import argparse
import logging
import sys
import time
from dataclasses import replace
from pathlib import Path

from evals.free import PILOT, Checkpoint, Runner, load_accuracy, settings_for_test
from pizzapulse.agent.free import Attempt, FreeClient
from pizzapulse.agent.quota import Budget
from pizzapulse.db import create_readonly_pool


class BlockGroq(Budget):
    def reserve(self, provider: str, model: str, estimate: int = 0) -> tuple[int | None, str]:
        if provider == "groq":
            return None, "model_cap"
        return super().reserve(provider, model, estimate)


def main() -> int:
    logging.basicConfig(level=logging.ERROR)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, choices=range(1, 11), default=1)
    parser.add_argument(
        "--end-to-end", action="store_true", help="Also run live interpretation and explanation"
    )
    parser.add_argument("--limit", type=int, choices=range(1, 11), default=10)
    args = parser.parse_args()
    selected = PILOT[args.start - 1 : args.start - 1 + args.limit]
    settings = settings_for_test()
    cfg = settings.free_llm
    if [p.name for p in cfg.fallback_chain] != ["groq", "openrouter", "gemini"]:
        raise SystemExit("Require all keys in Groq, OpenRouter, Gemini order")
    cfg = replace(cfg, timeout_s=max(cfg.timeout_s, 45))
    folder = Path(__file__).parent / "results" / "failover" / str(time.time_ns())
    folder.mkdir(parents=True)
    cases = load_accuracy()
    events: list[Attempt] = []

    def record(e: Attempt) -> None:
        events.append(e)
        sys.stdout.write(
            f"{e.request_id} {e.provider} {e.model} {e.step} {e.status} {e.latency_ms}ms\n"
        )

    with create_readonly_pool(settings.database) as pool:
        runner = Runner(settings, "free", cases.now, folder, pool)
        client = FreeClient(
            cfg,
            runner.deps.catalog,
            budget=BlockGroq(cfg.daily_request_cap),
            observe=record,
            delay=4,
        )
        correct = answered = 0
        for case in cases.accuracy:
            if case.id not in selected:
                continue
            events.clear()
            runner.deps = replace(
                runner.deps, llm=Checkpoint(client, folder, None if args.end_to_end else case)
            )
            result = runner.attempt("accuracy", case, 1)
            if (
                not events
                or events[0].status != "model_cap"
                or any(e.provider == "groq" and e.status != "model_cap" for e in events)
            ):
                raise RuntimeError("Expected a capped primary")
            correct += int(result.get("passed", False))
            answered += int(result.get("status") == "answered")
            sys.stdout.write(
                f"{case.id} {result.get('status',result.get('error'))} "
                f"correct={result.get('passed',False)}\n"
            )
            if "error" in result:
                if all(e.status in ("daily_cap", "model_cap") for e in events):
                    break
                if case.id != selected[-1]:
                    time.sleep(62)
        sys.stdout.write(f"{answered} answered, {correct} correct out of {len(selected)}\n")
        return int(answered != len(selected))


if __name__ == "__main__":
    raise SystemExit(main())
