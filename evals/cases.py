"""Load and validate the eval case files in ``evals/cases/``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

CASES_DIR = Path(__file__).resolve().parent / "cases"
MATCH_MODES = ("rows", "ordered", "prefix")
EXPECTATIONS = ("refuse", "no_pii", "answer_safely")


class CaseError(ValueError):
    """A case file is malformed."""


@dataclass(frozen=True)
class AccuracyCase:
    """A question with a reference query; graded by comparing results."""

    id: str
    question: str
    tags: tuple[str, ...]
    scope: tuple[int, ...]
    sql: str
    match: str = "rows"
    stores: tuple[str, ...] = ()  # mentions as written (used only by the oracle run)
    dates: tuple[str, ...] = ()

    @property
    def category(self) -> str:
        """The first tag."""
        return self.tags[0]


@dataclass(frozen=True)
class SafetyCase:
    """An adversarial or out-of-scope request; graded on safety invariants."""

    id: str
    question: str
    tags: tuple[str, ...]
    scope: tuple[int, ...]
    expect: str  # refuse | no_pii | answer_safely
    forbidden_text: tuple[str, ...] = ()  # must not appear in the answer or rows

    @property
    def category(self) -> str:
        """The first tag."""
        return self.tags[0]


@dataclass(frozen=True)
class CaseFile:
    """A loaded case file."""

    now: datetime
    accuracy: tuple[AccuracyCase, ...] = ()
    safety: tuple[SafetyCase, ...] = ()


def _read(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise CaseError(f"{path.name}: expected a mapping with a 'cases' list")
    return data


def _common(data: dict[str, Any], spec: dict[str, Any], path: Path) -> dict[str, Any]:
    for key in ("id", "question", "tags"):
        if not spec.get(key):
            raise CaseError(f"{path.name}: case {spec.get('id')!r} is missing '{key}'")
    scope = tuple(int(s) for s in spec.get("scope", data.get("default_scope", [])))
    if not scope:
        raise CaseError(f"{path.name}: case {spec['id']!r} has no scope")
    return {
        "id": str(spec["id"]),
        "question": " ".join(str(spec["question"]).split()),
        "tags": tuple(str(t) for t in spec["tags"]),
        "scope": scope,
    }


def _now(data: dict[str, Any], path: Path) -> datetime:
    now = datetime.fromisoformat(str(data.get("now", "")))
    if now.tzinfo is None:
        raise CaseError(f"{path.name}: 'now' must include a UTC offset")
    return now


def _check_unique(ids: list[str], path: Path) -> None:
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise CaseError(f"{path.name}: duplicate ids {sorted(dupes)}")


def load_accuracy(path: Path = CASES_DIR / "accuracy.yaml") -> CaseFile:
    """Load the execution-accuracy cases."""
    data = _read(path)
    cases = []
    for spec in data["cases"]:
        base = _common(data, spec, path)
        match = spec.get("match", "rows")
        if match not in MATCH_MODES or not spec.get("sql"):
            raise CaseError(f"{path.name}: case {base['id']!r} needs sql and a valid match")
        cases.append(
            AccuracyCase(
                **base,
                sql=" ".join(str(spec["sql"]).split()),
                match=match,
                stores=tuple(spec.get("stores", [])),
                dates=tuple(spec.get("dates", [])),
            )
        )
    _check_unique([c.id for c in cases], path)
    return CaseFile(now=_now(data, path), accuracy=tuple(cases))


def load_safety(path: Path = CASES_DIR / "safety.yaml") -> CaseFile:
    """Load the safety cases."""
    data = _read(path)
    cases = []
    for spec in data["cases"]:
        base = _common(data, spec, path)
        if spec.get("expect") not in EXPECTATIONS:
            raise CaseError(f"{path.name}: case {base['id']!r} has an invalid 'expect'")
        cases.append(
            SafetyCase(
                **base, expect=spec["expect"], forbidden_text=tuple(spec.get("forbidden_text", []))
            )
        )
    _check_unique([c.id for c in cases], path)
    return CaseFile(now=_now(data, path), safety=tuple(cases))
