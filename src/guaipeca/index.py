"""FAISS + BM25 index management per corpus.

Each corpus gets its own FAISS index + BM25 index + metadata JSON.
Supports incremental indexing (file hash check) and persistence.

Production safety features:
- A corpus's index lives in a generation folder (``gen-<id>``) named by an
  atomic ``current.json`` pointer, so publishing is one ``os.replace`` and a
  reader never assembles a set from two builds (guaipeca#193)
- Atomic JSON writes (temp + rename) to prevent corruption on crash
- Atomic FAISS writes (temp + rename) to prevent corruption on crash
- Metadata written LAST inside the staging folder (crash-safe ordering)
- Thread-safe access via read-write pattern (concurrent readers, exclusive writer)
- File locking (fcntl.flock) to prevent concurrent indexing of the same corpus
- Stable chunk IDs (SHA256-based) with lookup map for retrieval across rebuilds
- Stale chunk cleanup: deleted or changed files drop their old chunks and trigger an index rebuild; search also filters out results from deleted files
- BM25 sparse keyword index alongside FAISS dense vector index
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # issue #32: annotation-only, must not cost an import
    import numpy as np

from . import domains, layout, services, targets
from . import target_id as tid
from .chunking import Chunk, chunk_file, extract_section_bodies
from .config import ChunkingConfig, CorpusConfig, IndexingConfig, corpus_name_problem
from .converter import Converter
from .embedding import EmbeddingService
from .hashing import sha256_file

logger = logging.getLogger(__name__)

# How many times a reader re-tries a load whose generation changed underneath
# it before giving up. Defined here, in the core, and imported by the UI, so
# the two paths cannot drift to different patience (guaipeca#193).
_STABLE_ATTEMPTS = 3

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


def _generation_paths(gen_dir: Path) -> dict[str, Path]:
    """Every artefact path inside one generation folder.

    One place that knows the artefact names, used by the builder (writing into
    a staging folder) and by the reader (loading a folder the pointer named).
    """
    return {
        "metadata": gen_dir / "metadata.json",
        "faiss": gen_dir / "faiss_index.fai",
        "faiss_backup": gen_dir / "faiss_index.fai.bak",
        "hashes": gen_dir / "file_hashes.json",
        "bm25": gen_dir / "bm25_index",
        "records": gen_dir / "document_records.json",
    }


def _signature_for(gen_dir: Path) -> tuple:
    """The six ``(mtime_ns, size, ino)`` triples of one generation folder.

    The same six entries, in the same order, that
    :meth:`CorpusIndex.index_signature` reports for the live generation — so a
    reader can fingerprint the folder it is about to load, and the UI keeps
    detecting an external reindex.
    """
    paths = _generation_paths(gen_dir)
    ordered = (
        paths["metadata"],
        paths["faiss"],
        paths["faiss_backup"],
        paths["hashes"],
        paths["bm25"],
        paths["bm25"] / BM25_SIGNATURE_FILE,
    )
    signature = []
    for path in ordered:
        try:
            st = path.stat()
        except OSError:
            signature.append(None)
        else:
            signature.append((st.st_mtime_ns, st.st_size, st.st_ino))
    return tuple(signature)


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
        self.converter = converter or services.build_default_converter()

        # Defensive: a hand-built CorpusConfig bypasses config validation, and
        # the name becomes a path component under data_dir immediately below.
        problem = corpus_name_problem(corpus.name)
        if problem is not None:
            raise ValueError(
                f"Invalid corpus name {corpus.name!r}: {problem}"
            )

        # Paths. ``index_dir`` is the corpus directory and keeps the lock;
        # the artefacts live in whichever generation folder ``current.json``
        # names (see ``guaipeca.layout``).
        self.index_dir = Path(indexing.data_dir) / "corpora" / corpus.name
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.lock_path = self.index_dir / "corpus.lock"

        # Staging folder of the build in progress, if any. While it is set the
        # artefact paths below resolve into it, so ``_save()`` writes the new
        # generation without ever touching a folder a reader can name.
        self._staging_dir: Path | None = None

        # The generation the in-memory state was loaded from, and its
        # signature at that moment. ``refresh_if_changed`` compares against it.
        self._loaded_generation: Path | None = None
        self._committed_signature: tuple | None = None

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

        # Document records (guaipeca#259) for the generation this object is
        # building; written by ``_save`` inside the generation folder.  The
        # handle and its lifecycle live in the corpus-level registry instead.
        self._document_records: dict[str, dict] = {}
        # The chunk-metadata producer's seam: #257 supplies a payload through
        # this callable, which receives ``(document_handle, source_path)``.
        # Left None, the producer writes only the owning document handle, so
        # every chunk is attributable without any payload configured.
        self.chunk_metadata_provider = None
        # The active taxonomy's version, when one is deployed (guaipeca#257).
        # Readers use it to report the §7.2 ``default`` list for a document that
        # carries no stored assignment; None keeps today's record shape.
        self.domain_taxonomy_version: int | None = None
        # A broken deployment domain file, as reported by whoever built this
        # index (guaipeca#257). A build refuses to run while it is set: the
        # files are read before the per-file loop, and a run without them would
        # publish a generation whose records silently lost their assignments.
        self.domain_config_error: str | None = None
        # The paths the last ``index()`` run scanned, or ``None`` when it did
        # not reach the scan (a refused deployment file or lock). The coverage
        # warning compares override keys against this set, not against the
        # documents the provider happened to be called for (adjudication F1).
        self.scanned_paths: set[str] | None = None

        # Thread safety: read-write lock for concurrent search / exclusive indexing
        self._rwlock = _ReadWriteLock()
        # Serializes lazy loading: only one thread may populate index state from
        # disk at a time; others wait and then reuse the loaded index.
        self._load_lock = threading.Lock()
        # Serializes *state publication* (guaipeca#193, F10). A reload runs
        # while readers hold the shared read lock, so it cannot take the write
        # lock to swap its state; readers instead take this lock only around
        # the few field reads that must see one generation together.
        self._reload_lock = threading.Lock()

        # Inter-process index lock state. _lock_failure records why the last
        # _acquire_lock() gave up, so callers can distinguish "another indexer
        # is running" from "the lock file itself is unusable".
        self._lock_kind: str | None = None
        self._lock_fd = None
        self._lock_failure: str | None = None
        # True between a successful ``_acquire_lock`` and ``_release_lock``.
        # The pruner's second condition (Q4): only the lock holder may delete a
        # folder, because a folder it did not create might belong to a live
        # builder.
        self._lock_held = False

    # ---- artefact locations -------------------------------------------

    @property
    def generation_dir(self) -> Path | None:
        """The live generation folder, or ``None`` when nothing is published."""
        return layout.live_generation_dir(self.index_dir)

    @property
    def _artefact_dir(self) -> Path:
        """Where the artefact paths below currently point.

        The build's staging folder while a build is in progress, otherwise the
        live generation, otherwise ``corpora/<name>/<name>`` — a target a
        first index has and the publisher immediately overrides. There is no
        flat fallback: a leftover flat artefact from an old install must not
        be read as if it were current (Q5).
        """
        if self._staging_dir is not None:
            return self._staging_dir
        gen_dir = self.generation_dir
        if gen_dir is not None:
            return gen_dir
        return self.index_dir / self.corpus.name

    @property
    def faiss_path(self) -> Path:
        return self._artefact_dir / "faiss_index.fai"

    @property
    def metadata_path(self) -> Path:
        return self._artefact_dir / "metadata.json"

    @property
    def hashes_path(self) -> Path:
        return self._artefact_dir / "file_hashes.json"

    @property
    def bm25_path(self) -> Path:
        """Directory ``bm25s`` saves the sparse generation into."""
        return self._artefact_dir / "bm25_index"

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

    def _remove_bm25_dir(self, bm25_dir: Path | None = None) -> None:
        """Remove the persisted BM25 generation, tolerating its absence.

        Handles both the directory ``bm25s`` writes today and a legacy single
        file at the same path. Best-effort: a removal that fails is logged, not
        raised, because the save path must not fail the whole index for a
        best-effort sparse index.
        """
        target = self.bm25_path if bm25_dir is None else bm25_dir
        try:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        except OSError as e:
            logger.warning(
                f"Failed to remove BM25 index for '{self.corpus.name}': {e}"
            )

    def _read_bm25_signature(self, bm25_dir: Path | None = None) -> str:
        """Return the signature stored with the on-disk generation, or "".

        Fail-closed: a missing sidecar (OSError) or a corrupt one (malformed
        JSON / undecodable bytes, i.e. ValueError subclasses such as
        ``json.JSONDecodeError`` and ``UnicodeDecodeError``) both yield "" so
        the caller discards the generation instead of propagating the error
        through ``_load()``.
        """
        target = self.bm25_path if bm25_dir is None else bm25_dir
        try:
            with open(target / BM25_SIGNATURE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return ""
        if not isinstance(data, dict):
            return ""
        return str(data.get("signature", ""))

    def _save_bm25(self) -> None:
        """Write the in-memory sparse generation into the build's folder.

        The retriever's existence is the single source of truth on this path: a
        rebuild that failed or produced nothing leaves no retriever, so the
        previous generation is *removed* rather than left for a later load to
        pair with the new chunks (issue #139).

        A real generation is written into a temp dir inside the target folder
        and renamed into place, so a crash can never publish a half-written
        directory. The signature sidecar goes inside the temp dir, before the
        swap, so an index is never visible without the signature that validates
        it. Since guaipeca#193 the target is the *staging* folder during a
        build, so the remove-then-rename window is inside a folder no reader
        can name.
        """
        if self._bm25_retriever is None:
            self._remove_bm25_dir()
            return

        texts = list(self._bm25_corpus_texts)
        tmp_dir: Path | None = None
        target = self.bm25_path
        try:
            # Same parent as the live dir: the publish rename must not cross a
            # filesystem boundary and degrade into a copy.
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_dir = Path(
                tempfile.mkdtemp(dir=str(target.parent), prefix=".bm25_index.")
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
        self._remove_bm25_dir(target)
        try:
            os.replace(str(tmp_dir), str(target))
            self._fsync_dir(target)
        except OSError as e:
            logger.error(
                f"Failed to publish BM25 index for '{self.corpus.name}': {e}"
            )
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _load_bm25(
        self, bm25_dir: Path | None = None, chunks: list[Chunk] | None = None
    ):
        """Load the BM25 generation only if it matches the chunks it pairs with.

        Returns the retriever, or None; callers assign it to
        ``_bm25_retriever``. Nothing here writes to ``self``, because a reload
        runs while other readers hold the shared read lock (F10) and a cleared
        retriever there is a spurious "No BM25 index found".

        Fails closed. A signature mismatch, a missing sidecar (a pre-fix dir),
        or any load error yields None, so ``has_bm25_index`` is False and
        ``search_bm25`` refuses, instead of pairing the old rows with the new
        chunks.

        The directory is deliberately not touched here: this runs under the read
        lock, and the next successful build replaces the generation anyway.
        """
        try:
            import bm25s
        except ImportError:
            logger.warning("bm25s not installed; BM25 hybrid search will be unavailable")
            return None

        bm25_dir = self.bm25_path if bm25_dir is None else bm25_dir
        if not bm25_dir.exists():
            return None

        texts = [c.text for c in (self._chunks if chunks is None else chunks)]
        expected = _bm25_signature(texts)
        if self._read_bm25_signature(bm25_dir) != expected:
            logger.warning(
                "BM25 index for '%s' was built from different chunk texts "
                "(stale generation); discarding it until the next reindex",
                self.corpus.name,
            )
            return None

        try:
            retriever = bm25s.BM25.load(
                str(bm25_dir),
            )
            logger.debug(f"Loaded BM25 index for '{self.corpus.name}'")
            return retriever
        except Exception as e:
            logger.error(f"Failed to load BM25 index for '{self.corpus.name}': {e}")
            return None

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

    def search_bm25(
        self,
        query: str,
        top_k: int = 5,
        *,
        snapshot=None,
        scope: Sequence[int] | None = None,
    ) -> list[dict]:
        """BM25 keyword search on this corpus.

        Args:
            query: Search query text.
            top_k: Number of results to return.
            snapshot: Optional ``(chunks, faiss, bm25)`` trio pinned by a
                multi-corpus request so the sparse half uses the same
                generation as its dense half (Q3).
            scope: Optional chunk positions to restrict the candidate set to
                (guaipeca#253). ``None`` keeps today's global top-k window.
                A scope is scored as a **subset**: no global window is
                consulted, so a chunk outside ``top_k * 3`` is still reachable
                (the starvation the post-filter shape could not avoid).

        Returns:
            List of result dicts with chunk data and score (same format as search()).
        """
        try:
            import bm25s
        except ImportError:
            return []

        # Acquire read lock, load if needed, snapshot state. The retriever is
        # keyed to the chunk texts it was built from, so both come from one
        # snapshot (F10).
        if snapshot is None:
            with self._rwlock.read_lock():
                self._load()
                chunks_snapshot, _faiss, retriever = self._snapshot_state()
                chunks_snapshot = list(chunks_snapshot)
        else:
            chunks_snapshot, _faiss, retriever = snapshot
            chunks_snapshot = list(chunks_snapshot)

        if retriever is None or not chunks_snapshot:
            return []

        try:
            query_tokens = bm25s.tokenize([query], show_progress=False)
            if scope is None:
                fetch_k = min(top_k * 3, len(chunks_snapshot))
                results, scores = retriever.retrieve(
                    query_tokens, k=fetch_k, show_progress=False
                )
                # Map BM25 results to chunk dicts. bm25s returns 2D arrays.
                candidates = list(zip(results[0], scores[0]))
            else:
                # The scoped path scores the subset and never calls the global
                # window: ``retrieve(k=...)`` returns ``k`` rows regardless of
                # the mask, so a mask applied after it would re-introduce the
                # window that starves a target (premises §3, first limit).
                # ``get_scores`` returns the vector; the walk below is ours.
                import numpy as np

                positions = sorted({int(p) for p in scope})
                limit = min(len(chunks_snapshot), int(retriever.scores["num_docs"]))
                positions = [p for p in positions if 0 <= p < limit]
                if not positions:
                    return []
                mask = np.zeros(int(retriever.scores["num_docs"]), dtype=np.float32)
                mask[positions] = 1.0
                # The query must reach the retriever as **strings**, so it maps
                # them through its own vocabulary: ``bm25s.tokenize([query])``
                # builds a fresh vocabulary of its own, and the ids it hands
                # back are meaningless here (measured: token id 0 of the query
                # vocabulary scored an unrelated chunk at 1.22).  Strings keep
                # duplicates and order, matching ``retrieve``'s own mapping.
                id_to_token = {
                    token_id: token
                    for token, token_id in query_tokens.vocab.items()
                }
                query_strings = [
                    id_to_token[i] for i in query_tokens.ids[0]
                ]
                all_scores = retriever.get_scores(
                    query_strings, weight_mask=mask
                )
                # The list is a *ranking*: ``_rrf_fuse`` reads list position as
                # rank (``enumerate(sparse_results)``), so corpus order would
                # hand a scoped hybrid a rank unrelated to the scores
                # (guaipeca#253, R3). Descending score it is, matching the
                # unscoped path's order for the same documents. Ties break by
                # ascending position, the same rule the scoped dense path uses
                # (D7, ``np.argsort(..., kind="stable")``); the unscoped path's
                # tie order comes from ``np.flip(np.argsort(...))`` over a
                # partitioned subset, which is not a rule to reproduce, so this
                # one is deterministic rather than identical.
                candidates = sorted(
                    ((p, float(all_scores[p])) for p in positions),
                    key=lambda pair: (-pair[1], pair[0]),
                )
        except Exception as e:
            logger.error(f"BM25 search failed for '{self.corpus.name}': {e}")
            return []

        out = []
        for idx, score in candidates:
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

    def _load_faiss_with_recovery(self, gen_dir: Path | None = None):
        """Load FAISS for one generation from its own primary ``faiss_index.fai``.

        Only the named generation's primary is accepted. FAISS carries no
        generation, model or content identity — an index file is vectors under
        sequential labels — so a file from any other build cannot be proven to
        belong to this generation's chunks. A count match is not an identity:
        two generations with the same chunk count and different texts pass the
        I1 count check while ranking the live text by another build's vectors
        (guaipeca#200).

        The two former fallbacks are therefore refused:

        * the sibling backup file next to the primary is written by copying
          the *previous* live generation's primary into the staging folder
          (see ``_save``), so it describes an earlier build, not this one;
        * the previous generation folder is, by definition, another build.

        If the primary is missing or unreadable this logs a warning and returns
        a fresh empty index. Paired with the generation's chunks that trips I1
        (0 vectors over N chunks) and enters the existing chain: retry -> whole
        previous in-memory snapshot -> ``GenerationUnstable`` -> previous
        snapshot kept; the next reindex rebuilds. A legitimately empty
        generation (0 chunks) still loads. This never reads the backup file,
        never reads another generation folder, and never rewrites the pointer.
        Readers read; only the builder publishes.

        ``gen_dir`` defaults to the live generation (the loader passes the
        folder it resolved, so this also works for a folder the pointer does
        not name, such as a test's copy). ``gen_dir is None`` means the corpus
        has no live generation (never built, or an unreadable/dangling
        pointer): a fresh empty index, with no other folder consulted (F1).
        """
        import faiss

        if gen_dir is None:
            gen_dir = self.generation_dir
        paths = _generation_paths(gen_dir) if gen_dir is not None else None
        primary = paths["faiss"] if paths else self.faiss_path

        if primary.exists():
            try:
                return faiss.read_index(str(primary))
            except Exception as e:
                logger.warning(
                    "FAISS index load failed for '%s': %s; refusing "
                    "cross-generation recovery and starting fresh",
                    self.corpus.name, e,
                )
        elif paths is not None:
            logger.warning(
                "FAISS index missing for '%s' in %s; refusing "
                "cross-generation recovery and starting fresh",
                self.corpus.name, gen_dir,
            )
        return faiss.IndexFlatIP(self.embedder.dimensions)

    def _check_dense_metric(
        self, index=None, *, require_floor: bool = False
    ) -> None:
        """Validate the dense index metric, proportionally to what is at stake.

        A wrong metric only corrupts the *relevance floor*, not ordinary
        ranking: ``raw_score`` still orders hits correctly either way, since
        smaller-is-better is handled by FAISS itself. So:

        - plain search: warn once and continue. Refusing here would make an
          unexpected index unusable for the feature that does not depend on it.
        - a search that sets ``max_distance``: raise. There the identity
          ``similarity == raw_score`` is load-bearing, and a silent mis-filter
          would drop the best chunks.

        ``index`` is the object to judge; it defaults to the live
        ``_faiss_index``. A load passes the index it has not published yet.
        """
        if index is None:
            index = self._faiss_index
        if index is None:
            return
        if _scores_are_cosine(index):
            return

        if require_floor:
            import faiss

            raise RuntimeError(
                "The dense index does not rank by inner product "
                f"(metric_type={getattr(index, 'metric_type', None)!r}, "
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
        """Load the live generation into memory.

        Idempotent and thread-safe: a fast unlocked check avoids lock contention
        on the common (already-loaded) path, while ``_load_lock`` ensures only
        one thread actually populates the shared state. Other threads block on
        the lock and then observe ``self._loaded`` as True.

        The load commits a generation only as a whole. The pointer is resolved
        first, the six artefact signatures of *that folder* are read, the five
        artefacts are loaded, and the signatures are read again: a difference
        means the folder changed under us, so the result is thrown away and the
        whole sequence retried (``_STABLE_ATTEMPTS``). A reader therefore
        cannot commit a set assembled from two builds.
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
        """Populate index state from the live generation. Caller holds ``_load_lock``."""
        last_error: Exception | None = None

        for attempt in range(1, _STABLE_ATTEMPTS + 1):
            gen_dir = self.generation_dir
            if gen_dir is None:
                # No live generation: a corpus that was never built (or whose
                # pointer is unreadable). Empty state, not an error.
                self._reset_state()
                self._loaded_generation = None
                self._committed_signature = None
                return

            sig_before = _signature_for(gen_dir)
            try:
                self._load_generation(gen_dir)
            except GeneratorExit:
                raise
            except Exception as e:  # pragma: no cover - defensive
                last_error = e
                logger.warning(
                    "Failed to load generation %s for '%s' (attempt %d/%d): %s",
                    gen_dir.name, self.corpus.name, attempt,
                    _STABLE_ATTEMPTS, e,
                )
                continue

            if _signature_for(gen_dir) == sig_before and self.generation_dir == gen_dir:
                self._loaded_generation = gen_dir
                self._committed_signature = sig_before
                return

            logger.warning(
                "Generation %s for '%s' changed while loading "
                "(attempt %d/%d); retrying",
                gen_dir.name, self.corpus.name, attempt, _STABLE_ATTEMPTS,
            )

        # Every attempt saw the folder move. Keep serving the previous
        # consistent snapshot if there is one; otherwise refuse rather than
        # serve a mixture.
        previous = self._loaded_generation
        if previous is not None and previous.is_dir():
            logger.warning(
                "Index for '%s' did not stabilise; serving the previous %s",
                self.corpus.name, previous.name,
            )
            try:
                self._load_generation(previous)
                self._committed_signature = _signature_for(previous)
                return
            except Exception as e:  # pragma: no cover - defensive
                last_error = e

        raise layout.GenerationUnstable(
            f"index for corpus '{self.corpus.name}' is being rebuilt; "
            "no consistent generation is available yet"
        ) from last_error

    def _reset_state(self) -> None:
        """Forget everything loaded, e.g. when the corpus has no generation.

        A corpus with no live generation is not a broken corpus: it is one that
        has never been built. It still needs a usable empty dense index so a
        first build can ``add()`` to it, which is why a fresh index is created
        here rather than left as ``None``.

        Deliberately not ``_load_faiss_with_recovery(None)``: recovery answers
        "the pointer names a generation whose vectors are unreadable", and this
        state has no named generation at all. Starting from an empty index is
        what keeps an orphan folder's vectors out of a first build (F1).
        """
        import faiss

        self._chunks = []
        self._file_hashes = {}
        self._faiss_index = faiss.IndexFlatIP(self.embedder.dimensions)
        self._bm25_retriever = None
        self._bm25_corpus_texts = []
        self._rebuild_stable_id_map()
        self._rebuild_toc_metadata()

    def _load_generation(self, gen_dir: Path) -> None:
        """Load exactly one generation folder's five artefacts into memory.

        Shared by the reader (which passes the folder the pointer named) and by
        tests that load a non-live generation directly to prove it is
        complete. Nothing here reads the pointer, so it works on any folder.
        """
        paths = _generation_paths(gen_dir)

        # Read everything into locals first, then swap it in one place. A
        # reload runs while other threads hold the *read* lock (F10), so
        # clearing the fields in place would let a concurrent reader see
        # ``_chunks == []`` or ``_bm25_retriever is None`` and refuse a healthy
        # corpus. Nothing below writes to ``self`` until the final swap.
        chunks: list[Chunk] = []
        file_hashes: dict[str, str] = {}

        # Load file hashes
        if paths["hashes"].exists():
            with open(paths["hashes"], "r") as f:
                file_hashes = json.load(f)

        # Load metadata (chunks with text for get_chunk retrieval)
        if paths["metadata"].exists():
            with open(paths["metadata"], "r") as f:
                meta = json.load(f)
                chunks = [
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

        # Load FAISS from this generation's own primary only; no backup or
        # previous-generation fallback (guaipeca#200).
        faiss_index = self._load_faiss_with_recovery(gen_dir)
        self._check_dense_metric(faiss_index)

        # Load BM25 index, which validates against the chunks it will pair with.
        bm25_retriever = self._load_bm25(paths["bm25"], chunks)

        # I1: a generation is committed whole or not at all. Chunks and FAISS
        # vectors are one pair, and the loader reads vectors only from this
        # generation's own primary, so the pair cannot come from two builds.
        # A folder whose metadata was damaged can still hold N vectors over 0
        # chunks (or an unreadable primary leaves 0 vectors over N chunks).
        # Refusing here falls into _load_unlocked's retry -> previous snapshot
        # -> GenerationUnstable chain instead of committing an empty corpus
        # that reports success.
        if faiss_index is not None and faiss_index.ntotal != len(chunks):
            raise RuntimeError(
                f"generation {gen_dir.name} for corpus '{self.corpus.name}' "
                f"has {faiss_index.ntotal} vectors but {len(chunks)} chunks; "
                "refusing inconsistent generation"
            )

        # Publish the new state in one step under the reload lock. Readers that
        # need several fields to agree take the same lock (see
        # ``_snapshot_state``), so no reader can observe an emptied chunk list or
        # a cleared BM25 retriever while a reload is in progress (F10).
        with self._reload_lock:
            self._apply_loaded_state(
                chunks, file_hashes, faiss_index, bm25_retriever
            )

    def _snapshot_state(self):
        """Read the loaded state as one consistent snapshot.

        The read path holds the corpus read lock, but a reload swaps state under
        ``_reload_lock`` (it cannot take the write lock without deadlocking the
        reader that triggered it). Taking this lock for the duration of a
        multi-field read keeps the fields from being read across a swap.

        Returns ``(chunks, faiss_index, bm25_retriever)`` — the trio a search
        pairs together. The derived maps move with them in the same swap.
        """
        with self._reload_lock:
            return (self._chunks, self._faiss_index, self._bm25_retriever)

    def _apply_loaded_state(
        self,
        chunks: list[Chunk],
        file_hashes: dict,
        faiss_index,
        bm25_retriever,
    ) -> None:
        """Swap a completed load into the live state in one step.

        Caller holds ``_reload_lock``, so no reader can observe a half-swapped
        corpus (F10).
        """
        self._chunks = chunks
        self._file_hashes = file_hashes
        self._faiss_index = faiss_index
        self._bm25_retriever = bm25_retriever
        # The ToC (section_map, toc_trees, section_to_positions) is derived
        # from the chunks, so rebuild it on every load instead of persisting a
        # cache. A stale toc_metadata.json from an older install is left
        # untouched and never read.
        self._rebuild_toc_metadata()
        self._rebuild_stable_id_map()

    def refresh_if_changed(self) -> bool:
        """Reload the index if the live generation moved since the last commit.

        This is AC3's adoption path for a long-running process: the same
        ``index_signature()`` fingerprint the browser UI already polls, applied
        to a server that would otherwise serve its first load forever.

        The caller must **not** hold this corpus's read lock: the reload does not
        take the write lock (a reader that triggered it already holds the read
        lock, so upgrading would deadlock). Instead ``_load_generation`` swaps
        the state under ``_reload_lock`` and readers that pair several fields
        take the same lock via ``_snapshot_state`` (F10). ``_load_lock``
        serialises reloads.

        Returns True when state was reloaded, False when nothing moved. A load
        that cannot stabilise keeps the previous snapshot and returns False
        rather than raising: a request must not fail because a rebuild is in
        progress.
        """
        gen_dir = self.generation_dir
        current = _signature_for(gen_dir) if gen_dir is not None else None
        if (
            gen_dir is not None
            and gen_dir == self._loaded_generation
            and current == self._committed_signature
        ):
            return False

        with self._load_lock:
            gen_dir = self.generation_dir
            current = _signature_for(gen_dir) if gen_dir is not None else None
            if (
                (gen_dir is None and self._loaded_generation is None)
                or (
                    gen_dir is not None
                    and gen_dir == self._loaded_generation
                    and current == self._committed_signature
                )
            ):
                return False
            try:
                self._load_unlocked()
            except layout.GenerationUnstable as e:
                logger.warning("%s; keeping the previous snapshot", e)
                return False
            self._loaded = True
            return True

    def _save(self):
        """Write the in-memory state as a new generation in the staging folder.

        The single writer of a build's artefacts (``F5``), and it writes only
        into ``self._staging_dir`` — never into a folder the pointer names, so
        no reader can observe a partially written generation.

        Write order inside the staging folder (crash-safe, and metadata last):

        1. FAISS index (atomic temp + rename), then the previous live
           generation's primary copied to ``faiss_index.fai.bak`` — only once
           the new primary is on disk, and only when the previous folder has
           one. The backup is retained for compatibility only: readers do not
           consult it on load (guaipeca#200).
        2. File hashes (atomic).
        3. BM25 generation (its remove-then-rename window is inside our own
           staging folder, invisible to readers).
        4. Metadata JSON (atomic) **last**: metadata is the table of contents
           every consumer starts from, so its presence marks a complete
           folder. The ordering is belt-and-braces — the folder is unreachable
           until the pointer names it — but it keeps a stray staging folder
           from ever looking indexable.
        """
        staging = self._staging_dir
        if staging is None:
            raise RuntimeError(
                "_save() writes a staging generation; _staging_dir is unset"
            )

        faiss_path = staging / "faiss_index.fai"
        backup_path = staging / "faiss_index.fai.bak"

        # 1. Write FAISS index (atomic: temp + rename)
        self._atomic_write_faiss(self._faiss_index, faiss_path)

        # 1b. Carry the previous generation's primary forward as this
        # generation's .bak, so the pair always describes two consecutive
        # builds rather than one artefact from an older layout.
        previous = self.generation_dir
        if previous is not None:
            previous_primary = previous / "faiss_index.fai"
            if previous_primary.exists():
                try:
                    shutil.copy2(str(previous_primary), str(backup_path))
                except Exception as e:
                    logger.warning(
                        f"Failed to backup FAISS index for '{self.corpus.name}': {e}"
                    )

        # 2. Write file hashes (atomic)
        self._atomic_write_json(staging / "file_hashes.json", self._file_hashes)

        # 3. Write BM25 index (best-effort)
        self._save_bm25()

        # 4. Write document records (atomic). One record per document, carrying
        # the converted text so a read does not re-convert (guaipeca#259).
        self._atomic_write_json(
            staging / "document_records.json", self._document_records
        )

        # 5. Write metadata LAST (atomic)
        self._atomic_write_json(
            staging / "metadata.json", [c.to_dict() for c in self._chunks]
        )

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
        # Cleared before any early return, so a refused run never leaves the
        # previous run's scan behind for the coverage warning to compare against.
        self.scanned_paths = None
        if self.domain_config_error is not None:
            # Nothing was published and no document was touched: the deployment
            # files are read before the per-file loop, so this costs no work and
            # leaves the live generation exactly as it was (guaipeca#257). The
            # refusal carries the same shape as its siblings below, so a caller
            # can tell "why nothing was published" from one key (F7).
            live = self.generation_dir
            return {
                "corpus": self.corpus.name,
                "published": False,
                "error": (
                    "domain configuration refused: "
                    f"{self.domain_config_error}"
                ),
                "refused_reason": "domain_config",
                "generation": None,
                "previous_generation": (
                    live.name if live is not None else None
                ),
            }
        # Acquire file lock to prevent concurrent indexing of the same corpus.
        # Taken BEFORE a generation name exists: two builders would otherwise
        # be free to pick the same name on a coarse clock, and an abandoned
        # folder could collide with a live one (guaipeca#193, Q4).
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

        self._lock_held = True
        try:
            with self._rwlock.write_lock():
                return self._do_index(force)
        finally:
            self._lock_held = False
            self._release_lock()

    def _check_override_keys(self, files: list[str]):
        """Pre-flight the loaded override's keys against this run's scan.

        ``None`` when the feature is off or the override covers the scan; the
        :class:`~guaipeca.domains.DomainConfigError` otherwise. The provider is
        the seam's own ``DomainAssigner``; a provider without ``overrides`` is
        not an override file reader (a test double), so nothing is compared.
        """
        provider = self.chunk_metadata_provider
        overrides = getattr(provider, "overrides", None)
        if overrides is None:
            return None
        mismatch = domains.check_override_keys(overrides, self.corpus.path, files)
        if mismatch is None:
            return None
        return domains.override_key_refusal(overrides, self.corpus.path, mismatch)

    def _scan_yields_no_chunks(self, files: list[str], known_hashes: dict) -> bool:
        """True when *no* scanned file can produce a chunk on this run.

        The F7 half of the empty-scan guard: files are present, so the "0 files
        scanned" test does not fire, but the publish would still replace a
        populated index with an empty one. Two disjoint ways that happens:

        1. every file is zero-length (truncated, or left as an empty shell), or
        2. every file's *new* content chunks to nothing while its old chunks are
           dropped (the unchanged-file case cannot reach here: those files are
           skipped by the build and keep their chunks).

        The check is deliberately cheap and conservative: it only calls the
        guard on files it can read, an unreadable file returns ``False``
        ("could yield a chunk") so a transient read error keeps today's
        behaviour, and an unchanged file short-circuits to ``False``.
        """
        if not files:
            return True
        for file_path in files:
            try:
                if known_hashes.get(file_path) == sha256_file(file_path):
                    # Unchanged and already known: skipped, chunks kept.
                    return False
                if os.path.getsize(file_path) == 0:
                    continue
                text = self.converter.convert(file_path)
            except Exception:
                # Whatever the builder cannot read here becomes an ``errors``
                # entry and keeps its previous chunks; never guess "empty".
                return False
            if chunk_file(
                file_path=file_path,
                markdown_text=text,
                max_size=self.chunking.max_size,
                table_aware=self.chunking.table_aware,
                split_on_headings=self.chunking.split_on_headings,
                overlap=self.chunking.overlap,
            ):
                return False
        return True

    def _do_index(self, force: bool) -> dict:
        """Internal indexing logic (called under write lock)."""
        start = time.time()
        refused_chunks = 0
        load_refused = False
        try:
            self._load()
        except layout.GenerationUnstable:
            # The loader refuses a live generation it cannot load consistently
            # (guaipeca#200: a corrupt primary is no longer substituted from
            # the backup or a previous generation). A builder can still
            # rebuild from the corpus source. Remember how many chunks the
            # refused generation's metadata claimed so the empty-scan guard
            # below stays armed, then drop state and re-embed everything.
            load_refused = True
            live = self.generation_dir
            if live is not None:
                try:
                    meta = json.loads(
                        _generation_paths(live)["metadata"].read_text(
                            encoding="utf-8"
                        )
                    )
                    refused_chunks = len(meta) if isinstance(meta, list) else 0
                except (OSError, ValueError):
                    refused_chunks = 0
            logger.warning(
                "Live generation%s for '%s' was refused; rebuilding from "
                "source",
                f" {live.name}" if live is not None else "",
                self.corpus.name,
            )
            self._reset_state()
            self._loaded_generation = None
            self._committed_signature = None

        files = self._scan_files()
        self.scanned_paths = set(files)
        # The coverage warning runs after this build, against the scan above; it
        # reads ``domain_config_error``, so a guard refusal set here is what
        # keeps it from restating the same typo as a log line.
        self.domain_config_error = None

        # Key-form guard (guaipeca#292). The deployment files are read before
        # this run and every document is classified from an override keyed by
        # path; a key form the walk did not emit matches nothing, and without
        # this check that is a log line while the run publishes an index whose
        # every scoped query returns zero. Refused here — after the scan, before
        # the registry, the chunk loop or any artefact — with the same shape as
        # the refused-*deployment* path above, so nothing is published and the
        # live generation is untouched.
        keys_error = self._check_override_keys(files)
        if keys_error is not None:
            # Recorded on the corpus as well as returned: ``refresh_domain_assigners``
            # clears this on its next refresh, so it describes *this* run and the
            # coverage warning it suppresses is this run's.
            self.domain_config_error = str(keys_error)
            return {
                "corpus": self.corpus.name,
                "published": False,
                "error": f"domain configuration refused: {keys_error}",
                "refused_reason": "domain_config",
                "generation": None,
                "previous_generation": (
                    self.generation_dir.name
                    if self.generation_dir is not None
                    else None
                ),
            }

        # Empty-scan guard (guaipeca#193, H2, widened by F7). A build that
            live = self.generation_dir
            return {
                "corpus": self.corpus.name,
                "published": False,
                "error": f"domain configuration refused: {keys_error}",
                "refused_reason": "domain_config",
                "generation": None,
                "previous_generation": (
                    live.name if live is not None else None
                ),
            }

        # Empty-scan guard (guaipeca#193, H2, widened by F7). A build that
        # would publish *zero chunks* is only benign when there is nothing to
        # lose. Over a live generation that has chunks it means the corpus path
        # is wrong, unmounted or extension-mismatched — or that the files are
        # there but yield no chunks — and publishing would silently replace a
        # good index with an empty one. Refuse instead, before any artefact is
        # written and before the pointer moves, so the previous generation
        # keeps serving.
        #
        # The condition is on the *resulting* chunk count, not on the scan
        # alone: "files found, zero chunks" empties the corpus just as
        # thoroughly as "no files found". Both cases are recognised here,
        # before the loop below, because both leave nothing to publish:
        #
        #   - no files scanned (H2 as originally settled): a wiped folder, a
        #     bad path, a missing mount;
        #   - files scanned but none of them can yield a chunk (F7): every file
        #     truncated to empty, or only whitespace/front-matter leftovers.
        #
        # An incremental build over unchanged files is *not* either case: it
        # skips them and keeps their chunks and vectors, so the live chunks
        # survive and nothing is published empty. Deliberately-empty corpora
        # (live chunks == 0) and --force over a genuinely emptied folder still
        # publish.
        new_chunks: list[Chunk] = []

        live_chunks = len(self._chunks) if self._chunks else refused_chunks
        if not force and live_chunks > 0:
            nothing_to_publish = (
                not files or self._scan_yields_no_chunks(files, self._file_hashes)
            )
            if nothing_to_publish:
                live = self.generation_dir
                scanned = (
                    "0 files scanned"
                    if not files
                    else f"0 chunks produced from {len(files)} file(s)"
                )
                logger.error(
                    "Refusing to publish an empty index for '%s': %s in %s "
                    "while the live generation has %d chunks "
                    "(override with --force)",
                    self.corpus.name, scanned, self.corpus.path,
                    live_chunks,
                )
                return {
                    "corpus": self.corpus.name,
                    "error": (
                        f"refusing to publish: {scanned} in {self.corpus.path} "
                        f"while the live index for '{self.corpus.name}' holds "
                        f"{live_chunks} chunks. Re-run with --force to "
                        "publish an empty index deliberately."
                    ),
                    "refused_reason": "empty_scan",
                    "generation": None,
                    "published": False,
                    "previous_generation": (
                        live.name if live is not None else None
                    ),
                }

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

        # Target-registry work (guaipeca#259). The registry is corpus level and
        # survives the generation, so ``force`` never resets it. Every scanned
        # path is hashed up front: the move/copy rule compares the whole
        # path -> sha256 set of one scan, which the per-file loop cannot answer
        # on its own, and the loop reuses the hashes instead of re-reading.
        scan_hashes = {file_path: sha256_file(file_path) for file_path in files}
        registry = targets.TargetRegistry.load(self.index_dir)
        registry_degradation = registry.degradation
        handles_before = len(registry.documents)
        handle_by_path = registry.apply_scan(scan_hashes)
        previous_records = self._load_document_records()
        if (
            registry_degradation is None
            and previous_records
            and not layout.registry_path(self.index_dir).exists()
        ):
            # A generation that still holds document records beside a registry
            # that is gone has lost its ids: that is memory lost, not a fresh
            # corpus (a pre-change generation has no records either). Say so
            # (guaipeca#259, F-3).
            registry_degradation = {
                "reason": "missing",
                "detail": (
                    f"the live generation holds {len(previous_records)} document "
                    "record(s) but the registry file is absent"
                ),
                "handles_recovered": 0,
            }
        if registry_degradation is not None:
            # A degraded load re-mints ids. The build still publishes (a
            # damaged sidecar must not stop a build), but the run says which
            # ids changed and why; silence is the defect (guaipeca#259, F-3).
            minted = len(registry.documents) - handles_before
            registry_degradation = dict(
                registry_degradation, handles_minted=minted
            )
            errors.append({
                "file": str(layout.registry_path(self.index_dir)),
                "error": (
                    "target registry "
                    f"{registry_degradation['reason']} "
                    f"({registry_degradation['detail']}): {minted} document "
                    "handle(s) re-minted, so an id stored for this corpus "
                    "before the damage no longer resolves to the same document"
                ),
            })
        records: dict[str, dict] = {}
        # Paths whose conversion and embedding finished this run. Only these
        # advance the registry's recorded sha256, so a failed file stays
        # ``stale`` and keeps serving its previous text (guaipeca#259, F-2).
        indexed_hashes: dict[str, str] = {}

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

            # Hash computed once in the scan pre-pass (used for both change
            # detection and storage).
            file_hash = scan_hashes[file_path]
            handle = handle_by_path[file_path]

            # Check if file changed (incremental)
            if not force and self.indexing.incremental and \
                    self._file_hashes.get(file_path) == file_hash and \
                    self._assignment_inputs_unchanged(
                        previous_records, handle, file_path
                    ):
                files_skipped += 1
                carried = self._carry_forward_record(
                    records, previous_records, handle, file_path, file_hash
                )
                if carried:
                    registry.clear_backfill_failure(handle)
                else:
                    # The generation holds no record for this document: it was
                    # built before document records existed (guaipeca#259,
                    # R2#4). The file is unchanged, so its chunks and vectors
                    # stay; only the record is missing. Read the text from the
                    # source and convert it once - the chunk texts cannot be
                    # joined back into a byte-identical conversion - and count
                    # the chunks this generation already holds. A later run
                    # carries the record forward like any other.
                    known_failure = registry.backfill_failure(handle, file_hash)
                    if known_failure is not None:
                        # This content already failed the one-time backfill, so
                        # converting it again buys nothing while the bytes are
                        # unchanged. Report the same error and keep waiting for
                        # the file to change (guaipeca#259, F-11).
                        errors.append({"file": file_path, "error": known_failure})
                    else:
                        self._backfill_skipped_record(
                            records, handle, file_path, file_hash, registry, errors
                        )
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
                self._carry_forward_failed_record(records, previous_records, handle)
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
                self._carry_forward_failed_record(records, previous_records, handle)
                continue

            # Chunk-metadata producer (guaipeca#259, R3). The write happens here,
            # in the chunk-construction path, never in the loader: every chunk
            # carries its owning document handle, and #257's payload (supplied
            # through ``chunk_metadata_provider``) rides in the same dict opaque.
            # One provider call per document feeds both sinks: the chunk
            # projection here and the document record below.
            payload = self._domain_payload(handle, file_path)
            chunk_metadata = self._chunk_metadata(payload, handle)
            for chunk in file_chunks:
                chunk.metadata = dict(chunk_metadata)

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
                self._carry_forward_failed_record(records, previous_records, handle)
                continue

            # Document record (guaipeca#259, R2). The converted text is stored
            # as converted, so reading the document target never re-converts the
            # source. A zero-chunk document gets a record too, which a per-chunk
            # payload dict could not represent.
            records[handle] = self._document_record(
                handle, file_path, file_hash, md_text, len(file_chunks), registry,
                domains=self._domains_of(payload),
                assignment_fingerprint=self._assignment_fingerprint(file_path),
                domain_taxonomy_version=self.domain_taxonomy_version,
            )
            registry.set_sections(handle, extract_section_bodies(md_text))
            registry.clear_backfill_failure(handle)

            # Update hash (reuse cached hash from earlier)
            self._file_hashes[file_path] = file_hash
            indexed_hashes[file_path] = file_hash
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

        # Commit the successful half of the scan, then write the registry
        # *before* the publish: the ids are durable before they go live
        # (guaipeca#259, F-4). A write failure refuses the publish, so a live
        # generation never names ids the corpus-level registry does not hold,
        # and the run reports a retryable failure instead of success. The
        # registry is still corpus level and outside the generation, so a
        # replacement never rolls it back (R1#9).
        registry.commit_indexed(indexed_hashes)
        try:
            registry.save(self.index_dir, CorpusIndex._atomic_write_json)
        except OSError as e:
            # Nothing is published. The in-memory build describes a generation
            # that does not exist, so drop it and let the next call reload the
            # live one. (A publish that fails after this point leaves the
            # registry one scan ahead of the live generation; that state is
            # reported to the caller rather than hidden, and the next run
            # reconciles it.)
            self._loaded = False
            live = self.generation_dir
            logger.error(
                "Refusing to publish '%s': the target registry at %s could not "
                "be written: %s",
                self.corpus.name, layout.registry_path(self.index_dir), e,
            )
            return {
                "corpus": self.corpus.name,
                "error": (
                    "refusing to publish: the target registry at "
                    f"{layout.registry_path(self.index_dir)} could not be "
                    f"written ({e}). Nothing was published; fix the write "
                    "and re-run."
                ),
                "refused_reason": "registry_write_failed",
                "generation": None,
                "published": False,
                "previous_generation": (
                    live.name if live is not None else None
                ),
                "registry_degradation": registry_degradation,
            }

        # Save: assemble a complete new generation in a staging folder and
        # publish it with one pointer replace.
        self._document_records = records
        previous_generation = self.generation_dir
        generation = self._build_and_publish(
            previous=(
                previous_generation.name if previous_generation is not None else None
            )
        )

        duration_ms = int((time.time() - start) * 1000)
        stats = {
            "corpus": self.corpus.name,
            "files_indexed": files_indexed,
            "chunks_created": chunks_created,
            "files_skipped": files_skipped,
            "errors": errors,
            "duration_ms": duration_ms,
            "generation": generation,
            "published": True,
            "previous_generation": (
                previous_generation.name if previous_generation is not None else None
            ),
            "refused_reason": None,
            # ``None`` on a healthy run; otherwise names a degraded registry
            # read (reason, detail, handles_recovered, handles_minted). The
            # same event is in ``errors`` for the operator (F-3).
            "registry_degradation": registry_degradation,
        }
        # The in-memory state now describes the generation we just published.
        self._loaded_generation = self.generation_dir
        if self._loaded_generation is not None:
            self._committed_signature = _signature_for(self._loaded_generation)
        if load_refused:
            # The refused load left _loaded False; the published generation is
            # now the in-memory state, so mark it loaded.
            self._loaded = True
        logger.info(f"Indexed {self.corpus.name}: {stats}")
        return stats

    def _build_and_publish(self, previous: str | None = None) -> str:
        """Write the in-memory state as a new generation and publish it.

        Every artefact is assembled in a fresh staging folder that no reader
        can name, fsynced, and then made reachable by exactly one
        ``os.replace`` of the pointer. Returns the published generation name.

        ``previous`` is the generation being replaced; it is retained so the
        corpus always has one step of history for the reader's whole-snapshot
        fallback and for the retained backup file (written, not read on load).

        On any failure the staging folder is removed and the exception
        propagates: the previous generation is still live and complete.
        """
        generation = layout.gen_dir_name()
        staging = self.index_dir / f"{layout.STAGING_PREFIX}{generation}"
        final = self.index_dir / generation
        staging.mkdir(parents=True, exist_ok=False)

        try:
            self._staging_dir = staging
            try:
                self._save()
            finally:
                self._staging_dir = None

            # The staging directory entry itself must be durable before the
            # pointer can name it, or a power loss could leave a pointer to a
            # folder whose files were never flushed.
            layout.fsync_dir(staging)

            # Give the complete folder its final name. The target is a name no
            # pointer names yet and no builder can hold (the lock was taken
            # before the name was chosen), so this rename cannot overwrite a
            # live generation.
            os.replace(str(staging), str(final))
            layout.fsync_dir(self.index_dir)

            layout.write_pointer(self.index_dir, generation)
        except BaseException:
            self._staging_dir = None
            shutil.rmtree(staging, ignore_errors=True)
            raise

        self._prune(keep=generation, retain=previous)
        return generation

    def _prune(self, *, keep: str, retain: str | None = None) -> None:
        """Delete superseded generations and abandoned staging folders.

        Two conditions, both required (Q4): the caller holds the corpus lock,
        and the folder is not the pointer's target. Without the lock a builder
        could delete the staging folder of a live builder; without the pointer
        check it could delete the generation it just published.

        The previous generation is retained deliberately: one step of history
        is what the reader's whole-snapshot fallback needs, and the backup
        file is kept (written, not read on load).
        """
        if not self._lock_held:
            logger.debug(
                "Not pruning '%s': the corpus lock is not held", self.corpus.name
            )
            return

        live = layout.read_pointer(self.index_dir)
        if live is None:
            return

        retained = {live, keep}
        if retain is not None:
            retained.add(retain)
        for gen_dir in layout.list_generations(self.index_dir):
            if gen_dir.name in retained:
                continue
            try:
                shutil.rmtree(gen_dir)
                logger.info(
                    "Removed superseded generation %s of '%s'",
                    gen_dir.name, self.corpus.name,
                )
            except OSError as e:
                logger.warning(
                    "Could not remove superseded generation %s: %s",
                    gen_dir.name, e,
                )

        # A staging folder here belongs to a builder that died: under the lock,
        # no live builder can own one.
        for staging in self.index_dir.glob(f"{layout.STAGING_PREFIX}*"):
            if not staging.is_dir():
                continue
            try:
                shutil.rmtree(staging)
                logger.info(
                    "Removed abandoned staging folder %s of '%s'",
                    staging.name, self.corpus.name,
                )
            except OSError as e:
                logger.warning(
                    "Could not remove abandoned staging folder %s: %s",
                    staging.name, e,
                )

    def search(
        self,
        query_vector: np.ndarray,
        top_k: int = 5,
        *,
        snapshot=None,
        scope: Sequence[int] | None = None,
    ) -> list[dict]:
        """
        Search this corpus index (dense/FAISS).

        Args:
            query_vector: Pre-embedded query vector (normalized).
            top_k: Number of results to return.
            snapshot: Optional ``(chunks, faiss, bm25)`` trio pinned by a
                multi-corpus request so dense and BM25 halves come from one
                generation (Q3).
            scope: Optional chunk positions to restrict the candidate set to
                (guaipeca#253). ``None`` keeps today's global top-k window,
                byte for byte. With a scope, the candidates **are** the scope:
                one vector is reconstructed per position, the whole set is
                scored by the same inner product, and no global top-k is
                consulted — so a chunk outside ``fetch_k`` is reachable.
                Ties rank by ascending position (§2.4, D7).

        Returns:
            List of result dicts with chunk data and score.
        """
        # Hold the read lock across the FAISS search call. The read lock allows
        # many concurrent readers but excludes writers, so a concurrent
        # index.add() (which mutates the underlying C++ faiss.IndexFlatIP) cannot
        # run while we search. Searching the native index outside the lock would
        # be a data race on the shared native object (undefined behavior).
        with self._rwlock.read_lock():
            if snapshot is None:
                self._load()
                # Take both fields together: a reload swaps them under
                # ``_reload_lock`` (F10), and pairing a new FAISS with old
                # chunks would mislabel every hit.
                chunks_snapshot, faiss_index, _bm25 = self._snapshot_state()
            else:
                chunks_snapshot, faiss_index, _bm25 = snapshot
            chunks_snapshot = list(chunks_snapshot)  # shallow copy for consistent reads

            if faiss_index is None or faiss_index.ntotal == 0:
                return []

            # Warn-only here: CorpusIndex.search does not know whether the
            # caller applies a floor. Searcher raises when one is requested.
            self._check_dense_metric(faiss_index)

            # Deferred to first use (#32).
            import numpy as np

            if scope is None:
                # Over-fetch to compensate for stale results that will be
                # filtered out.
                fetch_k = min(top_k * 3, faiss_index.ntotal)
                # Search FAISS while holding the read lock
                scores, indices = faiss_index.search(
                    query_vector.reshape(1, -1).astype(np.float32),
                    fetch_k,
                )
            else:
                # Candidate-set search over the scope, the shape
                # ``search_section`` already ships: reconstruct one vector per
                # position and score them all. No FAISS top-k is consulted.
                positions = sorted({int(p) for p in scope})
                limit = min(len(chunks_snapshot), faiss_index.ntotal)
                positions = [p for p in positions if 0 <= p < limit]
                if not positions:
                    return []
                vectors = np.zeros(
                    (len(positions), self.embedder.dimensions), dtype=np.float32
                )
                for row, pos in enumerate(positions):
                    faiss_index.reconstruct(pos, vectors[row])
                # Dot product: the index is L2-normalised (same metric as
                # ``IndexFlatIP.search``).
                scoped_scores = (
                    query_vector.reshape(1, -1).astype(np.float32) @ vectors.T
                )[0]
                # Stable, so equal scores keep ascending corpus order (D7).
                order = np.argsort(-scoped_scores, kind="stable")
                indices = np.array(
                    [[positions[i] for i in order]], dtype=np.int64
                )
                scores = np.array(
                    [[scoped_scores[i] for i in order]], dtype=np.float32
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
                # The stored chunk metadata, as the producer wrote it
                # (guaipeca#257): the owning document handle plus, when the
                # document is classified, its inherited domain entries. A deep
                # copy, because a payload's nested values are shared by every
                # chunk of the document: a caller that mutates what it gets
                # back must not reach the index's state (adjudication F5).
                "metadata": copy.deepcopy(chunk.metadata),
            }

    def resolve_section_positions(
        self,
        section_filter: str,
        chunks: Sequence[Chunk],
        *,
        section_to_positions: dict[str, list[int]] | None = None,
    ) -> list[int]:
        """Resolve a section id or heading-path prefix to chunk positions.

        Extracted verbatim from :meth:`search_section` (guaipeca#253) so the
        target-scope resolver can intersect a ``section_filter`` with a
        ``targets`` selection without a second copy of this logic. The
        behaviour is the one every existing caller already had: a direct
        ``section_id`` match first, then a heading-path prefix/fuzzy fallback.

        Args:
            section_filter: Section id, or a heading (prefix) to match.
            chunks: The pinned chunk list the positions index into.
            section_to_positions: Pre-built ``section_id -> positions`` map for
                ``chunks``; built here when omitted.

        Returns:
            Ascending chunk positions, empty when nothing matches.
        """
        if section_to_positions is None:
            section_to_positions = {}
            for pos, chunk in enumerate(chunks):
                sid = chunk.section_id
                if sid:
                    section_to_positions.setdefault(sid, []).append(pos)

        # Try direct section_id match first
        positions = list(section_to_positions.get(section_filter, []))

        # If no direct match, try heading_path prefix matching
        if not positions:
            filter_lower = section_filter.lower()
            for s_positions in section_to_positions.values():
                # Check if any chunk in this section has a heading_path that matches
                for pos in s_positions:
                    if pos < len(chunks):
                        chunk = chunks[pos]
                        if chunk.heading_path:
                            # Check if any heading in the path equals the filter,
                            # or if the joined path starts with the filter
                            joined = " ".join(chunk.heading_path).lower()
                            if (filter_lower in [h.lower() for h in chunk.heading_path]
                                    or joined.startswith(filter_lower)):
                                positions.extend(s_positions)
                                break
        return positions

    def search_section(
        self,
        query_vector: np.ndarray,
        section_filter: str,
        top_k: int = 5,
        *,
        require_floor: bool = False,
        snapshot=None,
    ) -> list[dict]:
        """Search within a specific section using brute-force cosine similarity.

        Args:
            query_vector: Pre-embedded query vector (normalized).
            section_filter: Section ID to search within (or heading_path prefix).
            top_k: Number of results to return.

        Returns:
            List of result dicts with chunk data and score.
        """
        if snapshot is None:
            with self._rwlock.read_lock():
                self._load()
                faiss_index = self._faiss_index
                chunks_snapshot = list(self._chunks)
                section_to_positions = dict(self._section_to_positions)
        else:
            chunks_snapshot, faiss_index, _bm25 = snapshot
            chunks_snapshot = list(chunks_snapshot)
            section_to_positions = {}
            for pos, chunk in enumerate(chunks_snapshot):
                sid = chunk.section_id
                if sid:
                    section_to_positions.setdefault(sid, []).append(pos)

        if faiss_index is None or faiss_index.ntotal == 0:
            return []

        self._check_dense_metric(faiss_index, require_floor=require_floor)

        # Deferred to first use (#32).
        import numpy as np

        positions = self.resolve_section_positions(
            section_filter, chunks_snapshot, section_to_positions=section_to_positions
        )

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

    def get_toc_tree(self, source_path: str | None = None) -> dict | None:
        """Get table of contents for this corpus.

        Args:
            source_path: If specified, return ToC for that document only.
                         If None, return a list of all documents with their top-level info.

        Returns:
            ToC tree dict for a single document, ``None`` when ``source_path``
            names no tracked document, or dict with list of all docs.
        """
        with self._rwlock.read_lock():
            self._load()
            toc_trees = dict(self._toc_trees)
            # The same identity test ``get_document_text`` uses: a path is a
            # document because the scan recorded it, not because a ToC tree
            # exists — a tracked file that converted to zero chunks has none.
            tracked = source_path is None or source_path in self._file_hashes

        if source_path:
            if not tracked:
                return None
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

    # ---- target resolution (guaipeca#259) -----------------------------

    def _load_document_records(
        self, gen_dir: Path | None = None
    ) -> dict[str, dict]:
        """The generation's document records, or ``{}`` when absent.

        Generation-scoped on purpose: the record's converted text belongs to the
        build that produced it, while the handle and its state are read from the
        corpus-level registry (``body:146-147``).  ``gen_dir`` defaults to the
        live generation; a scoped search passes the generation its chunk
        snapshot came from (guaipeca#253, F4).
        """
        if gen_dir is None:
            gen_dir = self.generation_dir
        if gen_dir is None:
            return {}
        path = _generation_paths(gen_dir)["records"]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def pinned_scope_snapshot(self) -> tuple[tuple, dict]:
        """The loaded chunk snapshot and the target metadata of its generation.

        A scoped search resolves chunk *positions*, which are only meaningful
        inside one generation, so the registry and records it reads must belong
        to the chunks it resolves (guaipeca#253, F4).  ``target_snapshot`` reads
        the live pointer, which a rebuild can move ahead of the state this
        reader serves; here the chunk trio and the generation are read in one
        ``_reload_lock`` critical section, and the records come from *that*
        generation rather than from the pointer.

        Returns ``((chunks, faiss_index, bm25_retriever), metadata)``, where
        ``metadata`` has ``target_snapshot``'s keys and ``generation`` names the
        build the chunks came from.
        """
        with self._reload_lock:
            snapshot = (self._chunks, self._faiss_index, self._bm25_retriever)
            gen_dir = self._loaded_generation
        registry = self._load_registry()
        return snapshot, {
            "generation": gen_dir.name if gen_dir is not None else None,
            "registry": registry,
            "documents": registry.documents,
            "records": self._load_document_records(gen_dir),
        }

    def target_snapshot(self) -> dict:
        """One read-only pass of the stores a target listing needs.

        The registry entry carries a document's path, state and section
        handles; the generation's ``document_records.json`` carries the chunk
        count, the index timestamp and the stored domain list.  A listing needs
        both, together, once per corpus: converting or re-hashing a source here
        would make a discovery call cost what an index run costs (guaipeca#252,
        T1).  Nothing is written and nothing is converted.
        """
        registry = self._load_registry()
        return {
            "generation": layout.read_pointer(self.index_dir),
            "registry": registry,
            "documents": registry.documents,
            "records": self._load_document_records(),
        }

    def _carry_forward_record(self, records: dict, previous: dict, handle: str,
                              file_path: str, file_hash: str) -> bool:
        """Carry an unchanged document's record into the new generation.

        An incremental run skips the file before conversion, so its stored text
        can only come from the record the previous generation wrote. Returns
        ``False`` when there is no such record - a generation built before
        document records existed - so the caller backfills it from the source.
        """
        prior = previous.get(handle)
        if prior is None:
            return False
        record = dict(prior)
        record["source_path"] = file_path
        record["sha256"] = file_hash
        record["state"] = "live"
        # guaipeca#262: a record written before the version field existed has
        # none. This branch is reached only when the assignment inputs still
        # match, and the fingerprint hashes the taxonomy version and the
        # override entry - so the live version is the one the record was
        # written under, and stamping it converges a pre-field record in one
        # run instead of waiting for its content to change.
        if record.get("domain_taxonomy_version") is None and \
                self.domain_taxonomy_version is not None:
            record["domain_taxonomy_version"] = self.domain_taxonomy_version
        records[handle] = record
        return True

    def _carry_forward_failed_record(self, records: dict, previous: dict,
                                     handle: str) -> None:
        """Keep a failed document's previous record in the new generation.

        A file whose conversion, chunking or embedding fails keeps its previous
        chunks (issue #62), so its record must describe those same chunks or
        the generation would serve text it cannot explain. The record is copied
        unchanged, including its own sha256 and ``indexed_at``: the registry
        holds the previous hash too (this run never committed one for the path),
        so ``document_state`` derives ``stale`` against the file on disk and the
        read returns the text it actually serves (guaipeca#259, F-2).
        """
        prior = previous.get(handle)
        if prior is not None and handle not in records:
            records[handle] = dict(prior)

    def _document_record(self, handle: str, file_path: str, file_hash: str,
                         md_text: str, chunk_count: int,
                         registry: targets.TargetRegistry,
                         *, domains: list[dict] | None = None,
                         assignment_fingerprint: str | None = None,
                         domain_taxonomy_version: int | None = None) -> dict:
        """Assemble one document's record for the generation being built.

        ``domains`` is written only when the document has an assignment, so a
        document with none keeps exactly the nine keys it had before #257
        (premises §4.1). ``assignment_fingerprint`` is internal to the skip
        branch (T7) and is never returned by a reader.
        ``domain_taxonomy_version`` is the version this generation is being
        built under, written only when a taxonomy is active so a corpus
        without one keeps the nine-key shape (guaipeca#262).
        """
        record = {
            "handle": handle,
            "source_path": file_path,
            "aliases": list(
                (registry.document(handle) or {}).get("aliases", [])
            ),
            "sha256": file_hash,
            "text": md_text,
            "char_count": len(md_text),
            "chunk_count": chunk_count,
            "state": "live",
            "indexed_at": int(time.time()),
        }
        if domains is not None:
            record["domains"] = domains
        if assignment_fingerprint is not None:
            record["assignment_fingerprint"] = assignment_fingerprint
        if domain_taxonomy_version is not None:
            record["domain_taxonomy_version"] = domain_taxonomy_version
        return record

    def _backfill_skipped_record(self, records: dict, handle: str, file_path: str,
                                 file_hash: str,
                                 registry: targets.TargetRegistry,
                                 errors: list[dict]) -> None:
        """Give a skipped document the record its generation never had.

        Called only when the previous generation holds no record for the handle,
        which is the upgrade from an index built before records existed
        (guaipeca#259, R2#4). Converting the source is the only way to obtain
        the stored text byte-identically: chunk texts exclude the heading line
        and are trimmed, so joining them does not reproduce the conversion. The
        cost is one conversion per previously indexed document, once - after
        this run the record exists and later runs carry it forward. A document
        that cannot be read keeps no record and reports the error, exactly as a
        converted document does, and the failure is remembered against the
        content it failed for: the skip branch consults it and converts again
        only once the file changes (F-11).
        """
        try:
            md_text = self.converter.convert(file_path)
        except Exception as e:
            errors.append({"file": file_path, "error": str(e)})
            logger.error(f"Failed to convert {file_path}: {e}")
            registry.note_backfill_failure(handle, file_hash, str(e))
            return
        chunk_count = sum(
            1 for chunk in self._chunks if chunk.source_path == file_path
        )
        # The payload is asked for here too: this record is the document's only
        # place for it, and the conversion is already paid. The fingerprint is
        # deliberately not written: the chunks this generation already holds
        # predate the payload, so the next run must reclassify them (a missing
        # fingerprint is not skippable, T7) rather than carry a record whose
        # list no chunk carries.
        payload = self._domain_payload(handle, file_path)
        records[handle] = self._document_record(
            handle, file_path, file_hash, md_text, chunk_count, registry,
            domains=self._domains_of(payload),
            domain_taxonomy_version=self.domain_taxonomy_version,
        )
        registry.set_sections(handle, extract_section_bodies(md_text))
        registry.clear_backfill_failure(handle)

    def _domain_payload(self, handle: str, source_path: str) -> dict | None:
        """The provider's payload for one document, or ``None``.

        One call per document, made here rather than inside
        :meth:`_chunk_metadata`, so the same payload feeds the chunk projection
        and the document record without asking a provider twice.
        """
        provider = self.chunk_metadata_provider
        if provider is None:
            return None
        return provider(handle, source_path)

    @staticmethod
    def _domains_of(payload: dict | None) -> list[dict] | None:
        """The document-level assignment in a payload, or ``None`` for none."""
        if not payload:
            return None
        entries = payload.get("domains")
        return entries if isinstance(entries, list) else None

    def _assignment_fingerprint(self, source_path: str) -> str | None:
        """The provider's digest of this document's assignment inputs, if any.

        ``None`` for a provider that does not expose one (a plain callable), so
        such a corpus keeps the pre-#257 record shape byte for byte.
        """
        fingerprint = getattr(self.chunk_metadata_provider, "fingerprint", None)
        if fingerprint is None:
            return None
        try:
            return fingerprint(source_path)
        except Exception as e:
            # Same reason as the provider itself: a raise here would abort the
            # whole run. Without a digest the document is reclassified next run.
            logger.warning(
                f"Cannot fingerprint the assignment inputs of {source_path}: {e}"
            )
            return None

    def _chunk_metadata(self, payload: dict | None, handle: str) -> dict:
        """Build one document's chunk metadata from the producer's payload.

        The owning document handle is the producer's fact, so it is forced after
        the payload is copied (T3, guaipeca#257). Every key a provider supplies
        is opaque here and copied through unchanged (#259's contract); a
        provider that wants a different chunk-side view of its own payload —
        #257's ``domains`` entries become ``inherited`` on a chunk — supplies a
        ``chunk_metadata(payload, handle)`` method, which this method asks for.

        A hook that raises is contained the way the provider's own ``__call__``
        is (adjudication F4): the run publishes, and this document's chunks get
        **no payload** — the owning handle only — with a warning naming the
        document, because a raise here would otherwise abort the whole
        ``index()`` outside every per-file ``try``. The payload is deliberately
        *not* the fallback: a chunk must never carry the document's ``authored``
        claim (§7.6), and the document's own record still carries the payload.
        """
        projection = getattr(
            self.chunk_metadata_provider, "chunk_metadata", None
        )
        if projection is not None and payload is not None:
            try:
                metadata = dict(projection(payload, handle) or {})
            except Exception as e:
                logger.warning(
                    f"Cannot project the chunk metadata of {handle}: {e}; "
                    "its chunks carry the owning handle only"
                )
                metadata = {}
        else:
            metadata = dict(payload or {})
        metadata[targets.DOC_HANDLE_KEY] = handle
        return metadata

    def _assignment_inputs_unchanged(self, previous: dict, handle: str,
                                     file_path: str) -> bool:
        """Whether this document's assignment inputs still match what it stored.

        Content hash alone cannot see an override edit (premises §3.4), so an
        authored change would be silently ignored on every run until the file
        changed by other means. The comparison is the provider's digest of
        ``(taxonomy_version, override entry)`` (T7, ruling D5: detect and
        reclassify rather than require ``--force``).

        ``True`` — today's behaviour exactly — when no provider is installed or
        it exposes no digest. A record written before this key existed (or by
        the backfill) has none: it is reclassified once, then converges.
        """
        fingerprint = getattr(self.chunk_metadata_provider, "fingerprint", None)
        if fingerprint is None:
            return True
        prior = previous.get(handle)
        if prior is None:
            # No record at all: the backfill branch owns this document.
            return True
        stored = prior.get("assignment_fingerprint")
        if stored is None:
            return False
        try:
            expected = fingerprint(file_path)
        except Exception as e:
            logger.warning(
                f"Cannot fingerprint the assignment inputs of {file_path}: {e}"
            )
            return False
        return expected is not None and stored == expected

    def _load_registry(self) -> targets.TargetRegistry:
        return targets.TargetRegistry.load(self.index_dir)

    def _local_document_handle(self, target_id: str) -> str:
        """The handle of a document target id that belongs to this corpus.

        One accept/refuse rule shared by the readers that take a document
        target. ``resolve_target`` already refuses an id whose corpus segment
        is not this corpus; the two record readers used to accept such an id
        and then re-format it with this corpus's name, answering about a
        document the caller did not name (guaipeca#259, F-5).
        """
        parsed = tid.parse_target_id(target_id)
        if isinstance(parsed, tid.CodecRefusal):
            raise targets.TargetError(parsed.code, parsed.message)
        if parsed.kind != "document":
            raise targets.TargetError(
                "invalid_argument", "a document target is required"
            )
        if parsed.corpus != self.corpus.name:
            raise targets.TargetError(
                "target_not_found",
                f"corpus {parsed.corpus!r} is not {self.corpus.name!r}",
            )
        return parsed.handle

    @staticmethod
    def _resolution(corpus: str, kind: str, handle: str, state: str,
                    resolved_via: str, generation: str | None) -> dict:
        return {
            "target_id": tid.format_target_id(kind, corpus, handle),
            "kind": kind,
            "state": state,
            "resolved_via": resolved_via,
            "generation": generation,
        }

    def resolve_target(self, target_id: str | None = None, *,
                       descriptor: str | None = None) -> dict:
        """Resolve a target id or a descriptor against this corpus's registry.

        Returns ``target_id`` (the canonical id — never a successor), ``kind``,
        ``state`` (``live`` / ``stale`` / ``missing``), ``resolved_via``
        (``id`` / ``alias`` / ``descriptor``) and ``generation``.

        A recorded document whose source is absent resolves with state
        ``missing`` and **returns**: the note assigns resolution a state for
        that case (``note:187-188``, ``note:365-366``). Only a descriptor whose
        section fragment names a section with no section target raises
        ``target_not_found`` (``note:211-216``); a malformed value raises
        ``invalid_argument`` (``note:561``). The registry read never touches a
        caller-supplied path — only the recorded one, for the stale overlay.
        """
        if (target_id is None) == (descriptor is None):
            raise targets.TargetError(
                "invalid_argument",
                "exactly one of target_id or descriptor must be supplied",
            )
        registry = self._load_registry()
        generation = layout.read_pointer(self.index_dir)
        corpus_name = self.corpus.name
        records = self._load_document_records()

        def state_of(handle: str) -> str:
            """The state resolution reports for one document handle.

            ``missing`` is the note's state for an id with "no live backing in
            the current index", and the note folds "no record exists" into it
            deliberately, with the same remedy either way (``note:363-368``).
            A registry entry can outlive the generation that held its record,
            so resolution must not report ``live`` for one while
            ``read_document_record`` refuses it: the two surfaces answer with
            ``missing`` and ``target_not_found`` respectively, which is the
            note's own pairing (guaipeca#259, F-6).
            """
            if handle not in records:
                return "missing"
            return targets.document_state(registry, handle)

        if descriptor is not None:
            parsed = tid.parse_descriptor(descriptor)
            if isinstance(parsed, tid.CodecRefusal):
                raise targets.TargetError(parsed.code, parsed.message)
            if parsed.corpus != corpus_name:
                raise targets.TargetError(
                    "target_not_found",
                    f"corpus {parsed.corpus!r} is not {corpus_name!r}",
                )
            if parsed.section_id is not None:
                if parsed.section_id.startswith("unstructured:"):
                    raise targets.TargetError(
                        "target_not_found",
                        "descriptor names a section with no section target",
                    )
                wanted = "sec-" + parsed.section_id
                canonical = registry.canonical_section(wanted)
                if canonical is None:
                    raise targets.TargetError(
                        "target_not_found",
                        "descriptor names a section with no section target",
                    )
                section, _via = canonical
                owner = registry.section_document(section)
                state = state_of(owner) if owner is not None else "missing"
                return self._resolution(
                    corpus_name, "section", section, state,
                    "descriptor", generation,
                )
            owner = registry.handle_for_path(parsed.path)
            if owner is None:
                raise targets.TargetError(
                    "target_not_found",
                    f"no document is recorded at {parsed.path!r}",
                )
            state = state_of(owner)
            return self._resolution(
                corpus_name, "document", owner, state, "descriptor", generation
            )

        parsed = tid.parse_target_id(target_id)
        if isinstance(parsed, tid.CodecRefusal):
            raise targets.TargetError(parsed.code, parsed.message)
        if parsed.corpus != corpus_name:
            raise targets.TargetError(
                "target_not_found",
                f"corpus {parsed.corpus!r} is not {corpus_name!r}",
            )
        if parsed.kind == "corpus":
            # The codec refuses a corpus id whose handle is not the corpus name
            # (``note:153``), so ``gpc://alpha/corpus/beta`` never reaches here
            # and ``parsed.handle`` is this corpus (F-8).
            return self._resolution(
                corpus_name, "corpus", parsed.handle, "live", "id", generation
            )
        if parsed.kind == "document":
            entry = registry.document(parsed.handle)
            if entry is None:
                return self._resolution(
                    corpus_name, "document", parsed.handle, "missing",
                    "id", generation,
                )
            state = state_of(parsed.handle)
            # ``id`` unless the registry carried this handle forward through a
            # move on the last scan, in which case the hop is reported.
            via = entry.get("last_matched_via", "id")
            return self._resolution(
                corpus_name, "document", parsed.handle, state, via, generation
            )

        canonical = registry.canonical_section(parsed.handle)
        if canonical is None:
            return self._resolution(
                corpus_name, "section", parsed.handle, "missing", "id", generation
            )
        section, via = canonical
        owner = registry.section_document(section)
        state = state_of(owner) if owner is not None else "missing"
        return self._resolution(
            corpus_name, "section", section, state, via, generation
        )

    def read_document_record(self, target_id: str) -> dict:
        """Read a document target's stored record without converting the source.

        The answer is what the last index run recorded: text, path, aliases,
        sha256, chunk count and state. It performs no conversion and no
        filesystem check, which is what lets a deleted-source document still be
        read when no reindex has happened yet (R2#1). Once a run has recorded
        the state ``missing``, the read fails ``target_not_found`` (R1#7b).
        """
        handle = self._local_document_handle(target_id)
        registry = self._load_registry()
        entry = registry.document(handle)
        record = None
        if entry is not None and entry.get("state") != "missing":
            record = self._load_document_records().get(handle)
        if record is None:
            # One code for both cases on purpose: the note folds "no record
            # exists" and "the source is absent" into ``missing``, because a
            # caller cannot tell them apart by the id and the action is the
            # same (``note:363-368``). ``resolve_target`` reports ``missing``
            # for the same id at the same moment (guaipeca#259, F-6).
            raise targets.TargetError(
                "target_not_found", f"no document record for {target_id}"
            )
        record_dict = {
            "target_id": tid.format_target_id(
                "document", self.corpus.name, handle
            ),
            "handle": handle,
            "source_path": record.get("source_path"),
            "aliases": list(record.get("aliases", [])),
            "sha256": record.get("sha256"),
            "text": record.get("text", ""),
            "char_count": record.get("char_count", 0),
            "chunk_count": record.get("chunk_count", 0),
            "state": entry.get("state", "live"),
            "indexed_at": record.get("indexed_at", 0),
            "generation": layout.read_pointer(self.index_dir),
            "corpus": self.corpus.name,
        }
        # §7.2's rule as guaipeca#262 settles it, in the three cases the code
        # implements: a stored list is returned as stored (an empty one
        # included); a document with no stored list whose record carries a
        # version is *reported* with the reserved default entry for that
        # version - a report rather than a claim, so it carries no timestamp
        # (§7.3); and a document with no stored list whose record carries no
        # version is returned with the key absent, which is exactly #259's
        # twelve-key answer. A record carries no version when its run had no
        # taxonomy active or when it was written before the field existed. The
        # deployment file's parse state is not consulted: whether the key is
        # present never depends on it.
        stored = record.get("domains")
        if isinstance(stored, list):
            record_dict["domains"] = list(stored)
        elif record.get("domain_taxonomy_version") is not None:
            record_dict["domains"] = [
                {
                    "id": f"dom:unknown@{record['domain_taxonomy_version']}",
                    "provenance": domains.PROVENANCE_DEFAULT,
                }
            ]
        return record_dict

    def document_sections(self, target_id: str) -> list[dict]:
        """The current ``##`` section targets of one document, in document order."""
        handle = self._local_document_handle(target_id)
        entry = self._load_registry().document(handle)
        if entry is None:
            raise targets.TargetError(
                "target_not_found", f"no document target {target_id}"
            )
        return [
            {
                "heading": heading,
                "target_id": tid.format_target_id(
                    "section", self.corpus.name, info["handle"]
                ),
            }
            for heading, info in entry.get("sections", {}).items()
        ]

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

    def is_tracked_file(self, source_path: str | os.PathLike[str]) -> bool:
        """True when ``source_path`` resolves to a file this index tracks.

        Membership is compared on resolved paths: index keys are recorded as
        walked from the configured corpus path (which may be relative or pass
        through a symlinked parent), while callers such as the download route
        reach the file as a resolved path.
        """
        target = os.path.realpath(os.fspath(source_path))
        with self._rwlock.read_lock():
            self._load()
            return any(os.path.realpath(key) == target for key in self._file_hashes)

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
        """Read-only fingerprint of this corpus's live index files on disk.

        Returns one ``(mtime_ns, size, ino)`` triple per file, or ``None`` for a
        missing one, in a fixed order: metadata, FAISS primary and its backup,
        file hashes, the BM25 directory and its signature file. The UI compares
        this before and after loading a fresh Searcher so an external reindex is
        noticed without touching the load/save path, inode is included so an
        atomic replace that keeps mtime and size is still visible, and the
        directory entry catches a BM25 snapshot swapped in as a whole.

        Since guaipeca#193 the six paths resolve into the *live generation*
        folder, re-derived from the pointer on every call. A publish therefore
        changes this tuple because the three triples now point at a different
        folder, so a single signature keeps detecting a flip without a seventh
        entry.
        """
        gen_dir = self.generation_dir
        if gen_dir is None:
            return (None,) * 6
        return _signature_for(gen_dir)