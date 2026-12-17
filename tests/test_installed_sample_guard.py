"""The unmodified-sample guard from an *installed* layout (issue #183).

``_is_unedited_sample`` finds the reference sample at
``Path(__file__).resolve().parents[2] / "config" / "guaipeca.yaml``. That path
only exists in a source checkout: the wheel ships no ``config/`` and the
production image copies only ``pyproject.toml``, ``README.md`` and ``src/``.
The guard's ``except OSError: return False`` then disabled it silently, so a
container or pip user on the unedited sample got exit 1 ("path does not exist")
instead of exit 2 ("you are on the sample").

``tests/test_install_guards.py`` cannot see this: it runs against the source
tree, where the reference is present. Every test here runs the CLI as a
subprocess against a copy of ``src/guaipeca`` placed in a temporary directory
with **no** ``config/`` beside it, and asserts that layout before running, so a
test can never pass by accidentally still reading the checkout.

No embedding model and no network: each refusing/edited case that reaches the
index path would need one, so the cases assert on the guard and the
missing-path logic, and the edited-sample case is allowed to proceed only far
enough to prove the sample refusal did not fire.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"

# The sample source. ``config/guaipeca.yaml`` is the shipped sample and is what
# a user copies; ``tests/user/fixtures/sample-config.yaml`` (the user-test
# harness's verbatim copy, PR #184) is preferred when present because it is the
# exact bytes the container P1 run supplies. Both are byte-identical; the
# checkout copy is the fallback so this module does not depend on the harness
# being checked out beside it.
SAMPLE_FIXTURE = PROJECT_ROOT / "tests" / "user" / "fixtures" / "sample-config.yaml"
SAMPLE_CONFIG = PROJECT_ROOT / "config" / "guaipeca.yaml"


def _sample_bytes() -> bytes:
    source = SAMPLE_FIXTURE if SAMPLE_FIXTURE.is_file() else SAMPLE_CONFIG
    return source.read_bytes()


def _sample_text() -> str:
    source = SAMPLE_FIXTURE if SAMPLE_FIXTURE.is_file() else SAMPLE_CONFIG
    return source.read_text(encoding="utf-8")

# The placeholder the sample's only corpus uses. The refusal must name the path
# it found rather than a hardcoded one, so the tests look for this value.
PLACEHOLDER = "/path/to/your/docs"
_PLACEHOLDER_BYTES = PLACEHOLDER.encode("ascii")


def _installed_layout(tmp_path: Path) -> Path:
    """Copy ``src/guaipeca`` into *tmp_path* with no ``config/`` beside it.

    Returns the directory to put on ``PYTHONPATH``. ``__pycache__`` is skipped:
    a stale bytecode file keeps a source path inside it, and the point of this
    layout is that nothing resolves back to the checkout.
    """
    layout = tmp_path / "sitecopy"
    shutil.copytree(
        SRC / "guaipeca",
        layout / "guaipeca",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    # Assert the premise: this layout is *not* a checkout.
    assert not (layout / "config").exists()
    assert not (layout.parent / "config").exists()
    return layout


def _guaipeca_home(tmp_path: Path) -> Path:
    """A HOME with no ``~/.guaipeca`` and no ``./guaipeca.yaml`` around it."""
    home = tmp_path / "home"
    home.mkdir()
    return home


def _env(layout: Path, home: Path) -> dict[str, str]:
    """Environment for a subprocess run against the copied package.

    ``PYTHONPATH`` is replaced, not prepended: an inherited source-tree entry
    would let ``import guaipeca`` find the checkout and its ``config/``, which
    is exactly the accident this module exists to rule out.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = str(layout)
    env["HOME"] = str(home)
    env.pop("GUAIPECA_AUTH_TOKEN", None)
    env.pop("GUAIPECA_UI_AUTH_TOKEN", None)
    return env


def _run_cli(
    layout: Path, home: Path, *args: str, cwd: Path | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "guaipeca", *args],
        capture_output=True,
        text=True,
        env=_env(layout, home),
        cwd=str(cwd or home),
        timeout=120,
        check=False,
    )


