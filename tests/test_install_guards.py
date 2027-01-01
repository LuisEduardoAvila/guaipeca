"""Fresh-install guards (issue #30).

A fresh clone silently indexed nothing: ``cp config/guaipeca.yaml
~/.guaipeca/guaipeca.yaml`` fails when the directory does not exist, the
loader falls back to the bundled sample, whose corpus paths are placeholders
(``/path/to/your/docs``), and the run exited 0 having indexed 0 files.

These tests pin the three states that must stay distinguishable:

1. the unedited sample is detected by CONTENT (or, without a reference copy,
   by its placeholder corpus paths) and ``index`` refuses with 2 — including
   when the file is named with ``--config``, as the container's ENTRYPOINT
   does (#183);
2. a corpus path that does not exist is refused with 1, naming every bad path;
3. a corpus that exists but matches no file warns and still exits 0 **when it
   has no published generation**; over a live generation with chunks the same
   scan is a refusal with exit 1 (guaipeca#193, H2);
4. an incremental re-index with nothing changed stays silent and exits 0.

No embedding model and no network: ``_create_services`` is monkeypatched, and
``cmd_status`` is exercised with its Searcher and EmbeddingService replaced.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest
import yaml

from guaipeca import cli, search
from guaipeca.cli import _is_unedited_sample, cmd_index, cmd_status

# The bundled sample, located the same way the guard locates it: repo root is
# two levels above src/guaipeca/cli.py, i.e. tests/.. here.
SAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "config" / "guaipeca.yaml"


# ---- Helpers ---------------------------------------------------------------


def _status_embedder_stub():
    """EmbeddingService replacement that never loads a model.

    Built at module level so both the fake ``cli._create_services`` and the
    ``cmd_status`` patch point share one class.
    """

    class _StubEmbedder:
        """cmd_status only reads these attributes; no embed call happens."""

        def __init__(self, *args, **kwargs):
            self.cache_dir = None
            self.model_name = "stub"
            self.dimensions = 384
            self.preprocess = False
            self.cache_ttl_seconds = 3600
            self.cache_max_entries = 10000

    return _StubEmbedder


def _status_searcher_stub():
    """Searcher replacement exposing only the ``status`` dict cmd_status reads."""

    class _StubSearcher:
        def __init__(self, *args, **kwargs):
            self.status = {
                "embedding_model": "stub",
                "dimensions": 384,
                "hybrid_enabled": False,
                "max_distance": None,
                "corpora": [],
            }

    return _StubSearcher


class _SearcherStub:
    """Stands in for Searcher: returns one canned result, records calls.

    ``cmd_index`` only calls ``index_corpus(corpus_name=..., force=...)``, so
    this is the whole contract. ``calls`` is how the missing-path tests prove
    the guard fired BEFORE any indexing work was attempted.
    """

    def __init__(self, result: dict):
        self.result = result
        self.calls: list[str] = []

    def index_corpus(self, corpus_name: str, force: bool = False) -> dict:
        self.calls.append(corpus_name)
        return self.result


def _write_config(tmp_path: Path, corpora: list[dict]) -> Path:
    """Write a minimal config file pointing at *corpora*."""
    path = tmp_path / "guaipeca.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "corpora": corpora,
                "indexing": {"data_dir": str(tmp_path / "data")},
            }
        ),
        encoding="utf-8",
    )
    return path


def _fail_services(monkeypatch) -> None:
    """Make any attempt to build services fail the test.

    Indexing needs fastembed and faiss. A test that accidentally gets that far
    would be slow and environment-dependent, and one that does so on a refusal
    path would hide the guard being bypassed.
    """

    def _boom(config):  # pragma: no cover - only on a broken test
        raise AssertionError("_create_services must not be called in this test")

    monkeypatch.setattr(cli, "_create_services", _boom)


def _stub_searcher(monkeypatch, result: dict) -> _SearcherStub:
    stub = _SearcherStub(result)

    class _Unused:
        pass

    def _fake_create_services(config):
        return _Unused(), _Unused(), stub

    monkeypatch.setattr(cli, "_create_services", _fake_create_services)
    return stub


def _stats(corpus: str, indexed: int, skipped: int, chunks: int = 0) -> dict:
    """One corpus's stats, in the shape CorpusIndex._do_index returns."""
    return {
        "corpus": corpus,
        "files_indexed": indexed,
        "chunks_created": chunks,
        "files_skipped": skipped,
        "errors": [],
        "duration_ms": 1,
        "generation": "gen-stub",
        "published": True,
        "previous_generation": None,
        "refused_reason": None,
        "registry_degradation": None,
    }


