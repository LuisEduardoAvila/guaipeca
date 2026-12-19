"""The corpus generation layout (guaipeca#193, T2).

A corpus directory holds ``current.json`` (the pointer) and ``corpus.lock``;
its index artefacts live in ``gen-<id>/``. These tests pin the names, the
pointer's fail-closed reads, the atomic publish of the pointer, and the fact
that the paths the rest of the code (and the tests) use resolve into the live
generation.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from guaipeca import layout
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex


class StubEmbedder:
    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        return np.zeros((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        return np.zeros(8, dtype=np.float32)

    def clear_cache(self):
        pass


def make_corpus(tmp_path, name="alpha", *, files=("a.md",)) -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    for i, filename in enumerate(files):
        (docs / filename).write_text(
            f"# Doc {i}\n\ncontent number {i} about retrieval\n", encoding="utf-8"
        )
    return CorpusIndex(
        corpus=CorpusConfig(name=name, path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
    )


# ---------------------------------------------------------------------------
# Names and grammar
# ---------------------------------------------------------------------------


def test_generated_names_match_the_grammar():
    """1,000 names, all accepted by the reader's grammar."""
    for _ in range(1000):
        name = layout.gen_dir_name()
        assert layout.GEN_DIR_RE.match(name), name
        assert name.startswith(layout.GEN_DIR_PREFIX)


def test_names_sort_chronologically():
    """A lexicographic sort is a chronological one (fixed-width timestamp)."""
    names = [layout.gen_dir_name() for _ in range(50)]
    stamps = [name.split("-")[1] for name in names]
    assert stamps == sorted(stamps)


def test_corpus_lock_and_index_dir_do_not_move(tmp_path):
    """Q5: the lock must outlive generations, so it stays at the corpus root."""
    idx = make_corpus(tmp_path)
    assert idx.index_dir == tmp_path / "data" / "corpora" / "alpha"
    assert idx.lock_path == idx.index_dir / "corpus.lock"


# ---------------------------------------------------------------------------
# read_pointer is fail-closed, five ways
# ---------------------------------------------------------------------------


def test_missing_pointer_is_none(tmp_path):
    corpus_dir = tmp_path / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True)
    assert layout.read_pointer(corpus_dir) is None


def test_malformed_pointer_is_none(tmp_path):
    corpus_dir = tmp_path / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True)
    (corpus_dir / "gen-1").mkdir()
    (corpus_dir / "current.json").write_text("{not json", encoding="utf-8")
    assert layout.read_pointer(corpus_dir) is None


def test_wrong_version_is_none(tmp_path):
    corpus_dir = tmp_path / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True)
    (corpus_dir / "gen-1").mkdir()
    (corpus_dir / "current.json").write_text(
        json.dumps({"version": 99, "generation": "gen-1"}), encoding="utf-8"
    )
    assert layout.read_pointer(corpus_dir) is None


def test_invalid_generation_name_is_none(tmp_path):
    """A name with a separator, a parent, or uppercase is refused, not resolved."""
    corpus_dir = tmp_path / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True)
    for bad in ("../escape", "gen-../x", "Gen-1", "current.json", "gen-", "gen- a"):
        (corpus_dir / "current.json").write_text(
            json.dumps({"version": 1, "generation": bad}), encoding="utf-8"
        )
        assert layout.read_pointer(corpus_dir) is None, bad


def test_dangling_generation_is_none(tmp_path):
    corpus_dir = tmp_path / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True)
    (corpus_dir / "current.json").write_text(
        json.dumps({"version": 1, "generation": "gen-20260101t000000-1-aaaa"}),
        encoding="utf-8",
    )
    assert layout.read_pointer(corpus_dir) is None


# ---------------------------------------------------------------------------
# write_pointer is atomic
# ---------------------------------------------------------------------------


def test_interrupted_pointer_write_keeps_the_old_pointer(tmp_path, monkeypatch):
    """Killing between temp-write and replace leaves the old pointer intact."""
    corpus_dir = tmp_path / "corpora" / "alpha"
    (corpus_dir / "gen-old").mkdir(parents=True)
    (corpus_dir / "gen-new").mkdir()
    layout.write_pointer(corpus_dir, "gen-old")
    before = (corpus_dir / "current.json").read_bytes()

    def boom(src, dst):
        raise OSError("injected replace failure")

    monkeypatch.setattr(layout.os, "replace", boom)
    with pytest.raises(OSError):
        layout.write_pointer(corpus_dir, "gen-new")
    monkeypatch.undo()

    assert (corpus_dir / "current.json").read_bytes() == before
    assert json.loads(before)["generation"] == "gen-old"
    assert layout.read_pointer(corpus_dir) == "gen-old"


