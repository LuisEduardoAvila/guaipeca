"""FAISS + BM25 index management per corpus.

Each corpus gets its own FAISS index + BM25 index + metadata JSON.
Supports incremental indexing (file hash check) and persistence.

Production safety features:
- Atomic JSON writes (temp + rename) to prevent corruption on crash
- Atomic FAISS writes (temp + rename) to prevent corruption on crash
- Metadata written BEFORE FAISS index (crash-safe ordering)
- Thread-safe access via read-write pattern (concurrent readers, exclusive writer)
- File locking (fcntl.flock) to prevent concurrent indexing of the same corpus
- Stable chunk IDs (SHA256-based) with lookup map for retrieval across rebuilds
- Stale chunk cleanup: deleted or changed files drop their old chunks and trigger an index rebuild; search also filters out results from deleted files
- BM25 sparse keyword index alongside FAISS dense vector index
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # issue #32: annotation-only, must not cost an import
    import numpy as np

from .chunking import Chunk, chunk_file
from .config import ChunkingConfig, CorpusConfig, IndexingConfig, corpus_name_problem
from .converter import Converter
from .embedding import EmbeddingService
from .hashing import sha256_file

logger = logging.getLogger(__name__)

# Sidecar file, written inside the persisted BM25 directory, recording which
# ordered chunk texts that generation was built from (issue #139).
BM25_SIGNATURE_FILE = "bm25_signature.json"


def _bm25_signature(texts: list[str]) -> str:
    """Return a signature over the ordered chunk texts a BM25 index was built from.

    A BM25 index is a *generation*: its rows are positions in this list, so it
    is only valid for exactly these texts in this order. Chunk ids cannot stand
    in for it, because ``chunk.id`` hashes source + heading + offset and omits
    the text, so a text-only edit keeps the id and even the chunk count.

    NUL terminates each text: chunk text cannot contain a NUL, so no two
    different text lists (not even ``["a", "b"]`` and ``["a\\x00b"]``) join into
    the same preimage.
    """
    digest = hashlib.sha256()
    for text in texts:
        digest.update(text.encode("utf-8", errors="surrogatepass"))
        digest.update(b"\x00")
    return digest.hexdigest()


def _scores_are_cosine(index) -> bool:
    """Whether *index* ranks dense hits by cosine similarity.

    Search ranks dense hits by ``raw_score``, and issue #12 exposes that as the
    relevance floor ``max_distance``: keep only hits with ``raw_score >=
    1 - max_distance``. That identity holds only for inner-product search over
    L2-normalised vectors, where the score IS the cosine similarity. A flat L2
    index returns *smaller* scores for better matches, so the same comparison
    would keep the worst chunks and drop the best.

    Deliberately a predicate rather than an assert. Raising unconditionally
    would make any unexpected index unusable for *plain* searching, which needs
    no cosine interpretation at all - turning a niche configuration into an
    outage. Callers decide: search warns and continues, while a request that
    actually sets ``max_distance`` refuses, because only there is the identity
    load-bearing.

    ``metric_type is None`` means "cannot tell" (a test double or a wrapper),
    not "wrong metric": real index objects always report an int.
    """
    import faiss

    metric = getattr(index, "metric_type", None)
    if metric is None:
        return True
    return metric == faiss.METRIC_INNER_PRODUCT


class _ReadWriteLock:
    """Simple read-write lock using threading.Condition.

    Allows multiple concurrent readers or one exclusive writer.
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._readers = 0
        self._writer = False
        self._waiting_writers = 0

    def acquire_read(self):
        with self._cond:
            while self._writer or self._waiting_writers > 0:
                self._cond.wait()
            self._readers += 1

    def release_read(self):
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                self._cond.notify_all()

    def acquire_write(self):
        with self._cond:
            self._waiting_writers += 1
            while self._writer or self._readers > 0:
                self._cond.wait()
            self._waiting_writers -= 1
            self._writer = True

    def release_write(self):
        with self._cond:
            self._writer = False
            self._cond.notify_all()

    class _ReadContext:
        def __init__(self, lock):
            self._lock = lock

        def __enter__(self):
            self._lock.acquire_read()
            return self

        def __exit__(self, *args):
            self._lock.release_read()

    class _WriteContext:
        def __init__(self, lock):
            self._lock = lock

        def __enter__(self):
            self._lock.acquire_write()
            return self

        def __exit__(self, *args):
            self._lock.release_write()

    def read_lock(self):
        return self._ReadContext(self)

    def write_lock(self):
        return self._WriteContext(self)


