"""Stale BM25 generations (issue #139).

A BM25 index is a *generation*: it is only valid for the exact ordered chunk
texts it was built from. ``_save_bm25`` writes it and ``_load_bm25`` reads it
back, so any path that leaves a previous generation on disk next to new chunk
texts makes ``search_bm25`` pair old scores with new chunks.

The reproduction below is deliberately the equal-count one from the issue: one
chunk becomes one chunk, and ``chunk.id`` hashes source+heading+offset, not
text, so both generations carry the *same* id. A count or id check would pass
this reproduction and prove nothing; the fix has to look at the ordered texts.
"""

from __future__ import annotations

import numpy as np

from guaipeca.chunking import Chunk, _make_chunk_id
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex

DIMS = 8

# Sidecar holding the generation signature, inside the bm25_index directory.
# Spelled out here rather than imported so these tests are a specification of
# the on-disk contract, not a tautology over the implementation's constant.
SIGNATURE_FILE = "bm25_signature.json"

OLD_TEXT = "oldtoken zebra"
NEW_TEXT = "newtext entirely different"


class StubEmbedder:
    """No model, no vectors that matter: only ``dimensions`` is reached."""

    dimensions = DIMS
    model_name = "stub"
    preprocess = False

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.zeros((len(texts), DIMS), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return np.zeros(DIMS, dtype=np.float32)


def _make_index(tmp_path) -> CorpusIndex:
    """A throwaway corpus index rooted entirely under *tmp_path*."""
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(corpus_dir)),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data"), incremental=True),
        chunking=ChunkingConfig(max_size=10000, overlap=0, split_on_headings=False),
        embedding_service=StubEmbedder(),
    )


def _chunk(text: str, source_path) -> Chunk:
    """A chunk whose id comes from the real derivation (source+heading+offset).

    Same source, heading and offset give the same id for different text, which
    is exactly the equal-count trap this file has to reproduce.
    """
    heading = "body"
    offset = 0
    return Chunk(
        id=_make_chunk_id(str(source_path), heading, offset),
        heading=heading,
        text=text,
        source_path=str(source_path),
        char_offset=offset,
    )


def _seed(idx: CorpusIndex, chunks: list[Chunk]) -> None:
    """Populate chunks + dense vectors in memory, then build BM25 over them."""
    import faiss

    idx._chunks = list(chunks)
    idx._faiss_index = faiss.IndexFlatIP(DIMS)
    idx._faiss_index.add(np.zeros((len(chunks), DIMS), dtype=np.float32))
    idx._build_bm25_index(idx._chunks)


def _publish(idx: CorpusIndex) -> str:
    """Persist the current in-memory state exactly as ``index()`` does.

    Since guaipeca#193 that means assembling a generation in a staging folder
    and publishing it with one pointer replace; ``_save()`` alone writes only
    the staging folder and is not a publish.
    """
    return idx._build_and_publish(previous=None)


def _reload(tmp_path) -> CorpusIndex:
    """A brand-new CorpusIndex over the same data dir: a process restart."""
    idx = _make_index(tmp_path)
    idx._load()
    return idx


def _stale_hits(idx: CorpusIndex, term: str, live_chunks: list[Chunk]) -> list[tuple]:
    """Diagnostic: hits for *term*, paired with the live text of each chunk.

    A hit whose live text does not contain *term* is a stale generation being
    served against the new chunks -- the bug in one line.
    """
    live = {c.id: c.text for c in live_chunks}
    out = []
    for hit in idx.search_bm25(term, top_k=5):
        chunk_id = hit["chunk_id"].split(":", 1)[-1]
        out.append((chunk_id, live.get(chunk_id)))
    return out


def test_failed_equal_count_rebuild_discards_stale_generation(tmp_path):
    """The issue's reproduction: a failed rebuild must not keep the old dir."""
    source = tmp_path / "a.md"
    source.write_text(OLD_TEXT, encoding="utf-8")
    old = [_chunk(OLD_TEXT, source)]

    idx = _make_index(tmp_path)
    _seed(idx, old)
    _publish(idx)
    assert idx.has_bm25_index is True
    assert idx.bm25_path.is_dir()

    new = [_chunk(NEW_TEXT, source)]
    # The trap: identical count AND identical id, so neither can detect this.
    assert len(new) == len(old)
    assert new[0].id == old[0].id

    # Inject the failure the issue describes, then persist as index() does.
    import bm25s

    def boom(self, *args, **kwargs):
        raise RuntimeError("injected bm25 build failure")

    original_index = bm25s.BM25.index
    bm25s.BM25.index = boom
    try:
        idx._chunks = new
        idx._build_bm25_index(new)
        _publish(idx)
    finally:
        bm25s.BM25.index = original_index

    reloaded = _reload(tmp_path)
    assert [c.text for c in reloaded._chunks] == [NEW_TEXT]
    stale = _stale_hits(reloaded, "oldtoken", new)
    assert reloaded.has_bm25_index is False, (
        "a failed equal-count rebuild left the previous BM25 generation live: "
        f"dir_exists={reloaded.bm25_path.exists()}, "
        f"has_bm25_index={reloaded.has_bm25_index}, "
        f"stale 'oldtoken' hits mapped onto the new text={stale}"
    )
    assert reloaded.search_bm25("oldtoken", top_k=5) == []


