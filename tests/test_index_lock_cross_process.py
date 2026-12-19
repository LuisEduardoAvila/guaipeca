"""AC4: cross-process build exclusivity (guaipeca#193, T6).

The lock is per corpus, taken before a generation name exists, released by the
kernel when the holder dies, and never taken by a reader.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
import yaml

from guaipeca import layout
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex

PROJECT_ROOT = Path(__file__).resolve().parent.parent / "src"


class StubEmbedder:
    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        import numpy as np

        return np.zeros((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        import numpy as np

        return np.zeros(8, dtype=np.float32)

    def clear_cache(self):
        pass


def make_corpus(tmp_path) -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
    )


def _env() -> dict:
    env = dict(os.environ)
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{PROJECT_ROOT}{os.pathsep}{inherited}" if inherited else str(PROJECT_ROOT)
    )
    return env


# ---------------------------------------------------------------------------
# The lock is taken before a generation name is chosen
# ---------------------------------------------------------------------------


def test_lock_is_held_before_the_generation_is_named(tmp_path, monkeypatch):
    idx = make_corpus(tmp_path)
    seen = {}

    real = layout.gen_dir_name

    def recording():
        seen["lock_held"] = idx._lock_held
        seen["fd_open"] = idx._lock_fd is not None
        return real()

    monkeypatch.setattr(layout, "gen_dir_name", recording)
    idx.index(force=True)

    assert seen["lock_held"] is True
    assert seen["fd_open"] is True


# ---------------------------------------------------------------------------
# Two real processes: exactly one publishes
# ---------------------------------------------------------------------------


def _write_cli_config(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    docs.mkdir(exist_ok=True)
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    cfg = {
        "corpora": [
            {"name": "alpha", "path": str(docs), "extensions": [".md"]}
        ],
        "indexing": {"data_dir": str(tmp_path / "data")},
        "embedding": {"cache_dir": str(tmp_path / "models")},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def test_two_processes_race_and_one_publishes(tmp_path):
    config_path = _write_cli_config(tmp_path)
    args = [sys.executable, "-m", "guaipeca", "--config", str(config_path),
            "index", "alpha"]

    first = subprocess.Popen(args, env=_env(), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    # Give the first a head start on the model load, then race the lock.
    time.sleep(0.4)
    second = subprocess.Popen(args, env=_env(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)

    _, err1 = first.communicate(timeout=600)
    _, err2 = second.communicate(timeout=600)

    codes = (first.returncode, second.returncode)
    assert codes.count(0) >= 1, (codes, err1[-800:], err2[-800:])
    loser_err = err1 if first.returncode else err2
    if codes.count(0) == 1:
        assert "indexing in progress" in loser_err.lower() or "lock" in loser_err.lower()

    corpus_dir = tmp_path / "data" / "corpora" / "alpha"
    assert layout.read_pointer(corpus_dir) is not None
    assert len(layout.list_generations(corpus_dir)) <= 2


# ---------------------------------------------------------------------------
# flock dies with its holder (probe (ii) pinned as a test)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="death-release not probed on Windows")
def test_flock_is_released_when_the_holder_is_sigkilled(tmp_path):
    lock_path = tmp_path / "corpus.lock"
    child = textwrap.dedent(
        f"""
        import fcntl, sys, time
        f = open({str(lock_path)!r}, "a+b")
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("held", flush=True)
        time.sleep(60)
        """
    )
    process = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE,
                               text=True)
    assert process.stdout.readline().strip() == "held"

    # While the child lives, the region is held.
    f = open(lock_path, "a+b")
    with pytest.raises(OSError):
        import fcntl

        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    os.kill(process.pid, signal.SIGKILL)
    process.wait(timeout=10)

    import fcntl

    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    f.close()


def test_corpus_index_lock_refuses_a_second_builder_and_releases(tmp_path):
    """A held ``CorpusIndex`` lock refuses a second builder, then lets it in.

    F12: this test is about *refusal and release*, which is what it does. The
    "released on death" claim is pinned separately, through the same acquire
    path, in ``test_corpus_index_lock_is_released_when_the_holder_is_sigkilled``.
    """
    idx = make_corpus(tmp_path)
    assert idx._acquire_lock() is True
    try:
        contender = make_corpus(tmp_path)
        assert contender.index()["error"].startswith("indexing in progress")
    finally:
        idx._release_lock()

    # Once released, a second builder can take the lock and publish.
    other = make_corpus(tmp_path)
    result = other.index(force=True)
    assert "error" not in result, result
    assert layout.read_pointer(other.index_dir) is not None


@pytest.mark.skipif(sys.platform == "win32", reason="death-release not probed on Windows")
def test_corpus_index_lock_is_released_when_the_holder_is_sigkilled(tmp_path):
    """T6.3 through the builder's own acquire path, not raw ``fcntl``.

    A child process imports ``CorpusIndex``, takes the corpus lock with the
    same ``_acquire_lock`` a real build uses, and is then killed with
    ``SIGKILL`` (no cleanup runs). The parent must be able to acquire the lock
    with ``CorpusIndex._acquire_lock`` and publish — the kernel released the
    flock because the holder died.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    data_dir = tmp_path / "data"

    child = textwrap.dedent(
        f"""
        import numpy as np, sys, time
        from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
        from guaipeca.index import CorpusIndex

        class E:
            dimensions = 8
            model_name = "stub"
            preprocess = False
            def embed(self, texts):
                return np.zeros((len(texts), 8), dtype=np.float32)
            def embed_query(self, text):
                return np.zeros(8, dtype=np.float32)
            def clear_cache(self):
                pass

        idx = CorpusIndex(
            corpus=CorpusConfig(name="alpha", path={str(docs)!r}, extensions=[".md"]),
            chunking=ChunkingConfig(),
            indexing=IndexingConfig(data_dir={str(data_dir)!r}),
            embedding_service=E(),
        )
        assert idx._acquire_lock() is True, idx._lock_failure
        print("held", flush=True)
        time.sleep(60)
        """
    )
    process = subprocess.Popen(
        [sys.executable, "-c", child], stdout=subprocess.PIPE, text=True, env=_env()
    )
    try:
        assert process.stdout.readline().strip() == "held"

        # While the child lives, the builder's own acquire path is refused.
        contender = make_corpus(tmp_path)
        assert contender._acquire_lock() is False
        assert contender._lock_failure == "held by another process", contender._lock_failure
    finally:
        os.kill(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
        process.stdout.close()

    # The holder died; the kernel released the flock. A real build can proceed.
    after = make_corpus(tmp_path)
    assert after._acquire_lock() is True, after._lock_failure
    try:
        result = after.index(force=True)
    finally:
        after._release_lock()
    assert "error" not in result, result
    assert layout.read_pointer(after.index_dir) is not None


# ---------------------------------------------------------------------------
# A reader is never blocked by a builder
# ---------------------------------------------------------------------------


def test_a_search_is_not_blocked_by_a_held_build_lock(small_indexed_corpus):
    searcher = small_indexed_corpus
    corpus = searcher.corpora["test-docs"]

    builder = CorpusIndex(
        corpus=corpus.corpus,
        chunking=corpus.chunking,
        indexing=corpus.indexing,
        embedding_service=searcher.embedder,
        converter=searcher.converter,
    )
    assert builder._acquire_lock() is True
    try:
        start = time.monotonic()
        result = searcher.search("alpha", corpora=["test-docs"], hybrid=True)
        elapsed = time.monotonic() - start
    finally:
        builder._release_lock()

    assert "error" not in result, result
    assert elapsed < 2.0, f"a search waited {elapsed:.2f}s on the build lock"


def test_a_build_locked_by_another_process_is_refused(tmp_path):
    """Deterministic half of the race: the parent holds the lock, the CLI fails.

    The racing test above can, on a fast host, let the second process start
    after the first finished — both then publish, legitimately. This one pins
    the exclusion itself: while another *process's* lock is held, a real CLI
    build exits 1 with the backwards-compatible wording and publishes nothing.
    """
    config_path = _write_cli_config(tmp_path)

    holder = CorpusIndex(
        corpus=CorpusConfig(
            name="alpha", path=str(tmp_path / "docs"), extensions=[".md"]
        ),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
    )
    assert holder._acquire_lock() is True
    try:
        run = subprocess.run(
            [sys.executable, "-m", "guaipeca", "--config", str(config_path),
             "index", "alpha"],
            env=_env(), capture_output=True, text=True, timeout=600, check=False,
        )
    finally:
        holder._release_lock()

    assert run.returncode == 1, (run.returncode, run.stdout[-800:], run.stderr[-800:])
    assert "indexing in progress for corpus alpha" in run.stderr
    corpus_dir = tmp_path / "data" / "corpora" / "alpha"
    assert layout.read_pointer(corpus_dir) is None, "a refused build published a generation"
