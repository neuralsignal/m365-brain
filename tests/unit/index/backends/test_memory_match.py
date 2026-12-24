"""Matching rules of the in-memory text search."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from m365_brain.index.backends.base import MetadataFilter, TextQuery
from m365_brain.index.backends.memory_match import text_row_matches

ENTITY = SimpleNamespace(entity_type="note", tags=["a"], metadata={"k": {"n": "5"}})
ROW = ("Telescope", "mirror alignment", "optics")


def a_query(**overrides) -> TextQuery:
    fields = {
        "fts": None,
        "entity_type": None,
        "tag": None,
        "metadata": (),
        "archived": None,
        "page": 1,
        "page_size": 10,
    }
    return TextQuery(**{**fields, **overrides})


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"fts": "telesc*"}, True),
        ({"fts": '"mirror" AND optics'}, True),
        ({"fts": "mirror lens"}, False),
        ({"entity_type": "note"}, True),
        ({"entity_type": "memo"}, False),
        ({"tag": "a"}, True),
        ({"tag": "b"}, False),
        ({"metadata": (MetadataFilter(key="k.n", op="gte", values=(3.0,)),)}, True),
        ({"metadata": (MetadataFilter(key="k.n.x", op="eq", values=("5",)),)}, False),
    ],
)
def test_text_row_matches(overrides, expected):
    assert text_row_matches(ENTITY, ROW, a_query(**overrides)) is expected
