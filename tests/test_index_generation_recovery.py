"""Reader recovery and commit-or-retry (guaipeca#193, T4; guaipeca#200).

Three guarantees:

* a load commits only a generation whose six signatures held still, so a flip
  between the resolve and the reads cannot produce a mixed set;
* the loader accepts only the live generation's own ``faiss_index.fai``: a
  corrupt or missing primary is never substituted from ``.fai.bak`` or the
  previous generation folder (both are other builds), so the generation is
  refused and the existing whole-snapshot / ``GenerationUnstable`` chain takes
  over;
* the reader never rewrites the pointer.
"""

from __future__ import annotations

import hashlib
import json

import numpy as np
import pytest

from guaipeca import layout
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import _STABLE_ATTEMPTS, CorpusIndex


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


class ContentEmbedder:
    """Deterministic vector derived from the text, so text changes move vectors."""

    dimensions = 8
    model_name = "content-stub"
    preprocess = False

    @staticmethod
    def _vector(text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [digest[i] / 255.0 for i in range(ContentEmbedder.dimensions)]

    def embed(self, texts):
        return np.array([self._vector(t) for t in texts], dtype=np.float32)

    def embed_query(self, text):
        return np.array(self._vector(text), dtype=np.float32)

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


def make_content_corpus(base, text, name="alpha") -> CorpusIndex:
    docs = base / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "a.md").write_text(text, encoding="utf-8")
    return content_reader(base, name=name)


def content_reader(base, name="alpha") -> CorpusIndex:
    return CorpusIndex(
        corpus=CorpusConfig(name=name, path=str(base / "docs"), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(base / "data")),
        embedding_service=ContentEmbedder(),
    )


TEXT_ALPHA = "# A\n\nALPHA content about the first generation\n"
TEXT_BETA = "# A\n\nBETA content about the second generation\n"
TEXT_GAMMA = "# A\n\nGAMMA content about the third generation\n"


def faiss_vectors(path) -> np.ndarray:
    """The vectors stored in a FAISS file, row by row."""
    import faiss

    index = faiss.read_index(str(path))
    return np.array(index.reconstruct_n(0, index.ntotal), dtype=np.float32)


def expected_vectors(gen_dir, embedder) -> np.ndarray:
    """The vectors the generation's metadata chunk texts currently embed to."""
    metadata = json.loads((gen_dir / "metadata.json").read_text(encoding="utf-8"))
    return embedder.embed([c["text"] for c in metadata])


def build_two_generations(tmp_path):
    """A corpus with a live generation and the one it replaced.

    Three publishes, not two: ``.fai.bak`` is written by copying the previous
    generation's primary, so the first generation of a corpus has none. The
    middle one does, which lets the refusal tests exercise that file too.
    """
    writer = make_corpus(tmp_path)
    for _ in range(3):
        writer.index(force=True)
    gens = layout.list_generations(writer.index_dir)
    assert len(gens) == 2
    live, previous = gens[0], gens[1]
    assert (previous / "faiss_index.fai.bak").exists()
    return writer, previous, live


def build_equal_count_generations(base):
    """Two retained generations, same chunk count and ids, different texts/vectors.

    One markdown file is published three times with text-only changes: the
    chunk id hashes source + heading + offset and omits the text, and the
    content-dependent embedder gives every text its own vector. The live
    generation's ``.bak`` is the previous generation's primary, and the
    previous generation's ``.bak`` is the generation before that — so every
    fallback file a pre-fix loader consulted holds equal-count, wrong vectors.
    """
    writer = make_content_corpus(base, TEXT_ALPHA)
    for text in (TEXT_ALPHA, TEXT_BETA, TEXT_GAMMA):
        (base / "docs" / "a.md").write_text(text, encoding="utf-8")
        stats = writer.index(force=True)
        assert stats["published"] is True, stats

    live = writer.generation_dir
    assert live is not None
    gens = layout.list_generations(writer.index_dir)
    assert len(gens) == 2
    previous = next(g for g in gens if g != live)
    assert (previous / "faiss_index.fai.bak").exists()

    live_meta = json.loads((live / "metadata.json").read_text(encoding="utf-8"))
    prev_meta = json.loads((previous / "metadata.json").read_text(encoding="utf-8"))
    assert len(live_meta) == len(prev_meta) == 1
    assert [c["id"] for c in live_meta] == [c["id"] for c in prev_meta]
    assert [c["text"] for c in live_meta] != [c["text"] for c in prev_meta]
    assert not np.allclose(
        faiss_vectors(live / "faiss_index.fai"),
        faiss_vectors(previous / "faiss_index.fai"),
    )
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


