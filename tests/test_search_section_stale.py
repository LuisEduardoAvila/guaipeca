"""search_section must fill top_k with valid hits (CR-6, guaipeca#68).

search_section used to slice the ranked positions to ``top_k`` *before* dropping
chunks whose source file no longer exists, so every stale candidate shrank the
result set below ``top_k``. ``search()`` already iterates the whole ranked list
and stops once ``top_k`` valid hits are collected; search_section must do the
same.

Deterministic: a fake embedder supplies the dimension, and each chunk's vector
is a scalar multiple of the query vector, so the cosine score of chunk i is
exactly its stored scalar.
"""

from __future__ import annotations

import numpy as np
import pytest

from guaipeca.chunking import Chunk
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex

DIM = 8


class FakeEmbedder:
    """Only supplies dimensions; no embedding happens in these tests."""

    dimensions = DIM
    preprocess = False

    def embed(self, texts):
        raise AssertionError("search_section must not embed")

    def embed_query(self, text):
        raise AssertionError("search_section must not embed")


@pytest.fixture
def stale_section(tmp_path):
    """Six chunks in one section; the three best-scoring ones are stale.

    Scores descend with the chunk index (1.0 down to 0.5), so the top of the
    ranked list is exactly the three removed sources. A correct implementation
    walks past them and keeps the three valid chunks; the old one sliced first
    and returned two.
    """
    idx = CorpusIndex(
        corpus=CorpusConfig(name="stale", path=str(tmp_path), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=FakeEmbedder(),
    )

    import faiss

    idx._faiss_index = faiss.IndexFlatIP(DIM)
    chunks = []
    vectors = []
    paths = []
    for i in range(6):
        source = tmp_path / f"doc{i}.md"
        source.write_text(f"text {i}", encoding="utf-8")
        paths.append(source)
        chunks.append(
            Chunk(
                id=f"chunk-{i}",
                heading=f"Sec entry {i}",
                text=f"text {i}",
                source_path=str(source),
                char_offset=i,
                heading_path=["Sec"],
                section_id="sec",
            )
        )
        vector = np.zeros(DIM, dtype=np.float32)
        vector[0] = 1.0 - i * 0.1  # score of chunk i against the query below
        vectors.append(vector)

    idx._faiss_index.add(np.vstack(vectors))
    idx._chunks = chunks
    idx._rebuild_stable_id_map()
    idx._rebuild_toc_metadata()
    idx._loaded = True

    # Remove the three highest-scoring sources.
    for source in paths[:3]:
        source.unlink()

    query = np.zeros(DIM, dtype=np.float32)
    query[0] = 1.0
    return idx, query


def test_search_section_keeps_collecting_past_stale_hits(stale_section):
    idx, query = stale_section
    results = idx.search_section(query, section_filter="sec", top_k=5)
    assert len(results) == 3, (
        f"expected the 3 valid chunks, got {len(results)}; stale candidates "
        "must be skipped without consuming a top_k slot"
    )
    assert {r["chunk_id"] for r in results} == {"stale:chunk-3", "stale:chunk-4", "stale:chunk-5"}


def test_search_section_respects_small_top_k(stale_section):
    idx, query = stale_section
    results = idx.search_section(query, section_filter="sec", top_k=2)
    assert len(results) == 2
    # The two best *valid* hits, not two stale ones.
    assert [r["chunk_id"] for r in results] == ["stale:chunk-3", "stale:chunk-4"]
