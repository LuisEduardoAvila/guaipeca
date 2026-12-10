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
    runs BM25. The indexed corpus has a live BM25 retriever and
    ``search_bm25`` retrieves the rare token "zebracorn"; then, with dense
    search stubbed to an empty list, the fused result still contains the
    document, so the sparse hits must have reached fusion. The remaining
    ``result`` envelope check only confirms the #94 hybrid default:
    ``result["hybrid"]`` is a config echo, not evidence that BM25 ran."""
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
    index_stats = searcher.index_corpus(corpus_name="test-docs", force=True)

    # BM25 must actually retrieve the rare token. Call search_bm25 before
    # reading has_bm25_index: search_bm25 loads the corpus under the read
    # lock, the precondition has_bm25_index documents, so a False below means
    # the retriever was never built rather than merely not loaded yet.
    corpus_idx = searcher.corpora["test-docs"]
    bm25_hits = corpus_idx.search_bm25("zebracorn", top_k=5)

    assert corpus_idx.has_bm25_index is True, (
        "index_corpus built no BM25 retriever after load (is bm25s "
        "installed?); the hybrid default cannot be exercised. "
        f"index_corpus stats: {index_stats}"
    )
    assert bm25_hits, (
        "search_bm25('zebracorn') returned [] on the indexed corpus; "
        "the BM25 path did not run."
    )
    # Match on filename, not summary — the summary may be the heading
    # "BM25 Test". Use .get so a hit that lost the key reports its keys
    # instead of raising KeyError from inside the assertion.
    assert any(h.get("filename") == "bm25-test.md" for h in bm25_hits), (
        "BM25 did not return the zebracorn document; "
        f"hit keys: {[sorted(h) for h in bm25_hits]}"
    )

    # Search for the unique token and prove the sparse hits reach the fused
    # result. Dense search is stubbed to [] and _rrf_fuse is wrapped so we can
    # assert what fusion actually received: the only possible source of a hit
    # is then BM25, and a fusion step that calls BM25 but drops its list would
    # come back empty.
    fused_inputs = []
    orig_rrf_fuse = searcher._rrf_fuse

    def _recording_rrf_fuse(dense_results, sparse_results, *args, **kwargs):
        fused_inputs.append((dense_results, sparse_results))
        return orig_rrf_fuse(dense_results, sparse_results, *args, **kwargs)

    with patch.object(corpus_idx, "search", return_value=[]), patch.object(
        searcher, "_rrf_fuse", side_effect=_recording_rrf_fuse
    ):
        result = searcher.search("zebracorn", top_k=5)

    assert fused_inputs, (
        "Searcher.search never reached _rrf_fuse; the hybrid fusion path "
        "was not exercised."
    )
    assert all(dense == [] for dense, _ in fused_inputs), (
        "RRF received dense hits despite the stubbed dense search; a fused "
        "hit below could come from dense rather than BM25: "
        f"{[dense for dense, _ in fused_inputs]}"
    )
    assert any(sparse for _, sparse in fused_inputs), (
        "RRF received no BM25 hits for 'zebracorn'; the sparse hand-off to "
        "fusion was empty."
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
    # The BM25 evidence is the direct rare-token retrieval above and the
    # sparse-only hit in the fused result. result["hybrid"] is only a config
    # echo, so it proves nothing about whether BM25 ran.