def test_recovery_refuses_the_live_bak(tmp_path):
    """A corrupt live primary is not replaced by the live ``.bak`` (guaipeca#200).

    The ``.bak`` is a copy of the previous generation's primary, so accepting
    it commits the live metadata with another build's vectors.
    """
    _, _, live = build_two_generations(tmp_path)
    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")

    reader = fresh_reader(tmp_path)
    with pytest.raises(layout.GenerationUnstable):
        reader._load()
    assert reader._chunks == []
    assert not reader._loaded


def test_recovery_refuses_the_previous_generation(tmp_path):
    """A corrupt live pair is not replaced by the previous generation folder."""
    _, previous, live = build_two_generations(tmp_path)
    assert (previous / "faiss_index.fai").exists()
    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    (live / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")

    reader = fresh_reader(tmp_path)
    with pytest.raises(layout.GenerationUnstable):
        reader._load()
    assert reader._chunks == []
    assert not reader._loaded


def test_recovery_refuses_the_previous_generations_bak(tmp_path):
    """The previous generation's ``.bak`` is another older build; refuse it too."""
    _, previous, live = build_two_generations(tmp_path)
    assert (previous / "faiss_index.fai.bak").exists()
    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    (live / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")
    (previous / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX EITHER")

    reader = fresh_reader(tmp_path)
    with pytest.raises(layout.GenerationUnstable):
        reader._load()
    assert reader._chunks == []
    assert not reader._loaded


def test_recovery_refuses_a_fresh_empty_index_over_existing_chunks(tmp_path):
    """An unreadable primary does not commit 0 vectors over N chunks.

    The loader's fallback is a fresh empty index; paired with the generation's
    N chunks that is the I1 mismatch (empty IndexFlatIP counts as 0), so the
    load refuses and no previous snapshot exists to fall back to.
    """
    _, previous, live = build_two_generations(tmp_path)
    for gen in (live, previous):
        for name in ("faiss_index.fai", "faiss_index.fai.bak"):
            path = gen / name
            if path.exists():
                path.write_bytes(b"NOT A FAISS INDEX")

    reader = fresh_reader(tmp_path)
    with pytest.raises(layout.GenerationUnstable):
        reader._load()
    assert reader._chunks == []
    assert not reader._loaded


def test_recovery_never_rewrites_the_pointer(tmp_path):
    """A reader that repaired the pointer would be a publisher (R2)."""
    _, _, live = build_two_generations(tmp_path)
    pointer = live.parent / "current.json"
    before = pointer.read_bytes()

    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    (live / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")

    reader = fresh_reader(tmp_path)
    with pytest.raises(layout.GenerationUnstable):
        reader._load()

    assert pointer.read_bytes() == before
    assert layout.read_pointer(live.parent) == live.name


# ---------------------------------------------------------------------------
# Cross-generation refusal: equal counts are not an identity (guaipeca#200)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["live_bak", "previous_primary", "previous_bak"]
)
def test_equal_count_cross_generation_faiss_is_refused(tmp_path, path):
    """Same chunk count, different text and vectors: no cross-gen file is accepted.

    AC1/AC2/AC3: the pre-fix loader would have returned the candidate file's
    vectors while keeping the live metadata, and I1's count check would pass.
    Each applicable path is exercised separately; every one must refuse.
    """
    writer, previous, live = build_equal_count_generations(tmp_path)
    expected_live = expected_vectors(live, writer.embedder)

    fallback = {
        "live_bak": live / "faiss_index.fai.bak",
        "previous_primary": previous / "faiss_index.fai",
        "previous_bak": previous / "faiss_index.fai.bak",
    }[path]
    assert fallback.exists()
    fallback_vectors = faiss_vectors(fallback)
    assert fallback_vectors.shape[0] == expected_live.shape[0], (
        "test precondition: the fallback has the same chunk/vector count"
    )
    assert not np.allclose(fallback_vectors, expected_live), (
        "test precondition: the cross-generation file must not hold live vectors"
    )

    # Damage the live primary and every fallback file ahead of the one tested,
    # so a pre-fix loader would have been forced onto it.
    (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    if path != "live_bak":
        (live / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")
    if path == "previous_bak":
        (previous / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX EITHER")

    pointer = live.parent / "current.json"
    before = pointer.read_bytes()
    reader = content_reader(tmp_path)
    with pytest.raises(layout.GenerationUnstable):
        reader._load()

    # Nothing was committed: not the live text with the fallback's vectors,
    # and not any state at all.
    assert reader._chunks == []
    assert reader._faiss_index is None
    assert not reader._loaded
    assert pointer.read_bytes() == before
    assert layout.read_pointer(live.parent) == live.name


def test_damaged_equal_count_generation_keeps_previous_snapshot(tmp_path):
    """AC4: a damaged equal-count replacement leaves the reader on gen1's vectors."""
    writer = make_content_corpus(tmp_path, TEXT_ALPHA)
    stats = writer.index(force=True)
    assert stats["published"] is True
    gen1 = writer.generation_dir
    assert gen1 is not None
    gen1_texts = [
        c["text"] for c in json.loads((gen1 / "metadata.json").read_text())
    ]
    gen1_vectors = faiss_vectors(gen1 / "faiss_index.fai")

    reader = content_reader(tmp_path)
    reader._load()
    assert [c.text for c in reader._chunks] == gen1_texts

    # Second generation: same count and chunk id, different text and vectors.
    (tmp_path / "docs" / "a.md").write_text(TEXT_BETA, encoding="utf-8")
    stats = writer.index(force=True)
    assert stats["published"] is True
    gen2 = writer.generation_dir
    assert gen2 is not None and gen2 != gen1
    gen2_texts = [
        c["text"] for c in json.loads((gen2 / "metadata.json").read_text())
    ]
    assert len(gen2_texts) == len(gen1_texts) and gen2_texts != gen1_texts

    # Damage gen2's FAISS primary and its .bak (which holds gen1's vectors).
    (gen2 / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")
    (gen2 / "faiss_index.fai.bak").write_bytes(b"NOT A FAISS INDEX EITHER")

    assert reader.refresh_if_changed() is True

    # The reader must still serve gen1's chunk text paired with gen1's
    # vectors — never gen2's text with gen1's (equal-count) vectors.
    assert [c.text for c in reader._chunks] == gen1_texts
    assert [c.text for c in reader._chunks] != gen2_texts
    served = np.array(
        reader._faiss_index.reconstruct_n(0, reader._faiss_index.ntotal),
        dtype=np.float32,
    )
    assert np.array_equal(served, gen1_vectors)


def test_reindex_after_refused_generation_publishes_valid_vectors(tmp_path):
    """AC5: a fresh writer rebuilds a refused live generation from source.

    The live primary is corrupt and the previous generations hold a different
    text; the published generation must carry vectors for the *current* chunk
    texts, not the older ones. Repeated with force=True.
    """
    for force in (False, True):
        base = tmp_path / f"force-{force}"
        writer, previous, live = build_equal_count_generations(base)
        previous_vectors = faiss_vectors(previous / "faiss_index.fai")
        live_texts = [
            c["text"] for c in json.loads((live / "metadata.json").read_text())
        ]
        assert len(live_texts) == 1 and "GAMMA" in live_texts[0]

        (live / "faiss_index.fai").write_bytes(b"NOT A FAISS INDEX")

        # A fresh writer has no in-memory snapshot: the loader refuses the
        # live generation instead of using .bak/previous vectors.
        fresh = content_reader(base)
        stats = fresh.index(force=force)
        assert stats.get("published") is True, stats
        assert stats.get("error") is None, stats
        new_generation = layout.read_pointer(fresh.index_dir)
        assert new_generation is not None
        new_dir = fresh.index_dir / new_generation
        assert new_dir != live

        metadata = json.loads(
            (new_dir / "metadata.json").read_text(encoding="utf-8")
        )
        assert len(metadata) == 1
        new_vectors = faiss_vectors(new_dir / "faiss_index.fai")
        assert new_vectors.shape[0] == len(metadata)
        assert np.allclose(
            new_vectors, fresh.embedder.embed([c["text"] for c in metadata])
        ), "published vectors do not match the current chunk texts"
        assert not np.allclose(new_vectors, previous_vectors), (
            "published vectors still come from a previous generation"
        )

        # Read-back: a fresh reader loads the new generation and searches it.
        reader = content_reader(base)
        reader._load()
        assert [c.text for c in reader._chunks] == live_texts
        results = reader.search(
            reader.embedder.embed_query(TEXT_GAMMA), top_k=1
        )
        assert results, "search returned nothing for the rebuilt generation"
        chunk_id = results[0]["chunk_id"].split(":", 1)[1]
        got = reader.get_chunk(chunk_id)
        assert got is not None and "GAMMA" in got["text"]


def test_reindex_refuses_empty_scan_after_refused_generation(tmp_path):
    """T2 AC4: the empty-scan guard stays armed when the live load is refused.

    The refused generation's metadata still claims a chunk, so a scan that
    yields nothing must refuse to publish an empty index and leave the pointer
    alone (H2/F7).
    """
    _, previous, live = build_equal_count_generations(tmp_path)
    # Make the load refuse on both base and branch: every FAISS file is bad.
    for gen in (live, previous):
        for name in ("faiss_index.fai", "faiss_index.fai.bak"):
            path = gen / name
            if path.exists():
                path.write_bytes(b"NOT A FAISS INDEX")

    (tmp_path / "docs" / "a.md").unlink()
    pointer = live.parent / "current.json"
    before = pointer.read_bytes()
    live_name = layout.read_pointer(live.parent)

    fresh = content_reader(tmp_path)
    stats = fresh.index(force=False)

    assert stats.get("published") is False, stats
    assert stats.get("refused_reason") == "empty_scan", stats
    assert stats.get("generation") is None
    assert pointer.read_bytes() == before
    assert layout.read_pointer(live.parent) == live_name


# ---------------------------------------------------------------------------
# I1: FAISS ntotal must equal the chunk count at load time
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_mismatched_faiss_and_chunks_refuses_the_generation(tmp_path, damage):
    """A generation with N vectors and no readable metadata is not committed.

    Missing metadata reads as 0 chunks while the FAISS file still holds N
    vectors. Before the invariant this loaded as an empty corpus that
    reported success; it is now refused and falls into the existing
    retry -> previous-snapshot -> GenerationUnstable chain.
    """
    writer = make_corpus(tmp_path)
    writer.index(force=True)
    live = writer.generation_dir
    assert live is not None

    import faiss

    ntotal = faiss.read_index(str(live / "faiss_index.fai")).ntotal
    assert ntotal > 0

    metadata = live / "metadata.json"
    if damage == "missing":
        metadata.unlink()
    else:
        metadata.write_text("{ not json", encoding="utf-8")

    reader = fresh_reader(tmp_path)
    with pytest.raises(layout.GenerationUnstable):
        reader._load()

    # No previous snapshot exists, so the refusal must not have committed the
    # 0-chunks / N-vectors state.
    assert reader._chunks == []
    assert not reader._loaded


def test_mismatched_generation_falls_back_to_previous_snapshot(tmp_path):
    """With a loaded snapshot, a damaged live generation falls back to it."""
    writer = make_corpus(tmp_path)
    writer.index(force=True)
    gen1 = writer.generation_dir
    assert gen1 is not None
    ids1 = {c["id"] for c in json.loads((gen1 / "metadata.json").read_text())}
    assert ids1

    reader = fresh_reader(tmp_path)
    reader._load()
    assert {c.id for c in reader._chunks} == ids1

    # Publish a second, different generation, then damage its metadata.
    docs = tmp_path / "docs"
    (docs / "b.md").write_text("# B\n\nbeta second generation text\n", encoding="utf-8")
    writer.index(force=True)
    gen2 = writer.generation_dir
    assert gen2 != gen1
    ids2 = {c["id"] for c in json.loads((gen2 / "metadata.json").read_text())}
    assert ids2 != ids1
    (gen2 / "metadata.json").unlink()

    reader._committed_signature = ("stale",)
    assert reader.refresh_if_changed() is True

    assert {c.id for c in reader._chunks} == ids1, (
        "the damaged generation was committed instead of the previous snapshot"
    )
    assert reader._faiss_index.ntotal == len(ids1)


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
    """Every attempt sees the signature move; the last good snapshot survives.

    F8: the fake loader must *replace* the state it is asked to load, or the
    "previous snapshot was kept" assertion reads a list nothing ever wrote to
    and the test cannot fail (mutation-verified: committing without the
    stability check left it green). Here ``unstable`` installs a visibly
    different state on every attempt — chunks that are not the good ones — so
    a commit through the retry path changes what the assertions read.
    """
    writer = make_corpus(tmp_path)
    writer.index(force=True)

    reader = fresh_reader(tmp_path)
    reader._load()
    good = list(reader._chunks)
    good_generation = reader._loaded_generation
    assert good and good_generation is not None

    calls = {"n": 0}
    real_load = CorpusIndex._load_generation

    def unstable(gen_dir):
        # The keep-the-previous-snapshot fallback re-reads the generation after
        # the retries are spent; that read is honest and must restore the good
        # state. Only the first _STABLE_ATTEMPTS attempts are made unstable, and
        # the folder is repaired before the fallback so its read stabilises.
        if calls["n"] >= _STABLE_ATTEMPTS:
            (gen_dir / "file_hashes.json").write_text("{}", encoding="utf-8")
            real_load(reader, gen_dir)
            return
        calls["n"] += 1
        # Install a distinguishable state before the signature moves: if the
        # loader commits this instead of keeping the previous snapshot, the
        # assertions below see the sentinel.
        from guaipeca.chunking import Chunk

        reader._chunks = [
            Chunk(
                id=f"sentinel-{calls['n']}",
                heading="SENTINEL",
                text="not the good snapshot",
                source_path=str(tmp_path / "sentinel.md"),
                char_offset=0,
            )
        ]
        # Grow an artefact every call: the size changes even where the mtime
        # granularity is coarse, so sig_before != sig_after on every attempt.
        (gen_dir / "file_hashes.json").write_text("x" * (2 + calls["n"]), encoding="utf-8")

    # Pretend the generation moved since the load, so the refresh really runs.
    reader._committed_signature = ("stale",)
    reader._load_generation = unstable
    reader.refresh_if_changed()

    assert calls["n"] >= _STABLE_ATTEMPTS, calls
    assert [c.id for c in reader._chunks] == [c.id for c in good], (
        "the loader committed a state from a generation that never stabilised"
    )
    assert reader._loaded_generation == good_generation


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


# ---------------------------------------------------------------------------
# F1: no live generation means no generation, not "any folder"
# ---------------------------------------------------------------------------


def test_orphan_generation_is_not_read_when_the_pointer_is_unreadable(tmp_path):
    """An unreadable pointer must not turn an orphan folder into the reader's state.

    The state is real: a builder killed after the staging->final rename and
    before the pointer write leaves a complete ``gen-*`` folder and no
    ``current.json``. A reader that "recovers" from it gets N vectors over an
    empty ``_chunks``; the next non-force build then ``add``s onto those
    orphans and publishes metadata N over FAISS orphan+N, so every subsequent
    dense hit lands on the wrong chunk.
    """
    writer = make_corpus(tmp_path)
    writer.index(force=True)
    live = writer.generation_dir
    assert live is not None
    (live.parent / "current.json").write_text("{ not json", encoding="utf-8")

    reader = fresh_reader(tmp_path)
    reader._load()
    assert reader.generation_dir is None
    assert reader._chunks == []
    assert reader._faiss_index.ntotal == 0, "orphan vectors were loaded"

    # A following non-force build must publish matching counts.
    docs = tmp_path / "docs"
    (docs / "b.md").write_text("# B\n\nbeta second document text\n", encoding="utf-8")
    stats = reader.index(force=False)
    assert stats.get("published") is True, stats
    published = reader.generation_dir
    assert published is not None and published != live
    metadata = json.loads((published / "metadata.json").read_text(encoding="utf-8"))
    assert reader._faiss_index.ntotal == len(metadata), (
        f"published metadata has {len(metadata)} chunks but FAISS has "
        f"{reader._faiss_index.ntotal} vectors"
    )
