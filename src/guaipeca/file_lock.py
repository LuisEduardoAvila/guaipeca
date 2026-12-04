"""A small dependency-free cross-process advisory file lock.

Extracted from ``uploads._manifest_lock`` so the upload manifest and the config
editor share one locking primitive instead of each carrying a copy of the
fcntl/msvcrt/threading dance.

The only knob is what happens when the lock file cannot be opened - a
read-only directory, a vanished path. The upload manifest has always logged a
warning and proceeded under the in-process lock (a corrupt lock file must not
block an upload), while the config editor must surface the same failure as one
clean Error line, so it asks for the open failure to be raised. Everything
else - the blocking flock/locking, the "a+b" open, the threading fallback -
is identical for both.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager

logger = logging.getLogger(__name__)

# Process-local fallback for platforms with no fcntl/msvcrt, and for the
# window between the flock release and close. Shared by every caller of
# :func:`file_lock`, so an in-process-only deployment still serialises writers.
_PROCESS_FILE_LOCK = threading.Lock()


@contextmanager
def file_lock(lock_path: str | os.PathLike, *, raise_on_open_error: bool,
              no_follow: bool = False):
    """Hold an exclusive cross-process advisory lock on ``lock_path``.

    The lock file is opened ``"a+b"`` (never ``"w"``): truncating a held lock
    file is rejected by Windows and has broken locking before. It is left in
    place when done; it is empty and callers keep it out of document listings.

    Uses ``fcntl.flock`` on POSIX and ``msvcrt.locking`` on Windows, the same
    primitives as the index lock, but BLOCKING: the holder waits the fraction
    of a second the other writer needs. Falls back to a process-local
    threading lock when neither primitive is importable, so a single-process
    deployment stays correct there.

    ``raise_on_open_error`` selects the open-failure policy. ``True`` re-raises
    the ``OSError`` so the caller can turn it into one clean Error line;
    ``False`` logs a warning and proceeds under the in-process lock only (the
    manifest's historical behaviour).

    ``no_follow`` opens the lock file with ``O_NOFOLLOW`` where the platform
    provides it: a planted symlink where the lock file should be is refused
    with ``OSError`` instead of being followed to whatever it points at.
    Without the flag, or without the constant (Windows), the historical
    ``"a+b"`` open is used.
    """
    try:
        if no_follow and hasattr(os, "O_NOFOLLOW"):
            fd = os.fdopen(
                os.open(lock_path,
                        os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW,
                        0o666),
                "a+b",
            )
        else:
            fd = open(lock_path, "a+b")
    except OSError as e:
        if raise_on_open_error:
            raise
        logger.warning(
            f"Could not open lock {lock_path}: {e}; "
            f"proceeding without a cross-process lock"
        )
        with _PROCESS_FILE_LOCK:
            yield
        return

    try:
        try:
            import fcntl
        except ImportError:
            fcntl = None

        try:
            import msvcrt
        except ImportError:
            msvcrt = None

        if fcntl is not None:
            fcntl.flock(fd.fileno(), fcntl.LOCK_EX)
        elif msvcrt is not None:
            fd.seek(0)
            msvcrt.locking(fd.fileno(), msvcrt.LK_LOCK, 1)
        else:
            logger.warning(
                "No fcntl/msvcrt available; writes are "
                "serialised in-process only"
            )
            _PROCESS_FILE_LOCK.acquire()

        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                fd.seek(0)
                msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        fd.close()
        if fcntl is None and msvcrt is None and _PROCESS_FILE_LOCK.locked():
            _PROCESS_FILE_LOCK.release()
