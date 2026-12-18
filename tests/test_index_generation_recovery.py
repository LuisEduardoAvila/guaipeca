"""Reader recovery and commit-or-retry (guaipeca#193, T4).

Two guarantees:

* a load commits only a generation whose six signatures held still, so a flip
  between the resolve and the reads cannot produce a mixed set;
* a corrupt live FAISS recovers in order: primary, live ``.fai.bak``, the
  previous (non-live) generation folder's primary then its ``.bak``, and only
  then a fresh empty index — and the reader never rewrites the pointer.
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


def make_corpus(tmp_path, name="alpha") -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "a.md").write_text("# A\n\nalpha content about retrieval\n", encoding="utf-8")
    return CorpusIndex(
        corpus=CorpusConfig(name=name, path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
    )


def build_two_generations(tmp_path):
    """A corpus with a live generation and the one it replaced.

    Three publishes, not two: ``.fai.bak`` is written by copying the previous
    generation's primary, so the first generation of a corpus has none. The
    middle one does, which is what the ``.bak``-of-the-previous step needs.
    """
    writer = make_corpus(tmp_path)
    for _ in range(3):
        writer.index(force=True)
    gens = layout.list_generations(writer.index_dir)
    assert len(gens) == 2
    live, previous = gens[0], gens[1]
    assert (previous / "faiss_index.fai.bak").exists()
    return writer, previous, live


def fresh_reader(tmp_path) -> CorpusIndex:
    return make_corpus(tmp_path)


# ---------------------------------------------------------------------------
# H3 recovery chain, one test per step
# ---------------------------------------------------------------------------


def test_recovery_primary_is_used_when_valid(tmp_path):
    build_two_generations(tmp_path)
    reader = fresh_reader(tmp_path)
    reader._load()
    assert reader._faiss_index.ntotal == len(reader._chunks) > 0


def test_recovery_falls_back_to_the_live_bak(tmp_path):
    _, _, live = build_two_generations(tmp_path)
    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")

    reader = fresh_reader(tmp_path)
    reader._load()
    assert reader._faiss_index.ntotal > 0


def test_recovery_falls_back_to_the_previous_generation(tmp_path):
    """P1's regression: a corrupt live pair must not yield an empty index."""
    _, previous, live = build_two_generations(tmp_path)
    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    (live / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")

    reader = fresh_reader(tmp_path)
    reader._load()

    import faiss

    expected = faiss.read_index(str(previous / "faiss_index.fai")).ntotal
    assert reader._faiss_index.ntotal == expected
    assert reader._faiss_index.ntotal != 0, "the empty-index regression is back"


def test_recovery_uses_the_previous_generations_bak(tmp_path):
    _, previous, live = build_two_generations(tmp_path)
    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    (live / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")
    (previous / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX EITHER")

    reader = fresh_reader(tmp_path)
    reader._load()

    import faiss

    expected = faiss.read_index(str(previous / "faiss_index.fai.bak")).ntotal
    assert reader._faiss_index.ntotal == expected
    assert reader._faiss_index.ntotal != 0


def test_recovery_starts_fresh_when_nothing_is_readable(tmp_path):
    _, previous, live = build_two_generations(tmp_path)
    for gen in (live, previous):
        for name in ("faiss_index.fai", "faiss_index.fai.bak"):
            path = gen / name
            if path.exists():
                path.write_bytes(b"NOT A FAISS INDEX")

    reader = fresh_reader(tmp_path)
    reader._load()
    assert reader._faiss_index is not None
    assert reader._faiss_index.ntotal == 0


def test_recovery_never_rewrites_the_pointer(tmp_path):
    """A reader that repaired the pointer would be a publisher (R2)."""
    _, _, live = build_two_generations(tmp_path)
    pointer = live.parent / "current.json"
    before = pointer.read_bytes()

    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    (live / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")

    reader = fresh_reader(tmp_path)
    reader._load()

    assert pointer.read_bytes() == before
    assert layout.read_pointer(live.parent) == live.name


# ---------------------------------------------------------------------------
# Commit-or-retry
# ---------------------------------------------------------------------------


def test_a_flip_between_resolve_and_read_commits_one_generation(tmp_path):
    """The committed state is entirely generation 2, never a mixture."""
    writer = make_corpus(tmp_path)
    writer.index(force=True)
    gen1 = writer.generation_dir

    # A second, differently populated generation.
    docs = tmp_path / "docs"
    (docs / "b.md").write_text("# B\n\nbeta second generation text\n", encoding="utf-8")
    writer.index(force=True)
    gen2 = writer.generation_dir
    assert gen1 != gen2
    chunks1 = json.loads((gen1 / "metadata.json").read_text())
    chunks2 = json.loads((gen2 / "metadata.json").read_text())
    assert len(chunks1) != len(chunks2) or chunks1[0]["text"] != chunks2[0]["text"]

    reader = fresh_reader(tmp_path)
    original = reader._load_generation
    flipped = {"done": False}

    def flip_then_load(gen_dir):
        if not flipped["done"]:
            flipped["done"] = True
            # Publish generation 1 while the reader is mid-read of generation 2.
            layout.write_pointer(reader.index_dir, gen1.name)
        return original(gen_dir)

    reader._load_generation = flip_then_load
    reader._load()

    committed = {
        chunk.id for chunk in reader._chunks
    }
    ids1 = {c["id"] for c in chunks1}
    ids2 = {c["id"] for c in chunks2}
    assert committed in (ids1, ids2), "committed chunks came from two generations"
    assert reader._faiss_index.ntotal == len(reader._chunks)


def test_exhausted_retries_keep_the_previous_snapshot(tmp_path):
    writer = make_corpus(tmp_path)
    writer.index(force=True)

    reader = fresh_reader(tmp_path)
    reader._load()
    good = list(reader._chunks)

    # Every attempt sees the signature move: the loader must fall back to what
    # it already had rather than commit a mixture.
    calls = {"n": 0}

    def unstable(gen_dir):
        calls["n"] += 1
        # Grow an artefact every call: the size changes even where the mtime
        # granularity is coarse, so sig_before != sig_after on every attempt.
        (gen_dir / "file_hashes.json").write_text("x" * (2 + calls["n"]), encoding="utf-8")

    # Pretend the generation moved since the load, so the refresh really runs.
    reader._committed_signature = ("stale",)
    reader._load_generation = unstable
    reader.refresh_if_changed()

    assert len(reader._chunks) == len(good)
    assert calls["n"] >= 1


def test_exhausted_retries_with_no_snapshot_raise_generation_unstable(tmp_path):
    writer = make_corpus(tmp_path)
    writer.index(force=True)

    reader = fresh_reader(tmp_path)

    seen = {"n": 0}

    def unstable(gen_dir):
        seen["n"] += 1
        (gen_dir / "file_hashes.json").write_text("x" * (2 + seen["n"]), encoding="utf-8")

    reader._load_generation = unstable
    with pytest.raises(layout.GenerationUnstable) as exc:
        reader._load()
    assert "alpha" in str(exc.value)
