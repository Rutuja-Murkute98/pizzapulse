"""Validation for the sign-up and change-password forms (server side; the browser checks too)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,29}")
MIN_PASSWORD = 10
MAX_PASSWORD = 128
MAX_STORES = 10


@dataclass
class FormErrors:
    """Field -> message; empty means valid."""

    errors: dict[str, str] = field(default_factory=dict)

    def add(self, name: str, message: str) -> None:
        """Record the first problem for a field."""
        self.errors.setdefault(name, message)

    def __bool__(self) -> bool:
        return bool(self.errors)


def normalise_username(raw: str) -> str:
    """Usernames are case-insensitive and stored in lower case."""
    return (raw or "").strip().lower()


def check_password(
    password: str, confirm: str, username: str, errors: FormErrors, field_name: str = "password"
) -> None:
    """Basic password policy: length, not the username, typed the same twice."""
    if len(password) < MIN_PASSWORD:
        errors.add(field_name, f"Use at least {MIN_PASSWORD} characters.")
    elif len(password) > MAX_PASSWORD:
        errors.add(field_name, f"Use at most {MAX_PASSWORD} characters.")
    elif username and username in password.lower():
        errors.add(field_name, "Don't include your username in the password.")
    elif len(set(password)) < 4:
        errors.add(field_name, "That password is too easy to guess.")
    if password != confirm:
        errors.add("confirm", "The two passwords don't match.")


def parse_store_ids(raw: Iterable[str], allowed: Sequence[int]) -> list[int]:
    """Store ids from form checkboxes, keeping only real stores."""
    ids: set[int] = set()
    for value in raw:
        try:
            sid = int(value)
        except (TypeError, ValueError):
            continue
        if sid in allowed:
            ids.add(sid)
    return sorted(ids)


def validate_signup(
    username: str, display_name: str, password: str, confirm: str, store_ids: Sequence[int]
) -> FormErrors:
    """Check a sign-up form (``username`` already normalised)."""
    errors = FormErrors()
    if not USERNAME_RE.fullmatch(username):
        errors.add(
            "username",
            "3-30 characters: letters, numbers, dot, dash or underscore, "
            "starting with a letter or number.",
        )
    name = display_name.strip()
    if not 2 <= len(name) <= 60:
        errors.add("display_name", "Enter your name (2-60 characters).")
    check_password(password, confirm, username, errors)
    if not store_ids:
        errors.add("stores", "Choose at least one store you manage.")
    elif len(store_ids) > MAX_STORES:
        errors.add("stores", f"Choose at most {MAX_STORES} stores.")
    return errors
