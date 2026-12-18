"""Publishing, pruning and abandoned-folder cleanup (guaipeca#193, T3).

The publish step is one ``os.replace`` of ``current.json``; the superseded
generation survives exactly one publish; a staging folder left by a builder
that died is removed under the lock, and never without it.
"""

from __future__ import annotations

import re
from pathlib import Path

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


def make_corpus(tmp_path, name="alpha") -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    return CorpusIndex(
        corpus=CorpusConfig(name=name, path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
    )


def _artefact_names(gen_dir: Path) -> set[str]:
    return {p.name for p in gen_dir.iterdir()}


# ---------------------------------------------------------------------------
# One rename publishes; nothing else in the publish path mutates the pointer
# ---------------------------------------------------------------------------


def test_publish_path_has_exactly_one_pointer_replace(tmp_path):
    """Source-level: the only ``os.replace`` naming the pointer is the publish."""
    source = Path("src/guaipeca/index.py").read_text(encoding="utf-8")
    layout_source = Path("src/guaipeca/layout.py").read_text(encoding="utf-8")

    # The pointer is replaced in exactly one place, in layout.write_pointer.
    assert layout_source.count("os.replace(tmp, target)") == 1
    assert "POINTER_FILENAME" in layout_source
    # index.py never replaces the pointer itself; it calls the helper.
    assert "write_pointer" in source
    assert not re.search(r"os\.replace\([^\n]*current\.json", source)


def test_save_has_one_caller(tmp_path):
    """F5: ``_save`` is the single writer of a build's artefacts."""
    source = Path("src/guaipeca/index.py").read_text(encoding="utf-8")
    assert len(re.findall(r"self\._save\(\)", source)) == 1


def test_save_refuses_to_write_outside_a_build(tmp_path):
    idx = make_corpus(tmp_path)
    with pytest.raises(RuntimeError):
        idx._save()


# ---------------------------------------------------------------------------
# Retention: the live generation plus the one it replaced
# ---------------------------------------------------------------------------


def test_two_publishes_keep_at_most_two_generations(tmp_path):
    idx = make_corpus(tmp_path)
    for _ in range(3):
        result = idx.index(force=True)
        assert result["published"] is True
    assert len(layout.list_generations(idx.index_dir)) == 2


def test_the_previous_generation_is_a_complete_set(tmp_path):
    """The non-live folder must load on its own: all five artefacts agree."""
    idx = make_corpus(tmp_path)
    idx.index(force=True)
    first = idx.generation_dir
    idx.index(force=True)
    second = idx.generation_dir
    assert first != second

    names = _artefact_names(first)
    assert {"metadata.json", "faiss_index.fai",
            "file_hashes.json", "bm25_index"} <= names
    assert (first / "bm25_index" / "bm25_signature.json").exists()

    # ``.fai.bak`` needs a previous primary to copy, so the first generation of
    # a corpus cannot carry one; from the second publish on, the folder that is
    # being superseded has it (and conftest's ``_index_built`` relies on that).
    idx.index(force=True)
    middle = layout.list_generations(idx.index_dir)[1]
    assert "faiss_index.fai.bak" in _artefact_names(middle)

    # Loading the non-live folder directly yields a coherent snapshot.
    reader = make_corpus(tmp_path)
    reader._load_generation(middle)
    assert len(reader._chunks) > 0
    assert reader._faiss_index.ntotal == len(reader._chunks)
    assert reader.has_bm25_index is True


def test_force_does_not_mutate_the_previous_generation(tmp_path):
    idx = make_corpus(tmp_path)
    idx.index(force=True)
    previous = idx.generation_dir
    before = {p.name: p.read_bytes() for p in previous.rglob("*") if p.is_file()}

    idx.index(force=True)

    after = {p.name: p.read_bytes() for p in previous.rglob("*") if p.is_file()}
    assert after == before


# ---------------------------------------------------------------------------
# Pruning needs both conditions (Q4)
# ---------------------------------------------------------------------------


def test_prune_does_nothing_without_the_lock(tmp_path):
    idx = make_corpus(tmp_path)
    idx.index(force=True)
    live = idx.generation_dir
    stale = idx.index_dir / "gen-20200101t000000-1-dead"
    stale.mkdir(parents=True, exist_ok=True)
    stale.joinpath("metadata.json").write_text("[]", encoding="utf-8")

    assert idx._lock_held is False
    idx._prune(keep=live.name)

    assert stale.is_dir(), "a builder without the lock must not delete a folder"
    assert live.is_dir()


def test_prune_removes_only_non_live_folders(tmp_path):
    idx = make_corpus(tmp_path)
    idx.index(force=True)
    live = idx.generation_dir
    stale = idx.index_dir / "gen-20200101t000000-1-dead"
    stale.mkdir(parents=True, exist_ok=True)

    idx._lock_held = True
    try:
        idx._prune(keep=live.name)
    finally:
        idx._lock_held = False

    assert not stale.exists()
    assert live.is_dir()
    assert layout.read_pointer(idx.index_dir) == live.name


def test_abandoned_staging_folder_is_removed_by_the_next_build(tmp_path):
    idx = make_corpus(tmp_path)
    abandoned = idx.index_dir / (layout.STAGING_PREFIX + "gen-20200101t000000-1-dead")
    (abandoned / "bm25_index").mkdir(parents=True)
    (abandoned / "metadata.json").write_text("[]", encoding="utf-8")

    idx.index(force=True)

    assert not abandoned.exists(), "an abandoned staging folder survived a build"


def test_a_staging_folder_without_metadata_is_never_published(tmp_path):
    """Metadata last is the completion marker; the staging folder is invisible."""
    idx = make_corpus(tmp_path)
    idx.index(force=True)
    live = layout.read_pointer(idx.index_dir)

    for staging in idx.index_dir.glob(layout.STAGING_PREFIX + "*"):
        assert False, f"unexpected staging folder {staging}"

    # The published folder is reachable only through the pointer, and it has
    # the completion marker.
    gen_dir = idx.index_dir / live
    assert (gen_dir / "metadata.json").exists()
