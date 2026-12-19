"""Regression tests for index.py concurrency fixes (P1 races).

Covers three related FAISS/lock synchronization bugs:

1. search_section() read self._faiss_index without holding the read lock
   (now snapshots the native index reference under the read lock).
2. search() released the read lock before calling FAISS search, racing with
   concurrent index.add() mutating the same native faiss.IndexFlatIP
   (now holds the read lock across the native search call).
3. _load() allowed two threads to populate shared state simultaneously
   (now serialized via a dedicated _load_lock with double-checked guard).

The tests use a lightweight deterministic mock embedder so no model has to
load — keeping them fast on a Pi.
"""

from __future__ import annotations

import threading
import time

import numpy as np

from guaipeca.chunking import Chunk
from guaipeca.config import ChunkingConfig, CorpusConfig, GuaipecaConfig, IndexingConfig
from guaipeca.index import CorpusIndex

DIM = 32


class MockEmbedder:
    """Deterministic embedder — no model load, no external deps."""

    dimensions = DIM
    preprocess = False

    def embed(self, texts):
        out = []
        for t in texts:
            rng = np.random.default_rng(abs(hash(t)) % (2**32))
            v = rng.standard_normal(DIM).astype(np.float32)
            n = np.linalg.norm(v)
            out.append(v / n if n > 0 else v)
        return np.vstack(out)


def _make_index(tmp_path, name="conc-test"):
    corpus_cfg = CorpusConfig(name=name, path=str(tmp_path))
    chunking_cfg = ChunkingConfig()
    indexing_cfg = IndexingConfig(data_dir=str(tmp_path))
    return CorpusIndex(
        corpus=corpus_cfg,
        chunking=chunking_cfg,
        indexing=indexing_cfg,
        embedding_service=MockEmbedder(),
    ), indexing_cfg


def _seed(idx: CorpusIndex, n: int = 20) -> None:
    """Populate the in-memory index + chunks (bypassing disk scan)."""
    import faiss

    idx._faiss_index = faiss.IndexFlatIP(DIM)
    chunks = []
    vecs = []
    for i in range(n):
        c = Chunk(
            id=f"chunk-{i}",
            heading=f"H{i}",
            text=f"text {i}",
            source_path=str(idx.corpus.path),
            char_offset=i,
        )
        chunks.append(c)
        v = np.zeros(DIM, dtype=np.float32)
        v[i % DIM] = 1.0
        vecs.append(v)
    idx._faiss_index.add(np.vstack(vecs))
    idx._chunks = chunks
    idx._rebuild_stable_id_map()
    idx._rebuild_toc_metadata()
    idx._loaded = True


# ---------------------------------------------------------------------------
# Finding 1 — search_section uses a lock-protected native index snapshot
# ---------------------------------------------------------------------------

