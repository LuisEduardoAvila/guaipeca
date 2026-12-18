"""Malformed config is reported, not crashed, by every CLI entry point (#186).

`guaipeca config validate` / `config get` / `serve` / `ui` already printed one
``Error: could not load config: …`` line. The other thirteen subcommands and the
``--check-model`` flag fell through to a Python traceback, because only those
four call sites had a handler around ``_load_config``. The fix puts one guard
inside ``_load_config`` so all seventeen report the same way.

These tests go through ``subprocess`` on purpose. Six test modules
(``test_cli_json_output``, ``test_cli_search_output``, ``test_cors_cluster``,
``test_host_validation``, ``test_index_partial_failure``,
``test_status_output_parity``) monkeypatch ``cli._load_config`` wholesale, so a
unit test that patched it would assert on its own stub and prove nothing. Running
the real module is what exercises the guard.

The assertions are about *message shape*, not exit status: all fourteen entry
points already exited 1 before the fix, by crashing. ``returncode == 1`` passes
on the bug, so it is never the sole assertion here — the absence of a traceback
and the exact two-line shape are.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
HINT = "Run 'guaipeca config validate' to check the configuration."


def _run_cli(*args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("GUAIPECA_AUTH_TOKEN", None)
    env.pop("GUAIPECA_UI_AUTH_TOKEN", None)
    if env_extra:
        env.update(env_extra)
    src = str(PROJECT_ROOT / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src
    return subprocess.run(
        [sys.executable, "-m", "guaipeca", *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "guaipeca.yaml"
    p.write_text(body, encoding="utf-8")
    return p


# The fourteen entry points that tracebacked at c86e222. Not the issue's list:
# the issue names five, three of which (config validate/get and, by its own
# model, serve) were already correct, and omits nine that broke.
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

# `upload` takes a real file argument; the placeholder above is substituted so
# the test does not depend on a path existing (the guard exits before reading).
_UPLOAD_SENTINEL = "<file>"


def _argv(argv, work: Path):
    return tuple(str(work / "a.md") if a == _UPLOAD_SENTINEL else a for a in argv)


def _ids():
    seen: dict[str, int] = {}
    out = []
    for a in ENTRY_POINTS:
        key = a[0].lstrip("-")
        seen[key] = seen.get(key, 0) + 1
        out.append(key)
    return out


@pytest.mark.parametrize("argv", ENTRY_POINTS, ids=_ids())
def test_malformed_yaml_is_two_lines_and_never_a_traceback(argv, tmp_path):
    """Every entry point reports a broken config as one message plus the hint."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.md").write_text("hello", encoding="utf-8")
    cfg = _write(tmp_path, "server:\n  allowed_origins: [MARKER-SECRET\n")

    r = _run_cli("--config", str(cfg), *_argv(argv, work))

    # THE assertion, first: the bug is the traceback, not the exit code.
    assert "Traceback" not in r.stderr, r.stderr
    assert "Traceback" not in r.stdout, r.stdout

    lines = r.stderr.splitlines()
    assert len(lines) == 2, r.stderr
    assert lines[0] == "Error: could not load config: invalid YAML at line 3, column 1", r.stderr
    assert lines[1] == HINT, r.stderr
    assert r.stdout == "", r.stdout

    # The parser message quotes the offending source line; only the position is
    # reported, so a value on that line never reaches the terminal.
    assert "MARKER-SECRET" not in r.stderr + r.stdout

    # Last, and deliberately not first: exit was already 1 under the bug.
    assert r.returncode == 1, r.stderr


# ---------------------------------------------------------------------------
# T4: a secret on the offending line must not be echoed
# ---------------------------------------------------------------------------


def test_malformed_yaml_does_not_echo_a_token_on_the_offending_line(tmp_path):
    """`status` must not print the token that sits on the broken line.

    This is its own test, not a T3 case. A guard that printed ``str(exc)``
    instead of ``decode_detail(exc)`` produces *no traceback* and *one clean
    line* — it passes every T3 assertion — while leaking the token, because
    PyYAML's message quotes the source line and adds a caret. Only this
    assertion is load-bearing against that.
    """
    cfg = _write(tmp_path, 'server:\n  auth_token: "sk-sekrit-abc123" "unterminated\n')

    r = _run_cli("--config", str(cfg), "status")

    combined = r.stdout + r.stderr
    assert "sk-sekrit-abc123" not in combined
    assert "Traceback" not in r.stderr
    assert r.stderr.splitlines()[0] == (
        "Error: could not load config: invalid YAML at line 3, column 1"
    )