def _args(**kwargs) -> argparse.Namespace:
    """argparse.Namespace with the defaults cmd_index/cmd_status rely on."""
    base = {"config": None, "corpus": None, "force": False, "json": False}
    base.update(kwargs)
    return argparse.Namespace(**base)


def _copy_sample(tmp_path: Path) -> Path:
    copy = tmp_path / "guaipeca.yaml"
    copy.write_bytes(SAMPLE_CONFIG.read_bytes())
    return copy


def _simulate_fallback(monkeypatch, tmp_path: Path, copy: Path) -> None:
    """Make ``_find_config`` land on *copy* as the default path would.

    These cases model the issue #30 accident: ``cp config/guaipeca.yaml
    ~/.guaipeca/guaipeca.yaml`` and no edit. Since #183 an explicit ``--config``
    at the sample is refused the same way (see
    ``test_explicit_config_at_the_sample_is_refused``); this helper still
    simulates the no-flag fallback because that is the case the warning text is
    asserted against.
    """
    monkeypatch.setattr("guaipeca.cli._find_config", lambda explicit=None: str(copy))


# ---- 1. Sample detection ---------------------------------------------------


def test_bundled_sample_is_located():
    """The comparison target exists where the guard expects it.

    Keeps the *byte comparison* meaningful: it is the first check in
    ``_is_unedited_sample`` and the only exact one, so a checkout must keep
    shipping ``config/guaipeca.yaml``. Since #183 this failing no longer means
    the placeholder case is untested — the marker fallback in
    ``_placeholder_corpus_paths`` covers installed layouts, and
    ``tests/test_installed_sample_guard.py`` exercises it — but this test is the
    one that pins the byte path itself.
    """
    assert SAMPLE_CONFIG.is_file(), f"bundled sample missing: {SAMPLE_CONFIG}"


def test_unedited_sample_config_is_detected(tmp_path):
    """A byte-identical copy is the sample; one edited path is not."""
    copy = _copy_sample(tmp_path)
    assert _is_unedited_sample(str(copy)) is True

    text = SAMPLE_CONFIG.read_text(encoding="utf-8")
    assert "/path/to/your/docs" in text, (
        "the bundled sample no longer carries a placeholder path; this test "
        "needs a new value to edit"
    )
    edited = tmp_path / "edited.yaml"
    edited.write_text(text.replace("/path/to/your/docs", str(tmp_path), 1), encoding="utf-8")
    assert _is_unedited_sample(str(edited)) is False


def test_unreadable_config_is_not_the_sample(tmp_path):
    """A path that cannot be compared returns False instead of raising."""
    assert _is_unedited_sample(str(tmp_path / "does-not-exist.yaml")) is False


# ---- 2. Refusal on the sample ---------------------------------------------


