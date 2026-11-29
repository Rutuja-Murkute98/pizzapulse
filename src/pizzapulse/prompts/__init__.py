"""Prompt files for the four LLM steps of the agent (one Markdown file per step)."""

from __future__ import annotations

from functools import cache
from pathlib import Path

PROMPT_DIR = Path(__file__).resolve().parent
PROMPT_NAMES = ("understand", "generate_sql", "repair_sql", "explain")


@cache
def load_prompt(name: str) -> str:
    """Return the prompt text for one step (cached; byte-stable for prompt caching)."""
    if name not in PROMPT_NAMES:
        raise KeyError(f"unknown prompt: {name}")
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
