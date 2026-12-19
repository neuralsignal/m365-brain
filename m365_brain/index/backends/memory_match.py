"""Text-search matching for `InMemoryIndexBackend`: FTS5 decoration stripped, metadata filters evaluated."""

from __future__ import annotations

from m365_brain.index.backends.base import MetadataFilter, TextQuery
from m365_brain.index.backends.filters import evaluate
from m365_brain.model import Entity

_IGNORED_FTS_TOKENS = frozenset({"and", "or", "not", "(", ")", ""})


def _search_tokens(fts: str) -> list[str]:
    """Casefolded substrings to look for, with FTS5 decoration removed.

    `TextQuery.fts` carries FTS5 syntax. A fake that took `telesc*` literally
    would match nothing for anything routed through `index/search.py`, which is
    silence rather than an error.
    """
    tokens = (token.strip('*()"').casefold() for token in fts.split())
    return [token for token in tokens if token not in _IGNORED_FTS_TOKENS]


def _metadata_matches(entity: Entity, metadata_filter: MetadataFilter) -> bool:
    value: object = entity.metadata
    for part in metadata_filter.key.split("."):
        if not isinstance(value, dict):
            return False
        value = value.get(part)
    return evaluate(value, metadata_filter)


def text_row_matches(entity: Entity, row: tuple[str, str, str], query: TextQuery) -> bool:
    if query.fts is not None:
        haystack = " ".join(row).casefold()
        if not all(token in haystack for token in _search_tokens(query.fts)):
            return False
    if query.entity_type is not None and entity.entity_type != query.entity_type:
        return False
    if query.tag is not None and query.tag not in entity.tags:
        return False
    return all(_metadata_matches(entity, f) for f in query.metadata)
