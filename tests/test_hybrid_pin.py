"""Q3: one pinned generation per corpus for the whole hybrid search.

The dense half and the BM25 half of an RRF fusion, plus the pre-flight reads
that gate them, must all come from one ``_snapshot_state()`` per corpus per
request. These tests drive a reload landing between the pre-flight read and
the hybrid loop: with the pin the results stay in the generation the request
started on; without it the loop reads the reloaded live state and returns a
different generation.
"""

from __future__ import annotations

import json

import numpy as np

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
    SearchConfig,
)
from guaipeca.search import Searcher


class StubEmbedder:
    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        return np.ones((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        return np.ones(8, dtype=np.float32)

    def clear_cache(self):
        pass


def _make_searcher(tmp_path, docs_by_corpus) -> Searcher:
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(name=name, path=str(path), extensions=[".md"])
            for name, path in docs_by_corpus.items()
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        search=SearchConfig(hybrid=True),
    )
    return Searcher(config=config, embedding_service=StubEmbedder())


def _ids(gen_dir) -> set[str]:
    return {c["id"] for c in json.loads((gen_dir / "metadata.json").read_text())}


def _results_by_corpus(result: dict) -> dict[str, set[str]]:
    got: dict[str, set[str]] = {}
    for r in result["results"]:
        got.setdefault(r["corpus"], set()).add(r["chunk_id"].split(":", 1)[1])
    return got


def test_hybrid_search_pins_one_generation_per_corpus_across_a_refresh(tmp_path):
    names = ("alpha", "beta")
    docs = {}
    for name in names:
        doc_dir = tmp_path / name
        doc_dir.mkdir()
        (doc_dir / "a.md").write_text(
            f"# GenA {name}\n\ngenone {name} marker {name}\n", encoding="utf-8"
        )
        docs[name] = doc_dir

    writer = _make_searcher(tmp_path, docs)
    for name in names:
        stats = writer.index_corpus(corpus_name=name, force=True)
        assert "error" not in stats, stats

    gen_a = {name: writer.corpora[name].generation_dir for name in names}
    ids_a = {name: _ids(gen_a[name]) for name in names}
    assert all(ids_a.values())

    # Warm the reader on generation A so its committed snapshot is A.
    reader = _make_searcher(tmp_path, docs)
    warm = reader.search("marker", top_k=10, corpora=list(names), hybrid=True)
    assert "error" not in warm, warm
    warm_ids = _results_by_corpus(warm)
    for name in names:
        assert warm_ids.get(name), f"{name} returned no results on generation A"
        assert warm_ids[name] <= ids_a[name]

    # Publish generation B for both corpora, but do not adopt it yet.
    for name in names:
        (docs[name] / "b.md").write_text(
            f"# GenB {name}\n\ngentwo {name} marker {name}\n", encoding="utf-8"
        )
    for name in names:
        stats = writer.index_corpus(corpus_name=name, force=True)
        assert "error" not in stats, stats
    gen_b = {name: writer.corpora[name].generation_dir for name in names}
    ids_b = {name: _ids(gen_b[name]) for name in names}
    for name in names:
        assert gen_b[name] != gen_a[name]
        assert ids_b[name] != ids_a[name]

    # A reload lands between the pre-flight read and the hybrid loop: the
    # embed_query hook runs after total_indexed and _missing_bm25_error, and
    # before corpus_idx.search / search_bm25. Only alpha refreshes; beta stays
    # on A, so the request spans two corpora with a refresh on one (R1: no
    # cross-corpus consistency is asserted, only coherence within each).
    refreshed = []
    original_embed_query = reader.embedder.embed_query

    def embed_query_then_refresh(query):
        if not refreshed:
            refreshed.append(True)
            assert reader.corpora["alpha"].refresh_if_changed() is True
        return original_embed_query(query)

    reader.embedder.embed_query = embed_query_then_refresh

    result = reader.search(
        "marker", top_k=10, corpora=list(names), hybrid=True
    )
    assert refreshed == [True], "the mid-request refresh did not run"
    assert "error" not in result, result

    got = _results_by_corpus(result)
    for name in names:
        assert got.get(name), f"{name} returned no results after the refresh"
        assert got[name] <= ids_a[name], (
            f"{name} results came from outside the pinned generation A: "
            f"extra={got[name] - ids_a[name]}, expected subset={ids_a[name]}"
        )
