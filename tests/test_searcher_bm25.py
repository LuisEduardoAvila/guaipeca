"""Tests for Searcher.search_bm25 (issue #118)."""

from __future__ import annotations

import numpy as np

from guaipeca.chunking import Chunk
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
    SearchConfig,
)
from guaipeca.index import CorpusIndex
from guaipeca.search import MAX_QUERY_LENGTH, Searcher

DIMS = 8

QUERY = np.array([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float32)
HIGH_TEXT = "high similarity chunk"
HIGH_EMBEDDING = np.array([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float32)


class FakeEmbedder:
    """Deterministic embedder: fixed text -> unit vector map, any query -> QUERY."""

    model_name = "fake"
    dimensions = DIMS
    preprocess = False

    def __init__(self, mapping: dict[str, np.ndarray] | None = None):
        self.mapping = mapping or {HIGH_TEXT: HIGH_EMBEDDING}

    def embed_query(self, text: str) -> np.ndarray:
        return QUERY.copy()

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.vstack([self.mapping[t] for t in texts])


class FakeConverter:
    """Returns whatever the test registered for a path (no real conversion)."""

    def __init__(self):
        self.texts: dict[str, str] = {}

    def convert(self, path: str) -> str:
        return self.texts[path]


def _make_searcher(tmp_path, corpora: list[CorpusConfig], search: SearchConfig | None = None):
    config = GuaipecaConfig(
        corpora=corpora,
        chunking=ChunkingConfig(max_size=10000, overlap=0, split_on_headings=False),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data"), incremental=True),
        search=search or SearchConfig(hybrid=False),
    )
    embedder = FakeEmbedder()
    converter = FakeConverter()
    return Searcher(config=config, embedding_service=embedder, converter=converter), converter


def _add_chunk(searcher: Searcher, converter: FakeConverter, corpus: str, tmp_path,
               filename: str, text: str, embedding: np.ndarray) -> None:
    """Write a file and inject one chunk + its vector straight into the corpus index."""
    source = tmp_path / f"{corpus}-{filename}"
    source.write_text(text, encoding="utf-8")
    converter.texts[str(source)] = text

    corpus_idx: CorpusIndex = searcher.corpora[corpus]
    with corpus_idx._rwlock.write_lock():
        corpus_idx._load()
        corpus_idx._chunks.append(
            Chunk(
                id=f"c{len(corpus_idx._chunks):04d}",
                heading=text,
                text=text,
                source_path=str(source),
            )
        )
        corpus_idx._faiss_index.add(embedding.reshape(1, -1).astype(np.float32))
        corpus_idx._rebuild_stable_id_map()
        corpus_idx._rebuild_toc_metadata()
        corpus_idx._build_bm25_index(corpus_idx._chunks)


def test_bm25_rare_term_returns_right_file(tmp_path):
    """A rare token is found by BM25 even when dense misses it."""
    token_text = "zebracorn"
    searcher, converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "docs", tmp_path, "token.md", token_text, HIGH_EMBEDDING)
    result = searcher.search_bm25(token_text, top_k=5)
    assert "error" not in result
    assert result["total"] == 1
    assert result["results"][0]["summary"] == token_text


def test_bm25_corpora_filter_respected(tmp_path):
    """corpora= limits results to the named corpus."""
    searcher, converter = _make_searcher(
        tmp_path,
        [
            CorpusConfig(name="alpha", path=str(tmp_path), extensions=[".md"]),
            CorpusConfig(name="beta", path=str(tmp_path), extensions=[".md"]),
        ],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "alpha", tmp_path, "a.md", "alpha text", HIGH_EMBEDDING)
    _add_chunk(searcher, converter, "beta", tmp_path, "b.md", "beta text", HIGH_EMBEDDING)

    result = searcher.search_bm25("alpha", top_k=5, corpora=["alpha"])
    assert "error" not in result
    assert result["total"] == 1
    assert "alpha" in result["results"][0]["source_path"]


def test_bm25_top_k_respected(tmp_path):
    """top_k trims the merged result list."""
    searcher, converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    for i in range(5):
        _add_chunk(
            searcher, converter, "docs", tmp_path,
            f"doc{i}.md", f"common word {i}", HIGH_EMBEDDING,
        )
    result = searcher.search_bm25("common", top_k=2)
    assert result["total"] == 2
    assert len(result["results"]) == 2


def test_bm25_two_corpora_merge_by_weighted_score(tmp_path):
    """Results from multiple corpora are merged by score descending."""
    searcher, converter = _make_searcher(
        tmp_path,
        [
            CorpusConfig(name="heavy", path=str(tmp_path), extensions=[".md"], weight=2.0),
            CorpusConfig(name="light", path=str(tmp_path), extensions=[".md"], weight=0.5),
        ],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "heavy", tmp_path, "h.md", "shared term", HIGH_EMBEDDING)
    _add_chunk(searcher, converter, "light", tmp_path, "l.md", "shared term", HIGH_EMBEDDING)

    result = searcher.search_bm25("shared", top_k=5)
    assert result["total"] == 2
    scores = [r["score"] for r in result["results"]]
    # heavy weight 2.0 > light weight 0.5, so heavy should be first
    assert scores[0] > scores[1]


def test_bm25_no_index_gives_error_envelope(tmp_path):
    """If no corpus has a BM25 retriever, return a clear error envelope."""
    searcher, _converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    # Do NOT call _add_chunk, so there is no BM25 index.
    result = searcher.search_bm25("anything", top_k=5)
    assert result.get("error", "").startswith("No BM25 index found")
    assert result["total"] == 0


def test_bm25_partial_missing_corpus_errors(tmp_path):
    """A requested corpus with no BM25 index is an error, not a silent omission."""
    searcher, converter = _make_searcher(
        tmp_path,
        [
            CorpusConfig(name="alpha", path=str(tmp_path), extensions=[".md"]),
            CorpusConfig(name="beta", path=str(tmp_path), extensions=[".md"]),
        ],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "alpha", tmp_path, "a.md", "alpha text", HIGH_EMBEDDING)
    # beta has no chunks, so no BM25 index.

    result = searcher.search_bm25("alpha", top_k=5, corpora=["alpha", "beta"])
    assert result["total"] == 0
    assert result["results"] == []
    assert "beta" in result.get("error", "")
    assert "No BM25 index" in result.get("error", "")


def test_bm25_partial_missing_default_scope_errors(tmp_path):
    """corpora=None means all corpora, so an unindexed one is still a scope loss."""
    searcher, converter = _make_searcher(
        tmp_path,
        [
            CorpusConfig(name="alpha", path=str(tmp_path), extensions=[".md"]),
            CorpusConfig(name="beta", path=str(tmp_path), extensions=[".md"]),
        ],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "alpha", tmp_path, "a.md", "alpha text", HIGH_EMBEDDING)

    result = searcher.search_bm25("alpha", top_k=5)
    assert result["total"] == 0
    assert result["results"] == []
    assert "beta" in result.get("error", "")


def test_bm25_all_indexed_unchanged(tmp_path):
    """When every requested corpus is indexed, the success envelope is unchanged."""
    searcher, converter = _make_searcher(
        tmp_path,
        [
            CorpusConfig(name="alpha", path=str(tmp_path), extensions=[".md"]),
            CorpusConfig(name="beta", path=str(tmp_path), extensions=[".md"]),
        ],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "alpha", tmp_path, "a.md", "shared term", HIGH_EMBEDDING)
    _add_chunk(searcher, converter, "beta", tmp_path, "b.md", "shared term", HIGH_EMBEDDING)

    result = searcher.search_bm25("shared", top_k=5, corpora=["alpha", "beta"])
    assert "error" not in result
    assert result["total"] == 2


def test_has_bm25_index_uses_the_retriever_not_the_texts(tmp_path):
    """A retriever loaded from disk is usable even though corpus texts are not restored."""
    searcher, _converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    corpus_idx = searcher.corpora["docs"]
    corpus_idx._bm25_retriever = object()
    corpus_idx._bm25_corpus_texts = []

    assert corpus_idx.has_bm25_index is True


def test_bm25_validation_top_k(tmp_path):
    """top_k < 1 returns a validation error envelope."""
    searcher, _converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    result = searcher.search_bm25("q", top_k=0)
    assert result.get("error", "").startswith("top_k")


def test_bm25_validation_empty_query(tmp_path):
    """Empty query returns a validation error envelope."""
    searcher, _converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    result = searcher.search_bm25("", top_k=5)
    assert result.get("error", "").startswith("query required")


def test_bm25_validation_unknown_corpus(tmp_path):
    """Unknown corpus returns a validation error envelope."""
    searcher, _converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    result = searcher.search_bm25("q", top_k=5, corpora=["missing"])
    assert result.get("error", "").startswith("corpus not found")


def test_bm25_validation_long_query(tmp_path):
    """Over-long query returns a validation error envelope."""
    searcher, _converter = _make_searcher(
        tmp_path,
        [CorpusConfig(name="docs", path=str(tmp_path), extensions=[".md"])],
        SearchConfig(hybrid=True),
    )
    long_q = "x" * (MAX_QUERY_LENGTH + 1)
    result = searcher.search_bm25(long_q, top_k=5)
    assert result.get("error", "").startswith("Query too long")


def test_bm25_multiple_missing_corpora_all_named(tmp_path):
    """Every missing requested corpus is named, with the plural noun."""
    searcher, converter = _make_searcher(
        tmp_path,
        [
            CorpusConfig(name="alpha", path=str(tmp_path), extensions=[".md"]),
            CorpusConfig(name="beta", path=str(tmp_path), extensions=[".md"]),
            CorpusConfig(name="gamma", path=str(tmp_path), extensions=[".md"]),
        ],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "alpha", tmp_path, "a.md", "alpha text", HIGH_EMBEDDING)

    result = searcher.search_bm25("alpha", top_k=5, corpora=["alpha", "beta", "gamma"])

    assert result["total"] == 0
    assert result["results"] == []
    assert "No BM25 index for corpora" in result.get("error", "")
    assert "'beta'" in result["error"]
    assert "'gamma'" in result["error"]


def test_bm25_unrequested_missing_corpus_is_ignored(tmp_path):
    """A corpus outside the requested scope may lack an index without failing."""
    searcher, converter = _make_searcher(
        tmp_path,
        [
            CorpusConfig(name="alpha", path=str(tmp_path), extensions=[".md"]),
            CorpusConfig(name="beta", path=str(tmp_path), extensions=[".md"]),
        ],
        SearchConfig(hybrid=True),
    )
    _add_chunk(searcher, converter, "alpha", tmp_path, "a.md", "alpha text", HIGH_EMBEDDING)

    result = searcher.search_bm25("alpha", top_k=5, corpora=["alpha"])

    assert "error" not in result
    assert result["total"] == 1


def test_bm25_zero_configured_corpora_keeps_old_envelope(tmp_path):
    """No configured corpora is the original all-missing error, not a new one."""
    searcher, _converter = _make_searcher(tmp_path, [], SearchConfig(hybrid=True))

    result = searcher.search_bm25("anything", top_k=5)

    assert result["total"] == 0
    assert result["results"] == []
    assert result.get("error", "").startswith("No BM25 index found")
