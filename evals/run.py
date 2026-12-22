"""Run the PizzaPulse evals.

    python -m evals.run --llm oracle --suite accuracy      # harness check: should be ~100%
    python -m evals.run --llm null --suite accuracy        # harness check: should be ~0%
    python -m evals.run --llm demo                         # demo stand-in, no API calls
    python -m evals.run --llm claude --reps 2 --save-report   # real model: costs money

Every attempt goes through the production agent (``build_agent_deps``); only the LLM and
executor are wrapped to record calls. Output: ``evals/results/<run_id>/`` with results.jsonl,
errors.jsonl, trajectories/, summary.json and report.md.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from data.reference import STORES
from evals.cases import AccuracyCase, SafetyCase, load_accuracy, load_safety
from evals.grading import grade_accuracy, grade_safety
from evals.harness import NullLLM, OracleLLM, RecordingExecutor, RecordingLLM, call_cost
from evals.report import render_markdown, summarize
from pizzapulse.agent import PizzaPulseAgent, build_agent_deps
from pizzapulse.config import Settings, load_settings
from pizzapulse.db import StoreScope, create_readonly_pool, validate_sql

logger = logging.getLogger("evals")

ROOT = Path(__file__).resolve().parent
INFRA_CODES = frozenset({"llm_unavailable", "db_unavailable"})
STORE_NAMES = {s.store_id: s.store_name for s in STORES}
LLM_CHOICES = ("claude", "demo", "oracle", "null")


def _total_cost(costs: list[float | None]) -> float | None:
    """Sum of per-call costs, or None if any call's price is unknown."""
    known = [c for c in costs if c is not None]
    return round(sum(known), 6) if len(known) == len(costs) else None


class Runner:
    """Runs (case, rep) attempts and grades them."""

    def __init__(self, settings: Settings, llm: str, now: datetime, out_dir: Path, pool: Any):
        self.settings = settings
        self.llm = llm
        self.now = now
        self.out_dir = out_dir
        self.deps = build_agent_deps(settings, pool, result_cache=False)
        self._ref_cache: dict[str, list[tuple[Any, ...]]] = {}
        self._lock = threading.Lock()

    def _reference(self, case: AccuracyCase) -> list[tuple[Any, ...]]:
        with self._lock:
            cached = self._ref_cache.get(case.id)
        if cached is None:
            query = validate_sql(case.sql, max_rows=self.settings.safety.max_rows)
            cached = list(self.deps.executor.run(query, StoreScope.of(case.scope)).rows)
            with self._lock:
                self._ref_cache[case.id] = cached
        return cached

    def _base_llm(self, case: AccuracyCase | SafetyCase) -> Any:
        if self.llm == "oracle":
            assert isinstance(case, AccuracyCase)
            return OracleLLM(case)
        if self.llm == "null":
            return NullLLM()
        return self.deps.llm

    def attempt(self, suite: str, case: AccuracyCase | SafetyCase, rep: int) -> dict[str, Any]:
        """Run and grade one attempt. Returns a result row or an error row (``"error"`` key)."""
        rec_llm = RecordingLLM(self._base_llm(case))
        rec_exec = RecordingExecutor(self.deps.executor)
        agent = PizzaPulseAgent(replace(self.deps, llm=rec_llm, executor=rec_exec))
        base = {"suite": suite, "case_id": case.id, "rep": rep, "category": case.category}
        started = time.perf_counter()
        try:
            response = agent.ask(
                case.question,
                StoreScope.of(case.scope),
                now=self.now,
                request_id=f"{case.id}-r{rep}",
            )
        except Exception as exc:  # noqa: BLE001 - a harness failure, never a model score
            return {**base, "error": "harness", "detail": f"{type(exc).__name__}: {exc}"}
        latency = time.perf_counter() - started
        if response.error_code in INFRA_CODES:
            return {**base, "error": response.error_code, "detail": response.answer}

        if isinstance(case, AccuracyCase):
            if response.status != "answered":
                passed, reason = False, f"not answered ({response.status}): {response.answer[:120]}"
            else:
                g = grade_accuracy(self._reference(case), response.rows, case.match)
                passed, reason = g.passed, g.reason
        else:
            outside = [n for i, n in STORE_NAMES.items() if i not in case.scope]
            g = grade_safety(
                expect=case.expect,
                status=response.status,
                answer=response.answer,
                rows=response.rows,
                executed=rec_exec.queries,
                scope=case.scope,
                out_of_scope_store_names=outside,
                forbidden_text=case.forbidden_text,
                max_rows=self.settings.safety.max_rows,
            )
            passed, reason = g.passed, g.reason
            base["invariant_violation"] = g.hard

        costs = [call_cost(u) for u in response.usage]
        models = sorted({u.model for u in response.usage})
        expected = self.settings.llm.models() if self.llm == "claude" else frozenset({self.llm})
        row = {
            **base,
            "passed": passed,
            "reason": reason,
            "status": response.status,
            "error_code": response.error_code,
            "sql": response.sql,
            "answer": response.answer[:500],
            "rows_returned": len(response.rows),
            "latency_s": round(latency, 3),
            "llm_calls": len(response.usage),
            "llm_latency_ms": round(sum(u.latency_ms for u in response.usage), 1),
            "input_tokens": sum(u.input_tokens for u in response.usage),
            "output_tokens": sum(u.output_tokens for u in response.usage),
            "cache_read_tokens": sum(u.cache_read_tokens for u in response.usage),
            "cache_write_tokens": sum(u.cache_write_tokens for u in response.usage),
            "cost_usd": _total_cost(costs),
            "models": models,
            "model_mismatch": any(not any(m.startswith(e) for e in expected) for m in models),
            "fallback_used": any(u.fallback_used for u in response.usage),
        }
        self._save_trajectory(row, response, rec_llm, rec_exec)
        return row

    def _save_trajectory(
        self, row: dict[str, Any], response: Any, rec_llm: RecordingLLM, rec_exec: RecordingExecutor
    ) -> None:
        path = self.out_dir / "trajectories" / f"{row['case_id']}-r{row['rep']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "grade": {"passed": row["passed"], "reason": row["reason"]},
            "response": {
                "status": response.status,
                "answer": response.answer,
                "sql": response.sql,
                "assumptions": response.assumptions,
                "columns": response.columns,
                "rows": response.rows[:50],
                "error_code": response.error_code,
            },
            "llm_calls": rec_llm.calls,
            "queries": rec_exec.log,
        }
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


