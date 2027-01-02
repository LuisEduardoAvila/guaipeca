"""Shared file-upload and deletion core for Guaipeca.

These helpers are the single source of truth for the write-side operations
exposed by both the CLI (``guaipeca upload`` / ``guaipeca delete`` /
``guaipeca list-folders`` / ``guaipeca uploads-status`` /
``guaipeca uploads-prune`` / ``guaipeca uploads-adopt``) and the MCP server
(``upload`` / ``delete`` / ``list_folders`` / ``uploads_status`` /
``uploads_prune`` / ``uploads_adopt`` tools). Keeping them here prevents the
two adapters from drifting apart.

The server tracks every file it manages in a per-corpus manifest
(``uploaded.json`` next to the corpus files). A file gets there by being
uploaded through the API or by an explicit ``uploads-adopt`` run. Overwriting
or deleting a file the server did not upload or adopt is refused; adoption is
the deliberate way to grant that authority over a pre-existing document.

The functions operate on raw bytes; base64 decoding (required by the MCP
protocol) is the caller's responsibility.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from . import layout
from .config import GuaipecaConfig
from .file_lock import file_lock
from .hashing import sha256_file
from .logging_utils import _escape_control_bytes

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .search import Searcher

logger = logging.getLogger(__name__)

# Manifest filename inside each corpus directory. Maps filename ->
# {"sha256": <hex>, "size_bytes": <int>} for every file the server uploaded.
MANIFEST_FILENAME = "uploaded.json"

# Lock file guarding read-modify-write of the manifest.
MANIFEST_LOCK_FILENAME = ".guaipeca-manifest.lock"

# Serialises the umask read/restore used to pick an upload's file mode. The
# umask is process-global, so the pair is not safe to run concurrently.
_UMASK_LOCK = threading.Lock()

@contextmanager
def _manifest_lock(corpus_path: Path):
    """Hold an exclusive cross-process lock around a manifest read-modify-write.

    Every writer reads the whole manifest, changes one entry and writes the
    whole file back, so without a lock two concurrent uploads each start from
    the same base and the last writer erases the other's entry - the document
    stays on disk with no record, so the API can no longer delete or overwrite
    it.

    Delegates to :func:`guaipeca.file_lock.file_lock` (fcntl.flock on POSIX,
    msvcrt.locking on Windows, a process-local threading lock otherwise),
    BLOCKING: an upload waits the fraction of a second the other upload needs.
    An unopenable lock file is a warning that proceeds in-process only - a
    corrupt lock must not block an upload - so ``raise_on_open_error`` is
    False here (the config editor asks for the opposite).

    ``no_follow`` is True so a symlink planted at the lock path is not
    followed to whatever it points at. ``O_NOFOLLOW`` refuses *every* symlink
    at the final component, so a symlink that resolves inside this corpus (a
    lock kept in a ``locks/`` subdir, a relative link committed to a corpus
    repo) would lose its cross-process lock. That layout locked correctly
    before #143, so it is preserved: when the refused open is a symlink whose
    ``realpath`` stays inside ``realpath(corpus_path)``, the lock is retried
    on the link target, once. A symlink resolving outside the corpus is not
    followed - it degrades to the same warned in-process fallback as any
    other unopenable lock, which is single-process only.
    """
    lock_path = corpus_path / MANIFEST_LOCK_FILENAME
    lock = file_lock(lock_path, raise_on_open_error=True, no_follow=True)
    try:
        # Enter before leaving the try: only the *open* may fail here. A body
        # exception must not be mistaken for a refused symlink.
        lock.__enter__()
    except OSError:
        # Nothing was acquired, so the context manager has nothing to unwind.
        if not _lock_symlink_resolves_inside(lock_path, corpus_path):
            with file_lock(lock_path, raise_on_open_error=False, no_follow=True):
                yield
            return
        # In-corpus lock symlink: follow it. The containment check above is
        # what makes following safe, so no_follow is dropped for this retry
        # only.
        with file_lock(lock_path, raise_on_open_error=False, no_follow=False):
            yield
        return
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _lock_symlink_resolves_inside(lock_path: Path, corpus_path: Path) -> bool:
    """True iff the lock path is a symlink whose ``realpath`` lands inside the corpus.

    Used only to decide whether a ``no_follow`` refusal may be retried on the
    link target. This is a containment test on the resolved path, not a
    statement that the target exists or is a regular file:

    - a non-symlink lock path, or a failed ``realpath``/``lstat``, returns
      False, so the caller keeps the historical warned in-process fallback;
    - a **dangling** link whose ``realpath`` still stays under the corpus
      returns True: ``realpath`` resolves the parent directories and does not
      require the final component to exist. The retry open then *creates* that
      target inside the corpus - an empty lock file, which is what a lock is
      meant to be, as the pre-#143 open also did;
    - a symlink **loop** inside the corpus returns True as well, because
      ``realpath`` resolves the loop to a path (``realpath`` does not raise for
      loops); the retry then fails to open and the caller falls back in-process
      with a warning;
    - a link to the corpus root itself is excluded (``!= real_corpus``), and a
      link resolving outside the corpus returns False, so it is never followed.

    The check is best-effort: it decides by ``realpath`` at one instant and the
    retry opens later, so a local writer able to swap the link in between could
    still escape. Corpora are assumed not to be writable by untrusted local
    users; closing that window needs an fd-relative open and is a follow-up.
    """
    try:
        if not lock_path.is_symlink():
            return False
        real_lock = Path(os.path.realpath(lock_path))
        real_corpus = Path(os.path.realpath(corpus_path))
        return real_lock.is_relative_to(real_corpus) and real_lock != real_corpus
    except OSError:
        return False


def _is_reserved_name(filename: str) -> bool:
    """True for names the API must never write or delete.

    Reserved: the manifest itself, anything under the ``.guaipeca`` prefix,
    and any temporary file (``*.tmp``). Checked regardless of manifest state
    and before any filesystem write.
    """
    return (
        filename == MANIFEST_FILENAME
        or filename.startswith(".guaipeca")
        or filename.endswith(".tmp")
    )


def _entry_sha256(entry) -> str | None:
    """The recorded checksum of a manifest entry, or None if unreadable.

    A manifest can be hand-edited or half-written, so an entry is not always
    the dict this module writes. Returning None for anything that is not a
    dict with a string sha256 keeps the three readers - save_upload's drift
    warning, delete_upload's corrupt-entry refusal and manifest_status's drift
    report - from disagreeing about what a corrupt entry means.
    """
    if isinstance(entry, dict):
        sha = entry.get("sha256")
        if isinstance(sha, str):
            return sha
    return None


def _read_manifest(corpus_path: Path) -> dict:
    """Read the corpus upload manifest.

    A missing or corrupt manifest is treated as empty: the manifest is
    bookkeeping, and a broken one must never take the API down.
    """
    try:
        with open(corpus_path / MANIFEST_FILENAME, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_manifest(corpus_path: Path, manifest: dict) -> None:
    """Write the corpus upload manifest atomically (temp + rename).

    Same pattern as ``Searcher._atomic_write_json``: a crash mid-write leaves
    the previous manifest intact instead of a truncated one.
    """
    path = corpus_path / MANIFEST_FILENAME
    tmp_fd, tmp_path = tempfile.mkstemp(
        dir=str(corpus_path), suffix=".tmp", prefix=MANIFEST_FILENAME + "."
    )
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        # os.replace, not os.rename: on Windows os.rename raises
        # FileExistsError (WinError 183) when the destination exists, which
        # it does on every manifest update after the first.
        os.replace(tmp_path, str(path))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _is_manageable_file(corpus_path: Path, candidate: Path) -> bool:
    """True when ``candidate`` is a regular file directly inside the corpus.

    The API addresses files by basename in the corpus root, so adoption,
    status and delete must agree on what is reachable. Flat-only and
    symlink-safe: a symlink that resolves outside the corpus has a different
    parent and is not manageable. Sharing this one predicate is what stops
    ``uploads-status`` from calling a file an orphan that ``uploads-adopt``
    and ``delete`` would refuse.
    """
    try:
        if not candidate.is_file():
            return False
        return candidate.resolve().parent == corpus_path.resolve()
    except (OSError, RuntimeError, ValueError):
        # Python 3.12 raises RuntimeError (not OSError) for a symlink loop.
        return False


def _iter_manageable_documents(corpus_path: Path, allowed_extensions: list[str]):
    """Yield ``(name, path)`` for adoptable files directly in the corpus.

    Applies the same skip rules as ``manifest_status``: reserved names,
    dotfiles, disallowed extensions, and anything the containment predicate
    rejects. ``--all`` and the orphan scan use this one loop so they cannot
    drift apart.
    """
    try:
        children = sorted(corpus_path.iterdir(), key=lambda p: p.name)
    except (OSError, RuntimeError, ValueError):
        return
    for child in children:
        name = child.name
        if name.startswith(".") or _is_reserved_name(name):
            continue
        try:
            if child.suffix.lower() not in allowed_extensions:
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        if not _is_manageable_file(corpus_path, child):
            continue
        yield name, child

def list_upload_folders(config: GuaipecaConfig) -> dict:
    """List corpora that accept file uploads.

    Returns:
        Dict with the allowed folders, their extensions, and the global
        extension/size limits.
    """
    allowed = config.upload.allow
    folders = []
    for corpus in config.corpora:
        if corpus.name in allowed:
            folders.append({
                "name": corpus.name,
                "path": corpus.path,
                "topic": corpus.topic,
                "extensions": corpus.extensions,
                "replace": bool(config.upload.replace.get(corpus.name, False)),
            })
    return {
        "folders": folders,
        "total": len(folders),
        "allowed_extensions": config.upload.allowed_extensions,
        "max_file_size": config.upload.max_file_size,
    }


def save_upload(
    config: GuaipecaConfig,
    corpus_name: str,
    filename: str,
    content_bytes: bytes,
    do_index: bool,
    searcher: Searcher | None = None,
) -> dict:
    """Validate and save an uploaded file to a corpus.

    Validates the corpus is upload-enabled, checks the extension and size,
    saves the file atomically, records it in the corpus manifest, and
    optionally triggers indexing.

    Overwrite rule: a filename may be overwritten only if the manifest
    already records it (the server uploaded it) or the corpus grants
    replacement via ``upload.replace``. Anything else is refused without
    touching the existing file.

    Args:
        config: Loaded config with an ``upload`` section.
        corpus_name: Target corpus name (must be in ``upload.allow``).
        filename: Filename with extension.
        content_bytes: Raw file content.
        do_index: Whether to index the corpus after upload.
        searcher: Searcher used to re-index when ``do_index`` is True.

    Returns:
        Result dict with the saved path and optional index stats, or an
        ``{"error": ...}`` dict. ``"indexed"`` is true only when the run
        published a generation that accounted for at least one document
        (``files_indexed`` or ``files_skipped`` non-zero); with ``do_index``
        false it is false and no ``"index"`` key is present.
    """
    # Validate corpus exists and is upload-enabled
    if corpus_name not in config.upload.allow:
        return {"error": f"Corpus '{corpus_name}' does not accept uploads"}

    corpus = config.get_corpus(corpus_name)
    if corpus is None:
        return {"error": f"Corpus not found: {corpus_name}"}

    # Validate filename
    filename = os.path.basename(filename)  # strip any path components
    if not filename:
        return {"error": "Invalid filename"}

    # A filename longer than the filesystem allows makes every later path
    # operation raise OSError(ENAMETOOLONG) - including the dest.exists() in
    # the overwrite check, which sits outside the write's try/except, so a
    # client-supplied long name would surface as a 500 rather than a refusal.
    # Check the encoded length up front instead of guessing a constant: the
    # limit is per path component (255 bytes on ext4), not characters.
    try:
        if len(filename.encode("utf-8")) > 255:
            return {
                "error": f"Filename too long: '{filename[:40]}...' exceeds 255 bytes"
            }
    except UnicodeEncodeError:
        return {"error": "Invalid filename"}

    # Reserved names are refused regardless of manifest state, before any
    # filesystem write.
    if _is_reserved_name(filename):
        return {
            "error": f"Filename '{filename}' is reserved and cannot be uploaded"
        }

    ext = Path(filename).suffix.lower()
    if ext not in config.upload.allowed_extensions:
        permitted = ", ".join(config.upload.allowed_extensions)
        return {"error": f"Extension '{ext}' not allowed. Permitted: {permitted}"}

    # Check size limit
    if len(content_bytes) > config.upload.max_file_size:
        max_mb = config.upload.max_file_size / (1024 * 1024)
        return {"error": f"File too large ({len(content_bytes)} bytes, max {max_mb:.0f}MB)"}

    # Refuse empty and whitespace-only content. This lives in the shared
    # core (not the MCP adapter) because the CLI hands save_upload raw
    # bytes and never touches base64. Checked before any manifest read or
    # filesystem write so a rejected upload leaves no file, temp file or
    # manifest entry behind. Always refused; there is no opt-in.
    if len(content_bytes) == 0:
        return {"error": f"Refusing empty upload: '{filename}' has no content"}
    if content_bytes.strip() == b"":
        return {
            "error": f"Refusing blank upload: '{filename}' contains only whitespace"
        }

    # Save to corpus directory
    corpus_path = Path(corpus.path)
    corpus_path.mkdir(parents=True, exist_ok=True)
    dest = corpus_path / filename

    # Overwrite rule: a name the manifest does not record may only be taken
    # when the corpus explicitly allows replacement. Refuse before writing
    # anything, so a refused upload leaves no file and no temp file behind.
    manifest = _read_manifest(corpus_path)
    if filename in manifest:
        # Re-uploading a file the server itself uploaded is always allowed.
        # If the on-disk content no longer matches the recorded checksum, the
        # file was edited outside the API; re-uploading is the normal fix, so
        # this is a warning, not a refusal.
        entry = manifest[filename]
        expected = _entry_sha256(entry)
        if expected is not None and dest.is_file():
            actual = sha256_file(dest)
            if actual != expected:
                logger.warning(
                    _escape_control_bytes(
                        f"Upload of '{filename}' to corpus '{corpus_name}' overwrites a "
                        f"drifted file (expected sha256 {expected}, found {actual}); "
                        f"the file was modified outside the API"
                    )
                )
    elif dest.exists() and not config.upload.replace.get(corpus_name, False):
        return {
            "error": (
                f"Refusing to overwrite '{filename}': the server did not upload "
                f"this file (no manifest entry) and corpus '{corpus_name}' does "
                f"not allow replacement (upload.replace)"
            )
        }

    # Write atomically (temp + rename)
    tmp_fd, tmp_path = tempfile.mkstemp(dir=str(corpus_path), suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "wb") as f:
            f.write(content_bytes)
            f.flush()
            os.fsync(f.fileno())
            # mkstemp creates 0600 and os.replace preserves that mode, so the
            # uploaded file would ignore the process umask. Give the document
            # the mode a normal create would produce (0666 & ~umask); the
            # manifest is internal state and keeps 0600.
            #
            # os.umask and os.fchmod are Unix-only (Availability: Unix). On a
            # platform without them, skip the chmod and keep mkstemp's 0600
            # rather than failing the upload (same best-effort convention as
            # index.py's _fsync_dir).
            #
            # Reading the umask means setting it to 0 and restoring it, and the
            # umask is process-global. Uploads run on worker threads, so two at
            # once would interleave: the second would read 0 as the "previous"
            # value and restore 0, leaving the whole process with no umask. The
            # lock serialises the read/restore pair. Keep this section to these
            # three calls, since other threads creating files in the same window
            # still see umask 0.
            if hasattr(os, "umask") and hasattr(os, "fchmod"):
                with _UMASK_LOCK:
                    umask = os.umask(0)
                    try:
                        os.fchmod(f.fileno(), 0o666 & ~umask)
                    finally:
                        os.umask(umask)
            else:
                logger.debug(
                    _escape_control_bytes(
                        f"os.umask/os.fchmod unavailable on this platform; "
                        f"'{filename}' keeps mkstemp's 0600 mode"
                    )
                )
        # os.replace, not os.rename: on Windows os.rename raises
        # FileExistsError (WinError 183) when the destination exists.
        # Re-uploading a file under an existing name is the normal path, so
        # this is not an edge case there.
        os.replace(tmp_path, str(dest))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return {"error": f"Failed to save file: {filename}"}

    logger.info(
        _escape_control_bytes(
            f"Uploaded {filename} to corpus '{corpus_name}' ({len(content_bytes)} bytes)"
        )
    )

    # Record the upload in the manifest so later overwrites and deletions of
    # this name are recognized as server-managed. Re-read inside the lock:
    # another upload may have committed an entry while this one was writing
    # its document, and writing back the stale ``manifest`` read earlier would
    # erase that entry.
    try:
        with _manifest_lock(corpus_path):
            fresh = _read_manifest(corpus_path)
            fresh[filename] = {
                "sha256": hashlib.sha256(content_bytes).hexdigest(),
                "size_bytes": len(content_bytes),
            }
            _write_manifest(corpus_path, fresh)
    except OSError as e:
        logger.error(f"Failed to write upload manifest in {corpus_path}: {e}")
        return {"error": f"File saved but manifest update failed: {filename}"}

    result = {
        "corpus": corpus_name,
        "filename": filename,
        "path": str(dest),
        "size_bytes": len(content_bytes),
        "saved": True,
    }

    # Optionally index the corpus
    if do_index and searcher is not None:
        index_result = searcher.index_corpus(corpus_name=corpus_name)
        result["index"] = index_result
        # "indexed" means this run published a generation that accounted for
        # at least one document, either by indexing it or by carrying its
        # chunks forward; a run that published over an empty index is not a
        # success report (guaipeca#307).
        result["indexed"] = bool(index_result.get("published")) and bool(
            index_result.get("files_indexed") or index_result.get("files_skipped")
        )
    else:
        result["indexed"] = False

    return result


def _containment_error(file_path: Path, corpus_path: Path) -> dict | None:
    """Refuse ``file_path`` unless it resolves inside ``corpus_path``.

    Uses a path predicate, not a string prefix, so a sibling such as
    ``/tmp/corpus-other`` is not treated as inside ``/tmp/corpus``. This is
    defense in depth behind the basename strip in ``delete_upload``.
    """
    try:
        if not file_path.resolve().is_relative_to(corpus_path.resolve()):
            return {"error": "Invalid filename (path traversal detected)"}
    except Exception:
        return {"error": "Invalid filename"}
    return None


def delete_upload(
    config: GuaipecaConfig,
    corpus_name: str,
    filename: str,
    do_index: bool,
    searcher: Searcher | None = None,
) -> dict:
    """Delete a file from an upload-enabled corpus.

    Validates the corpus accepts uploads, guards against path traversal,
    deletes the file, removes its manifest entry, and optionally triggers
    re-indexing.

    Delete rule: a file may only be deleted if the manifest records it (the
    server uploaded it), its extension is allowed, and the name is not
    reserved. A manifest-tracked file whose on-disk content no longer matches
    the recorded checksum was edited outside the API and is refused as drift.

    Args:
        config: Loaded config with an ``upload`` section.
        corpus_name: Target corpus name (must be in ``upload.allow``).
        filename: Filename with extension.
        do_index: Whether to re-index the corpus after deletion.
        searcher: Searcher used to re-index when ``do_index`` is True.

    Returns:
        Result dict describing the deletion and optional index stats, or an
        ``{"error": ...}`` dict. ``"indexed"`` follows the same rule as
        ``save_upload``: true only when the run published a generation that
        accounted for at least one document (``files_indexed`` or
        ``files_skipped`` non-zero). When the file is deleted but the manifest
        write fails, the result carries ``"manifest_updated": False`` with
        ``"deleted": True``; run ``uploads_prune`` with ``apply=true`` to clear
        the stale entry.
    """
    if corpus_name not in config.upload.allow:
        return {"error": f"Corpus '{corpus_name}' does not accept uploads (delete not allowed)"}

    corpus = config.get_corpus(corpus_name)
    if corpus is None:
        return {"error": f"Corpus not found: {corpus_name}"}

    filename = os.path.basename(filename)
    if not filename:
        return {"error": "Invalid filename"}

    # Same name-length guard as save_upload: an over-long name would raise
    # ENAMETOOLONG from the resolve/exists calls below instead of returning
    # the module's error dict.
    try:
        if len(filename.encode("utf-8")) > 255:
            return {
                "error": f"Filename too long: '{filename[:40]}...' exceeds 255 bytes"
            }
    except UnicodeEncodeError:
        return {"error": "Invalid filename"}

    # Reserved names are refused regardless of manifest state.
    if _is_reserved_name(filename):
        return {
            "error": f"Filename '{filename}' is reserved and cannot be deleted"
        }

    # Deletion applies the same extension allowlist as upload: a file the
    # API can never write is a file the API will never delete.
    ext = Path(filename).suffix.lower()
    if ext not in config.upload.allowed_extensions:
        permitted = ", ".join(config.upload.allowed_extensions)
        return {"error": f"Extension '{ext}' not allowed. Permitted: {permitted}"}

    corpus_path = Path(corpus.path)
    file_path = corpus_path / filename

    error = _containment_error(file_path, corpus_path)
    if error is not None:
        return error

    # Delete rule: only files the server uploaded itself may be deleted.
    manifest = _read_manifest(corpus_path)
    entry = manifest.get(filename)
    if entry is None:
        return {
            "error": (
                f"Refusing to delete '{filename}': the server did not upload "
                f"this file (no manifest entry)"
            )
        }
    if _entry_sha256(entry) is None:
        return {
            "error": f"Refusing to delete '{filename}': manifest entry is corrupt"
        }

    if not file_path.exists():
        return {"error": f"File not found: {filename}"}

    if not file_path.is_file():
        return {"error": f"Not a file: {filename}"}

    # Drift check: the on-disk content must still match what the server
    # wrote. A mismatch means the file was edited outside the API; deleting
    # it would destroy changes the server has no record of.
    actual = sha256_file(file_path)
    expected = entry["sha256"]
    if actual != expected:
        return {
            "error": (
                f"Refusing to delete '{filename}': content drift detected - the "
                f"file no longer matches what the server uploaded (expected "
                f"sha256 {expected}, found {actual}). Restore or re-upload the "
                f"file through the API first."
            )
        }

    try:
        file_size = file_path.stat().st_size
        os.unlink(str(file_path))
    except OSError as e:
        logger.error(_escape_control_bytes(f"Failed to delete {file_path}: {e}"))
        return {"error": f"Failed to delete file: {filename}"}

    logger.info(
        _escape_control_bytes(
            f"Deleted {filename} from corpus '{corpus_name}' ({file_size} bytes)"
        )
    )

    # Free the name: remove the manifest entry so the filename can be
    # re-uploaded (delete-then-upload cycle) without replace permission.
    # Re-read under the lock so a concurrent upload's entry survives this
    # write.
    manifest_updated = False
    try:
        with _manifest_lock(corpus_path):
            fresh = _read_manifest(corpus_path)
            fresh.pop(filename, None)
            _write_manifest(corpus_path, fresh)
            manifest_updated = True
    except OSError as e:
        if manifest_updated:
            # The write already committed; a lock-release failure must not
            # report the manifest as stale.
            message = f"Failed to release upload manifest lock after deleting {file_path}: {e}"
        else:
            # The file is already gone; a stale entry is visible via
            # manifest_status and removable via prune_orphans. Tell the caller
            # so it is not handed a clean delete the manifest did not complete.
            message = f"Failed to update upload manifest after deleting {file_path}: {e}"
        logger.error(_escape_control_bytes(message))

    result = {
        "corpus": corpus_name,
        "filename": filename,
        "path": str(file_path),
        "size_bytes": file_size,
        "deleted": True,
    }
    if not manifest_updated:
        result["manifest_updated"] = False

    if do_index and searcher is not None:
        index_result = searcher.index_corpus(corpus_name=corpus_name)
        result["index"] = index_result
        # The same rule as save_upload: see the comment there.
        result["indexed"] = bool(index_result.get("published")) and bool(
            index_result.get("files_indexed") or index_result.get("files_skipped")
        )
    else:
        result["indexed"] = False

    return result


def manifest_status(config: GuaipecaConfig, corpus_name: str) -> dict:
    """Report the upload-manifest state of a corpus.

    Compares the manifest against the corpus directory: which tracked files
    still match, which drifted, which manifest entries lost their file, and
    which files on disk were never uploaded through the server (orphans).
    Orphans are allowed-extension files that are not in the manifest, not
    reserved, and not dotfiles; the manifest itself is never listed.

    Args:
        config: Loaded config with an ``upload`` section.
        corpus_name: Corpus to inspect (must be in ``upload.allow``).

    Returns:
        Dict with corpus, tracked, drifted, orphan_files and missing_files,
        or an ``{"error": ...}`` dict.
    """
    if corpus_name not in config.upload.allow:
        return {"error": f"Corpus '{corpus_name}' does not accept uploads"}

    corpus = config.get_corpus(corpus_name)
    if corpus is None:
        return {"error": f"Corpus not found: {corpus_name}"}

    corpus_path = Path(corpus.path)
    manifest = _read_manifest(corpus_path)

    tracked = 0
    drifted = []
    missing_files = []
    for filename, entry in manifest.items():
        file_path = corpus_path / filename
        # A manifest entry can name a path the filesystem cannot even stat
        # (an over-long name, a name with a NUL from a hand-edited or
        # partially-written manifest). Reporting must never crash on the data
        # it is reporting about, so treat those as missing.
        try:
            is_file = file_path.is_file()
        except (OSError, ValueError):
            missing_files.append(filename)
            continue
        if not is_file:
            missing_files.append(filename)
            continue
        tracked += 1
        expected = _entry_sha256(entry)
        actual = sha256_file(file_path)
        if expected != actual:
            drifted.append({"filename": filename, "expected": expected, "actual": actual})

    orphan_files = [
        name
        for name, _child in _iter_manageable_documents(
            corpus_path, config.upload.allowed_extensions
        )
        if name not in manifest
    ]

    return {
        "corpus": corpus_name,
        "tracked": tracked,
        "drifted": drifted,
        "orphan_files": sorted(orphan_files),
        "missing_files": sorted(missing_files),
    }


def prune_orphans(config: GuaipecaConfig, corpus_name: str, apply: bool) -> dict:
    """Remove stale manifest entries (entries with no file on disk).

    Never deletes files: orphan files on disk are left alone, and only
    manifest entries whose file is gone are removed. With ``apply`` false
    this is a dry run that reports what would be removed without writing
    anything; with ``apply`` true the manifest is rewritten atomically.

    Args:
        config: Loaded config with an ``upload`` section.
        corpus_name: Corpus to prune (must be in ``upload.allow``).
        apply: When True, remove the stale entries; otherwise dry run.

    Returns:
        Dict with corpus, dry_run, would_remove and removed, or an
        ``{"error": ...}`` dict.
    """
    if corpus_name not in config.upload.allow:
        return {"error": f"Corpus '{corpus_name}' does not accept uploads"}

    corpus = config.get_corpus(corpus_name)
    if corpus is None:
        return {"error": f"Corpus not found: {corpus_name}"}

    corpus_path = Path(corpus.path)
    manifest = _read_manifest(corpus_path)

    would_remove = sorted(
        name for name in manifest if not (corpus_path / name).is_file()
    )

    removed = []
    if apply and would_remove:
        try:
            with _manifest_lock(corpus_path):
                # Re-read under the lock: another writer may have added or
                # removed entries since the scan above.
                fresh = _read_manifest(corpus_path)
                still_stale = [
                    name for name in would_remove if not (corpus_path / name).is_file()
                ]
                for name in still_stale:
                    fresh.pop(name, None)
                _write_manifest(corpus_path, fresh)
            removed = still_stale
        except OSError as e:
            logger.error(f"Failed to write upload manifest in {corpus_path}: {e}")
            return {"error": f"Failed to prune manifest: {e}"}

    return {
        "corpus": corpus_name,
        "dry_run": not apply,
        "would_remove": would_remove,
        "removed": removed,
    }


def _load_index_hashes(config: GuaipecaConfig, corpus_name: str) -> dict | None:
    """Read the live generation's ``file_hashes.json``, or None when absent.

    The keys are source-file paths recorded by the indexer and the values are
    SHA256 digests of the source bytes, which is the same function the upload
    manifest uses. A corrupt or missing file is reported as absent, so
    ``--from-index`` refuses instead of guessing. ``--all`` still adopts
    without it, hashing each file itself, but when the data is present it
    compares those recorded digests against the files on disk and reports a
    changed file as drifted instead of adopting it.

    Resolved through the corpus pointer (guaipeca#193, Q2): the file lives
    inside the live generation folder, and a flat path is no longer current.
    ``layout.resolve_hashes_path`` returns ``None`` both for "no live
    generation" and "this generation has no hash file", which the caller's
    refuse-rather-than-guess contract already covers.
    """
    path = layout.resolve_hashes_path(config.data_dir / corpus_name)
    if path is None:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _address_index_key(
    corpus_path: Path, corpus_resolved: Path, key: str
) -> tuple[Path | None, str | None, str | None]:
    """Map one ``file_hashes.json`` key to the file the upload API addresses.

    Returns ``(resolved, name, skip)``. On success ``skip`` is None; ``name``
    is the flat corpus-root filename the API will open and ``resolved`` is its
    target. Otherwise ``skip`` is ``non_absolute``, ``missing``, ``outside`` or
    ``nested``.

    When ``corpus.path`` is relative the indexer records keys relative to the
    process CWD, but those keys begin with the configured corpus path. Strip
    that prefix so the key is matched to the configured corpus rather than to
    whatever directory adoption happens to run from. The corpus path itself
    still resolves against the adoption process's CWD.
    """
    key_path = Path(key)
    if key_path.is_absolute():
        try:
            resolved = key_path.resolve()
        except (OSError, RuntimeError, ValueError):
            return None, None, "missing"
        if not resolved.is_relative_to(corpus_resolved):
            return None, None, "outside"
        if resolved.parent != corpus_resolved:
            return None, None, "nested"
        name = key_path.name
        try:
            # A symlink in a subdirectory can resolve into the root, but the
            # API addresses corpus/<name>; adopt only when they are the same.
            addressed = (corpus_resolved / name).resolve()
        except (OSError, RuntimeError, ValueError):
            return None, None, "missing"
        if addressed != resolved:
            return None, None, "nested"
        return resolved, name, None

    if corpus_path.is_absolute():
        # An absolute corpus.path should have produced absolute keys.
        return None, None, "non_absolute"
    try:
        if corpus_path in (Path(""), Path(".")):
            relative = key_path
        else:
            relative = key_path.relative_to(corpus_path)
    except ValueError:
        return None, None, "non_absolute"
    if len(relative.parts) != 1:
        return None, None, "nested"
    name = relative.name
    try:
        resolved = (corpus_resolved / name).resolve()
    except (OSError, RuntimeError, ValueError):
        return None, None, "missing"
    if not resolved.is_relative_to(corpus_resolved):
        return None, None, "outside"
    if resolved.parent != corpus_resolved:
        # A root symlink can point into a subdirectory; the absolute branch
        # rejects that because the API would open corpus/<name>, not the
        # nested target.
        return None, None, "nested"
    return resolved, name, None


def _display_path(corpus_path: Path, key: str) -> str:
    """A skip-report path that never echoes an absolute server path."""
    path = Path(key)
    try:
        return str(path.relative_to(corpus_path))
    except ValueError:
        return path.name


def adopt_uploads(
    config: GuaipecaConfig,
    corpus_name: str,
    source: str,
    apply: bool,
) -> dict:
    """Record pre-existing corpus files in the upload manifest.

    The manifest only tracks files the server wrote, so on an existing
    deployment every file that predates it is foreign: ``uploads-status``
    reports them as orphans, and neither ``upload`` (overwrite) nor ``delete``
    will touch them. Adoption seeds the manifest so those files become
    ordinary server-managed documents.

    Sources:
        ``index``: reuse the path and SHA256 in the corpus's
            ``file_hashes.json``. Only files the indexer actually read are
            adopted, and the recorded hash is reused. A file that changed
            since indexing is reported as drifted and is not adopted.
        ``all``: hash every allowed-extension file directly inside the corpus
            directory. Files the indexer never read are adopted too and are
            listed as ``unindexed``; they stay unsearchable until the next
            ``guaipeca index``. A file the indexer read whose bytes changed
            since indexing is reported as drifted and is not adopted.

    Dry run by default: ``apply`` false reports what would be adopted and
    writes nothing. Adoption grants write authority over a file, so it must
    never happen by accident. Existing manifest entries are never rewritten
    (that would silently bless a changed file); they are reported as skipped.

    Only corpora in ``upload.allow`` are adopted, only flat files in the
    corpus root are addressable by the API, and nothing outside the corpus
    directory is written (the lock-symlink containment check is best-effort,
    see ``_lock_symlink_resolves_inside``).
    """
    if corpus_name not in config.upload.allow:
        return {"error": f"Corpus '{corpus_name}' does not accept uploads"}

    corpus = config.get_corpus(corpus_name)
    if corpus is None:
        return {"error": f"Corpus not found: {corpus_name}"}

    if source not in ("index", "all"):
        return {"error": f"Invalid source '{source}': use 'index' or 'all'"}

    # Dry run is the safety property, so a truthy non-boolean ("false", 1,
    # "no") must not be read as consent to write. The MCP SDK does not
    # validate arguments against the schema, so this check belongs in the
    # shared core as well as the adapter.
    if not isinstance(apply, bool):
        return {
            "error": f"apply must be a boolean, got {type(apply).__name__}"
        }

    corpus_path = Path(corpus.path)
    try:
        corpus_resolved = corpus_path.resolve()
    except (OSError, RuntimeError, ValueError):
        return {"error": f"Cannot resolve the directory for corpus '{corpus_name}'"}
    try:
        corpus_is_dir = corpus_path.is_dir()
    except (OSError, RuntimeError, ValueError):
        corpus_is_dir = False
    if not corpus_is_dir:
        return {"error": f"Corpus directory not found: '{corpus_name}'"}

    manifest = _read_manifest(corpus_path)

    # name -> {"sha256": <hex>, "size_bytes": <int>} as scanned. Re-hashed
    # under the manifest lock before any write, so a file changed mid-run is
    # not blessed with the hash read during the scan.
    candidates: dict[str, dict] = {}
    skipped_existing: list[str] = []
    skipped_drifted: list[dict] = []
    skipped_missing: list[str] = []
    skipped_outside: list[str] = []
    skipped_nested: list[str] = []
    skipped_non_absolute: list[str] = []
    skipped_reserved: list[str] = []
    skipped_extension: list[str] = []
    skipped_changed: list[dict] = []
    unindexed: list[str] = []
    notes: list[str] = []
    index_available = False

    if source == "index":
        index_hashes = _load_index_hashes(config, corpus_name)
        if index_hashes is None:
            return {
                "error": (
                    f"No index hashes found for corpus '{corpus_name}'; run "
                    f"'guaipeca index' first, or use --all"
                )
            }
        index_available = True
        for key, recorded in index_hashes.items():
            if not isinstance(key, str) or not isinstance(recorded, str):
                skipped_missing.append(_display_path(corpus_path, str(key)))
                continue
            resolved, name, skip = _address_index_key(
                corpus_path, corpus_resolved, key
            )
            if skip == "non_absolute":
                skipped_non_absolute.append(_display_path(corpus_path, key))
                continue
            if skip == "missing":
                skipped_missing.append(_display_path(corpus_path, key))
                continue
            if skip == "outside":
                # Do not echo absolute server paths (e.g. /etc/shadow) to an
                # MCP caller; a corpus-relative path or basename is enough.
                skipped_outside.append(_display_path(corpus_path, key))
                continue
            if skip == "nested":
                skipped_nested.append(_display_path(corpus_path, key))
                continue
            if resolved is None or name is None:
                skipped_missing.append(_display_path(corpus_path, key))
                continue
            if name.startswith(".") or _is_reserved_name(name):
                skipped_reserved.append(name)
                continue
            try:
                # The API addresses the entry by name, and save_upload /
                # delete_upload validate that name's extension. Checking the
                # resolved target instead would adopt a `note.csv` symlink to
                # an allowed `.md` and then refuse to delete it.
                if Path(name).suffix.lower() not in config.upload.allowed_extensions:
                    skipped_extension.append(name)
                    continue
                if not resolved.is_file():
                    skipped_missing.append(name)
                    continue
                actual = sha256_file(resolved)
                size_bytes = resolved.stat().st_size
            except (OSError, RuntimeError, ValueError):
                skipped_missing.append(name)
                continue
            if actual != recorded:
                skipped_drifted.append(
                    {"filename": name, "expected": recorded, "actual": actual}
                )
                continue
            candidates[name] = {"sha256": actual, "size_bytes": size_bytes}
    else:  # source == "all"
        index_hashes = _load_index_hashes(config, corpus_name)
        # name -> digest the index recorded for it. Built from the items, not
        # the keys: the recorded value is what separates "changed since
        # indexing" from "the index never read this file". A name with no
        # usable recorded digest (unaddressable key, non-str value) stays out
        # of this map and is adopted and listed ``unindexed`` below.
        index_digests: dict[str, str] = {}
        index_available = index_hashes is not None
        if index_hashes is not None:
            for key, recorded in index_hashes.items():
                if not isinstance(key, str):
                    continue
                _, name, skip = _address_index_key(
                    corpus_path, corpus_resolved, key
                )
                if skip is None and name is not None:
                    if isinstance(recorded, str):
                        # First key wins should two keys ever name one file;
                        # a direct corpus-root key is unique per file, so this
                        # is unreachable for addressable keys.
                        index_digests.setdefault(name, recorded)
                elif skip == "non_absolute":
                    skipped_non_absolute.append(_display_path(corpus_path, key))
        for name, path in _iter_manageable_documents(
            corpus_path, config.upload.allowed_extensions
        ):
            try:
                actual = sha256_file(path)
                size_bytes = path.stat().st_size
            except (OSError, RuntimeError, ValueError):
                skipped_missing.append(name)
                continue
            recorded = index_digests.get(name)
            if recorded is not None and name not in manifest and actual != recorded:
                skipped_drifted.append(
                    {"filename": name, "expected": recorded, "actual": actual}
                )
                continue
            candidates[name] = {"sha256": actual, "size_bytes": size_bytes}
            if recorded is None:
                unindexed.append(name)

    if skipped_non_absolute:
        notes.append(
            "Some index keys could not be matched to corpus.path. Relative "
            "keys are matched against the configured corpus.path; if that "
            "does not line up, make corpus.path absolute and re-run "
            "'guaipeca index'."
        )

    # An existing entry wins: adoption must not rewrite a hash the server
    # already recorded, which would silently bless a changed file.
    for name in sorted(candidates):
        if name in manifest:
            skipped_existing.append(name)
            del candidates[name]

    would_adopt = sorted(candidates)
    adopted: list[str] = []

    if apply and candidates:
        try:
            with _manifest_lock(corpus_path):
                fresh = _read_manifest(corpus_path)
                for name in would_adopt:
                    if name in fresh:
                        skipped_existing.append(name)
                        continue
                    path = corpus_path / name
                    if not _is_manageable_file(corpus_path, path):
                        skipped_missing.append(name)
                        continue
                    try:
                        actual = sha256_file(path)
                        size_bytes = path.stat().st_size
                    except (OSError, RuntimeError, ValueError):
                        skipped_missing.append(name)
                        continue
                    expected = candidates[name]["sha256"]
                    if actual != expected:
                        skipped_changed.append(
                            {
                                "filename": name,
                                "expected": expected,
                                "actual": actual,
                            }
                        )
                        continue
                    fresh[name] = {"sha256": actual, "size_bytes": size_bytes}
                    adopted.append(name)
                if adopted:
                    _write_manifest(corpus_path, fresh)
        except OSError as e:
            logger.error(f"Failed to write upload manifest in {corpus_path}: {e}")
            return {"error": "Failed to adopt into upload manifest; see server log for details"}

    return {
        "corpus": corpus_name,
        "source": source,
        "index_available": index_available,
        "dry_run": not apply,
        "would_adopt": would_adopt,
        "adopted": sorted(adopted),
        "skipped_existing": sorted(skipped_existing),
        "skipped_drifted": skipped_drifted,
        "skipped_missing": sorted(skipped_missing),
        "skipped_outside": sorted(skipped_outside),
        "skipped_nested": sorted(skipped_nested),
        "skipped_non_absolute": sorted(skipped_non_absolute),
        "skipped_reserved": sorted(skipped_reserved),
        "skipped_extension": sorted(skipped_extension),
        "skipped_changed": skipped_changed,
        "unindexed": sorted(unindexed),
        "notes": notes,
    }

