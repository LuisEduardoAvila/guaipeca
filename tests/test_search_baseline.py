"""C4, the checkable half: the 13 old tool objects and ``search`` unchanged.

The baseline was captured at e51e91c in a detached worktree by running three
queries over ``tests/fixtures/search-baseline-corpus`` (a repo-relative corpus
path, so a chunk id — which hashes the source path — is the same in every
checkout). The comparison is chunk ids, order and score: a change in any of
them is a regression.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.converter import Converter
from guaipeca.embedding import EmbeddingService
from guaipeca.mcp_server import TOOLS
from guaipeca.search import Searcher

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = (
    PROJECT_ROOT / "tests" / "fixtures" / "search_baseline_e51e91c.json"
)
GOLDEN_V13_PATH = (
    PROJECT_ROOT / "tests" / "fixtures" / "tools_list_golden_v13.json"
)
CORPUS = "tests/fixtures/search-baseline-corpus"

QUERIES = [
    "retention requirements for customer records",
    "quarterly consolidation close",
    "vendor onboarding procurement",
]

# The twelve keys that must remain, unchanged (note §5.5:541-542). This set is
# not "everything a row may carry": #253 adds exactly ADDED_ROW_KEYS below.
SEARCH_ROW_KEYS = {
    "chunk_id", "summary", "location", "source_path", "filename", "corpus",
    "topic", "score", "raw_score", "distance", "heading_path", "section_id",
}

# §5.5:531 makes these unconditional on every result shape. Exactly these two:
# `test_search_rows_gain_exactly_the_two_added_fields` asserts that a third
# added key fails the same predicate, so this amendment keeps its teeth.
ADDED_ROW_KEYS = {"target_id", "domains"}


@pytest.fixture(scope="module")
def embedder():
    return EmbeddingService(
        model_name="all-MiniLM-L6-v2",
        cache_dir=os.path.expanduser("~/.guaipeca/models"),
        dimensions=384,
    )


def build_searcher(tmp_path, monkeypatch, embedder) -> Searcher:
    monkeypatch.chdir(PROJECT_ROOT)
    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=CORPUS, extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(PROJECT_ROOT / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=embedder, converter=Converter()
    )
    searcher.index_corpus("alpha")
    return searcher


def test_search_is_unchanged_since_the_pin(tmp_path, monkeypatch, embedder):
    """`tools/list` gains one entry: this asserts that no existing tool's
    inputs, outputs or results change, not that the tool list is unchanged.
    """
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    assert set(baseline) == set(QUERIES)

    searcher = build_searcher(tmp_path, monkeypatch, embedder)

    for query in QUERIES:
        result = searcher.search(query, top_k=10)
        assert not result.get("error"), result
        rows = result["results"]
        expected = baseline[query]
        assert [row["chunk_id"] for row in rows] == [
            item["chunk_id"] for item in expected
        ], query
        for row, item in zip(rows, expected):
            assert row["source_path"] == item["source_path"]
            assert abs(row["score"] - item["score"]) <= 1e-6, (
                query, row["chunk_id"], row["score"], item["score"]
            )
        print(query, [(row["chunk_id"], round(row["score"], 6))
                      for row in rows])


def test_the_13_tool_objects_match_the_v13_capture_except_get_toc_description():
    """The 13 pre-existing objects equal the v13 capture field-for-field,
    except ``get_toc.description``, the one field edited under human ruling A
    of 2026-12-28."""
    captured = {
        tool["name"]: tool
        for tool in json.loads(GOLDEN_V13_PATH.read_text(encoding="utf-8"))[
            "tools"
        ]
    }
    live = {tool["name"]: tool for tool in TOOLS}
    assert len(captured) == 13
    assert set(live) - set(captured) == {"list_targets"}
    assert set(captured) - set(live) == set()
    for name, expected in captured.items():
        assert live[name] == expected, name


def test_search_rows_gain_exactly_the_two_added_fields(tmp_path, monkeypatch, embedder):
    """A call omitting the new narrowing inputs carries the twelve old keys
    plus exactly ``target_id`` and ``domains`` — no more, no fewer."""
    searcher = build_searcher(tmp_path, monkeypatch, embedder)
    # Dense-only, so the row is ``_result_dict``'s own key set: hybrid mode
    # legitimately adds ``rrf_score``, which predates this change.
    rows = searcher.search("retention", top_k=3, hybrid=False)["results"]
    assert rows
    for row in rows:
        assert set(row) == SEARCH_ROW_KEYS | ADDED_ROW_KEYS, sorted(row)
        assert SEARCH_ROW_KEYS <= set(row)
    # The amendment keeps teeth: a third added key fails the same predicate.
    mutated = dict(rows[0], unexpected_field=None)
    assert set(mutated) != SEARCH_ROW_KEYS | ADDED_ROW_KEYS
    print("search row keys:", sorted(set(rows[0])))
