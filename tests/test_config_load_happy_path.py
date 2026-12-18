"""A valid config still works on every entry point (#186).

This is the guard's blast radius check. The fix wraps ``from_yaml`` inside
``_load_config``; the risk is that a guard placed one line too high swallows
something a valid config needs (the sample-config stamp that makes ``index``
exit 2, for instance) or that a retyped ``from_yaml`` turns a good file into an
error.

What is asserted here is scoped on purpose. "No traceback anywhere on a valid
config" is *not* the criterion: some commands traceback on a valid config in a
dependency-light environment for reasons that predate this issue and are
unrelated to config loading. The criterion is that no entry point reports a
*config* error on a file that is valid, and that the commands whose outcome is
fully observable did not change.

The valid-config fixture writes a real corpus directory and a real data_dir, so
a command can get past config loading and fail only for its own reasons (a
missing chunk, an index that was never built, and so on) — never for a config
error.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent

# Same fourteen entry points as the error matrix, for the same reason: one
# function, fourteen callers plus the flag path.
ENTRY_POINTS = [
    ("index",),
    ("search", "q"),
    ("status",),
    ("upload", "--corpus", "docs", "<file>"),
    ("delete", "--corpus", "docs", "a.md"),
    ("uploads-status", "--corpus", "docs"),
    ("uploads-prune", "--corpus", "docs"),
    ("uploads-adopt", "--corpus", "docs", "--from-index"),
    ("get-chunk", "abc"),
    ("get-document", "--corpus", "docs", "--path", "a.md"),
    ("list-documents",),
    ("list-folders",),
    ("get-toc", "--corpus", "docs"),
    ("--check-model",),
]

_UPLOAD_SENTINEL = "<file>"


def _ids():
    return [a[0].lstrip("-") for a in ENTRY_POINTS]


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("GUAIPECA_AUTH_TOKEN", None)
    env.pop("GUAIPECA_UI_AUTH_TOKEN", None)
    src = str(PROJECT_ROOT / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src
    return subprocess.run(
        [sys.executable, "-m", "guaipeca", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        check=False,
    )


def _write_valid(tmp_path: Path) -> Path:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("# Title\n\nSome text for the corpus.\n", encoding="utf-8")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cfg = tmp_path / "guaipeca.yaml"
    cfg.write_text(
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {corpus}\n"
        "    topic: \"Docs\"\n"
        "    weight: 1.0\n"
        "    extensions: [.md, .txt]\n"
        "embedding:\n"
        "  model: all-MiniLM-L6-v2\n"
        "  dimensions: 384\n"
        "  preprocess: false\n"
        "chunking:\n"
        "  max_size: 2000\n"
        "  overlap: 200\n"
        "indexing:\n"
        f"  data_dir: {data_dir}\n"
        "  incremental: true\n",
        encoding="utf-8",
    )
    return cfg


def _argv(argv, work: Path):
    return tuple(str(work / "a.md") if a == _UPLOAD_SENTINEL else a for a in argv)


@pytest.mark.parametrize("argv", ENTRY_POINTS, ids=_ids())
def test_valid_config_never_reports_a_config_error(argv, tmp_path):
    """The guard must not fire on a config that loads cleanly.

    Env note: this repository's test environment has ``faiss`` and ``fastembed``
    installed, but a model download may still be unavailable. Commands that
    need the embedder can therefore fail for their own reasons. That is fine
    and expected; what must never appear is a *config loading* failure.
    """
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.md").write_text("hello", encoding="utf-8")
    cfg = _write_valid(tmp_path)

    r = _run_cli("--config", str(cfg), *_argv(argv, work))

    assert "could not load config" not in r.stderr, (argv, r.stderr)
    assert "invalid YAML" not in r.stderr, (argv, r.stderr)
    assert "Empty config file" not in r.stderr, (argv, r.stderr)
    assert "config file not found" not in r.stderr, (argv, r.stderr)

    # A positive signal, so this cannot pass on a guard that substituted a
    # default config instead of reading the file: a defaults mutant prints an
    # empty Corpora section, the real code prints the configured corpus.
    # `status` only; the other entry points either fail for their own reasons
    # or print nothing observable here.
    if argv == ("status",):
        assert "[docs]" in r.stdout, r.stdout


def test_index_on_a_valid_config_is_not_the_sample_refusal(tmp_path):
    """`index` exits 2 only for the unmodified sample; a valid file must not.

    This pins the one behaviour most at risk from a guard placed too high: the
    sample-config stamp lives in `_load_config` *after* `from_yaml`, and
    swallowing it would make every `index` look like an untouched sample.
    """
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.md").write_text("hello", encoding="utf-8")
    cfg = _write_valid(tmp_path)

    r = _run_cli("--config", str(cfg), "index")

    assert r.returncode != 2, r.stderr
    assert "unmodified sample config" not in r.stderr, r.stderr