def test_write_pointer_records_the_generation(tmp_path):
    corpus_dir = tmp_path / "corpora" / "alpha"
    (corpus_dir / "gen-20260101t000000-1-aaaa").mkdir(parents=True)
    layout.write_pointer(corpus_dir, "gen-20260101t000000-1-aaaa")

    data = json.loads((corpus_dir / "current.json").read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["generation"] == "gen-20260101t000000-1-aaaa"
    assert isinstance(data["published_at_unix"], int)
    assert data["published_at_iso"].endswith("Z")
    assert layout.read_pointer(corpus_dir) == data["generation"]


# ---------------------------------------------------------------------------
# The paths resolve into the live generation
# ---------------------------------------------------------------------------


def test_artefact_paths_follow_the_pointer(tmp_path):
    idx = make_corpus(tmp_path)
    # No pointer yet: a target exists for a first build, but it is not the
    # corpus root (no flat layout).
    assert idx.generation_dir is None
    assert idx.faiss_path == idx.index_dir / "alpha" / "faiss_index.fai"

    idx.index(force=True)
    gen_dir = idx.generation_dir
    assert gen_dir is not None
    assert idx.faiss_path == gen_dir / "faiss_index.fai"
    assert idx.metadata_path == gen_dir / "metadata.json"
    assert idx.hashes_path == gen_dir / "file_hashes.json"
    assert idx.bm25_path == gen_dir / "bm25_index"


def test_a_full_run_publishes_one_complete_generation(tmp_path):
    idx = make_corpus(tmp_path)
    idx.index(force=True)

    corpus_dir = idx.index_dir
    top = sorted(p.name for p in corpus_dir.iterdir())
    assert "corpus.lock" in top
    assert "current.json" in top
    for flat in ("metadata.json", "faiss_index.fai", "file_hashes.json", "bm25_index"):
        assert flat not in top, f"flat artefact left at the corpus root: {flat}"

    gen_dir = layout.live_generation_dir(corpus_dir)
    assert gen_dir is not None
    assert layout.GEN_DIR_RE.match(gen_dir.name)
    contents = sorted(p.name for p in gen_dir.iterdir())
    assert "metadata.json" in contents
    assert "faiss_index.fai" in contents
    assert "faiss_index.fai.bak" in contents or len(layout.list_generations(corpus_dir)) == 1
    assert "file_hashes.json" in contents
    assert "bm25_index" in contents
    assert (gen_dir / "bm25_index" / "bm25_signature.json").exists()


def test_signature_is_still_six_entries(tmp_path):
    """H3: the arity the UI pins does not change; the paths move instead."""
    idx = make_corpus(tmp_path)
    assert idx.index_signature() == (None,) * 6

    idx.index(force=True)
    signature = idx.index_signature()
    assert len(signature) == 6
    # The first generation has no previous primary to copy, so ``.fai.bak`` is
    # legitimately absent; every other entry is present.
    assert signature[3] is not None and signature[4] is not None
    assert signature[5] is not None

    idx.index(force=True)
    assert all(part is not None for part in idx.index_signature())


def test_signature_changes_when_the_pointer_flips(tmp_path):
    idx = make_corpus(tmp_path)
    idx.index(force=True)
    first = idx.index_signature()
    idx.index(force=True)
    assert idx.index_signature() != first


def test_resolve_hashes_path_is_none_without_a_generation(tmp_path):
    assert layout.resolve_hashes_path(tmp_path / "nothing") is None


def test_list_generations_is_newest_first(tmp_path):
    corpus_dir = tmp_path / "corpora" / "alpha"
    for name in ("gen-20260101t000000-1-aaaa", "gen-20260102t000000-1-bbbb"):
        (corpus_dir / name).mkdir(parents=True)
    names = [p.name for p in layout.list_generations(corpus_dir)]
    assert names == ["gen-20260102t000000-1-bbbb", "gen-20260101t000000-1-aaaa"]
