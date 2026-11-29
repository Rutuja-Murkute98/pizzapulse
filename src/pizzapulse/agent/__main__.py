"""Ask the agent one question from the command line (developer tool; calls the Claude API).

    python -m pizzapulse.agent "How many pizzas did we sell last week?" --stores 1,2

Needs the database env vars from .env and ANTHROPIC_API_KEY (or an `ant auth login` profile).
"""

from __future__ import annotations

import argparse
import logging
import sys

from dotenv import load_dotenv

from pizzapulse.agent import create_agent
from pizzapulse.config import ConfigError, load_settings
from pizzapulse.db import StoreScope, create_readonly_pool


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; writes the answer to stdout."""
    load_dotenv()
    parser = argparse.ArgumentParser(description="Ask PizzaPulse a question.")
    parser.add_argument("question")
    parser.add_argument("--stores", default="1", help="comma-separated store ids, e.g. 1,2")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    logging.basicConfig(level=settings.log_level, format="%(levelname)s %(name)s: %(message)s")
    scope = StoreScope.of(int(s) for s in args.stores.split(","))
    with create_readonly_pool(settings.database) as pool:
        response = create_agent(settings, pool).ask(args.question, scope)
    out = [f"[{response.status}] {response.answer}"]
    if response.assumptions:
        out.append("Assumptions: " + "; ".join(response.assumptions))
    if response.sql:
        out.append(f"SQL: {response.sql}")
    if response.rows:
        out.append(" | ".join(response.columns))
        out += [" | ".join(str(v) for v in row) for row in response.rows[:20]]
    tokens = sum(u.input_tokens + u.output_tokens for u in response.usage)
    out.append(f"({len(response.usage)} LLM calls, {tokens} tokens)")
    sys.stdout.write("\n".join(out) + "\n")
    return 0 if response.status != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