def _assert_layout_is_not_the_checkout(layout: Path) -> None:
    """Prove the subprocess imports the copy and cannot see a ``config/``.

    Asserted inside the *same* environment the case runs in, because the
    failure mode this guards against is a path entry leaking the checkout in.
    """
    probe = (
        "import guaipeca, pathlib\n"
        "p = pathlib.Path(guaipeca.__file__).resolve()\n"
        "print(p)\n"
        "print((p.parents[2] / 'config' / 'guaipeca.yaml').is_file())\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        env=_env(layout, layout.parent),
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    package_file, reference_present = r.stdout.splitlines()
    assert package_file.startswith(str(layout.resolve())), (
        f"the subprocess imported {package_file}, not the installed copy: the "
        "test would have been reading the checkout's config/"
    )
    assert reference_present == "False", (
        "the copied package still resolves a config/ reference: the layout is "
        "not installed-shaped"
    )


def _copy_sample(tmp_path: Path, name: str = "guaipeca.yaml") -> Path:
    """Byte-identical copy of the sample in *tmp_path*."""
    copy = tmp_path / name
    copy.write_bytes(_sample_bytes())
    return copy


# ---- 1. index refuses the unedited sample (fallback layout) ----------------


def test_installed_layout_index_refuses_unedited_sample(tmp_path):
    """~/.guaipeca/guaipeca.yaml is the unedited sample: exit 2, actionable text.

    The reported user case (issue #183): copy the sample to the default location,
    never edit it, run ``index``. From an installed package this exited 1 with
    only "path does not exist", naming nothing the user could act on.
    """
    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    home = _guaipeca_home(tmp_path)
    (home / ".guaipeca").mkdir()
    cfg = _copy_sample(home / ".guaipeca")

    r = _run_cli(layout, home, "index")

    assert r.returncode == 2, f"rc={r.returncode}\nstderr:\n{r.stderr}"
    assert "unmodified sample config" in r.stderr, r.stderr
    # AC2: name the placeholder that was actually found, the file, and validate.
    assert PLACEHOLDER in r.stderr, r.stderr
    assert str(cfg) in r.stderr, r.stderr
    assert "guaipeca config validate" in r.stderr, r.stderr
    # The refusal happens before any indexing work, so no stats can print.
    assert "Files indexed:" not in r.stdout
    assert "Traceback" not in r.stderr


# ---- 2. config validate agrees and warns first ----------------------------


def test_installed_layout_validate_warns_and_names_index(tmp_path):
    """config validate warns about the sample *before* the missing-path warning.

    Exit stays 0: validate's contract is "report every failure", and warnings do
    not fail. stdout is unchanged — only stderr gains the sample line.
    """
    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    home = _guaipeca_home(tmp_path)
    (home / ".guaipeca").mkdir()
    cfg = _copy_sample(home / ".guaipeca")

    r = _run_cli(layout, home, "config", "validate")

    assert r.returncode == 0, r.stderr
    assert r.stdout == f"Config is valid: {cfg}\n", r.stdout
    lines = r.stderr.splitlines()
    sample_lines = [i for i, line in enumerate(lines) if "sample config" in line]
    assert sample_lines, f"no sample warning:\n{r.stderr}"
    sample_index = sample_lines[0]
    missing = [i for i, line in enumerate(lines) if "Corpus path does not exist" in line]
    assert missing, f"the missing-path warning vanished:\n{r.stderr}"
    assert sample_index < missing[0], (
        f"the sample warning must come first:\n{r.stderr}"
    )
    # The user must know validate and index do not disagree.
    assert "'guaipeca index' will refuse" in lines[sample_index], r.stderr
    assert "exit 2" in lines[sample_index], r.stderr


# ---- 3. no false positive on a config without the marker ------------------


def test_installed_layout_validate_unchanged_without_sample_marker(tmp_path):
    """A real corpus path prints no sample warning.

    This is the guard against warning on *every* config: the marker decides, not
    "the path is missing" (a missing path is already a separate Warning) and not
    "--config was passed" (validate is always called with one).
    """
    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    home = _guaipeca_home(tmp_path)
    real = tmp_path / "real-docs"
    real.mkdir()
    cfg = tmp_path / "plain.yaml"
    cfg.write_text(
        "corpora:\n"
        "  - name: docs\n"
        f"    path: {real}\n"
        "server:\n"
        "  transport: stdio\n",
        encoding="utf-8",
    )

    r = _run_cli(layout, home, "--config", str(cfg), "config", "validate")

    assert r.returncode == 0, r.stderr
    assert r.stdout == f"Config is valid: {cfg}\n", r.stdout
    assert r.stderr == "", r.stderr


# ---- 4. explicit --config at the sample is refused too (container shape) ---


def test_installed_layout_explicit_config_at_sample_still_refused(tmp_path):
    """The container names the sample itself, so the sample must still refuse.

    ``Dockerfile``'s ENTRYPOINT runs ``guaipeca --config
    /data/config/guaipeca.yaml ...``: the path is named by the image, not by a
    human. A user who copies the sample into ``/data/config`` and starts the
    container gets no intent of their own to protect, so an explicit path is no
    longer treated as a deliberate choice — see
    ``tests/test_install_guards.py::test_explicit_config_at_the_sample_is_refused``
    for the history of that premise.
    """
    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    home = _guaipeca_home(tmp_path)
    cfg = _copy_sample(tmp_path, name="container-config.yaml")

    r = _run_cli(layout, home, "--config", str(cfg), "index")

    assert r.returncode == 2, f"rc={r.returncode}\nstderr:\n{r.stderr}"
    assert "unmodified sample config" in r.stderr, r.stderr
    assert PLACEHOLDER in r.stderr, r.stderr
    assert str(cfg) in r.stderr, r.stderr
    assert "guaipeca config validate" in r.stderr, r.stderr
    assert "Files indexed:" not in r.stdout


# ---- 5. an edited sample is not refused -----------------------------------


def test_installed_layout_edited_sample_indexes(tmp_path):
    """Replacing the placeholder makes the guard stand down.

    The index run then proceeds to the normal code path, which in this sandbox
    stops at the missing-path check or at service construction: both need no
    model, and the assertions are about the guard, not about embedding. Exit 2
    is the one outcome that must not happen.
    """
    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    home = _guaipeca_home(tmp_path)
    (home / ".guaipeca").mkdir()
    real = tmp_path / "edited-docs"
    real.mkdir()
    (real / "note.md").write_text("# Note\n\nhello\n", encoding="utf-8")

    text = _sample_text()
    assert PLACEHOLDER in text, "the fixture no longer carries the placeholder"
    cfg = home / ".guaipeca" / "guaipeca.yaml"
    cfg.write_text(text.replace(PLACEHOLDER, str(real), 1), encoding="utf-8")

    r = _run_cli(layout, home, "index")

    assert r.returncode != 2, f"rc={r.returncode}\nstderr:\n{r.stderr}"
    assert "unmodified sample config" not in r.stderr, r.stderr
    assert PLACEHOLDER not in r.stderr, r.stderr


# ---- Marker robustness: malformed YAML must not raise ---------------------


def test_installed_layout_malformed_yaml_is_not_the_sample(tmp_path):
    """A file that will not parse is \"not the sample\", not an exception.

    The guard runs on every command, and ``config set`` exists precisely to
    repair files that would fail a strict load, so a parse failure there must
    fall back to False rather than raise. Asserted in-process: the CLI's own
    ``from_yaml`` raises on malformed YAML (pre-existing, outside this issue),
    so a subprocess run would fail on that and say nothing about the guard.
    """
    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    cfg = tmp_path / "broken.yaml"
    cfg.write_text("corpora: [unclosed\n", encoding="utf-8")

    probe = (
        "from guaipeca.cli import _is_unedited_sample, _placeholder_corpus_paths\n"
        f"print(_is_unedited_sample({str(cfg)!r}))\n"
        f"print(_placeholder_corpus_paths({str(cfg)!r}))\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        env=_env(layout, tmp_path),
        timeout=60,
        check=False,
    )

    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["False", "[]"]
    assert "Traceback" not in r.stderr


def _cp1252_sample_bytes() -> bytes:
    """The sample, saved as cp1252, with a byte that is genuinely non-UTF-8.

    A pure-ASCII file is NOT a repro: ``utf-8-sig`` decodes it, the loader never
    warns, and the double-warning defect cannot show. cp1252 cannot encode the
    sample comments' box-drawing and warning-sign characters, so those are
    replaced; every decodable character is written as its cp1252 byte, which
    makes the em dashes single bytes (0x97 etc.) that strict UTF-8 rejects.
    """
    body = _sample_bytes().decode("utf-8").encode("cp1252", errors="replace")
    assert _PLACEHOLDER_BYTES in body
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:  # pragma: no cover - only if cp1252 became a UTF-8 subset
        raise AssertionError("the cp1252 sample decoded as UTF-8: not a repro")
    return body


@pytest.mark.parametrize(
    ("command", "expected_rc"),
    [
        (("index",), 2),
        (("config", "validate"), 0),
    ],
)
def test_installed_layout_cp1252_sample_is_still_detected(tmp_path, command, expected_rc):
    """A cp1252-saved sample is recognised, and its encoding warns exactly once.

    Two properties at once:

    * the marker fallback must decode the way ``config._read_config_text`` does
      (utf-8-sig, then cp1252). Opening with plain UTF-8 would raise on the
      sample's non-ASCII bytes, the guard would fall back to False, and the
      refusal would silently stop working for exactly the Windows user it
      guards;
    * the user must see "not UTF-8" once, not per read. The guard makes a
      secondary read of a file the loader already read, so a loud second read
      printed the same warning twice (issue #183 review). A count assertion is
      the only way to catch that - the exit code was right either way.

    ``status`` is not parametrised here: it loads faiss, whose INFO log lines
    on stderr are unrelated noise. Its warning count is checked separately by
    ``test_installed_layout_cp1252_status_warns_once``.
    """
    body = _cp1252_sample_bytes()

    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    home = _guaipeca_home(tmp_path)
    (home / ".guaipeca").mkdir()
    (home / ".guaipeca" / "guaipeca.yaml").write_bytes(body)

    r = _run_cli(layout, home, *command)

    encoding_warnings = [
        line for line in r.stderr.splitlines() if "is not UTF-8" in line
    ]
    assert len(encoding_warnings) == 1, (
        f"expected exactly one encoding warning, got {len(encoding_warnings)}:\n{r.stderr}"
    )
    assert r.returncode == expected_rc, f"rc={r.returncode}\nstderr:\n{r.stderr}"
    if expected_rc == 2:
        assert PLACEHOLDER in r.stderr, r.stderr
    else:
        assert "unmodified sample config" in r.stderr, r.stderr


def test_installed_layout_cp1252_status_warns_once(tmp_path):
    """``status`` shows the encoding warning once too.

    Split from the parametrised test because ``status`` imports faiss, which
    logs two INFO lines to stderr in this environment; the count is taken over
    the encoding warning only.
    """
    layout = _installed_layout(tmp_path)
    _assert_layout_is_not_the_checkout(layout)
    home = _guaipeca_home(tmp_path)
    (home / ".guaipeca").mkdir()
    (home / ".guaipeca" / "guaipeca.yaml").write_bytes(_cp1252_sample_bytes())

    r = _run_cli(layout, home, "status")

    encoding_warnings = [line for line in r.stderr.splitlines() if "is not UTF-8" in line]
    assert len(encoding_warnings) == 1, (
        f"expected exactly one encoding warning, got {len(encoding_warnings)}:\n{r.stderr}"
    )
    assert "sample config" in r.stderr, r.stderr


@pytest.mark.parametrize(
    "body",
    [
        # corpora is not a list
        "corpora: not-a-list\n",
        # an entry is not a mapping
        "corpora:\n  - just-a-string\n",
        # an entry has no path
        "corpora:\n  - name: docs\n",
        # path is not a string
        "corpora:\n  - name: docs\n    path: 42\n",
        # list where a mapping is expected, at the corpus entry
        "corpora:\n  - name: docs\n    path: [/path/to/your/docs]\n",
    ],
)
def test_installed_layout_odd_shapes_never_are_the_sample(tmp_path, body):
    """Every non-conforming shape is "not the sample", never an exception.

    These go through ``config get`` because it is the one command that reads the
    YAML without validating it, so the guard's verdict is what surfaces.
    """
    layout = _installed_layout(tmp_path)
    home = _guaipeca_home(tmp_path)
    cfg = tmp_path / "odd.yaml"
    cfg.write_text(body, encoding="utf-8")

    r = _run_cli(layout, home, "--config", str(cfg), "config", "get", "server.port")

    assert "Traceback" not in r.stderr, r.stderr
    assert r.returncode != 2, r.stderr
