"""SQL-level guarantees of the write path.

Three of these are invisible above the adapter and each was a real defect
somewhere: the cascade depends on a pragma that SQLite defaults off, the resolve
count means "resolved" rather than "attempted", and the text index has to carry
the document body or prose-only files are unsearchable.
"""

from __future__ import annotations

import json

from m365_brain.index.backends import sqlite_write as write
from tests.unit.index.conftest import a_relation, an_entity, an_observation


def rows(backend, sql: str, params: tuple = ()) -> list:
    with backend.connect(readonly=True) as conn:
        return conn.execute(sql, params).fetchall()


def test_cascade_delete_removes_children(sqlite_backend):
    sqlite_backend.upsert_entities(
        [
            an_entity(
                observations=[an_observation("Role", "Engineer")],
                relations=[a_relation("knows", "Other")],
            )
        ]
    )
    sqlite_backend.delete_entities(["corpus/note.md"])
    assert rows(sqlite_backend, "SELECT * FROM observation") == []
    assert rows(sqlite_backend, "SELECT * FROM relation") == []


def test_reupsert_replaces_children_rather_than_appending(sqlite_backend):
    sqlite_backend.upsert_entities([an_entity(observations=[an_observation("Role", "Engineer")])])
    sqlite_backend.upsert_entities([an_entity(observations=[an_observation("Role", "Analyst")])])
    stored = rows(sqlite_backend, "SELECT content FROM observation")
    assert [r["content"] for r in stored] == ["Analyst"]


def test_duplicate_edges_are_collapsed_by_the_unique_constraint(sqlite_backend):
    duplicate = [a_relation("knows", "Other"), a_relation("knows", "Other")]
    sqlite_backend.upsert_entities([an_entity(relations=duplicate)])
    assert len(rows(sqlite_backend, "SELECT * FROM relation")) == 1


def test_tags_aliases_and_metadata_are_stored_as_json(sqlite_backend):
    sqlite_backend.upsert_entities([an_entity(tags=["a", "b"], aliases=["Al"], metadata={"priority": "3"})])
    row = rows(sqlite_backend, "SELECT tags, aliases, metadata FROM entity")[0]
    assert json.loads(row["tags"]) == ["a", "b"]
    assert json.loads(row["aliases"]) == ["Al"]
    assert json.loads(row["metadata"]) == {"priority": "3"}


def test_empty_collections_are_stored_as_null(sqlite_backend):
    sqlite_backend.upsert_entities([an_entity()])
    row = rows(sqlite_backend, "SELECT tags, aliases, metadata FROM entity")[0]
    assert row["tags"] is None
    assert row["aliases"] is None
    assert row["metadata"] is None


def test_resolve_counts_resolutions_not_attempts(sqlite_backend):
    """The UPDATE touches every unresolved row, including the ones it cannot
    resolve. Its rowcount would report two here; only one edge found a target."""
    sqlite_backend.upsert_entities(
        [
            an_entity(
                key="corpus/a.md",
                permalink="a",
                title="A",
                relations=[a_relation("knows", "B"), a_relation("knows", "Ghost")],
            ),
            an_entity(key="corpus/b.md", permalink="b", title="B"),
        ]
    )
    assert sqlite_backend.resolve_relations() == 1


def test_resolve_is_idempotent(sqlite_backend):
    sqlite_backend.upsert_entities(
        [
            an_entity(key="corpus/a.md", permalink="a", title="A", relations=[a_relation("knows", "B")]),
            an_entity(key="corpus/b.md", permalink="b", title="B"),
        ]
    )
    assert sqlite_backend.resolve_relations() == 1
    assert sqlite_backend.resolve_relations() == 0


def test_resolve_matches_a_permalink(sqlite_backend):
    sqlite_backend.upsert_entities(
        [
            an_entity(key="corpus/a.md", permalink="a", title="A", relations=[a_relation("knows", "b")]),
            an_entity(key="corpus/b.md", permalink="b", title="B"),
        ]
    )
    assert sqlite_backend.resolve_relations() == 1


def test_text_index_carries_the_body_of_a_prose_only_file(sqlite_backend):
    """A file with no observation lines still has to be findable."""
    sqlite_backend.upsert_entities([an_entity(content="Note\nan entirely prose document")])
    sqlite_backend.rebuild_text_index()
    row = rows(sqlite_backend, "SELECT content FROM search_index")[0]
    assert "entirely prose document" in row["content"]


def test_text_index_carries_observations_and_body_together(sqlite_backend):
    sqlite_backend.upsert_entities(
        [an_entity(observations=[an_observation("Role", "Engineer")], content="Note\nprose")]
    )
    sqlite_backend.rebuild_text_index()
    content = rows(sqlite_backend, "SELECT content FROM search_index")[0]["content"]
    assert "Role: Engineer" in content
    assert "prose" in content


def test_rebuild_replaces_rather_than_appends(sqlite_backend):
    sqlite_backend.upsert_entities([an_entity()])
    sqlite_backend.rebuild_text_index()
    sqlite_backend.rebuild_text_index()
    assert len(rows(sqlite_backend, "SELECT * FROM search_index")) == 1


def test_delete_of_nothing_is_not_a_query(sqlite_backend):
    assert sqlite_backend.delete_entities([]) == 0


def _scans_per_row(conn, sql: str) -> list[str]:
    """Plan lines that scan a table inside a correlated subquery, i.e. once per outer row."""
    plan = conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
    parents = {row["id"]: row["parent"] for row in plan}
    correlated = {row["id"] for row in plan if row["detail"].startswith("CORRELATED")}

    def under_correlated(node: int) -> bool:
        while node:
            if node in correlated:
                return True
            node = parents.get(node, 0)
        return False

    return [row["detail"] for row in plan if row["detail"].startswith("SCAN") and under_correlated(row["parent"])]