def test_malformed_yaml_does_not_echo_a_token_on_the_check_model_flag(tmp_path):
    """The top-level flag path must go through the same redacting guard.

    ``--check-model`` is handled before subcommand dispatch, so a refactor that
    moves the guard into a subcommand helper would bypass it. Two cases, not
    fourteen: this test is about the message, not the matrix.
    """
    cfg = _write(tmp_path, 'server:\n  auth_token: "sk-sekrit-abc123" "unterminated\n')

    r = _run_cli("--config", str(cfg), "--check-model")

    combined = r.stdout + r.stderr
    assert "sk-sekrit-abc123" not in combined
    assert "Traceback" not in r.stderr
    assert r.stderr.splitlines()[0] == (
        "Error: could not load config: invalid YAML at line 3, column 1"
    )


# ---------------------------------------------------------------------------
# The split shape: a type violation keeps its own `Error: <message>` line
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["status", "list-folders", "--check-model"])
def test_type_violation_keeps_its_own_error_line(command, tmp_path):
    """A type violation is not prefixed `could not load config:`.

    Folding the two except clauses into one is the tempting simplification and
    it is wrong: `ValueError` is `from_yaml`'s own contract for a type
    violation, so the message is already an `Error:` line from validate. The
    prefix would read "could not load config: embedding.dimensions must be a
    positive integer", which misdescribes a file that was read and understood.
    """
    cfg = _write(tmp_path, 'corpora:\n  - name: docs\n    path: /tmp/docs\nembedding:\n  dimensions: "384"\n')

    r = _run_cli("--config", str(cfg), command)

    lines = r.stderr.splitlines()
    assert len(lines) == 2, r.stderr
    assert lines[0] == "Error: embedding.dimensions must be a positive integer, got: '384'", r.stderr
    assert lines[1] == HINT, r.stderr
    assert "could not load config" not in r.stderr
    assert "Traceback" not in r.stderr
    assert r.returncode == 1


# ---------------------------------------------------------------------------
# A document nested past the parser's recursion limit is a refusal, not a crash
# ---------------------------------------------------------------------------

# Far above the effective threshold (measured ~485-490 in this CLI) on purpose:
# the limit tracks the interpreter default and the caller's stack depth, so a
# fixture sitting near the boundary would flip for reasons unrelated to the fix.
DEEP_BODY = (
    "corpora:\n  - name: docs\n    path: /tmp\n    junk: "
    + "[" * 5000
    + "]" * 5000
    + "\n"
)

# The two families of the four paths, as they behave today and must keep
# behaving: `status` and `--check-model` print the message plus the hint;
# `config validate` and `config get` print the message alone (validate *is* the
# hint). A uniform line count across all four would be wrong — that is the trap.
DEEP_CASES = [
    pytest.param(("status",), 2, id="status"),
    pytest.param(("--check-model",), 2, id="check-model"),
    pytest.param(("config", "validate"), 1, id="config-validate"),
    pytest.param(("config", "get", "server.port"), 1, id="config-get"),
]


@pytest.mark.parametrize("argv, expected_lines", DEEP_CASES)
def test_deeply_nested_config_is_an_error_not_a_traceback(argv, expected_lines, tmp_path):
    """A 5000-level document exhausts PyYAML's recursion budget (#186, M4).

    This is a second exception class on the same code paths: a RecursionError
    from ``safe_load`` is not a ``yaml.YAMLError``, so it escaped the guards in
    both ``cli._load_config`` and ``config_cli.decode_config`` and printed a
    ~3,000-line traceback on all four of these commands. The refusal reuses the
    ``invalid YAML`` family and the existing "too deeply nested" wording; it is
    value-free, so nothing from the file can be echoed.
    """
    cfg = _write(tmp_path, DEEP_BODY)

    r = _run_cli("--config", str(cfg), *argv)

    # The bug, first: this is a traceback test, not an exit-code test.
    assert "Traceback" not in r.stderr, r.stderr[:2000]
    assert "Traceback" not in r.stdout, r.stdout
    assert "RecursionError" not in r.stderr, r.stderr[:2000]

    lines = r.stderr.splitlines()
    assert len(lines) == expected_lines, r.stderr
    assert lines[0] == (
        "Error: could not load config: invalid YAML: document is too deeply nested"
    ), r.stderr
    if expected_lines == 2:
        assert lines[1] == HINT, r.stderr
    assert r.returncode == 1, r.stderr
