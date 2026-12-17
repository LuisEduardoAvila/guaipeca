"""Primitive-level tests for guaipeca.file_lock (guaipeca#143).

``_manifest_lock`` used to open the corpus lock file through
``file_lock(..., raise_on_open_error=False)`` without ``no_follow``, so a
symlink planted at ``corpus/.guaipeca-manifest.lock`` was followed and the
lock open created an empty file outside the corpus. These tests pin the
primitive behaviour the manifest relies on: ``no_follow=True`` refuses a
symlink (the warning/in-process fallback runs instead, and no target is
created), while a regular lock file still serialises writers as before.

Platforms without ``os.symlink`` skip the module, matching
``tests/test_index_scan_symlinks.py``.
"""

from __future__ import annotations

import logging
import os
import threading

import pytest

from guaipeca.file_lock import file_lock

pytestmark = pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)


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


def test_regular_lock_serialises_writers(tmp_path):
    lock_path = tmp_path / ".guaipeca-manifest.lock"
    order: list[str] = []

    def first():
        with file_lock(lock_path, raise_on_open_error=False, no_follow=True):
            order.append("first-enter")
            assert not second_entered.is_set()
            second_entered.wait(timeout=0.2)
            order.append("first-exit")

    second_entered = threading.Event()

    def second():
        with file_lock(lock_path, raise_on_open_error=False, no_follow=True):
            second_entered.set()
            order.append("second-enter")

    t1 = threading.Thread(target=first)
    t2 = threading.Thread(target=second)
    t1.start()
    t1.join(timeout=5)
    t2.start()
    t2.join(timeout=5)

    assert not t1.is_alive()
    assert not t2.is_alive()
    assert order == ["first-enter", "first-exit", "second-enter"]
    assert lock_path.exists()
    assert not os.path.islink(lock_path)
