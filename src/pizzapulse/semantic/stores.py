"""Match store mentions ("banjara", "Jublee Hills", "HTC") to the manager's stores.

Matching is deterministic and uses only the standard library:

1. exact alias match (after normalising case, punctuation and filler words like "store");
2. short aliases/codes (<= 4 letters, e.g. "bjh", "sec") match only as a whole word;
3. a longer alias contained in the phrase;
4. the phrase is part of a store name ("hills" -> Banjara Hills *and* Jubilee Hills: ambiguous);
5. fuzzy similarity for typos (difflib), above a threshold.

The result says which stores were found **within the manager's scope**, which mentions name a
store the manager cannot see, which are unknown, and which are ambiguous, so the agent can ask
a clarifying question instead of guessing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from pizzapulse.semantic.catalog import StoreAliases

MATCH_THRESHOLD = 0.82
AMBIGUITY_MARGIN = 0.03
_SHORT_ALIAS = 4
_FILLER = frozenset(
    {
        "the",
        "store",
        "stores",
        "outlet",
        "outlets",
        "branch",
        "shop",
        "restaurant",
        "our",
        "my",
        "dominos",
        "domino",
        "pizza",
        "hyderabad",
        "hyd",
        "location",
        "area",
        "one",
    }
)
_ALL_STORES = frozenset(
    {
        "all",
        "all stores",
        "all my stores",
        "my stores",
        "my store",
        "our store",
        "our stores",
        "every store",
        "each store",
        "both",
        "both stores",
        "all outlets",
        "my outlets",
        "overall",
        "total",
        "combined",
    }
)


@dataclass(frozen=True)
class VisibleStore:
    """A store the manager may see (read from the database under their store scope)."""

    store_id: int
    store_code: str
    store_name: str


@dataclass(frozen=True)
class StoreMatch:
    """One candidate store for a mention."""

    store_code: str
    store_name: str
    score: float
    alias: str


@dataclass(frozen=True)
class StoreResolution:
    """Outcome of resolving every store mention in a question."""

    found: tuple[VisibleStore, ...] = ()
    out_of_scope: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()
    ambiguous: tuple[tuple[str, tuple[str, ...]], ...] = ()
    all_stores: bool = False

    @property
    def ok(self) -> bool:
        """True when every mention resolved to exactly one visible store."""
        return not (self.out_of_scope or self.unknown or self.ambiguous)


def normalise(text: str) -> str:
    """Lower-case, drop apostrophes and punctuation, collapse spaces."""
    text = text.lower().replace("&", " and ").replace("'", "").replace("’", "")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def _strip_filler(text: str) -> str:
    return " ".join(t for t in text.split() if t not in _FILLER)


def is_all_stores_phrase(phrase: str) -> bool:
    """True for mentions like "all my stores" or "both" that mean the whole scope."""
    return normalise(phrase) in _ALL_STORES


_NO_MATCH = StoreMatch("", "", 0.0, "")


def _score(alias: str, phrase: str) -> float:
    if alias == phrase:
        return 1.0
    tokens = phrase.split()
    if len(alias.replace(" ", "")) <= _SHORT_ALIAS:
        return 0.98 if alias in tokens else 0.0
    if re.search(rf"\b{re.escape(alias)}\b", phrase):
        return 0.95
    alias_tokens = alias.split()
    if tokens and all(t in alias_tokens for t in tokens) and len(phrase) >= 4:
        return 0.85  # the phrase is part of this store's name
    n = len(alias_tokens)
    windows = [" ".join(tokens[i : i + n]) for i in range(max(1, len(tokens) - n + 1))]
    best = max(SequenceMatcher(None, alias, w).ratio() for w in windows)
    squashed = SequenceMatcher(None, alias.replace(" ", ""), phrase.replace(" ", "")).ratio()
    return 0.95 * max(best, squashed)


def match_store(
    phrase: str, stores: Sequence[StoreAliases], *, threshold: float = MATCH_THRESHOLD
) -> list[StoreMatch]:
    """Candidate stores for one mention, best first (one entry per store)."""
    cleaned = _strip_filler(normalise(phrase))
    if not cleaned:  # only filler words such as "the store"
        return []
    best: dict[str, StoreMatch] = {}
    for store in stores:
        for alias in store.aliases:
            alias_key = _strip_filler(normalise(alias)) or normalise(alias)
            score = _score(alias_key, cleaned)
            if score >= threshold and score > best.get(store.store_code, _NO_MATCH).score:
                best[store.store_code] = StoreMatch(store.store_code, store.name, score, alias)
    return sorted(best.values(), key=lambda m: (-m.score, m.store_name))


def alias_key(alias: str) -> str:
    """Normalised form used to compare and de-duplicate aliases."""
    key = normalise(alias)
    return _strip_filler(key) or key


def merge_aliases(
    catalog_stores: Sequence[StoreAliases], extra: Iterable[tuple[str, str, str]]
) -> list[StoreAliases]:
    """``stores.yaml`` aliases plus extra ``(store_code, store_name, alias)`` rows (admin-added)."""
    merged = {s.store_code: s for s in catalog_stores}
    order = [s.store_code for s in catalog_stores]
    for code, name, alias in extra:
        current = merged.get(code)
        if current is None:
            merged[code] = StoreAliases(code, name, (name.lower(), alias))
            order.append(code)
        elif alias not in current.aliases:
            merged[code] = StoreAliases(code, current.name, (*current.aliases, alias))
    return [merged[c] for c in order]


def check_new_alias(alias: str, store_code: str, stores: Sequence[StoreAliases]) -> str | None:
    """Why ``alias`` can't be added for ``store_code`` (a message for the admin), or None."""
    text = " ".join(alias.split())
    if not 3 <= len(text) <= 40:
        return "Nicknames must be 3 to 40 characters."
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .'&-]*", text):
        return "Use letters, numbers, spaces and . ' & - only."
    key = alias_key(text)
    if not _strip_filler(normalise(text)):
        return "That's only common words like 'store'; add something specific."
    if is_all_stores_phrase(text):
        return "That phrase already means 'all my stores'."
    for store in stores:
        for existing in (store.name, *store.aliases):
            if alias_key(existing) == key:
                if store.store_code == store_code:
                    return f"'{existing}' is already a nickname of {store.name}."
                return f"'{existing}' already refers to {store.name}."
    rivals = [
        m for m in match_store(text, stores) if m.store_code != store_code and m.score >= 0.95
    ]
    if rivals:
        return f"Too close to {rivals[0].store_name} ('{rivals[0].alias}'); it would be ambiguous."
    return None