def test_resolve_does_not_scan_entities_once_per_unresolved_edge(sqlite_backend):
    """Every index run retries every unresolved edge. A per-edge scan of
    `entity` costs unresolved x entities row reads: 183 s per run on a
    43k-entity index with 3.5k edges that never resolve."""
    sqlite_backend.upsert_entities(
        [an_entity(key="corpus/a.md", permalink="a", title="A", relations=[a_relation("knows", "Ghost")])]
    )
    statements: list[str] = []
    with sqlite_backend.connect(readonly=False) as conn:
        conn.set_trace_callback(statements.append)
        write.resolve_relations(conn)

    # Replay so each statement is planned against the state it actually ran in.
    with sqlite_backend.connect(readonly=False) as replay:
        replay.isolation_level = None
        replay.execute("BEGIN")
        for sql in statements:
            if sql.split()[0].upper() in {"BEGIN", "COMMIT"}:
                continue
            assert _scans_per_row(replay, sql) == [], sql
            replay.execute(sql)
        replay.execute("ROLLBACK")


def test_resolve_prefers_the_lowest_entity_id_on_a_name_clash(sqlite_backend):
    sqlite_backend.upsert_entities(
        [
            an_entity(key="corpus/a.md", permalink="a", title="A", relations=[a_relation("knows", "Bee")]),
            an_entity(key="corpus/b.md", permalink="b", title="Bee"),
            an_entity(key="corpus/c.md", permalink="c", title="C", aliases=["Bee"]),
        ]
    )
    sqlite_backend.resolve_relations()
    ids = sqlite_backend.indexed_files()
    edge = rows(sqlite_backend, "SELECT to_entity_id FROM relation")[0]
    assert edge["to_entity_id"] == ids["corpus/b.md"].entity_id


def _fts_rows(backend) -> list[tuple]:
    sql = "SELECT rowid, title, content, tags, type, file_path, permalink FROM search_index ORDER BY rowid"
    return [tuple(r) for r in rows(backend, sql)]


def _corpus():
    return [
        an_entity(
            key=f"corpus/{name}.md",
            file_path=f"{name}.md",
            permalink=name,
            title=name.upper(),
            tags=["t1"],
            observations=[an_observation("Role", f"{name} engineer")],
            content=f"{name} body",
        )
        for name in ("a", "b", "c")
    ]


def test_refresh_leaves_unchanged_rows_untouched(sqlite_backend):
    """The index step used to rewrite every FTS row (20.7 s on 43,683 entities)
    to pick up a handful of changed files."""
    sqlite_backend.upsert_entities(_corpus())
    sqlite_backend.rebuild_text_index()
    with sqlite_backend.connect(readonly=False) as conn:
        conn.execute("UPDATE search_index SET content = 'sentinel' WHERE title = 'B'")
    changed = an_entity(key="corpus/a.md", file_path="a.md", permalink="a", title="A", content="a new body")
    sqlite_backend.upsert_entities([changed])
    sqlite_backend.refresh_text_index(["corpus/a.md"])
    by_title = {r["title"]: r["content"] for r in rows(sqlite_backend, "SELECT title, content FROM search_index")}
    assert by_title["B"] == "sentinel"
    assert "a new body" in by_title["A"]


def test_refresh_of_an_update_and_a_new_entity_equals_a_full_rebuild(sqlite_backend):
    sqlite_backend.upsert_entities(_corpus())
    sqlite_backend.rebuild_text_index()
    updated = an_entity(
        key="corpus/b.md",
        file_path="b.md",
        permalink="b",
        title="B2",
        tags=["t2"],
        observations=[an_observation("Role", "analyst")],
        content="b changed",
    )
    added = an_entity(key="corpus/d.md", file_path="d.md", permalink="d", title="D", content="d body")
    sqlite_backend.upsert_entities([updated, added])
    sqlite_backend.refresh_text_index(["corpus/b.md", "corpus/d.md"])
    incremental = _fts_rows(sqlite_backend)
    sqlite_backend.rebuild_text_index()
    assert incremental == _fts_rows(sqlite_backend)
    assert [r[1] for r in incremental] == ["A", "B2", "C", "D"]


def test_refresh_drops_the_rows_of_deleted_entities(sqlite_backend):
    sqlite_backend.upsert_entities(_corpus())
    sqlite_backend.rebuild_text_index()
    sqlite_backend.delete_entities(["corpus/b.md"])
    sqlite_backend.refresh_text_index([])
    incremental = _fts_rows(sqlite_backend)
    sqlite_backend.rebuild_text_index()
    assert incremental == _fts_rows(sqlite_backend)
    assert [r[1] for r in incremental] == ["A", "C"]


def test_refresh_does_not_leave_a_stale_match_for_replaced_text(sqlite_backend):
    sqlite_backend.upsert_entities([an_entity(content="oldtoken here")])
    sqlite_backend.rebuild_text_index()
    sqlite_backend.upsert_entities([an_entity(content="newtoken here")])
    sqlite_backend.refresh_text_index(["corpus/note.md"])
    assert rows(sqlite_backend, "SELECT rowid FROM search_index WHERE search_index MATCH 'oldtoken'") == []
    assert len(rows(sqlite_backend, "SELECT rowid FROM search_index WHERE search_index MATCH 'newtoken'")) == 1


def test_refresh_adds_an_entity_whose_fts_row_is_missing(sqlite_backend):
    sqlite_backend.upsert_entities(_corpus())
    sqlite_backend.refresh_text_index([])
    assert [r[1] for r in _fts_rows(sqlite_backend)] == ["A", "B", "C"]
