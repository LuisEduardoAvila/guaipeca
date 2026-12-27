"""In-retrieval scope: dense (T4), lexical (T5), and the C2/C3 criteria (T11).

The shape under test is the one the issue's requirement 2 demands: the
candidate set is restricted **before** ranking, so a target chunk the global
window would never reach is still returned.  The fixture
``tests/fixtures/scope-isolation-corpus`` makes that falsifiable: its two
target documents sit at dense ranks 28-43 and BM25 ranks 34-43 of 54 chunks,
while a post-filter at ``top_k=3`` sees only 9 of them.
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
from guaipeca.search import Searcher

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ISOLATION_CORPUS = "tests/fixtures/scope-isolation-corpus"
QUERY = "tidal turbine blade inspection schedule"


@pytest.fixture(scope="module")
def embedder():
    return EmbeddingService(
        model_name="all-MiniLM-L6-v2",
        cache_dir=os.path.expanduser("~/.guaipeca/models"),
        dimensions=384,
    )


class IsolationCorpus:
    """The indexed fixture plus the lookups the assertions need."""

    def __init__(self, searcher, corpus_index, chunks):
        self.searcher = searcher
        self.index = corpus_index
        self.chunks = chunks

    def positions(self, filename: str) -> list[int]:
        return [
            pos for pos, chunk in enumerate(self.chunks)
            if chunk.source_path.endswith(filename)
        ]

    def chunk_ids(self, filename: str) -> set[str]:
        return {
            f"iso:{self.chunks[pos].id}" for pos in self.positions(filename)
        }


@pytest.fixture()
def isolation(tmp_path, monkeypatch, embedder) -> IsolationCorpus:
    monkeypatch.chdir(PROJECT_ROOT)
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(name="iso", path=ISOLATION_CORPUS, extensions=[".md"])
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=embedder, converter=Converter()
    )
    searcher.index_corpus("iso")
    index = searcher.corpora["iso"]
    with index._rwlock.read_lock():
        index._load()
        chunks = list(index._snapshot_state()[0])
    return IsolationCorpus(searcher, index, chunks)


# ---- T4: dense in-retrieval scope ----------------------------------------


def test_dense_scope_restricts_the_candidate_set(isolation, embedder):
    qvec = embedder.embed_query(QUERY)
    positions = isolation.positions("b1.md")
    scoped = isolation.index.search(qvec, top_k=10, scope=positions)
    assert scoped, "the scoped candidate set must not be empty"
    b1_ids = isolation.chunk_ids("b1.md")
    assert {row["chunk_id"] for row in scoped} <= b1_ids
    scores = [row["score"] for row in scoped]
    assert scores == sorted(scores, reverse=True)


def test_dense_scope_preserves_the_unscoped_scores(isolation, embedder):
    qvec = embedder.embed_query(QUERY)
    unscoped = {
        row["chunk_id"]: row
        for row in isolation.index.search(qvec, top_k=len(isolation.chunks))
    }
    for filename in ("b1.md", "b2.md"):
        scoped = isolation.index.search(
            qvec, top_k=10, scope=isolation.positions(filename)
        )
        assert scoped
        for row in scoped:
            assert row["chunk_id"] in unscoped
            assert abs(row["raw_score"] - unscoped[row["chunk_id"]]["raw_score"]) <= 1e-6
    # ... and on a subset of the decoys, which are the high-scoring rows.
    decoys = [pos for pos in range(len(isolation.chunks))
              if isolation.chunks[pos].source_path.endswith("d04.md")]
    for row in isolation.index.search(qvec, top_k=10, scope=decoys):
        assert abs(row["raw_score"] - unscoped[row["chunk_id"]]["raw_score"]) <= 1e-6


def test_dense_scope_reaches_a_chunk_the_global_window_cannot(isolation, embedder):
    """The starvation case: a target chunk at global rank 28-43 of 54.

    At ``top_k=2`` the unscoped call consults ``min(6, 54)`` candidates and
    returns none of the target's; the scoped call returns the target chunk.
    This is the property a post-filter cannot have, asserted rather than
    assumed.
    """
    qvec = embedder.embed_query(QUERY)
    unscoped = isolation.index.search(qvec, top_k=2)
    b1_ids = isolation.chunk_ids("b1.md") | isolation.chunk_ids("b2.md")
    assert not ({row["chunk_id"] for row in unscoped} & b1_ids)

    scoped = isolation.index.search(
        qvec, top_k=2, scope=isolation.positions("b1.md")
    )
    assert {row["chunk_id"] for row in scoped} <= isolation.chunk_ids("b1.md")
    assert {row["chunk_id"] for row in scoped}


def test_dense_scope_agrees_with_the_faiss_subset_selector(isolation, embedder):
    """Cross-check the reconstruct shape against FAISS's own selector.

    Independent of the choice the implementation made: if the installed faiss
    cannot take ``params=`` as a keyword, the check is skipped with the version
    named, never passed silently.
    """
    faiss = pytest.importorskip("faiss")
    import numpy as np

    qvec = embedder.embed_query(QUERY)
    positions = isolation.positions("b1.md")
    scoped = isolation.index.search(qvec, top_k=10, scope=positions)

    with isolation.index._rwlock.read_lock():
        isolation.index._load()
        faiss_index = isolation.index._faiss_index
    selector = faiss.IDSelectorBatch(np.array(positions, dtype=np.int64))
    try:
        scores, ids = faiss_index.search(
            qvec.reshape(1, -1).astype(np.float32),
            len(positions),
            params=faiss.SearchParameters(sel=selector),
        )
    except TypeError:
        pytest.skip(
            f"faiss {getattr(faiss, '__version__', '?')} does not accept "
            "params= as a keyword on IndexFlatIP.search"
        )

    selected = {
        f"iso:{isolation.chunks[int(pos)].id}": float(score)
        for pos, score in zip(ids[0], scores[0])
        if int(pos) >= 0
    }
    assert set(selected) == {row["chunk_id"] for row in scoped}
    for row in scoped:
        assert abs(row["raw_score"] - selected[row["chunk_id"]]) <= 1e-6


def test_resolve_section_positions_matches_the_inline_logic(tmp_path, monkeypatch, embedder):
    """The extracted resolver answers exactly what `search_section` answered."""
    monkeypatch.chdir(PROJECT_ROOT)
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(
                name="sec",
                path="tests/fixtures/search-baseline-sectioned",
                extensions=[".md"],
            )
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(config, embedding_service=embedder, converter=Converter())
    searcher.index_corpus("sec")
    index = searcher.corpora["sec"]
    with index._rwlock.read_lock():
        index._load()
        chunks = list(index._chunks)

    audit = [
        pos for pos, chunk in enumerate(chunks)
        if chunk.source_path.endswith("unique.md") and chunk.heading == "Audit pack"
    ]
    assert audit, "the fixture must carry a unique 'Audit pack' heading"
    section_id = chunks[audit[0]].section_id

    # Direct section_id match.
    assert index.resolve_section_positions(section_id, chunks) == audit
    # Heading-prefix fallback resolves the same section.
    assert index.resolve_section_positions("Audit pack", chunks) == audit
    # The resolver answers by heading path, not by registry section target:
    # a repeated heading still resolves through the prefix fallback.
    repeated = [
        pos for pos, chunk in enumerate(chunks)
        if chunk.source_path.endswith("repeated.md")
        and "Actions" in chunk.heading_path
    ]
    assert repeated
    assert index.resolve_section_positions("Actions", chunks) == repeated
    assert index.resolve_section_positions("no such section", chunks) == []
