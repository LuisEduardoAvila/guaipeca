"""On-disk layout of a corpus index: one pointer, one generation folder.

A corpus directory held its index artefacts flat until guaipeca#193::

    corpora/<name>/metadata.json
    corpora/<name>/faiss_index.fai
    corpora/<name>/faiss_index.fai.bak
    corpora/<name>/file_hashes.json
    corpora/<name>/bm25_index/
    corpora/<name>/corpus.lock

Writing those five artefacts in place cannot be atomic across all of them: a
reader that arrives between two writes sees a set built by two different index
runs (metadata from run N, BM25 from run N-1). The artefacts now live inside a
*generation* folder and are published by replacing a small pointer file::

    corpora/<name>/current.json          <- the pointer, the only publish step
    corpora/<name>/gen-<id>/metadata.json
    corpora/<name>/gen-<id>/faiss_index.fai
    corpora/<name>/gen-<id>/faiss_index.fai.bak
    corpora/<name>/gen-<id>/file_hashes.json
    corpora/<name>/gen-<id>/bm25_index/
    corpora/<name>/corpus.lock           <- DOES NOT MOVE

One ``os.replace`` of ``current.json`` therefore publishes all five artefacts
at once, and a reader that resolves the pointer gets a complete set from
exactly one build.

``corpus.lock`` stays at the corpus-directory level on purpose: the lock must
outlive the generation it protects. Inside a generation, two builders would
lock two different folders and interleave.

This module owns the names, the pointer format and the grammar. It deliberately
does not import ``index`` (``uploads.py`` needs the resolve helper and must not
pull FAISS in) and does not build, read or lock an index.

Platform scope: POSIX (Linux/macOS) is the supported and tested scope for the
generation layout. ``os.replace`` of a *file* is atomic there and on Windows,
but the surrounding claims (``flock`` released on process death, replacing an
open file) were measured on Linux only. See
``docs/atomic-index-publish-design.md``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# Bumped only for an incompatible pointer/layout change. A pointer written by a
# newer version is refused (fail closed) instead of guessed at.
CORPUS_LAYOUT_VERSION = 1

# A generation folder is named ``gen-<id>``; the id is a compact UTC timestamp,
# the builder's pid and four random hex digits. The grammar is enforced on read
# so a pointer cannot name a path with a separator or ``..`` in it.
GEN_DIR_PREFIX = "gen-"
GEN_DIR_RE = re.compile(r"^gen-[a-z0-9][a-z0-9._-]*$")

# A build assembles its artefacts here, inside the corpus directory, and the
# folder only becomes reachable once the pointer names it. The leading dot keeps
# it out of a corpus listing; the prefix is what identifies it as abandoned.
STAGING_PREFIX = ".tmp-gen-"

POINTER_FILENAME = "current.json"

# The target registry (guaipeca#259) lives beside the pointer, at corpus
# directory level, because a minted target id outlives every generation and the
# folder a build replaces cannot hold it. The name must not be one of the
# generation artefacts and must not match GEN_DIR_RE, so list_generations and
# the "no flat artefact" layout test both ignore it.
REGISTRY_FILENAME = "target_registry.json"


class GenerationUnstable(RuntimeError):
    """No index generation held still long enough to be served consistently.

    Raised by the reader when the live generation changed on every attempt to
    load it and no previous snapshot is available to keep serving. The UI wraps
    this in its own ``IndexUnavailable``; the core cannot import the UI layer.
    """


def pointer_path(corpus_dir: str | os.PathLike) -> Path:
    """Path of the pointer file for *corpus_dir*."""
    return Path(corpus_dir) / POINTER_FILENAME


def registry_path(corpus_dir: str | os.PathLike) -> Path:
    """Path of the corpus-level target registry for *corpus_dir*."""
    return Path(corpus_dir) / REGISTRY_FILENAME


def gen_dir_name() -> str:
    """Return a fresh generation-folder name.

    Unique under the corpus lock, and unique enough without it that an
    abandoned folder from a dead builder can never collide with a later one:
    two builds in the same second differ by pid, and two builds in the same
    process differ by the random suffix.

    The timestamp is fixed-width and zero-padded so a lexicographic sort of the
    folder names is also a chronological sort, which is what
    :func:`list_generations` relies on.
    """
    stamp = time.strftime("%Y%m%dt%H%M%S", time.gmtime())
    return f"{GEN_DIR_PREFIX}{stamp}-{os.getpid()}-{os.urandom(2).hex()}"


def read_pointer(corpus_dir: str | os.PathLike) -> str | None:
    """Return the generation folder name the pointer names, or ``None``.

    Fail-closed on purpose. Every failure mode returns ``None`` — meaning "this
    corpus has no live generation" — rather than raising or guessing a folder:

    * the pointer file is missing (a corpus that was never built);
    * it is not valid JSON, or not a JSON object;
    * ``version`` is not :data:`CORPUS_LAYOUT_VERSION`;
    * ``generation`` is not a string matching :data:`GEN_DIR_RE`;
    * ``generation`` names a folder that does not exist.

    A reader that guessed would serve whatever a half-written or hostile
    pointer happened to name, which is the failure this layout exists to
    remove.
    """
    path = pointer_path(corpus_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        # Missing is the normal first-build state and needs no warning.
        if path.exists():
            logger.warning("Ignoring unreadable index pointer %s", path)
        return None

    if not isinstance(data, dict):
        logger.warning("Ignoring malformed index pointer %s: not an object", path)
        return None
    version = data.get("version")
    if version != CORPUS_LAYOUT_VERSION:
        logger.warning(
            "Ignoring index pointer %s: unsupported version %r (expected %r)",
            path, version, CORPUS_LAYOUT_VERSION,
        )
        return None
    generation = data.get("generation")
    if not isinstance(generation, str) or not GEN_DIR_RE.match(generation):
        logger.warning(
            "Ignoring index pointer %s: invalid generation name %r", path, generation
        )
        return None
    if not (Path(corpus_dir) / generation).is_dir():
        logger.warning(
            "Ignoring index pointer %s: generation folder %r does not exist",
            path, generation,
        )
        return None
    return generation


def write_pointer(corpus_dir: str | os.PathLike, generation: str) -> None:
    """Publish *generation* by atomically replacing the pointer file.

    This is the only publish step: build every artefact in a staging folder
    first, then call this once. The write is a temp file in the corpus
    directory (same filesystem, so the rename cannot degrade into a copy),
    fsync of the bytes, ``os.replace``, and fsync of the directory so the new
    name is durable.

    A caller that dies before the replace leaves the previous pointer intact;
    one that dies after it leaves the new generation live. There is no state in
    between.
    """
    corpus_dir = Path(corpus_dir)
    if not GEN_DIR_RE.match(generation):
        raise ValueError(f"invalid generation name: {generation!r}")

    data = {
        "version": CORPUS_LAYOUT_VERSION,
        "generation": generation,
        "published_at_unix": int(time.time()),
        "published_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    target = corpus_dir / POINTER_FILENAME
    tmp = corpus_dir / f".{POINTER_FILENAME}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
        fsync_dir(corpus_dir)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def fsync_dir(path: Path) -> None:
    """fsync a directory so a rename inside it survives power loss.

    Best-effort: a directory fsync is not portable everywhere and a durability
    hint must never turn a write that already succeeded into a failure.
    """
    try:
        fd = os.open(str(path), os.O_RDONLY)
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


def list_generations(corpus_dir: str | os.PathLike) -> list[Path]:
    """Return every generation folder in *corpus_dir*, newest first.

    Ordered by the folder's mtime, with the name as a tiebreak. The name alone
    is not enough: two builds in the same second share the timestamp prefix and
    differ only in pid and random suffix, so a name sort would not be
    chronological. A published generation folder is never written again, so its
    mtime is the moment it was completed.
    """
    corpus_dir = Path(corpus_dir)
    try:
        entries = [
            entry for entry in corpus_dir.iterdir()
            if entry.is_dir() and GEN_DIR_RE.match(entry.name)
        ]
    except OSError:
        return []
    return sorted(
        entries,
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )


def live_generation_dir(corpus_dir: str | os.PathLike) -> Path | None:
    """Return the folder the pointer names, or ``None`` when there is none."""
    generation = read_pointer(corpus_dir)
    if generation is None:
        return None
    return Path(corpus_dir) / generation


def resolve_hashes_path(corpus_dir: str | os.PathLike) -> Path | None:
    """Return the live generation's ``file_hashes.json`` path, or ``None``.

    ``None`` covers both "no live generation" and "the live generation has no
    hash file"; the caller's contract (``--from-index`` refusing rather than
    guessing) does not distinguish them.
    """
    gen_dir = live_generation_dir(corpus_dir)
    if gen_dir is None:
        return None
    path = gen_dir / "file_hashes.json"
    return path if path.exists() else None
