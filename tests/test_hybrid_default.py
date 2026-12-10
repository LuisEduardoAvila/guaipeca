"""Integration test for the hybrid default (issue #94).

Verifies that a Searcher built from a config with no ``search:`` section
defaults to ``hybrid=True`` and actually returns BM25 hits — the behavioural
test that #67/#93 were missing.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from guaipeca.config import GuaipecaConfig
from guaipeca.search import Searcher


@pytest.fixture
def hybrid_default_config(tmp_path: Path) -> Path:
    """A minimal config with NO ``search:`` section — the dataclass default
    must apply."""
    cfg = {
        "corpora": [
            {
                "name": "test-docs",
                "path": str(tmp_path),
                "topic": "Test corpus",
                "weight": 1.0,
                "extensions": [".md"],
            }
        ],
        "upload": {"allow": ["test-docs"], "auto_index": True},
        "embedding": {
            "model": "all-MiniLM-L6-v2",
            "dimensions": 384,
            "cache_dir": str(tmp_path / "models"),
        },
        "chunking": {"max_size": 2000, "overlap": 200},
        "indexing": {"data_dir": str(tmp_path / "data"), "max_file_size": 52428800},
    }
    cfg_path = tmp_path / "hybrid-default-config.yaml"
    with open(cfg_path, "w") as f:
        yaml.dump(cfg, f)
    return cfg_path


def test_searcher_defaults_to_hybrid(hybrid_default_config):
    """A Searcher built from a config with no ``search:`` section runs
    hybrid search by default."""
    cfg = GuaipecaConfig.from_yaml(str(hybrid_default_config))
    # The dataclass default must be True.
    assert cfg.search.hybrid is True, (
        f"Expected search.hybrid to default to True, got {cfg.search.hybrid}"
    )


def test_hybrid_default_returns_bm25_hits(hybrid_default_config, embedder):
    """A Searcher built from a config with no ``search:`` section really
    runs BM25: the indexed corpus has a live BM25 retriever, and
    ``search_bm25`` retrieves the rare token "zebracorn". Those two
    assertions are the BM25 evidence; the ``result`` envelope checks below
    only confirm the #94 hybrid default and a non-empty result."""
    cfg = GuaipecaConfig.from_yaml(str(hybrid_default_config))
    searcher = Searcher(config=cfg, embedding_service=embedder)

    # Create a corpus directory with a document containing a unique token.
    doc_dir = hybrid_default_config.parent / "docs"
    doc_dir.mkdir(exist_ok=True)
    doc_path = doc_dir / "bm25-test.md"
    # Use a token that is unlikely to appear in any embedding training data.
    doc_path.write_text(
        "## BM25 Test\n\n"
        "The zebracorn unicorn flew over the moon and back.\n",
        encoding="utf-8",
    )

    # Index the corpus.
    searcher.index_corpus(corpus_name="test-docs", force=True)

    # The BM25 retriever must be live after indexing, checked through the
    # public accessor — without it the hybrid default cannot be exercised.
    corpus_idx = searcher.corpora["test-docs"]
    assert corpus_idx.has_bm25_index is True, (
        "index_corpus built no BM25 retriever (is bm25s installed?); "
        "the hybrid default cannot be exercised."
    )

    # BM25 must actually retrieve the rare token. Match on filename, not
    # summary — the summary may be the heading "BM25 Test".
    bm25_hits = corpus_idx.search_bm25("zebracorn", top_k=5)
    assert bm25_hits, (
        "search_bm25('zebracorn') returned [] on the indexed corpus; "
        "the BM25 path did not run."
    )
    assert any(h["filename"] == "bm25-test.md" for h in bm25_hits), (
        f"BM25 did not return the zebracorn document; got {[h['filename'] for h in bm25_hits]}"
    )

    # Search for the unique token and prove the sparse hits reach the fused
    # result. Dense search is stubbed out for this call so the only possible
    # source of a hit is BM25: a green run cannot be explained by the dense
    # side returning the same document, and a fusion step that calls BM25
    # but drops its list would come back empty.
    bm25_calls = []
    orig_search_bm25 = corpus_idx.search_bm25

    def _recording_search_bm25(query, top_k=5):
        hits = orig_search_bm25(query, top_k=top_k)
        bm25_calls.append((query, hits))
        return hits

    with patch.object(
        corpus_idx, "search", return_value=[]
    ) as dense_mock, patch.object(
        corpus_idx, "search_bm25", side_effect=_recording_search_bm25
    ):
        result = searcher.search("zebracorn", top_k=5)

    # The dense stub is only meaningful if the dense call actually happened.
    # If Searcher.search renames or bypasses corpus_idx.search, the patch goes
    # silent, the real dense search returns the document, and the fused
    # assertion below passes for the wrong reason — exactly the false green
    # this regression test exists to prevent.
    assert dense_mock.call_count == 1, (
        "Searcher.search did not call corpus_idx.search exactly once "
        f"(got {dense_mock.call_count}); the dense side is stubbed for this "
        "run, so this test is no longer exercising the fusion path it claims."
    )

    assert bm25_calls and bm25_calls[0][0] == "zebracorn", (
        "Hybrid fusion never consulted BM25 for the query; "
        "a green result here says nothing about the sparse path."
    )
    assert bm25_calls[0][1], (
        "Searcher.search consulted search_bm25 but got no hits back for "
        "'zebracorn'; the sparse hand-off passed an empty list to fusion."
    )

    assert "error" not in result, f"Search failed: {result['error']}"
    assert result["hybrid"] is True, (
        f"Expected hybrid=True in search result, got {result.get('hybrid')}"
    )
    # With dense stubbed to [], this hit can only come from BM25 having been
    # fused in, so it proves contribution rather than mere invocation.
    assert any(
        r.get("filename") == "bm25-test.md" for r in result["results"]
    ), (
        "Sparse-only search returned no bm25-test.md hit; the BM25 results "
        f"did not reach the fused output: {[r.get('filename') for r in result['results']]}"
    )
    # Tie the fused hit back to the recorded BM25 hit by chunk_id so the
    # contribution is proven to be the sparse result, not a filename match
    # produced some other way.
    bm25_chunk_ids = {
        h.get("chunk_id") for _, hits in bm25_calls for h in hits
    }
    assert any(r.get("chunk_id") in bm25_chunk_ids for r in result["results"]), (
        "No fused result carries a chunk_id recorded from search_bm25; "
        f"fused={[r.get('chunk_id') for r in result['results']]}, "
        f"bm25={sorted(str(c) for c in bm25_chunk_ids)}"
    )
    assert result["total"] >= 1, (
        "Expected at least one hit from BM25; got zero. "
        "The hybrid default may not be working."
    )
    # The BM25 evidence is the three checks above: a live retriever, the
    # rare-token retrieval, and the sparse-only hit in the fused result.
    # result["hybrid"] is only a config echo and total >= 1 is
    # dense-satisfiable, so neither alone proves BM25 ran.