def test_sample_config_index_refuses(tmp_path, monkeypatch, capsys):
    """The unedited sample never reaches an index run: exit 2, no services."""
    copy = _copy_sample(tmp_path)
    _simulate_fallback(monkeypatch, tmp_path, copy)
    _fail_services(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cmd_index(_args(config=None))

    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "sample config" in err
    # The advice must point at the file the user is meant to create. Telling
    # them to edit the bundled config/ sample would silently undo itself on the
    # next `git pull`.
    assert "~/.guaipeca/guaipeca.yaml" in err


def test_sample_config_read_command_warns_only(tmp_path, monkeypatch, capsys):
    """status on the unedited sample warns but does not exit non-zero.

    Read commands must stay usable: the warning names the file to edit, and
    nothing about ``status`` depends on the corpora holding documents.
    """
    copy = _copy_sample(tmp_path)
    _simulate_fallback(monkeypatch, tmp_path, copy)
    _fail_services(monkeypatch)

    # cmd_status imports both inside the function, so the patch goes on the
    # source modules: neither name is a cli attribute to replace.
    import guaipeca.embedding as embedding_module

    monkeypatch.setattr(embedding_module, "EmbeddingService", _status_embedder_stub())
    monkeypatch.setattr(search, "Searcher", _status_searcher_stub())

    cmd_status(_args(config=None))  # must not raise SystemExit

    assert "sample config" in capsys.readouterr().err


def test_explicit_config_at_the_sample_is_refused(tmp_path, monkeypatch, capsys):
    """Passing the sample with --config is refused too: exit 2, same message.

    This test used to assert the opposite (exit 1, no sample message) on the
    premise that naming a path is a deliberate act, and refusing it would be the
    tool overriding a stated intent. That premise no longer holds (#183): the
    container's own ENTRYPOINT names the path — ``--config
    /data/config/guaipeca.yaml`` in the Dockerfile — so the path is named by the
    image, not by a person, and there is no user intent to protect. The guard
    cannot tell an image-named path from a human-named one, so the rule is now
    uniform: an unedited sample is refused however it was reached. What differs
    is only the advice — an explicit file gets "edit it" rather than "copy it"
    (copying is wrong inside /data/config, where this file already is).

    The distinction the old docstring drew still matters elsewhere: exit 2 says
    "this file is a placeholder" and is checked before the missing-path guard,
    which would otherwise report the same file as "these folders are wrong."
    """
    copy = _copy_sample(tmp_path)
    _fail_services(monkeypatch)

    with pytest.raises(SystemExit) as exc:
        cmd_index(_args(config=str(copy)))

    assert exc.value.code == 2, "an explicit --config at the sample is refused"
    err = capsys.readouterr().err
    assert "unmodified sample config" in err
    assert "/path/to/your/docs" in err
    assert str(copy) in err
    assert "guaipeca config validate" in err
    # Copy advice belongs to the fallback case only; here the file already is
    # where the user said it should be.
    assert "Copy it to" not in err


# ---- 3. Missing corpus paths ---------------------------------------------


def test_missing_corpus_path_exits_1(tmp_path, monkeypatch, capsys):
    """corpus=all: every missing path is reported, then exit 1, no indexing."""
    real = tmp_path / "real-docs"
    real.mkdir()
    (real / "a.md").write_text("# A\ntext\n", encoding="utf-8")
    gone_a = tmp_path / "gone-a"
    gone_b = tmp_path / "gone-b"

    config_path = _write_config(
        tmp_path,
        [
            {"name": "real", "path": str(real)},
            {"name": "gone-a", "path": str(gone_a)},
            {"name": "gone-b", "path": str(gone_b)},
        ],
    )
    stub = _stub_searcher(monkeypatch, {"corpora": []})

    with pytest.raises(SystemExit) as exc:
        cmd_index(_args(config=str(config_path)))

    assert exc.value.code == 1
    err = capsys.readouterr().err
    # A path that does not exist is reported as a missing directory, not as a
    # path-shaped corpus name: the error already quotes the name.
    assert "Error: corpus 'gone-a': path does not exist:" in err
    assert "Error: corpus 'gone-b': path does not exist:" in err
    # Every bad path is reported: stopping at the first would make the user
    # rediscover the second only on the next run.
    #
    # Count only the CLI's own message. The indexer also warns
    # "Corpus path does not exist" per corpus from _scan_files, so a bare
    # substring count would reach 4 and say nothing about our reporting.
    assert err.count("Error: corpus 'gone-") == 2
    # The healthy corpus is not blamed.
    assert "'real'" not in err
    # The fix names the config that actually won.
    assert f"Fix: edit paths in {config_path}" in err
    # Refused before doing any work.
    assert stub.calls == []


def test_missing_single_corpus_exits_1(tmp_path, monkeypatch, capsys):
    """A named corpus with a bad path is refused too: exit 1, no indexing."""
    real = tmp_path / "real-docs"
    real.mkdir()
    gone = tmp_path / "gone"
    config_path = _write_config(
        tmp_path,
        [
            {"name": "real", "path": str(real)},
            {"name": "gone", "path": str(gone)},
        ],
    )
    stub = _stub_searcher(monkeypatch, _stats("gone", 0, 0))

    with pytest.raises(SystemExit) as exc:
        cmd_index(_args(config=str(config_path), corpus="gone"))

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Error: corpus 'gone': path does not exist:" in err
    assert f"Fix: edit paths in {config_path}" in err
    assert stub.calls == []


# ---- 4. Empty-but-existing corpus, and incremental no-op -----------------


def test_empty_existing_corpus_warns_exit_0(tmp_path, monkeypatch, capsys):
    """Existing folder, 0 matched, nothing published yet: a warning, exit 0.

    Moved by guaipeca#193 (H2). The 0/0 stats are stubbed, as before, but the
    case they model is now narrower: a corpus with **no live generation**. It
    is still a warning and still exit 0 — nothing is broken, the folder simply
    holds no indexable file — but a corpus that already has chunks refuses the
    same scan with exit 1 (see ``test_populated_empty_scan_refuses_exit_1``).
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "notes.xyz").write_text("not an indexed extension\n", encoding="utf-8")
    config_path = _write_config(tmp_path, [{"name": "docs", "path": str(docs)}])
    _stub_searcher(monkeypatch, _stats("docs", 0, 0))

    cmd_index(_args(config=str(config_path)))  # no SystemExit

    err = capsys.readouterr().err
    assert "0 files matched" in err
    assert "'docs'" in err


def test_populated_empty_scan_refuses_exit_1(tmp_path, monkeypatch, capsys):
    """H2: the same scan over a live generation is a refusal, not a warning.

    The builder returns the error dict; ``cmd_index`` maps it to exit 1 through
    the existing error branch and prints the message the builder wrote, which
    names the file count, the live chunk count, the corpus path and the
    override.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    config_path = _write_config(tmp_path, [{"name": "docs", "path": str(docs)}])
    refusal = {
        "corpus": "docs",
        "error": (
            f"refusing to publish: 0 files scanned in {docs} while the live "
            "index for 'docs' holds 12 chunks. Re-run with --force to publish "
            "an empty index deliberately."
        ),
        "refused_reason": "empty_scan",
        "generation": None,
        "published": False,
        "previous_generation": "gen-20260101t000000-1-aaaa",
    }
    _stub_searcher(monkeypatch, refusal)

    with pytest.raises(SystemExit) as exc:
        cmd_index(_args(config=str(config_path)))

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "0 files scanned" in err
    assert "12 chunks" in err
    assert str(docs) in err
    assert "--force" in err


def test_index_stats_prints_the_published_generation(capsys):
    """AC6: a human run says which generation it published and what it replaced."""
    stats = _stats("docs", 3, 0)
    stats.update(
        {"generation": "gen-20260101t000000-1-aaaa",
         "published": True,
         "previous_generation": "gen-20251231t000000-1-bbbb",
         "refused_reason": None}
    )

    cli._print_index_stats(stats)

    out = capsys.readouterr().out
    assert (
        "Published generation: gen-20260101t000000-1-aaaa "
        "(previous: gen-20251231t000000-1-bbbb)" in out
    )


def test_index_stats_says_none_for_a_first_publish(capsys):
    stats = _stats("docs", 1, 0)
    stats.update(
        {"generation": "gen-20260101t000000-1-aaaa",
         "published": True,
         "previous_generation": None,
         "refused_reason": None}
    )

    cli._print_index_stats(stats)

    assert "(previous: none)" in capsys.readouterr().out


def test_incremental_no_change_exits_0(tmp_path, monkeypatch, capsys):
    """Nothing changed (files_skipped > 0) is success, and silent.

    Stubbed rather than a real second index: the behaviour under test is how
    the CLI reads the stats, and a real run would need fastembed and write an
    index to disk for no extra coverage. ``_stats`` is the exact shape
    CorpusIndex._do_index returns.
    """
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# A\n", encoding="utf-8")
    config_path = _write_config(tmp_path, [{"name": "docs", "path": str(docs)}])
    _stub_searcher(monkeypatch, _stats("docs", 0, 1))

    cmd_index(_args(config=str(config_path)))  # no SystemExit

    assert "0 files matched" not in capsys.readouterr().err


def test_warning_is_per_corpus_not_per_run(tmp_path, monkeypatch, capsys):
    """In a corpus=all result only the empty corpus warns.

    A guard reading aggregate stats would blame every corpus for one empty one.
    """
    docs_a = tmp_path / "a"
    docs_b = tmp_path / "b"
    docs_a.mkdir()
    docs_b.mkdir()
    config_path = _write_config(
        tmp_path,
        [{"name": "a", "path": str(docs_a)}, {"name": "b", "path": str(docs_b)}],
    )
    _stub_searcher(monkeypatch, {"corpora": [_stats("a", 2, 0, 5), _stats("b", 0, 0)]})

    cmd_index(_args(config=str(config_path)))

    err = capsys.readouterr().err
    assert "'b'" in err
    assert "'a'" not in err


def test_conversion_errors_do_not_report_as_no_files_matched(tmp_path, monkeypatch, capsys):
    """A run where every file errored must not be blamed on the extension filter.

    Both cases report files_indexed == 0 and files_skipped == 0, so without
    checking `errors` first the CLI prints "0 files matched", which sends the
    reader to look at their `extensions:` list while the real cause — a missing
    dependency, an unreadable file — scrolls past above it.
    """
    config_path = _write_config(tmp_path, [{"name": "docs", "path": str(tmp_path)}])
    stats = {
        "corpus": "docs",
        "files_indexed": 0,
        "chunks_created": 0,
        "files_skipped": 0,
        "duration_ms": 1,
        "errors": [{"file": "note.md", "error": "No module named 'fastembed'"}],
    }
    _stub_searcher(monkeypatch, {"corpora": [stats]})

    cmd_index(_args(config=str(config_path)))  # must not raise

    err = capsys.readouterr().err
    assert "0 files matched" not in err, (
        "a conversion failure must not be reported as an extension-filter miss"
    )
