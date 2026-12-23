"""Deterministic tests for the embedding cache's memory-pressure knob.

``_EmbeddingCache.put`` evicts down to ``int(maxsize * 0.7)`` when the host
looks short on RAM. The knob is a deliberate degradation path, so it should
not be left to whatever the CI machine happens to be doing: these tests make
psutil unavailable and feed a fake ``/proc/meminfo`` through ``builtins.open``.

Only the reader is patched. ``/proc`` is never touched, so the tests are equal
on Linux, macOS and Windows (there the fallback simply sees no file).
"""

from __future__ import annotations

import builtins
import importlib.abc
import logging
import sys
import types

import numpy as np
import pytest

from guaipeca.embedding import _EmbeddingCache

MEMINFO_PATH = "/proc/meminfo"


def _meminfo_lines(total_kb: int, available_kb: int) -> list[str]:
    """The two lines ``_is_memory_pressure_high`` actually reads."""
    return [
        f"MemTotal:       {total_kb} kB\n",
        f"MemAvailable:   {available_kb} kB\n",
        "Buffers:             0 kB\n",
    ]


class _FakeMeminfo:
    """Minimal stand-in for the file object returned by ``open``."""

    def __init__(self, lines: list[str]):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def readlines(self) -> list[str]:
        return list(self._lines)


@pytest.fixture
def meminfo(monkeypatch):
    """Serve ``/proc/meminfo`` from memory, delegating every other open()."""
    state = {"lines": _meminfo_lines(1000, 900)}  # 10% used: no pressure
    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        if str(path) == MEMINFO_PATH:
            return _FakeMeminfo(state["lines"])
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    return state


@pytest.fixture
def no_psutil(monkeypatch):
    """Force the /proc fallback even on a host that has psutil installed."""
    monkeypatch.setitem(sys.modules, "psutil", None)


def _vector() -> np.ndarray:
    return np.zeros(3, dtype=np.float32)


class _RaisingFinder(importlib.abc.MetaPathFinder):
    """A ``sys.meta_path`` finder that fails the ``psutil`` import on demand."""

    def __init__(self, exc: BaseException):
        self.exc = exc

    def find_spec(self, name, path=None, target=None):
        if name == "psutil":
            raise self.exc


def _block_psutil_import(monkeypatch, exc):
    """Make ``import psutil`` raise ``exc`` even when it is already imported.

    A finder only runs for an import that is not already cached, and sibling
    tests in this suite import psutil, so the ``sys.modules`` entry has to go.
    ``sys.modules["psutil"] = None`` is not a substitute: it raises
    ``ModuleNotFoundError`` without ever consulting ``sys.meta_path``.
    """
    monkeypatch.delitem(sys.modules, "psutil", raising=False)
    monkeypatch.setattr(sys, "meta_path", [_RaisingFinder(exc), *sys.meta_path])


def _stub_psutil(monkeypatch, exc: BaseException):
    """Install an importable ``psutil`` whose ``virtual_memory()`` raises ``exc``.

    ``sys.modules`` makes ``import psutil`` succeed, so the failure happens at
    call time rather than import time — the distinction the guard keeps (#222).
    """
    stub = types.ModuleType("psutil")

    def virtual_memory():
        raise exc

    stub.virtual_memory = virtual_memory
    monkeypatch.setitem(sys.modules, "psutil", stub)


class TestMemoryPressureEviction:
    def test_pressure_evicts_to_seventy_percent_then_inserts(self, meminfo, no_psutil):
        """A full 10-entry cache is trimmed to 7 under pressure, then grows to 8."""
        cache = _EmbeddingCache(maxsize=10, ttl=3600)
        for i in range(10):
            cache.put(f"k{i}", _vector())

        assert cache.stats["size"] == 10
        assert cache.stats["evictions"] == 0

        # 1000 MiB total, 100 MiB available -> 90% used -> above the 85% bar.
        meminfo["lines"] = _meminfo_lines(1000, 100)
        assert cache._is_memory_pressure_high() is True

        cache.put("new", _vector())

        assert cache.stats["size"] == 8
        assert cache.stats["evictions"] == 3
        assert list(cache._cache) == [f"k{i}" for i in range(3, 10)] + ["new"]

    def test_no_pressure_keeps_full_cache(self, meminfo, no_psutil):
        """At 10% used only the maxsize rule evicts, one entry at a time."""
        cache = _EmbeddingCache(maxsize=10, ttl=3600)
        for i in range(10):
            cache.put(f"k{i}", _vector())

        assert cache.stats["size"] == 10
        assert cache.stats["evictions"] == 0
        assert cache._is_memory_pressure_high() is False

        cache.put("k10", _vector())

        assert cache.stats["size"] == 10
        assert cache.stats["evictions"] == 1
        assert "k0" not in cache._cache
        assert "k10" in cache._cache

    def test_no_psutil_and_unreadable_meminfo_is_not_pressure(
        self, no_psutil, monkeypatch
    ):
        """Both readers unavailable: report no pressure instead of raising."""
        def unreadable_open(path, *args, **kwargs):
            raise OSError("no /proc/meminfo on this platform")

        monkeypatch.setattr(builtins, "open", unreadable_open)

        cache = _EmbeddingCache(maxsize=10, ttl=3600)

        assert cache._is_memory_pressure_high() is False


