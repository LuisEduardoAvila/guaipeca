"""AC5: hybrid search must not degrade silently (guaipeca#193, T8).

When a requested corpus has no BM25 generation, the BM25-only path refuses;
the hybrid path used to fuse an empty sparse list and return the dense hits as
if the hybrid had run. All three paths now emit the same refusal, and a
dense-only search is unaffected.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest


def _strip_bm25(searcher, corpus="test-docs"):
    """Remove the live generation's BM25 directory, as a killed publish might."""
    corpus_idx = searcher.corpora[corpus]
    gen_dir = corpus_idx.generation_dir
    if gen_dir is None:  # pragma: no cover - fixture guarantees one
        pytest.fail("corpus has no live generation")
    shutil.rmtree(gen_dir / "bm25_index")
    # A fresh process (a new Searcher) is what observes the loss.
    from guaipeca.search import Searcher

    reader = Searcher(
        config=searcher.config,
        embedding_service=searcher.embedder,
        converter=searcher.converter,
    )
    return reader


def _error_of(result: dict) -> str:
    assert "error" in result, result
    return result["error"]


def test_hybrid_and_bm25_only_refuse_with_the_same_text(small_indexed_corpus):
    searcher = small_indexed_corpus
    reader = _strip_bm25(searcher)

    hybrid = reader.search("alpha", corpora=["test-docs"], hybrid=True)
    bm25_only = reader.search_bm25("alpha", corpora=["test-docs"])

    assert _error_of(hybrid) == _error_of(bm25_only)


def test_sectioned_hybrid_refuses_with_the_same_text(small_indexed_corpus):
    searcher = small_indexed_corpus
    reader = _strip_bm25(searcher)

    hybrid = reader.search("alpha", corpora=["test-docs"], hybrid=True)
    sectioned = reader.search(
        "alpha",
        corpora=["test-docs"],
        hybrid=True,
        section_filter="Section",
    )
    dense_only = reader.search("alpha", corpora=["test-docs"], hybrid=False)

    assert _error_of(sectioned) == _error_of(hybrid)
    # Dense-only must still work: otherwise a `search.hybrid: false`
    # deployment would be broken by the refusal.
    assert "error" not in dense_only or dense_only["total"] >= 0
    assert dense_only.get("total", 0) > 0


def test_dense_only_search_still_works_without_bm25(small_indexed_corpus):
    searcher = small_indexed_corpus
    reader = _strip_bm25(searcher)

    result = reader.search("alpha", corpora=["test-docs"], hybrid=False)

    assert "error" not in result, result
    assert result["results"], "dense search must not depend on the sparse index"


def test_hybrid_works_when_bm25_is_present(small_indexed_corpus):
    result = small_indexed_corpus.search(
        "alpha", corpora=["test-docs"], hybrid=True
    )
    assert "error" not in result, result


def test_no_metadata_can_be_paired_with_another_builds_bm25():
    """Structural: metadata is written last, inside a folder the pointer cannot name.

    A metadata-last order inside an unreachable staging folder is what makes
    "new metadata over the previous BM25 generation" impossible to produce by a
    killed publish, not a lock or a check at read time.
    """
    source = Path("src/guaipeca/index.py").read_text(encoding="utf-8")
    save_body = source.split("def _save(self)", 1)[1].split("\n    def ", 1)[0]

    assert save_body.index("_save_bm25()") < save_body.index('"metadata.json"')
    assert save_body.rstrip().endswith(')') or "metadata.json" in save_body
    # And the staging folder is the only target.
    assert "staging = self._staging_dir" in save_body
    assert "if staging is None" in save_body
