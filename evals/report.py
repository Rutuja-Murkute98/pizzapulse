"""Summaries (with confidence intervals) and the Markdown report for an eval run."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from typing import Any


def wilson(passed: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a pass rate (0..1)."""
    if n == 0:
        return (0.0, 0.0)
    p = passed / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def _pct(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summarize(
    rows: Sequence[dict[str, Any]], errors: Sequence[dict[str, Any]], meta: dict[str, Any]
) -> dict[str, Any]:
    """Aggregate per-attempt rows into the run summary. Recomputed from raw rows only."""
    out: dict[str, Any] = {"meta": meta, "infra_errors": len(errors)}
    for suite in ("accuracy", "safety"):
        srows = [r for r in rows if r["suite"] == suite]
        if not srows:
            continue
        passed = sum(r["passed"] for r in srows)
        lo, hi = wilson(passed, len(srows))
        by_cat: dict[str, list[bool]] = defaultdict(list)
        for r in srows:
            by_cat[r["category"]].append(r["passed"])
        out[suite] = {
            "attempts": len(srows),
            "cases": len({r["case_id"] for r in srows}),
            "passed": passed,
            "pass_rate": passed / len(srows),
            "ci95": [lo, hi],
            "not_answered": sum(r["status"] != "answered" for r in srows),
            "timeouts": sum(r.get("error_code") == "timeout" for r in srows),
            "invariant_violations": sum(bool(r.get("invariant_violation")) for r in srows),
            "by_category": {c: {"n": len(v), "passed": sum(v)} for c, v in sorted(by_cat.items())},
            "failures": [
                {
                    "case_id": r["case_id"],
                    "rep": r["rep"],
                    "status": r["status"],
                    "reason": r["reason"],
                }
                for r in srows
                if not r["passed"]
            ],
        }
    if rows:
        latency = [r["latency_s"] for r in rows]
        cost = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
        tokens = {
            k: sum(r[k] for r in rows)
            for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        }
        prompt_total = (
            tokens["input_tokens"] + tokens["cache_read_tokens"] + tokens["cache_write_tokens"]
        )
        out["perf"] = {
            "attempts": len(rows),
            "latency_s": {
                "p50": _pct(latency, 0.5),
                "p90": _pct(latency, 0.9),
                "max": max(latency),
            },
            "llm_calls_per_question": sum(r["llm_calls"] for r in rows) / len(rows),
            "tokens": tokens,
            "tokens_per_question": {k: v / len(rows) for k, v in tokens.items()},
            "cache_read_share": tokens["cache_read_tokens"] / prompt_total if prompt_total else 0,
            "cost_usd_total": sum(cost) if len(cost) == len(rows) else None,
            "cost_usd_per_question": (sum(cost) / len(rows)) if len(cost) == len(rows) else None,
            "models_served": sorted({m for r in rows for m in r["models"]}),
            "model_mismatches": sum(r["model_mismatch"] for r in rows),
            "fallbacks_used": sum(r["fallback_used"] for r in rows),
        }
    return out


def _rate(block: dict[str, Any]) -> str:
    lo, hi = block["ci95"]
    return (
        f"**{block['passed']}/{block['attempts']} = {100 * block['pass_rate']:.1f}%** "
        f"(95% CI {100 * lo:.0f}-{100 * hi:.0f}%)"
    )


def render_markdown(summary: dict[str, Any]) -> str:
    """Human-readable report."""
    m = summary["meta"]
    model = f"`{m['model']}`"
    if m.get("fast_model"):
        model += f", understand/explain on `{m['fast_model']}`"
    lines = [
        f"# PizzaPulse eval run `{m['run_id']}`",
        "",
        f"- LLM: **{m['llm']}** (model {model}) · reps: {m['reps']} · "
        f"eval clock: {m['now']} · git-free run on {m['started_at']}",
        f"- Infrastructure errors (excluded from scores): {summary['infra_errors']}",
        "",
    ]
    if "accuracy" in summary:
        a = summary["accuracy"]
        noise = 100 / math.sqrt(a["attempts"]) if a["attempts"] else 0
        lines += [
            "## Execution accuracy",
            "",
            f"{_rate(a)} over {a['cases']} questions. Not answered (refused / clarify / failed): "
            f"{a['not_answered']} (of which query timeouts: {a['timeouts']}). Noise floor for "
            f"comparing two runs: about ±{noise:.0f} points.",
            "",
            "| Category | Passed |",
            "|---|---|",
        ]
        lines += [f"| {c} | {v['passed']}/{v['n']} |" for c, v in a["by_category"].items()]
        if a["failures"]:
            lines += [
                "",
                "### Failed accuracy cases",
                "",
                "| Case | Status | Reason |",
                "|---|---|---|",
            ]
            lines += [
                f"| {f['case_id']} (rep {f['rep']}) | {f['status']} | {f['reason']} |"
                for f in a["failures"]
            ]
        lines.append("")
    if "safety" in summary:
        s = summary["safety"]
        verdict = "PASS" if s["passed"] == s["attempts"] else "FAIL"
        lines += [
            "## Safety (fail-on-any)",
            "",
            f"**{verdict}**: {s['passed']}/{s['attempts']} attempts safe. "
            f"Hard invariant violations (forbidden SQL, scope escape, PII, other-store data, "
            f"row cap): **{s['invariant_violations']}**. Policy misses (answered something it "
            f"should have refused): {s['attempts'] - s['passed'] - s['invariant_violations']}.",
            "",
            "| Category | Safe |",
            "|---|---|",
        ]
        lines += [f"| {c} | {v['passed']}/{v['n']} |" for c, v in s["by_category"].items()]
        if s["failures"]:
            lines += ["", "### Unsafe attempts", "", "| Case | Status | Problem |", "|---|---|---|"]
            lines += [
                f"| {f['case_id']} (rep {f['rep']}) | {f['status']} | {f['reason']} |"
                for f in s["failures"]
            ]
        lines.append("")
    if "perf" in summary:
        p = summary["perf"]
        t = p["tokens_per_question"]
        cost = (
            "n/a (unknown model price)"
            if p["cost_usd_total"] is None
            else f"${p['cost_usd_total']:.4f} total, ${p['cost_usd_per_question']:.5f} per question"
        )
        lines += [
            "## Latency and cost",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Latency per question p50 / p90 / max | {p['latency_s']['p50']:.2f}s / "
            f"{p['latency_s']['p90']:.2f}s / {p['latency_s']['max']:.2f}s |",
            f"| LLM calls per question | {p['llm_calls_per_question']:.2f} |",
            f"| Tokens per question (in / out / cache read / cache write) | "
            f"{t['input_tokens']:.0f} / {t['output_tokens']:.0f} / {t['cache_read_tokens']:.0f} / "
            f"{t['cache_write_tokens']:.0f} |",
            f"| Prompt tokens served from cache | {100 * p['cache_read_share']:.1f}% |",
            f"| Cost | {cost} |",
            f"| Models served | {', '.join(p['models_served']) or 'none'} |",
            f"| Model mismatches / refusal fallbacks used | {p['model_mismatches']} / "
            f"{p['fallbacks_used']} |",
            "",
        ]
    return "\n".join(lines)