def _with_visible(
    catalog_stores: Sequence[StoreAliases], visible: Sequence[VisibleStore]
) -> list[StoreAliases]:
    """Catalog aliases plus any visible store the catalog doesn't know yet."""
    known = {s.store_code for s in catalog_stores}
    extra = [
        StoreAliases(v.store_code, v.store_name, (v.store_name.lower(),))
        for v in visible
        if v.store_code not in known
    ]
    return [*catalog_stores, *extra]


def resolve_stores(
    mentions: Iterable[str],
    visible: Sequence[VisibleStore],
    catalog_stores: Sequence[StoreAliases],
) -> StoreResolution:
    """Resolve every store mention against the manager's visible stores."""
    candidates = _with_visible(catalog_stores, visible)
    by_code = {v.store_code: v for v in visible}
    found: dict[str, VisibleStore] = {}
    out_of_scope: list[str] = []
    unknown: list[str] = []
    ambiguous: list[tuple[str, tuple[str, ...]]] = []
    all_stores = False

    for mention in mentions:
        if not mention or not mention.strip():
            continue
        if is_all_stores_phrase(mention):
            all_stores = True
            continue
        matches = match_store(mention, candidates)
        if not matches:
            unknown.append(mention)
            continue
        top = matches[0]
        rivals = [m for m in matches[1:] if top.score - m.score <= AMBIGUITY_MARGIN]
        if rivals:
            ambiguous.append((mention, tuple(m.store_name for m in [top, *rivals])))
        elif top.store_code in by_code:
            found[top.store_code] = by_code[top.store_code]
        elif top.store_name not in out_of_scope:
            out_of_scope.append(top.store_name)

    if all_stores and not found:
        found = {v.store_code: v for v in visible}
    return StoreResolution(
        found=tuple(sorted(found.values(), key=lambda v: v.store_id)),
        out_of_scope=tuple(out_of_scope),
        unknown=tuple(unknown),
        ambiguous=tuple(ambiguous),
        all_stores=all_stores,
    )
