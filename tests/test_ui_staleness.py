"""Index-signature and Searcher-refresh tests for the UI (#87)."""

from __future__ import annotations

from pathlib import Path

import pytest
from _ui_fakes import FakeSearcher

from guaipeca.config import GuaipecaConfig
from guaipeca.search import Searcher
from guaipeca.ui.state import IndexUnavailable, UiState


def test_index_signature_changes_on_reindex(small_indexed_corpus, tmp_path):
    searcher = small_indexed_corpus
    corpus = searcher.corpora["test-docs"]
    first = corpus.index_signature()
    assert len(first) == 6
    assert any(part is not None for part in first)

    result = searcher.index_corpus("test-docs", force=True)
    assert "error" not in result, result
    assert corpus.index_signature() != first

    # A corpus that has never been indexed is all None, not a crash.
    config = GuaipecaConfig.from_yaml(searcher.config.config_path)
    config.indexing.data_dir = str(Path(tmp_path) / "empty")
    empty = Searcher(
        config=config,
        embedding_service=searcher.embedder,
        converter=searcher.converter,
    )
    assert empty.corpora["test-docs"].index_signature() == (None,) * 6


def test_indexed_at_matches_metadata_mtime(small_indexed_corpus):
    corpus = small_indexed_corpus.corpora["test-docs"]
    assert corpus.indexed_at == int(corpus.metadata_path.stat().st_mtime)
    corpus.metadata_path.unlink()
    assert corpus.indexed_at == 0


def test_ui_sees_external_reindex(small_indexed_corpus):
    searcher = small_indexed_corpus
    config = searcher.config
    state = UiState(config, embedder=searcher.embedder, converter=searcher.converter)

    first = state.get_searcher()
    before = {
        doc["filename"]
        for doc in first.list_documents("test-docs")["documents"]
    }
    assert "small.md" in before

    doc_dir = Path(config.corpora[0].path)
    (doc_dir / "beta.md").write_text(
        "# Beta\n\n## Section\n\nBeta marker for an external reindex.\n",
        encoding="utf-8",
    )
    # A separate Searcher writes the index, the way `guaipeca index` does.
    writer = Searcher(
        config=config,
        embedding_service=searcher.embedder,
        converter=searcher.converter,
    )
    result = writer.index_corpus("test-docs")
    assert "error" not in result, result

    second = state.get_searcher()
    assert second is not first
    after = {
        doc["filename"]
        for doc in second.list_documents("test-docs")["documents"]
    }
    assert "beta.md" in after


def test_ui_does_not_rebuild_when_signatures_unchanged():
    calls = []

    def factory():
        calls.append(1)
        return FakeSearcher(corpora={})

    state = UiState(
        GuaipecaConfig(),
        embedder=object(),
        converter=object(),
        searcher_factory=factory,
    )
    first = state.get_searcher()
    for _ in range(3):
        assert state.get_searcher() is first
    assert len(calls) == 1


def test_stable_snapshot_retries_when_signature_changes(monkeypatch):
    builds = []

    def factory():
        builds.append(1)
        return FakeSearcher(corpora={})

    state = UiState(
        GuaipecaConfig(),
        embedder=object(),
        converter=object(),
        searcher_factory=factory,
    )
    values = iter(["before-1", "after-1", "stable", "stable"])
    monkeypatch.setattr(state, "signatures_for", lambda searcher: next(values))

    result = state.get_searcher()
    assert result is not None
    assert len(builds) == 2
    assert state._signatures == "stable"


def test_unstable_index_serves_previous_consistent_snapshot(monkeypatch):
    import itertools

    def factory():
        return FakeSearcher(corpora={})

    state = UiState(
        GuaipecaConfig(),
        embedder=object(),
        converter=object(),
        searcher_factory=factory,
    )
    first = state.get_searcher()

    # Make the current snapshot look stale without changing its files, then
    # make every reload unstable.
    state._signatures = "stale"
    counter = itertools.count()
    monkeypatch.setattr(state, "signatures_for", lambda searcher: next(counter))
    second = state.get_searcher()
    assert second is first


def test_unstable_first_load_raises_index_unavailable(monkeypatch):
    import itertools

    state = UiState(
        GuaipecaConfig(),
        embedder=object(),
        converter=object(),
        searcher_factory=lambda: FakeSearcher(corpora={}),
    )
    counter = itertools.count()
    monkeypatch.setattr(state, "signatures_for", lambda searcher: next(counter))
    with pytest.raises(IndexUnavailable):
        state.get_searcher()
