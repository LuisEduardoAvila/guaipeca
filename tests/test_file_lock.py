"""Primitive-level tests for guaipeca.file_lock (guaipeca#143).

``_manifest_lock`` used to open the corpus lock file through
``file_lock(..., raise_on_open_error=False)`` without ``no_follow``, so a
symlink planted at ``corpus/.guaipeca-manifest.lock`` was followed and the
lock open created an empty file outside the corpus. These tests pin the
primitive behaviour the manifest relies on: ``no_follow=True`` refuses a
symlink (the warning/in-process fallback runs instead, and no target is
created), while a regular lock file still serialises writers as before.

The serialisation tests spawn real processes. A thread-based test cannot see
the bug these pin: ``_PROCESS_FILE_LOCK`` is a ``threading.Lock``, so two
threads of one process serialise even when flock never happens. Only separate
processes catch a lock that silently stopped being cross-process, so the
multiprocess test below fails when ``no_follow`` refuses a lock that should be
held.

Platforms without ``os.symlink`` skip the module, matching
``tests/test_index_scan_symlinks.py``.
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import threading
import time

import pytest

from guaipeca.file_lock import file_lock

pytestmark = pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)

# Long enough for a second process to enter while the first sleeps inside the
# critical section; short enough to keep the suite quick.
CRITICAL_SECTION_SECONDS = 0.25


def _inside_markers(directory):
    """Paths of the per-pid ``inside-<pid>`` markers in ``directory``."""
    return [
        os.path.join(directory, name)
        for name in os.listdir(directory)
        if name.startswith("inside-")
    ]


def _contend(file_lock_path, no_follow, results, start):
    """Hold the lock for a while and record any overlap with another process.

    ``results`` is a list; a worker appends one verdict. Each worker writes
    its own ``inside-<pid>`` marker on entry and sees an overlap when any
    *other* pid's marker is present. A single shared marker would be removed
    by whichever worker releases first, so a later starter could see none and
    report ``exclusive`` while another worker is inside: the verdict would
    then depend on scheduling rather than on the lock.
    """
    from guaipeca.file_lock import file_lock as _file_lock

    directory = os.path.dirname(file_lock_path)
    marker = os.path.join(directory, f"inside-{os.getpid()}")
    start.wait()
    with _file_lock(
        file_lock_path, raise_on_open_error=False, no_follow=no_follow
    ):
        open(marker, "a").close()
        others = [path for path in _inside_markers(directory) if path != marker]
        already_inside = bool(others)
        try:
            time.sleep(CRITICAL_SECTION_SECONDS)
        finally:
            # Only this worker ever removes this marker.
            try:
                os.remove(marker)
            except FileNotFoundError:
                pass
    results.append("overlapped" if already_inside else "exclusive")


def _run_contending_processes(lock_path, *, no_follow, workers=3):
    """Run ``workers`` processes that all contend once; return their verdicts.

    ``spawn``, not ``fork``: the test host's fork can inherit a locked
    threading.Lock state from pytest, which would hide (or fake) an overlap.
    """
    ctx = multiprocessing.get_context("spawn")
    results = ctx.Manager().list()
    start = ctx.Event()
    processes = [
        ctx.Process(
            target=_contend,
            args=(str(lock_path), no_follow, results, start),
        )
        for _ in range(workers)
    ]
    for process in processes:
        process.start()
    start.set()
    for process in processes:
        process.join(timeout=30)
    assert all(not process.is_alive() for process in processes), "worker hung"
    assert all(process.exitcode == 0 for process in processes), [
        process.exitcode for process in processes
    ]
    return list(results)


def test_multiprocess_regular_lock_serialises_writers(tmp_path):
    """A regular lock file excludes writers in *other processes*.

    This is the load-bearing test: it fails if the lock degrades to
    ``_PROCESS_FILE_LOCK``, where each process holds its own independent
    lock.
    """
    lock_path = tmp_path / ".guaipeca-manifest.lock"

    verdicts = _run_contending_processes(lock_path, no_follow=True)

    assert verdicts == ["exclusive"] * len(verdicts)


def test_multiprocess_locked_symlink_serialises_writers(tmp_path):
    """Following an in-corpus symlink still excludes other processes."""
    real = tmp_path / "real.lock"
    real.touch()
    lock_path = tmp_path / ".guaipeca-manifest.lock"
    lock_path.symlink_to(real)

    verdicts = _run_contending_processes(lock_path, no_follow=False)

    assert verdicts == ["exclusive"] * len(verdicts)


def test_thread_regular_lock_serialises_writers(tmp_path):
    """Two threads started *before* either joins cannot be inside at once.

    Both threads are started first, so the in-section assertion is live; the
    previous version joined the first thread before starting the second and
    passed with no lock at all.
    """
    lock_path = tmp_path / ".guaipeca-manifest.lock"
    order: list[str] = []
    inside = threading.Event()
    second_tried = threading.Event()

    def first():
        with file_lock(lock_path, raise_on_open_error=False, no_follow=True):
            order.append("first-enter")
            inside.set()
            # Give the second thread time to reach its own acquire.
            second_tried.wait(timeout=5)
            order.append("first-exit")

    def second():
        inside.wait(timeout=5)
        with file_lock(lock_path, raise_on_open_error=False, no_follow=True):
            order.append("second-enter")
            second_tried.set()

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t2.start()
    second_tried.wait(timeout=5)
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not t1.is_alive()
    assert not t2.is_alive()
    assert order == ["first-enter", "first-exit", "second-enter"]
    assert lock_path.exists()
    assert not os.path.islink(lock_path)


def test_no_follow_does_not_create_a_symlink_target(tmp_path, caplog):
    lock_path = tmp_path / ".guaipeca-manifest.lock"
    target = tmp_path / "outside-created-by-lock"
    lock_path.symlink_to(target)

    with (
        caplog.at_level(logging.WARNING, logger="guaipeca.file_lock"),
        file_lock(lock_path, raise_on_open_error=False, no_follow=True),
    ):
        pass

    assert not target.exists()
    assert os.path.islink(lock_path)
    assert any(
        "Could not open lock" in record.getMessage()
        for record in caplog.records
    )