class CorpusIndex:
    """Manages FAISS index + BM25 index + metadata for a single corpus."""

    def __init__(
        self,
        corpus: CorpusConfig,
        chunking: ChunkingConfig,
        indexing: IndexingConfig,
        embedding_service,
        converter: Converter | None = None,
    ):
        """
        Args:
            corpus: Corpus configuration (name, path, weight, etc.)
            chunking: Chunking parameters.
            indexing: Indexing settings (data dir, incremental, etc.)
            embedding_service: EmbeddingService instance.
            converter: Document converter (markitdown). If None, only .md/.txt supported.
        """
        self.corpus = corpus
        self.chunking = chunking
        self.indexing = indexing
        self.embedder = embedding_service
        self.converter = converter or Converter()

        # Defensive: a hand-built CorpusConfig bypasses config validation, and
        # the name becomes a path component under data_dir immediately below.
        problem = corpus_name_problem(corpus.name)
        if problem is not None:
            raise ValueError(
                f"Invalid corpus name {corpus.name!r}: {problem}"
            )

        # Paths
        self.index_dir = Path(indexing.data_dir) / "corpora" / corpus.name
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.faiss_path = self.index_dir / "faiss_index.fai"
        self.metadata_path = self.index_dir / "metadata.json"
        self.hashes_path = self.index_dir / "file_hashes.json"
        self.lock_path = self.index_dir / "corpus.lock"

        # BM25 paths
        self.bm25_path = self.index_dir / "bm25_index"  # directory for bm25s save

        # State
        self._faiss_index = None
        self._chunks: list[Chunk] = []
        self._file_hashes: dict[str, str] = {}
        self._loaded = False
        # Stable ID → FAISS positional index lookup map
        self._stable_id_to_pos: dict[str, int] = {}
        # ToC-aware: section_id → list of chunk_ids
        self._section_map: dict[str, list[str]] = {}
        # ToC-aware: source_path → toc tree dict
        self._toc_trees: dict[str, dict] = {}
        # ToC-aware: section_id → list of FAISS positions
        self._section_to_positions: dict[str, list[int]] = {}

        # BM25 state
        self._bm25_retriever = None
        self._bm25_corpus_texts: list[str] = []

        # Thread safety: read-write lock for concurrent search / exclusive indexing
        self._rwlock = _ReadWriteLock()
        # Serializes lazy loading: only one thread may populate index state from
        # disk at a time; others wait and then reuse the loaded index.
        self._load_lock = threading.Lock()

        # Inter-process index lock state. _lock_failure records why the last
        # _acquire_lock() gave up, so callers can distinguish "another indexer
        # is running" from "the lock file itself is unusable".
        self._lock_kind: str | None = None
        self._lock_fd = None
        self._lock_failure: str | None = None

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        """fsync the directory holding ``path`` so a rename survives power loss.

        fsync on a file makes its bytes durable; the directory entry created by
        the rename needs its own fsync or a power loss can leave the old name
        (or no name) in place even though the data blocks are on disk.

        Best-effort by design: opening a directory read-only and fsyncing it is
        not portable (Windows has no directory fsync, some filesystems refuse
        the open), and a durability hint must never turn a write that already
        succeeded into a failure.
        """
        try:
            fd = os.open(str(path.parent), os.O_RDONLY)
        except (OSError, AttributeError):
            return
        try:
            os.fsync(fd)
        except (OSError, AttributeError):
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    @staticmethod
    def _atomic_write_json(path: Path, data) -> None:
        """
        Write JSON to a file atomically.

        Writes to a temp file first, then renames to the final path.
        This ensures a crash during write doesn't corrupt the file.
        """
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=str(path.parent), suffix=".tmp", prefix=path.name + "."
        )
        try:
            with os.fdopen(tmp_fd, "w") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            # os.replace, not os.rename: on Windows os.rename raises
            # FileExistsError (WinError 183) when the destination exists,
            # which it always does on a re-index. os.replace overwrites on
            # every platform and keeps the atomic-replace guarantee.
            os.replace(tmp_path, str(path))
            # Make the rename itself durable, not just the temp file's bytes.
            CorpusIndex._fsync_dir(path)
        except Exception:
            # Clean up temp file on error
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    @staticmethod
    def _atomic_write_faiss(faiss_index, path: Path) -> None:
        """
        Write FAISS index atomically.

        Writes to a temp file first, then renames to the final path.
        Ensures a crash during write doesn't corrupt the index file.
        """
        import faiss

        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=str(path.parent), suffix=".tmp", prefix=path.name + "."
        )
        try:
            os.close(tmp_fd)
            faiss.write_index(faiss_index, tmp_path)
            # faiss writes through its own handle, so the temp file was never
            # fsynced. Reopen it and fsync before the rename publishes it;
            # otherwise a power loss can leave a rename to unwritten blocks.
            tmp_fd = os.open(tmp_path, os.O_RDONLY)
            try:
                os.fsync(tmp_fd)
            finally:
                os.close(tmp_fd)
            os.replace(tmp_path, str(path))
            CorpusIndex._fsync_dir(path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _rebuild_stable_id_map(self) -> None:
        """Rebuild the stable_id → FAISS positional index lookup map."""
        self._stable_id_to_pos = {
            chunk.id: pos for pos, chunk in enumerate(self._chunks)
        }
        # Also rebuild section_to_positions
        self._section_to_positions = {}
        for pos, chunk in enumerate(self._chunks):
            sid = chunk.section_id
            if sid:
                self._section_to_positions.setdefault(sid, []).append(pos)

    def _rebuild_toc_metadata(self) -> None:
        """Rebuild section_map, toc_trees, and section_to_positions from chunk metadata.

        Called on every load (the ToC is derived state, not a persisted file)
        and after indexing.
        """
        # Rebuild section_map: section_id → list of chunk_ids
        self._section_map = {}
        for chunk in self._chunks:
            sid = chunk.section_id
            if sid:
                self._section_map.setdefault(sid, []).append(chunk.id)

        # Rebuild toc_trees: source_path → tree dict
        self._toc_trees = {}
        for chunk in self._chunks:
            src = chunk.source_path
            if src not in self._toc_trees:
                # Build a minimal toc tree for this document
                self._toc_trees[src] = self._build_toc_tree_for_doc(src)

        # Rebuild section_to_positions
        self._section_to_positions = {}
        for pos, chunk in enumerate(self._chunks):
            sid = chunk.section_id
            if sid:
                self._section_to_positions.setdefault(sid, []).append(pos)

    def _build_toc_tree_for_doc(self, source_path: str) -> dict:
        """Build a ToC tree for a single document from its chunks.

        Returns a nested dict:
        {"title": str, "heading": str, "level": int, "children": [...], "chunk_count": int, "structured": bool}
        """
        doc_chunks = [c for c in self._chunks if c.source_path == source_path]
        if not doc_chunks:
            return {"title": "", "heading": "", "level": 0, "children": [], "chunk_count": 0, "structured": False}

        # Check if document has structure (any non-empty heading_path)
        has_structure = any(c.heading_path for c in doc_chunks)

        if not has_structure:
            # Non-structured document
            filename = os.path.basename(source_path)
            return {
                "title": filename,
                "heading": "",
                "level": 0,
                "children": [],
                "chunk_count": len(doc_chunks),
                "structured": False,
            }

        # Build nested tree from heading_paths
        # Collect all unique heading_paths to determine tree structure
        title = doc_chunks[0].heading_path[0] if doc_chunks[0].heading_path else os.path.basename(source_path)

        root = {
            "title": title,
            "heading": title,
            "level": 1,
            "children": [],
            "chunk_count": 0,
            "structured": True,
        }

        # Track nodes by heading_path tuple for nesting
        nodes_by_path: dict[tuple[str, ...], dict] = {(title,): root}

        for chunk in doc_chunks:
            hp = chunk.heading_path
            # Every chunk belongs to the root, including one with no heading
            # path. Ancestors are incremented on the way down, so each node's
            # count is its whole subtree and the root is the sum of its
            # children rather than a second tally of len(doc_chunks).
            root["chunk_count"] += 1
            if not hp:
                continue

            # Walk down the heading_path, creating nodes as needed
            current_path: tuple[str, ...] = (hp[0],)
            current_node = root

            for i, heading in enumerate(hp[1:], start=1):
                current_path = current_path + (heading,)
                if current_path not in nodes_by_path:
                    new_node = {
                        "title": heading,
                        "heading": heading,
                        "level": i + 1,
                        "children": [],
                        "chunk_count": 0,
                        "structured": True,
                    }
                    current_node["children"].append(new_node)
                    nodes_by_path[current_path] = new_node
                current_node = nodes_by_path[current_path]
                current_node["chunk_count"] += 1

        return root

    # ---- BM25 methods ----

    def _build_bm25_index(self, chunks: list[Chunk]) -> None:
        """Build BM25 index from chunk texts.

        Full rebuild on every index() call — BM25 is cheap to build
        (pure token frequency counting, no model inference).
        """
        try:
            import bm25s
        except ImportError:
            logger.warning("bm25s not installed; BM25 hybrid search will be unavailable")
            self._bm25_retriever = None
            self._bm25_corpus_texts = []
            return

        if not chunks:
            self._bm25_retriever = None
            self._bm25_corpus_texts = []
            return

        texts = [c.text for c in chunks]
        try:
            corpus_tokens = bm25s.tokenize(texts, show_progress=False)
            self._bm25_retriever = bm25s.BM25()
            self._bm25_retriever.index(corpus_tokens, show_progress=False)
            self._bm25_corpus_texts = texts
            logger.debug(f"Built BM25 index for '{self.corpus.name}' with {len(texts)} chunks")
        except Exception as e:
            logger.error(f"Failed to build BM25 index for '{self.corpus.name}': {e}")
            self._bm25_retriever = None
            self._bm25_corpus_texts = []

    def _remove_bm25_dir(self) -> None:
        """Remove the persisted BM25 generation, tolerating its absence.

        Handles both the directory ``bm25s`` writes today and a legacy single
        file at the same path. Best-effort: a removal that fails is logged, not
        raised, because the save path must not fail the whole index for a
        best-effort sparse index.
        """
        try:
            if self.bm25_path.is_dir():
                shutil.rmtree(self.bm25_path)
            elif self.bm25_path.exists():
                self.bm25_path.unlink()
        except OSError as e:
            logger.warning(
                f"Failed to remove BM25 index for '{self.corpus.name}': {e}"
            )

    def _read_bm25_signature(self) -> str:
        """Return the signature stored with the on-disk generation, or "".

        Fail-closed: a missing sidecar (OSError) or a corrupt one (malformed
        JSON / undecodable bytes, i.e. ValueError subclasses such as
        ``json.JSONDecodeError`` and ``UnicodeDecodeError``) both yield "" so
        the caller discards the generation instead of propagating the error
        through ``_load()``.
        """
        try:
            with open(self.bm25_path / BM25_SIGNATURE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return ""
        if not isinstance(data, dict):
            return ""
        return str(data.get("signature", ""))

    def _save_bm25(self) -> None:
        """Make the on-disk BM25 generation match the in-memory retriever.

        The retriever's existence is the single source of truth on this path: a
        rebuild that failed or produced nothing leaves no retriever, so the
        previous generation is *removed* rather than left for a later load to
        pair with the new chunks (issue #139).

        A real generation is written into a sibling temp dir and swapped in, so
        a crash can never publish a half-written or mixed directory. The
        signature sidecar goes inside the temp dir, before the swap, so an
        index is never visible without the signature that validates it.
        """
        if self._bm25_retriever is None:
            self._remove_bm25_dir()
            return

        texts = list(self._bm25_corpus_texts)
        tmp_dir: Path | None = None
        try:
            # Same parent as the live dir: the publish rename must not cross a
            # filesystem boundary and degrade into a copy.
            tmp_dir = Path(
                tempfile.mkdtemp(dir=str(self.index_dir), prefix=".bm25_index.")
            )
            self._bm25_retriever.save(str(tmp_dir), corpus=texts)
            self._atomic_write_json(
                tmp_dir / BM25_SIGNATURE_FILE,
                {"signature": _bm25_signature(texts)},
            )
        except Exception as e:
            logger.error(f"Failed to save BM25 index for '{self.corpus.name}': {e}")
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            return

        # Replacing a non-empty directory is not portable (os.replace onto an
        # existing dir fails), so the old generation goes first. This index is
        # cheap to rebuild and the failure directions are not symmetric: a
        # missing dir fails closed, a stale one is the bug this fixes.
        self._remove_bm25_dir()
        try:
            os.replace(str(tmp_dir), str(self.bm25_path))
            self._fsync_dir(self.bm25_path)
        except OSError as e:
            logger.error(
                f"Failed to publish BM25 index for '{self.corpus.name}': {e}"
            )
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _load_bm25(self) -> None:
        """Load the BM25 generation only if it matches the current chunks.

        Fails closed. A signature mismatch, a missing sidecar (a pre-fix dir),
        or any load error leaves ``_bm25_retriever`` None, so ``has_bm25_index``
        is False and ``search_bm25`` refuses, instead of pairing the old rows
        with the new chunks.

        The directory is deliberately not touched here: this runs under the read
        lock, and the next successful build replaces the generation anyway.
        """
        try:
            import bm25s
        except ImportError:
            logger.warning("bm25s not installed; BM25 hybrid search will be unavailable")
            self._bm25_retriever = None
            return

        self._bm25_retriever = None
        if not self.bm25_path.exists():
            return

        expected = _bm25_signature([c.text for c in self._chunks])
        if self._read_bm25_signature() != expected:
            logger.warning(
                "BM25 index for '%s' was built from different chunk texts "
                "(stale generation); discarding it until the next reindex",
                self.corpus.name,
            )
            return

        try:
            self._bm25_retriever = bm25s.BM25.load(
                str(self.bm25_path),
            )
            logger.debug(f"Loaded BM25 index for '{self.corpus.name}'")
        except Exception as e:
            logger.error(f"Failed to load BM25 index for '{self.corpus.name}': {e}")
            self._bm25_retriever = None

    @property
    def has_bm25_index(self) -> bool:
        """True when a BM25 retriever is available for this corpus.

        The retriever is what ``search_bm25`` uses. ``_bm25_corpus_texts`` is
        only populated during a build and is not restored from disk on load,
        so it must not be part of this check: a retriever loaded from disk is
        fully usable with an empty ``_bm25_corpus_texts``.

        Callers must have loaded the corpus first (``_load()`` under the read
        lock), as ``search_bm25`` and the eval preflight already do.
        """
        return self._bm25_retriever is not None

    def _result_dict(
        self,
        chunk: Chunk,
        score: float,
        raw_score: float,
        distance: float | None,
    ) -> dict:
        """Build a search-result dict shared by every search path.

        Args:
            chunk: The chunk being returned.
            score: Corpus-weighted score.
            raw_score: Unweighted score as the backend reported it.
            distance: ``1 - raw_score`` for a dense (cosine) hit, or ``None``
                for a sparse-only hit: there is no dense score to measure, so
                there is no distance either.
        """
        return {
            "chunk_id": f"{self.corpus.name}:{chunk.id}",
            "summary": chunk.summary,
            "location": f"{chunk.source_path}#{chunk.heading}".rstrip("#"),
            "source_path": chunk.source_path,
            "filename": os.path.basename(chunk.source_path),
            "corpus": self.corpus.name,
            "topic": self.corpus.topic,
            "score": score,
            "raw_score": raw_score,
            "distance": distance,
            "heading_path": chunk.heading_path,
            "section_id": chunk.section_id,
        }

    def search_bm25(self, query: str, top_k: int = 5) -> list[dict]:
        """BM25 keyword search on this corpus.

        Args:
            query: Search query text.
            top_k: Number of results to return.

        Returns:
            List of result dicts with chunk data and score (same format as search()).
        """
        try:
            import bm25s
        except ImportError:
            return []

        # Acquire read lock, load if needed, snapshot state
        with self._rwlock.read_lock():
            self._load()
            retriever = self._bm25_retriever
            chunks_snapshot = list(self._chunks)

        if retriever is None or not chunks_snapshot:
            return []

        try:
            query_tokens = bm25s.tokenize([query], show_progress=False)
            fetch_k = min(top_k * 3, len(chunks_snapshot))
            results, scores = retriever.retrieve(
                query_tokens, k=fetch_k, show_progress=False
            )
        except Exception as e:
            logger.error(f"BM25 search failed for '{self.corpus.name}': {e}")
            return []

        # Map BM25 results to chunk dicts
        out = []
        result_indices = results[0]  # bm25s returns 2D array
        result_scores = scores[0]

        for idx, score in zip(result_indices, result_scores):
            if idx < 0 or idx >= len(chunks_snapshot):
                continue

            # A zero BM25 score is the absence of a match, not a weak one:
            # bm25s returns top_k*3 rows regardless of relevance, so padding
            # arrives with score 0.0. Keeping them makes hybrid look noisy and
            # hands the relevance floor nothing to judge (there is no dense
            # score on a sparse-only hit).
            if float(score) <= 0.0:
                continue

            chunk = chunks_snapshot[idx]

            # Filter out stale results
            if not os.path.exists(chunk.source_path):
                continue

            # Apply corpus weight
            weighted_score = float(score) * self.corpus.weight

            out.append(
                self._result_dict(chunk, weighted_score, float(score), None)
            )

            if len(out) >= top_k:
                break

        return out

    # ---- End BM25 methods ----

    def _load_faiss_with_recovery(self):
        """Load FAISS index with validation and backup recovery.

        Tries the primary .fai file first. If it's missing or corrupted,
        falls back to the .fai.bak backup. If both fail, starts fresh.
        Logs warnings on all fallback paths.
        """
        import faiss

        backup_path = self.faiss_path.with_suffix(".fai.bak")

        # Try primary index
        if self.faiss_path.exists():
            try:
                index = faiss.read_index(str(self.faiss_path))
                return index
            except Exception as e:
                logger.warning(
                    f"FAISS index load failed for '{self.corpus.name}': {e}, "
                    f"trying backup"
                )

        # Try backup
        if backup_path.exists():
            try:
                index = faiss.read_index(str(backup_path))
                logger.warning(
                    f"Recovered FAISS index from backup for '{self.corpus.name}' "
                    f"({index.ntotal} vectors)"
                )
                return index
            except Exception as e:
                logger.warning(
                    f"FAISS backup also corrupted for '{self.corpus.name}': {e}, "
                    f"starting fresh"
                )

        # Fresh index
        if self.faiss_path.exists() or backup_path.exists():
            logger.warning(
                f"No valid FAISS index found for '{self.corpus.name}', starting fresh"
            )
        return faiss.IndexFlatIP(self.embedder.dimensions)

    def _check_dense_metric(self, *, require_floor: bool = False) -> None:
        """Validate the dense index metric, proportionally to what is at stake.

        A wrong metric only corrupts the *relevance floor*, not ordinary
        ranking: ``raw_score`` still orders hits correctly either way, since
        smaller-is-better is handled by FAISS itself. So:

        - plain search: warn once and continue. Refusing here would make an
          unexpected index unusable for the feature that does not depend on it.
        - a search that sets ``max_distance``: raise. There the identity
          ``similarity == raw_score`` is load-bearing, and a silent mis-filter
          would drop the best chunks.
        """
        if self._faiss_index is None:
            return
        if _scores_are_cosine(self._faiss_index):
            return

        if require_floor:
            import faiss

            raise RuntimeError(
                "The dense index does not rank by inner product "
                f"(metric_type={getattr(self._faiss_index, 'metric_type', None)!r}, "
                f"expected faiss.METRIC_INNER_PRODUCT={faiss.METRIC_INNER_PRODUCT}), "
                "so raw_score is not a cosine similarity and max_distance "
                "(1 - cosine) cannot be applied. Omit max_distance, or re-index "
                "to recreate the index as IndexFlatIP."
            )

        if not getattr(self, "_metric_warned", False):
            self._metric_warned = True
            logger.warning(
                "Corpus '%s': dense index does not rank by inner product, so "
                "raw_score is not a cosine similarity and max_distance is "
                "unavailable for this corpus. Plain search is unaffected.",
                self.corpus.name,
            )

    def _load(self):
        """Load existing index and metadata from disk.

        Idempotent and thread-safe: a fast unlocked check avoids lock contention
        on the common (already-loaded) path, while ``_load_lock`` ensures only
        one thread actually populates the shared state. Other threads block on
        the lock and then observe ``self._loaded`` as True.
        """
        if self._loaded:
            return

        with self._load_lock:
            # Double-checked: another thread may have loaded while we waited.
            if self._loaded:
                return

            self._load_unlocked()
            # Set the flag LAST, after all shared state is fully populated.
            self._loaded = True

    def _load_unlocked(self) -> None:
        """Populate index state from disk. Caller must hold ``_load_lock``."""
        # Load file hashes
        if self.hashes_path.exists():
            with open(self.hashes_path, "r") as f:
                self._file_hashes = json.load(f)

        # Load metadata (chunks with text for get_chunk retrieval)
        if self.metadata_path.exists():
            with open(self.metadata_path, "r") as f:
                meta = json.load(f)
                self._chunks = [
                    Chunk(
                        id=c["id"],
                        heading=c.get("heading", ""),
                        text=c.get("text", ""),
                        source_path=c.get("source_path", ""),
                        char_offset=c.get("char_offset", 0),
                        metadata=c.get("metadata", {}),
                        heading_path=c.get("heading_path", []),  # Migration guard: default [] for old indexes
                        section_id=c.get("section_id", ""),  # Migration guard: default "" for old indexes
                    )
                    for c in meta
                ]

        # The ToC (section_map, toc_trees, section_to_positions) is derived
        # from the chunks, so rebuild it on every load instead of persisting a
        # cache. A stale toc_metadata.json from an older install is left
        # untouched and never read.
        self._rebuild_toc_metadata()

        # Load FAISS index (with backup recovery)
        self._faiss_index = self._load_faiss_with_recovery()
        self._check_dense_metric()

        # Rebuild stable ID lookup map
        self._rebuild_stable_id_map()

        # Load BM25 index
        self._load_bm25()

    def _save(self):
        """Persist index and metadata to disk with atomic writes.

        Write order (crash-safe):
        1. Metadata JSON (atomic) — if this succeeds but FAISS write fails,
           old FAISS index still matches old metadata (safe, indices align)
        2. FAISS index (atomic) — temp + rename
        3. File hashes (atomic)
        4. BM25 index — best-effort save (not critical for crash safety)
        """
        # 1. Write metadata FIRST (atomic)
        self._atomic_write_json(self.metadata_path, [c.to_dict() for c in self._chunks])

        # 1b. Backup existing FAISS index before overwriting
        if self.faiss_path.exists():
            backup_path = self.faiss_path.with_suffix(".fai.bak")
            try:
                import shutil
                shutil.copy2(str(self.faiss_path), str(backup_path))
            except Exception as e:
                logger.warning(
                    f"Failed to backup FAISS index for '{self.corpus.name}': {e}"
                )

        # 2. Write FAISS index (atomic: temp + rename)
        self._atomic_write_faiss(self._faiss_index, self.faiss_path)

        # 3. Write file hashes (atomic)
        self._atomic_write_json(self.hashes_path, self._file_hashes)

        # 4. Write BM25 index (best-effort)
        self._save_bm25()

    def _acquire_lock(self) -> bool:
        """
        Acquire an exclusive file lock for indexing this corpus.

        Uses fcntl.flock on POSIX and msvcrt.locking on Windows. Returns True
        if the lock was acquired, False if it was not. On failure, the reason
        is recorded in ``self._lock_failure`` so callers can tell the cases
        apart and word the error accordingly.

        Three modes, two of which fail CLOSED (return False):

        * ``fcntl`` / ``msvcrt`` available, region free -> True. The descriptor
          stays open until ``_release_lock()``.
        * ``fcntl`` / ``msvcrt`` available, region held by another process ->
          False, ``_lock_failure = "held by another process"``. Fail closed:
          a second indexer must not write metadata.json / FAISS concurrently.
        * Lock file could not be opened (permissions, a directory at that
          path, a path too long, an antivirus share-mode denial on Windows)
          -> False, ``_lock_failure = "lock file could not be opened: <err>"``.
          Fail closed: without a descriptor there can be no lock, and
          proceeding unlocked is what let two indexers interleave before.

        Fail-open mode, deliberately kept: if neither fcntl nor msvcrt can be
        imported there is no locking primitive on this platform at all. A
        warning is logged and True is returned so indexing still runs, since
        refusing to index would break the tool everywhere such a platform
        exists. ``_lock_failure`` is left None in this mode.

        The file is opened ``"a+b"`` (O_CREAT|O_RDWR|O_APPEND). Never ``"w"``:
        opening with ``"w"`` truncated the lock file before any lock was taken,
        which on Windows can make the OS reject the truncation while another
        process holds byte 0 -- and that rejection used to be swallowed into
        "proceeding unlocked". ``a+b`` creates the file if missing and never
        truncates; ``seek(0)`` below positions the msvcrt byte-range lock.

        Without a platform lock, two concurrent index runs against the same
        corpus can interleave their writes to metadata.json / *.faiss and
        produce a corrupt or half-updated index.
        """
        self._lock_kind = None
        self._lock_failure = None
        try:
            self._lock_fd = open(self.lock_path, "a+b")
        except OSError as e:
            self._lock_fd = None
            self._lock_failure = f"lock file could not be opened: {e}"
            logger.warning(
                "Could not open lock file %s: %s; refusing to index unlocked",
                self.lock_path, e,
            )
            return False

        try:
            import fcntl
        except ImportError:
            fcntl = None

        if fcntl is not None:
            try:
                fcntl.flock(self._lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._lock_kind = "fcntl"
                return True
            except OSError:
                self._lock_failure = "held by another process"
                self._close_lock_fd()
                return False

        try:
            import msvcrt
        except ImportError:
            msvcrt = None

        if msvcrt is not None:
            try:
                # Lock 1 byte at offset 0. msvcrt.locking works on the file
                # descriptor and raises OSError when the region is held.
                self._lock_fd.seek(0)
                msvcrt.locking(self._lock_fd.fileno(), msvcrt.LK_NBLCK, 1)
                self._lock_kind = "msvcrt"
                return True
            except OSError:
                self._lock_failure = "held by another process"
                self._close_lock_fd()
                return False

        logger.warning(
            "No file locking available on this platform (no fcntl or msvcrt); "
            "file locking disabled"
        )
        self._close_lock_fd()
        return True

    def _close_lock_fd(self) -> None:
        """Close and forget the lock file descriptor."""
        if getattr(self, "_lock_fd", None):
            try:
                self._lock_fd.close()
            except OSError:
                pass
        self._lock_fd = None

    def _release_lock(self) -> None:
        """Release the file lock."""
        if not getattr(self, "_lock_fd", None):
            return

        kind = getattr(self, "_lock_kind", None)
        try:
            if kind == "fcntl":
                import fcntl
                fcntl.flock(self._lock_fd.fileno(), fcntl.LOCK_UN)
            elif kind == "msvcrt":
                import msvcrt
                self._lock_fd.seek(0)
                msvcrt.locking(self._lock_fd.fileno(), msvcrt.LK_UNLCK, 1)
        except (OSError, ImportError):
            pass
        self._close_lock_fd()
        self._lock_kind = None
        # A released lock is no longer a reason for the next index() to report
        # a failure; _acquire_lock() resets it anyway, but keep the invariant
        # (failure reason implies no lock held) true after release as well.
        self._lock_failure = None

    def _scan_files(self) -> list[str]:
        """Scan corpus directory for files to index."""
        corpus_path = Path(self.corpus.path)
        if not corpus_path.exists():
            logger.warning(f"Corpus path does not exist: {corpus_path}")
            return []

        files = []
        skipped_symlinks = 0
        for root, dirs, filenames in os.walk(corpus_path):
            # Filter out excluded dirs
            dirs[:] = [d for d in dirs if d not in self.indexing.exclude_dirs]

            for filename in filenames:
                file_path = os.path.join(root, filename)
                ext = Path(filename).suffix.lower()

                if ext not in self.corpus.extensions:
                    continue

                # A symlink can point outside the corpus (os.walk already does
                # not follow directory symlinks; file symlinks need the same
                # treatment), so index only files that live in the corpus.
                if os.path.islink(file_path):
                    logger.debug(f"Skipping symlinked file: {file_path}")
                    skipped_symlinks += 1
                    continue

                # Check file size
                try:
                    size = os.path.getsize(file_path)
                    if size > self.indexing.max_file_size:
                        logger.warning(f"File too large ({size} bytes): {file_path}")
                        continue
                except OSError:
                    continue

                files.append(file_path)

        if skipped_symlinks:
            logger.debug(
                f"Skipped {skipped_symlinks} symlinked file(s) in '{self.corpus.name}'"
            )

        return sorted(files)

    def _rebuild_index(self, keep_files: set[str]) -> None:
        """
        Rebuild the FAISS index from scratch, keeping only chunks from files in keep_files.

        Triggered whenever a file was deleted or changed: the surviving chunk
        texts are re-embedded and the FAISS index is rebuilt from them, so no
        stale vector survives in the index.
        """
        import faiss

        logger.info(f"Rebuilding index for corpus '{self.corpus.name}' (stale vector cleanup)")

        # Collect chunks that belong to still-existing files
        keep_chunks = []
        keep_texts = []
        keep_headings = []
        for chunk in self._chunks:
            if chunk.source_path in keep_files:
                keep_chunks.append(chunk)
                keep_texts.append(chunk.text)
                keep_headings.append(chunk.heading)

        # Re-embed and rebuild
        if keep_texts:
            if getattr(self.embedder, 'preprocess', False):
                embed_texts = [
                    EmbeddingService.preprocess_text(t, h)
                    for t, h in zip(keep_texts, keep_headings)
                ]
            else:
                embed_texts = keep_texts
            embeddings = self.embedder.embed(embed_texts)
            self._faiss_index = faiss.IndexFlatIP(self.embedder.dimensions)
            self._faiss_index.add(embeddings)
        else:
            self._faiss_index = faiss.IndexFlatIP(self.embedder.dimensions)

        self._chunks = keep_chunks
        # Rebuild stable ID lookup map after reordering
        self._rebuild_stable_id_map()

    def index(self, force: bool = False) -> dict:
        """
        Index (or re-index) this corpus.

        Args:
            force: If True, re-index all files even if unchanged.

        Returns:
            Stats dict: files_indexed, chunks_created, files_skipped, errors, duration_ms
        """
        # Acquire file lock to prevent concurrent indexing of the same corpus
        if not self._acquire_lock():
            # Distinguish contention from an unusable lock file. The contention
            # message is kept verbatim: scripts and users already match on it.
            if self._lock_failure == "held by another process":
                return {
                    "corpus": self.corpus.name,
                    "error": f"indexing in progress for corpus {self.corpus.name}",
                }
            reason = self._lock_failure or "unknown lock error"
            return {
                "corpus": self.corpus.name,
                "error": (
                    f"could not acquire lock for corpus {self.corpus.name}: "
                    f"{reason}; refusing to index"
                ),
            }

        try:
            with self._rwlock.write_lock():
                return self._do_index(force)
        finally:
            self._release_lock()

    def _do_index(self, force: bool) -> dict:
        """Internal indexing logic (called under write lock)."""
        start = time.time()
        self._load()

        files = self._scan_files()
        files_indexed = 0
        chunks_created = 0
        files_skipped = 0
        errors = []

        # When force=True, reset the index to avoid duplicate vectors.
        # We keep existing chunks/hashes for incremental skip logic, but
        # rebuild FAISS + chunks from scratch so re-indexing is idempotent.
        if force:
            import faiss
            self._faiss_index = faiss.IndexFlatIP(self.embedder.dimensions)
            self._chunks = []
            self._file_hashes = {}
            self._rebuild_stable_id_map()
            # Reset BM25 state too
            self._bm25_retriever = None
            self._bm25_corpus_texts = []
            # Clear embedding cache on force reindex
            if hasattr(self.embedder, 'clear_cache'):
                self.embedder.clear_cache()

        new_chunks: list[Chunk] = []
        new_embeddings: list[np.ndarray] = []

        # Keep track of which files still exist (for cleanup)
        current_files = set()

        # Files whose content changed since the last run. A changed file is
        # never in the "deleted" set (its hash entry is overwritten before
        # that set is computed), so it is tracked separately and cleaned up
        # the same way (issue #62).
        changed_files = set()

        for file_path in files:
            current_files.add(file_path)

            # Compute file hash once (used for both change detection and storage)
            file_hash = sha256_file(file_path)

            # Check if file changed (incremental)
            if not force and self.indexing.incremental and \
                    self._file_hashes.get(file_path) == file_hash:
                files_skipped += 1
                continue

            # The file is being (re)indexed. If it was already indexed with a
            # different hash, its old chunks are stale - record it BEFORE the
            # hash entry is overwritten below so cleanup can drop them. Only a
            # file that finishes this run counts as changed: a file whose
            # conversion or embedding fails keeps its previous chunks, because
            # losing a document to a transient error is worse than one stale
            # chunk surviving until the next successful run (issue #62).
            pending_change = file_path in self._file_hashes

            # Convert to markdown
            try:
                md_text = self.converter.convert(file_path)
            except Exception as e:
                errors.append({"file": file_path, "error": str(e)})
                logger.error(f"Failed to convert {file_path}: {e}")
                continue

            # Chunk (pass overlap from config)
            try:
                file_chunks = chunk_file(
                    file_path=file_path,
                    markdown_text=md_text,
                    max_size=self.chunking.max_size,
                    table_aware=self.chunking.table_aware,
                    split_on_headings=self.chunking.split_on_headings,
                    overlap=self.chunking.overlap,
                )
            except Exception as e:
                errors.append({"file": file_path, "error": str(e)})
                logger.error(f"Failed to chunk {file_path}: {e}")
                continue

            # Embed (with optional preprocessing for better semantic signal)
            try:
                if getattr(self.embedder, 'preprocess', False):
                    texts = [
                        EmbeddingService.preprocess_text(c.text, c.heading)
                        for c in file_chunks
                    ]
                else:
                    texts = [c.text for c in file_chunks]
                if texts:
                    embeddings = self.embedder.embed(texts)
                    new_chunks.extend(file_chunks)
                    new_embeddings.append(embeddings)
            except Exception as e:
                errors.append({"file": file_path, "error": str(e)})
                logger.error(f"Failed to embed {file_path}: {e}")
                continue

            # Update hash (reuse cached hash from earlier)
            self._file_hashes[file_path] = file_hash
            if pending_change:
                changed_files.add(file_path)
            files_indexed += 1
            chunks_created += len(file_chunks)

        # Clean up deleted files
        deleted = set(self._file_hashes.keys()) - current_files
        if deleted:
            for f in deleted:
                logger.info(f"File removed: {f}")
                self._file_hashes.pop(f, None)

        if changed_files or deleted:
            # A changed file's old chunks are stale in exactly the same way a
            # deleted file's chunks are: the file still exists, so the
            # read-time stale filter cannot catch them. Drop every chunk that
            # belongs to a changed or deleted file (the new chunks for changed
            # files have not been appended yet), append the new chunks, and
            # rebuild the FAISS index from the surviving chunks. The rebuild
            # is unconditional - a below-threshold duplicate is invisible to
            # the user, so correctness wins over the re-embedding cost.
            stale_files = changed_files | deleted
            self._chunks = [c for c in self._chunks if c.source_path not in stale_files]
            self._chunks.extend(new_chunks)
            self._rebuild_index(current_files)
        else:
            # Add new embeddings to FAISS index
            if new_embeddings:
                import numpy as np

                all_new = np.vstack(new_embeddings)
                self._faiss_index.add(all_new)
                self._chunks.extend(new_chunks)

        # Rebuild stable ID map (positions may have changed)
        self._rebuild_stable_id_map()

        # Rebuild ToC metadata (section_map, toc_trees, section_to_positions)
        self._rebuild_toc_metadata()

        # Build BM25 index from all current chunks (full rebuild — cheap)
        self._build_bm25_index(self._chunks)

        # Save
        self._save()

        duration_ms = int((time.time() - start) * 1000)
        stats = {
            "corpus": self.corpus.name,
            "files_indexed": files_indexed,
            "chunks_created": chunks_created,
            "files_skipped": files_skipped,
            "errors": errors,
            "duration_ms": duration_ms,
        }
        logger.info(f"Indexed {self.corpus.name}: {stats}")
        return stats

    def search(self, query_vector: np.ndarray, top_k: int = 5) -> list[dict]:
        """
        Search this corpus index (dense/FAISS).

        Args:
            query_vector: Pre-embedded query vector (normalized).
            top_k: Number of results to return.

        Returns:
            List of result dicts with chunk data and score.
        """
        # Hold the read lock across the FAISS search call. The read lock allows
        # many concurrent readers but excludes writers, so a concurrent
        # index.add() (which mutates the underlying C++ faiss.IndexFlatIP) cannot
        # run while we search. Searching the native index outside the lock would
        # be a data race on the shared native object (undefined behavior).
        with self._rwlock.read_lock():
            self._load()
            faiss_index = self._faiss_index
            chunks_snapshot = list(self._chunks)  # shallow copy for consistent reads

            if faiss_index is None or faiss_index.ntotal == 0:
                return []

            # Warn-only here: CorpusIndex.search does not know whether the
            # caller applies a floor. Searcher raises when one is requested.
            self._check_dense_metric()

            # Over-fetch to compensate for stale results that will be filtered out
            fetch_k = min(top_k * 3, faiss_index.ntotal)

            # Deferred to first use (#32).
            import numpy as np

            # Search FAISS while holding the read lock
            scores, indices = faiss_index.search(
                query_vector.reshape(1, -1).astype(np.float32),
                fetch_k,
            )

        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < 0 or idx >= len(chunks_snapshot):
                continue

            chunk = chunks_snapshot[idx]

            # Filter out stale results: skip chunks whose source file no longer exists
            if not os.path.exists(chunk.source_path):
                continue

            # Apply corpus weight
            weighted_score = float(score) * self.corpus.weight

            results.append(
                self._result_dict(
                    chunk, weighted_score, float(score), 1.0 - float(score)
                )
            )

            # Stop once we have enough valid results
            if len(results) >= top_k:
                break

        return results

    def get_chunk(self, stable_id: str) -> dict | None:
        """Get full chunk content by stable chunk ID.

        Args:
            stable_id: The chunk's stable SHA256-based ID.

        Returns:
            Chunk dict or None if not found.
        """
        with self._rwlock.read_lock():
            self._load()

            pos = self._stable_id_to_pos.get(stable_id)
            if pos is None or pos < 0 or pos >= len(self._chunks):
                return None

            chunk = self._chunks[pos]
            return {
                "chunk_id": f"{self.corpus.name}:{stable_id}",
                "text": chunk.text,
                "source": chunk.source_path,
                "heading": chunk.heading,
                "corpus": self.corpus.name,
                "char_count": chunk.char_count,
                "heading_path": chunk.heading_path,
                "section_id": chunk.section_id,
            }

    def search_section(
        self,
        query_vector: np.ndarray,
        section_filter: str,
        top_k: int = 5,
        *,
        require_floor: bool = False,
    ) -> list[dict]:
        """
        Search within a specific section using brute-force cosine similarity.

        Args:
            query_vector: Pre-embedded query vector (normalized).
            section_filter: Section ID to search within (or heading_path prefix).
            top_k: Number of results to return.

        Returns:
            List of result dicts with chunk data and score.
        """
        with self._rwlock.read_lock():
            self._load()
            faiss_index = self._faiss_index
            chunks_snapshot = list(self._chunks)
            section_to_positions = dict(self._section_to_positions)

        if faiss_index is None or faiss_index.ntotal == 0:
            return []

        self._check_dense_metric(require_floor=require_floor)

        # Deferred to first use (#32).
        import numpy as np

        # Try direct section_id match first
        positions = section_to_positions.get(section_filter, [])

        # If no direct match, try heading_path prefix matching
        if not positions:
            filter_lower = section_filter.lower()
            for s_positions in section_to_positions.values():
                # Check if any chunk in this section has a heading_path that matches
                for pos in s_positions:
                    if pos < len(chunks_snapshot):
                        chunk = chunks_snapshot[pos]
                        if chunk.heading_path:
                            # Check if any heading in the path equals the filter,
                            # or if the joined path starts with the filter
                            joined = " ".join(chunk.heading_path).lower()
                            if (filter_lower in [h.lower() for h in chunk.heading_path]
                                    or joined.startswith(filter_lower)):
                                positions.extend(s_positions)
                                break

        if not positions:
            return []  # Section not found

        # Get vectors for these positions via FAISS reconstruct
        vectors = []
        valid_positions = []
        for pos in positions:
            if pos < len(chunks_snapshot):
                vec = np.zeros((1, self.embedder.dimensions), dtype=np.float32)
                faiss_index.reconstruct(pos, vec[0])
                vectors.append(vec[0])
                valid_positions.append(pos)

        if not vectors:
            return []

        vectors_array = np.array(vectors, dtype=np.float32)

        # Brute-force cosine similarity (dot product since L2-normalized)
        query_2d = query_vector.reshape(1, -1).astype(np.float32)
        scores = (query_2d @ vectors_array.T)[0]  # shape: (n_positions,)

        # Sort by score descending
        sorted_indices = np.argsort(-scores)

        results = []
        # Walk the whole ranked list and stop once top_k *valid* chunks are
        # collected, the same shape search() uses: a stale candidate must not
        # consume a slot and silently shrink the result set below top_k.
        for i in sorted_indices:
            pos = valid_positions[i]
            chunk = chunks_snapshot[pos]

            if not os.path.exists(chunk.source_path):
                continue

            weighted_score = float(scores[i]) * self.corpus.weight

            results.append(
                self._result_dict(
                    chunk, weighted_score, float(scores[i]), 1.0 - float(scores[i])
                )
            )

            if len(results) >= top_k:
                break

        return results

    def get_section_chunks(self, section_id: str) -> list[Chunk]:
        """Get all chunks belonging to a section by section_id.

        Args:
            section_id: The section identifier.

        Returns:
            List of Chunk objects in the section, sorted by char_offset.
        """
        with self._rwlock.read_lock():
            self._load()
            chunks_snapshot = list(self._chunks)
            section_map = dict(self._section_map)

        chunk_ids = section_map.get(section_id, [])
        if not chunk_ids:
            return []

        # Find chunks by ID
        id_set = set(chunk_ids)
        section_chunks = [c for c in chunks_snapshot if c.id in id_set]
        # Sort by char_offset to maintain document order
        section_chunks.sort(key=lambda c: c.char_offset)
        return section_chunks

    def get_toc_tree(self, source_path: str | None = None) -> dict:
        """Get table of contents for this corpus.

        Args:
            source_path: If specified, return ToC for that document only.
                         If None, return a list of all documents with their top-level info.

        Returns:
            ToC tree dict for a single document, or dict with list of all docs.
        """
        with self._rwlock.read_lock():
            self._load()
            toc_trees = dict(self._toc_trees)

        if source_path:
            return toc_trees.get(source_path, {
                "title": os.path.basename(source_path),
                "heading": "",
                "level": 0,
                "children": [],
                "chunk_count": 0,
                "structured": False,
            })

        # Return all documents
        docs = []
        for src_path, tree in toc_trees.items():
            docs.append({
                "filename": os.path.basename(src_path),
                "source_path": src_path,
                "title": tree.get("title", os.path.basename(src_path)),
                "structured": tree.get("structured", False),
                "chunk_count": tree.get("chunk_count", 0),
                "top_level_headings": [
                    child["heading"] for child in tree.get("children", [])
                ] if tree.get("structured") else [],
            })

        return {"documents": docs, "total": len(docs)}

    def list_documents(self) -> list[dict]:
        """List all indexed documents in this corpus.

        Returns metadata for each tracked file: source_path, filename,
        chunk count, file size, and last_indexed timestamp.
        """
        with self._rwlock.read_lock():
            self._load()

            # Count chunks per source_path
            chunk_counts: dict[str, int] = {}
            for chunk in self._chunks:
                chunk_counts[chunk.source_path] = (
                    chunk_counts.get(chunk.source_path, 0) + 1
                )

            docs = []
            for source_path in self._file_hashes:
                filename = os.path.basename(source_path)
                try:
                    file_size = os.path.getsize(source_path)
                except OSError:
                    file_size = 0

                # Get last_indexed from metadata file mtime
                try:
                    mtime = os.path.getmtime(str(self.metadata_path))
                    last_indexed = int(mtime)
                except OSError:
                    last_indexed = 0

                docs.append({
                    "source_path": source_path,
                    "filename": filename,
                    "corpus": self.corpus.name,
                    "chunk_count": chunk_counts.get(source_path, 0),
                    "file_size": file_size,
                    "last_indexed": last_indexed,
                })
            return docs

    def get_document_text(self, source_path: str) -> dict | None:
        """Get full converted text of a document by source_path.

        Args:
            source_path: Absolute path to the source file within this corpus.

        Returns:
            Dict with text, source_path, filename, corpus, file_size,
            chunk_count, or None if not found.
        """
        with self._rwlock.read_lock():
            self._load()

            # Check if this file is tracked
            if source_path not in self._file_hashes:
                return None

            # Check if file exists on disk
            if not os.path.exists(source_path):
                return None

            # Convert the file to markdown text
            try:
                text = self.converter.convert(source_path)
            except Exception as e:
                logger.error(f"Failed to convert {source_path}: {e}")
                return None

            # Count chunks for this document
            chunk_count = sum(
                1 for c in self._chunks if c.source_path == source_path
            )

            try:
                file_size = os.path.getsize(source_path)
            except OSError:
                file_size = 0

            return {
                "source_path": source_path,
                "filename": os.path.basename(source_path),
                "corpus": self.corpus.name,
                "text": text,
                "char_count": len(text),
                "file_size": file_size,
                "chunk_count": chunk_count,
            }

    @property
    def stats(self) -> dict:
        """Index statistics."""
        with self._rwlock.read_lock():
            self._load()
            return {
                "corpus": self.corpus.name,
                "total_chunks": len(self._chunks),
                "total_vectors": self._faiss_index.ntotal if self._faiss_index else 0,
                "files_tracked": len(self._file_hashes),
                "bm25_available": self._bm25_retriever is not None,
            }

    @property
    def indexed_at(self) -> int:
        """Metadata mtime as a UNIX timestamp, or 0 when nothing is indexed.

        The metadata file is written by :meth:`_save` before the FAISS bytes, so
        this is the "last index run finished writing metadata" time. It is a
        display value only; freshness decisions use :meth:`index_signature`.
        """
        try:
            return int(self.metadata_path.stat().st_mtime)
        except OSError:
            return 0

    def index_signature(self) -> tuple:
        """Read-only fingerprint of this corpus's index files on disk.

        Returns one ``(mtime_ns, size, ino)`` triple per file, or ``None`` for a
        missing one, in a fixed order: metadata, FAISS primary and its backup,
        file hashes, the BM25 directory and its signature file. The UI compares
        this before and after loading a fresh Searcher so an external reindex is
        noticed without touching the load/save path, inode is included so an
        atomic replace that keeps mtime and size is still visible, and the
        directory entry catches a BM25 snapshot swapped in as a whole.
        """
        paths = (
            self.metadata_path,
            self.faiss_path,
            self.faiss_path.with_suffix(".fai.bak"),
            self.hashes_path,
            self.bm25_path,
            self.bm25_path / BM25_SIGNATURE_FILE,
        )
        signature = []
        for path in paths:
            try:
                st = path.stat()
            except OSError:
                signature.append(None)
            else:
                signature.append((st.st_mtime_ns, st.st_size, st.st_ino))
        return tuple(signature)