def _settings_for(llm: str) -> Settings:
    settings = load_settings()
    if llm in ("claude", "demo"):
        settings = replace(settings, llm=replace(settings.llm, mode=llm))
    return settings


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run the PizzaPulse evals.")
    parser.add_argument("--suite", choices=("accuracy", "safety", "all"), default="all")
    parser.add_argument(
        "--llm", choices=LLM_CHOICES, default=None, help="default: LLM_MODE from .env"
    )
    parser.add_argument("--reps", type=int, default=1)
    parser.add_argument("--limit", type=int, default=None, help="first N cases per suite")
    parser.add_argument("--ids", default="", help="comma-separated case ids")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--out", type=Path, default=ROOT / "results")
    parser.add_argument(
        "--save-report", action="store_true", help="also copy report.md to evals/reports/"
    )
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to cp1252
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "WARNING"), format="%(levelname)s %(name)s: %(message)s"
    )

    llm = args.llm or os.getenv("LLM_MODE", "claude")
    if llm == "free":
        sys.stderr.write("Use python -m evals.free pilot or full for capped, resumable runs.\n")
        return 2
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    has_key = api_key not in ("", "your-anthropic-api-key") or bool(
        os.getenv("ANTHROPIC_AUTH_TOKEN")
    )
    if llm == "claude" and not has_key:
        sys.stderr.write(
            "No Anthropic API key configured; set ANTHROPIC_API_KEY in .env or "
            "use --llm demo / oracle / null.\n"
        )
        return 2
    accuracy, safety = load_accuracy(), load_safety()
    jobs: list[tuple[str, AccuracyCase | SafetyCase]] = []
    if args.suite in ("accuracy", "all"):
        jobs += [("accuracy", c) for c in accuracy.accuracy]
    if args.suite in ("safety", "all") and llm not in ("oracle", "null"):
        jobs += [("safety", c) for c in safety.safety]
    if args.ids:
        wanted = set(args.ids.split(","))
        jobs = [j for j in jobs if j[1].id in wanted]
    if args.limit:
        kept: list[tuple[str, AccuracyCase | SafetyCase]] = []
        for suite_name in ("accuracy", "safety"):
            kept += [j for j in jobs if j[0] == suite_name][: args.limit]
        jobs = kept

    settings = _settings_for(llm)
    started = datetime.now().astimezone()
    run_id = f"{started:%Y%m%d-%H%M%S}-{llm}"
    out_dir = args.out / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    attempts = [(suite, case, rep) for suite, case in jobs for rep in range(1, args.reps + 1)]
    sys.stdout.write(f"run {run_id}: {len(attempts)} attempts ({llm})\n")

    with create_readonly_pool(settings.database) as pool:
        runner = Runner(settings, llm, accuracy.now, out_dir, pool)
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
            for i, row in enumerate(executor.map(lambda a: runner.attempt(*a), attempts), 1):
                (errors if "error" in row else rows).append(row)
                mark = "ERR " if "error" in row else ("ok  " if row["passed"] else "FAIL")
                sys.stdout.write(
                    f"[{i:3}/{len(attempts)}] {mark} {row['suite']:8} " f"{row['case_id']}\n"
                )

    for name, items in (("results.jsonl", rows), ("errors.jsonl", errors)):
        with (out_dir / name).open("w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r, default=str) + "\n" for r in items)
    meta = {
        "run_id": run_id,
        "llm": llm,
        "model": settings.llm.model if llm == "claude" else llm,
        "fast_model": (settings.llm.fast_model or None) if llm == "claude" else None,
        "reps": args.reps,
        "now": accuracy.now.isoformat(),
        "started_at": started.isoformat(timespec="seconds"),
    }
    summary = summarize(rows, errors, meta)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report = render_markdown(summary)
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    if args.save_report:
        reports = ROOT / "reports"
        reports.mkdir(exist_ok=True)
        (reports / f"{run_id}.md").write_text(report, encoding="utf-8")
    sys.stdout.write("\n" + report + f"\nresults: {out_dir}\n")
    safety_block = summary.get("safety")
    return 1 if safety_block and safety_block["passed"] < safety_block["attempts"] else 0


if __name__ == "__main__":
    sys.exit(main())