class TestSearchSectionLocking:
    def test_search_section_works_with_seeded_index(self, tmp_path):
        idx, _ = _make_index(tmp_path)
        _seed(idx)
        q = np.zeros(DIM, dtype=np.float32)
        q[0] = 1.0
        out = idx.search_section(q, section_filter="H0", top_k=5)
        # Section lookup returns *something* (either direct id or heading match)
        assert isinstance(out, list)

    def test_search_section_survives_concurrent_search(self, tmp_path):
        """search_section must not read self._faiss_index unlocked while
        another reader/search touches it."""
        idx, _ = _make_index(tmp_path)
        _seed(idx)
        q = np.zeros(DIM, dtype=np.float32)
        q[0] = 1.0

        errors = []

        def run_section():
            try:
                for _ in range(50):
                    idx.search_section(q, section_filter="H0", top_k=5)
            except Exception as e:  # pragma: no cover - failure reporting
                errors.append(e)

        def run_search():
            try:
                for _ in range(50):
                    idx.search(q, top_k=5)
            except Exception as e:  # pragma: no cover - failure reporting
                errors.append(e)

        threads = [threading.Thread(target=run_section) for _ in range(3)]
        threads += [threading.Thread(target=run_search) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"concurrent search_section raised: {errors}"


# ---------------------------------------------------------------------------
# Finding 2 — search() holds the read lock across the native FAISS call so it
# mutually excludes index.add() (we prove the lock is actually held).
# ---------------------------------------------------------------------------

class TestSearchHoldsReadLock:
    def test_search_holds_read_lock_during_faiss_call(self, tmp_path):
        idx, _ = _make_index(tmp_path)
        _seed(idx)

        observed = {}

        class SpyIndex:
            """Wraps the native index and records whether a writer could enter."""

            def __init__(self, native, rwlock):
                self._native = native
                self._rwlock = rwlock

            @property
            def ntotal(self):
                return self._native.ntotal

            def search(self, *a, **kw):
                # A writer must not be able to acquire the write lock while we
                # are inside the native search call.
                got_write = self._rwlock._cond.acquire(timeout=0)
                try:
                    observed["writer_blocked"] = not (
                        self._rwlock._writer or self._rwlock._readers == 0
                    )
                finally:
                    if got_write:
                        self._rwlock._cond.release()
                return self._native.search(*a, **kw)

        native = idx._faiss_index
        idx._faiss_index = SpyIndex(native, idx._rwlock)

        q = np.zeros(DIM, dtype=np.float32)
        q[0] = 1.0
        idx.search(q, top_k=5)

        # Inside search() at least one read lock must have been held.
        assert observed.get("writer_blocked") is True, (
            "search() did not hold the read lock across the FAISS search call"
        )


# ---------------------------------------------------------------------------
# Finding 3 — concurrent _load() is serialized
# ---------------------------------------------------------------------------

class TestConcurrentLoad:
    def test_only_one_thread_populates_state(self, tmp_path):
        idx, _ = _make_index(tmp_path)

        calls = []
        real_load = idx._load_unlocked

        def counting_load():
            calls.append(threading.current_thread().name)
            # simulate a slow disk load so other threads pile up on the lock
            time.sleep(0.05)
            real_load()

        idx._load_unlocked = counting_load

        start = threading.Barrier(8)

        def worker():
            start.wait()
            idx._load()

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(calls) == 1, (
            f"_load() ran the population path {len(calls)} times; expected 1"
        )
        assert idx._loaded is True
        assert idx._faiss_index is not None

    def test_load_is_idempotent(self, tmp_path):
        idx, _ = _make_index(tmp_path)
        idx._load()
        first = idx._faiss_index
        idx._load()
        assert idx._faiss_index is first


# ---------------------------------------------------------------------------
# guaipeca#193 F10 — a reload must not be observable half-done by a reader
# ---------------------------------------------------------------------------


class TestReloadIsInvisibleToConcurrentReaders:
    """``Searcher.refresh_if_changed`` reloads under a shared read lock.

    Every reader shares that lock, so the reload must not touch the fields a
    reader reads until they are all consistent again. On the code this test
    was written for, ``_load_generation`` clears ``_chunks`` and ``_load_bm25``
    clears ``_bm25_retriever`` in place, so a reader that arrives mid-reload
    sees ``chunks == []`` / ``bm25 is None`` and refuses a healthy corpus with
    "No BM25 index found".
    """

    def test_concurrent_reader_never_observes_a_half_rebuilt_state(self, tmp_path):
        from guaipeca.search import Searcher

        # A real build, so the corpus has chunks and (if bm25s is installed) a
        # BM25 generation to reload.
        builder, cfg = _make_index(tmp_path, name="f10")
        docs = tmp_path / "docs"
        docs.mkdir()
        for i in range(3):
            (docs / f"d{i}.md").write_text(
                f"# D{i}\n\nconcurrent reload body {i}\n", encoding="utf-8"
            )
        builder.corpus.path = str(docs)
        builder.index(force=True)

        config = GuaipecaConfig(
            corpora=[builder.corpus],
            chunking=builder.chunking,
            indexing=cfg,
        )
        searcher = Searcher(config=config, embedding_service=MockEmbedder())
        corpus_idx = searcher.corpora["f10"]
        corpus_idx._load()
        assert len(corpus_idx._chunks) > 0, "fixture did not load"
        chunks_before = len(corpus_idx._chunks)

        # Publish a new generation, then make the next request adopt it.
        builder.index(force=True)
        corpus_idx._committed_signature = ("stale",)
        assert corpus_idx.generation_dir != corpus_idx._loaded_generation

        # Deterministic overlap. The reload is paused after it has cleared and
        # read its own local state but before the swap. The test does not clear
        # anything itself: whatever the reader sees is what the *code* left
        # behind. A pre-fix loader cleared ``_chunks``/``_bm25_retriever`` in
        # place and the reader sees that; a fixed loader publishes a complete
        # state in one step under ``_reload_lock`` and the reader sees the
        # previous generation.
        # The window the finding names is "a reader is inside a request while
        # the reload runs". Both are therefore on their own threads, started
        # together: the reader repeatedly reads the two fields a search reads
        # under the shared read lock, and records the worst thing it saw. The
        # test never writes state itself; it only asks whether a reader *ever*
        # observed an emptied corpus. A pre-fix loader clears in place and one
        # of the reads lands in that window; a fixed loader swaps a complete
        # state under ``_reload_lock`` and none does.
        start_flag = threading.Barrier(2, timeout=10)
        stop = threading.Event()
        observations = []

        def reader():
            start_flag.wait()
            while not stop.is_set():
                with corpus_idx._rwlock.read_lock():
                    observations.append(
                        (len(corpus_idx._chunks),
                         corpus_idx._bm25_retriever is not None)
                    )

        def reloader():
            start_flag.wait()
            for _ in range(5):
                corpus_idx._committed_signature = ("stale",)
                searcher.refresh_if_changed()
                time.sleep(0.01)
            stop.set()

        reader_thread = threading.Thread(target=reader)
        reload_thread = threading.Thread(target=reloader)
        reader_thread.start()
        reload_thread.start()
        reload_thread.join(30)
        stop.set()
        reader_thread.join(30)

        assert not reload_thread.is_alive(), "reload hung"
        assert not reader_thread.is_alive(), "reader hung"
        assert observations, "the reader never observed anything"

        empties = [o for o in observations if o[0] == 0 or not o[1]]
        assert not empties, (
            f"a concurrent reader observed a half-rebuilt state {len(empties)}/"
            f"{len(observations)} times (chunks==0 or bm25 missing) during reload"
        )
        assert all(o[0] == chunks_before for o in observations), (
            f"chunk counts seen: {sorted({o[0] for o in observations})}"
        )

    def test_reload_lock_keeps_a_snapshot_whole(self, tmp_path):
        """``_snapshot_state`` and the reload's swap serialise on ``_reload_lock``.

        The test above cannot fail when ``_reload_lock`` is neutralised because
        ``_apply_loaded_state`` assigns every field in one GIL slice, so two
        reads never land mid-swap in CPython. This test puts the pause *inside*
        the swap: it replaces ``_apply_loaded_state`` with the same assignments
        split around a barrier (chunks first, then the rest only after the
        reader has tried). If the lock is real, the reader calling
        ``_snapshot_state`` blocks until the swap finishes and sees the new
        FAISS index; if ``_reload_lock`` is neutralised, the reader enters while
        the swap is paused and pairs the new chunks with the old FAISS index.
        """
        import faiss

        idx, _ = _make_index(tmp_path, name="f10-lock")
        _seed(idx, n=5)
        old_chunks = list(idx._chunks)
        new_faiss = faiss.IndexFlatIP(DIM)
        new_faiss.add(np.ones((1, DIM), dtype=np.float32))

        paused = threading.Event()
        release = threading.Event()

        def split_swap(chunks, file_hashes, faiss_index, bm25_retriever):
            # The same assignments as _apply_loaded_state, split around a pause.
            idx._chunks = chunks
            paused.set()
            release.wait(5)
            idx._faiss_index = faiss_index
            idx._bm25_retriever = bm25_retriever

        idx._apply_loaded_state = split_swap
        result = {}

        def reloader():
            with idx._reload_lock:
                idx._apply_loaded_state(
                    old_chunks,
                    dict(idx._file_hashes),
                    new_faiss,
                    idx._bm25_retriever,
                )

        def reader():
            assert paused.wait(5), "reload never reached the swap"
            time.sleep(0.1)  # let the reloader block on the lock (or run on)
            result["snapshot"] = idx._snapshot_state()
            release.set()

        t_reload = threading.Thread(target=reloader)
        t_read = threading.Thread(target=reader)
        t_reload.start()
        t_read.start()
        t_reload.join(10)
        t_read.join(10)
        assert not t_reload.is_alive() and not t_read.is_alive()

        _chunks, faiss_seen, _bm25 = result["snapshot"]
        assert faiss_seen is new_faiss, (
            "_snapshot_state returned the previous generation's FAISS while a "
            "swap was paused inside _reload_lock; the lock is not serialising"
        )