class TestNonImportErrorImportFailure:
    def test_put_survives_non_importerror_import_failure(self, meminfo, monkeypatch):
        """A broken psutil install must not abort ``put()`` (#222, AC3/AC4)."""
        _block_psutil_import(monkeypatch, RuntimeError("broken psutil install"))
        cache = _EmbeddingCache(maxsize=10, ttl=3600)

        cache.put("k1", _vector())

        assert cache.stats["size"] == 1

    @pytest.mark.parametrize(
        "total_kb,available_kb,expected",
        [
            (1000, 100, True),  # 90% used: above the 85% bar
            (1000, 900, False),  # 10% used: below it
        ],
    )
    def test_non_importerror_degrades_to_meminfo_verdict(
        self, meminfo, monkeypatch, total_kb, available_kb, expected
    ):
        """The fallback decides the verdict from fabricated meminfo (#222, AC1/AC2)."""
        _block_psutil_import(monkeypatch, RuntimeError("broken psutil install"))
        meminfo["lines"] = _meminfo_lines(total_kb, available_kb)
        cache = _EmbeddingCache(maxsize=10, ttl=3600)

        assert cache._is_memory_pressure_high() is expected

    @pytest.mark.parametrize(
        "exc,expected_warnings",
        [
            (ImportError("no psutil"), 0),  # genuinely absent: still silent
            (RuntimeError("broken psutil install"), 1),  # broken: one latched warning
        ],
    )
    def test_only_non_importerror_warns(
        self, meminfo, monkeypatch, caplog, exc, expected_warnings
    ):
        """Silence for ImportError, one latched warning otherwise (#222, AC6)."""
        _block_psutil_import(monkeypatch, exc)
        cache = _EmbeddingCache(maxsize=10, ttl=3600)

        with caplog.at_level(logging.WARNING, logger="guaipeca.embedding"):
            for i in range(3):
                cache.put(f"k{i}", _vector())

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == expected_warnings
        if warnings:
            # The text must stay true where /proc/meminfo does not exist: the
            # fallback is named as Linux-only, not promised (#222, F3/D1).
            message = warnings[0].getMessage()
            assert str(exc) in message
            assert "/proc/meminfo" in message
            assert "Linux" in message


class TestCallTimeFailurePropagates:
    """A psutil that imports and then fails at call time must not be swallowed.

    ``virtual_memory()`` is deliberately outside the import arm (#222): the
    failure is a call-time defect, so it propagates instead of being degraded
    under a message that blames the import.
    """

    def test_virtual_memory_failure_propagates_out_of_pressure_check(
        self, meminfo, monkeypatch, caplog
    ):
        """The pressure check re-raises; no import-failure record is emitted."""
        _stub_psutil(monkeypatch, RuntimeError("psutil cannot read /proc/stat"))
        cache = _EmbeddingCache(maxsize=10, ttl=3600)

        with (
            caplog.at_level(logging.WARNING, logger="guaipeca.embedding"),
            pytest.raises(RuntimeError, match="psutil cannot read /proc/stat"),
        ):
            cache._is_memory_pressure_high()

        messages = [
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        ]
        assert not any("could not import psutil" in m for m in messages), messages

    def test_virtual_memory_failure_propagates_out_of_put(self, meminfo, monkeypatch):
        """``put()`` does not store and does not degrade: the caller sees the failure."""
        _stub_psutil(monkeypatch, RuntimeError("psutil cannot read /proc/stat"))
        cache = _EmbeddingCache(maxsize=10, ttl=3600)

        with pytest.raises(RuntimeError, match="psutil cannot read /proc/stat"):
            cache.put("k1", _vector())

        assert cache.stats["size"] == 0


class TestConstructionBypass:
    def test_object_new_instance_degrades_instead_of_raising(self, meminfo, monkeypatch):
        """An instance built without ``__init__`` can still read its latch (#222, F4)."""
        _block_psutil_import(monkeypatch, RuntimeError("broken psutil install"))
        cache = object.__new__(_EmbeddingCache)

        assert cache._is_memory_pressure_high() is False
        assert cache._psutil_fallback_warned is True