def test_empty_rebuild_removes_dir_and_reload_has_no_index(tmp_path):
    """An empty rebuild clears memory AND the disk generation it can no longer match."""
    source = tmp_path / "a.md"
    source.write_text(OLD_TEXT, encoding="utf-8")

    idx = _make_index(tmp_path)
    _seed(idx, [_chunk(OLD_TEXT, source)])
    _publish(idx)
    assert idx.bm25_path.is_dir()

    idx._chunks = []
    import faiss

    idx._faiss_index = faiss.IndexFlatIP(DIMS)
    idx._build_bm25_index([])
    _publish(idx)
    assert not idx.bm25_path.exists(), (
        "an empty rebuild left the previous BM25 generation on disk"
    )

    reloaded = _reload(tmp_path)
    assert reloaded._chunks == []
    assert reloaded.has_bm25_index is False, (
        f"a restart after an empty rebuild still loaded a BM25 retriever "
        f"(dir_exists={reloaded.bm25_path.exists()})"
    )
    assert reloaded.search_bm25("oldtoken", top_k=5) == []


def test_crash_window_new_metadata_old_bm25_dir_fails_closed(tmp_path):
    """New chunks over an old BM25 generation must still fail closed on load.

    Since guaipeca#193 the builder cannot produce this state: metadata is the
    last artefact written into a staging folder nobody can name, and BM25 is
    built into that same folder, so a published generation always pairs its own
    metadata with its own BM25. The state is still *reachable* by hand (a copied
    folder plus a written pointer), and the reader's signature check is what
    makes it harmless — which is what this test now pins.
    """
    source = tmp_path / "a.md"
    source.write_text(OLD_TEXT, encoding="utf-8")

    idx = _make_index(tmp_path)
    _seed(idx, [_chunk(OLD_TEXT, source)])
    _publish(idx)

    new = [_chunk(NEW_TEXT, source)]
    live = idx.generation_dir
    # Hand-build the old window: a generation whose metadata and FAISS describe
    # the new chunks while bm25_index/ is still the previous build's.
    from guaipeca import layout

    mixed = idx.index_dir / "gen-99999999t000000-1-ffff"
    mixed.mkdir()
    idx._atomic_write_json(mixed / "metadata.json", [c.to_dict() for c in new])
    idx._atomic_write_faiss(idx._faiss_index, mixed / "faiss_index.fai")
    import shutil

    shutil.copytree(live / "bm25_index", mixed / "bm25_index")
    layout.write_pointer(idx.index_dir, mixed.name)
    assert (mixed / "bm25_index").is_dir()

    reloaded = _reload(tmp_path)
    assert [c.text for c in reloaded._chunks] == [NEW_TEXT]
    stale = _stale_hits(reloaded, "oldtoken", new)
    assert reloaded.has_bm25_index is False, (
        "a BM25 generation built for other chunk texts was loaded as current: "
        f"has_bm25_index={reloaded.has_bm25_index}, "
        f"stale 'oldtoken' hits mapped onto the new text={stale}"
    )
    assert reloaded.search_bm25("oldtoken", top_k=5) == []


def test_missing_signature_sidecar_fails_closed(tmp_path):
    """A generation with no signature (a pre-fix dir) cannot be trusted."""
    source = tmp_path / "a.md"
    source.write_text(OLD_TEXT, encoding="utf-8")

    idx = _make_index(tmp_path)
    _seed(idx, [_chunk(OLD_TEXT, source)])
    _publish(idx)
    # Strip the sidecar, leaving the generation exactly as the pre-fix code
    # wrote it: bm25s files only, metadata alongside, no signature.
    (idx.bm25_path / SIGNATURE_FILE).unlink()
    assert idx.bm25_path.is_dir()
    assert not (idx.bm25_path / SIGNATURE_FILE).exists()

    reloaded = _reload(tmp_path)
    assert [c.text for c in reloaded._chunks] == [OLD_TEXT]
    assert reloaded.has_bm25_index is False, (
        "an unsigned (pre-fix) BM25 generation was loaded as if it matched the "
        "current chunks"
    )


def test_corrupt_signature_sidecar_fails_closed(tmp_path):
    """A malformed (non-JSON) sidecar must degrade, not raise on every load."""
    source = tmp_path / "a.md"
    source.write_text(OLD_TEXT, encoding="utf-8")

    idx = _make_index(tmp_path)
    _seed(idx, [_chunk(OLD_TEXT, source)])
    _publish(idx)
    assert idx.has_bm25_index is True

    # Filesystem corruption or a hand edit: the sidecar is no longer valid JSON.
    (idx.bm25_path / SIGNATURE_FILE).write_text("{not json\x00\x01", encoding="utf-8")

    reloaded = _reload(tmp_path)
    assert [c.text for c in reloaded._chunks] == [OLD_TEXT]
    assert reloaded.has_bm25_index is False, (
        "a corrupt signature sidecar did not fail closed"
    )
    # Dense search still works: the corruption discards only the sparse index.
    assert isinstance(reloaded.search(np.zeros(DIMS, dtype=np.float32), top_k=5), list)


def test_successful_save_reload_keeps_live_retriever(tmp_path):
    """Guard: the normal build -> save -> reload path still yields a usable index."""
    source = tmp_path / "a.md"
    source.write_text("alpha content about retrieval", encoding="utf-8")

    idx = _make_index(tmp_path)
    _seed(idx, [_chunk("alpha content about retrieval", source)])
    _publish(idx)

    reloaded = _reload(tmp_path)
    assert reloaded.has_bm25_index is True

    hits = reloaded.search_bm25("retrieval", top_k=5)
    assert len(hits) == 1
    assert hits[0]["chunk_id"] == f"alpha:{reloaded._chunks[0].id}"
