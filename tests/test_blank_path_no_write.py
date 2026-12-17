"""No command reads or writes the process CWD through a blank corpus path (#144).

Every test here runs the real CLI as a subprocess with ``cwd`` set to a temp
directory that holds ``victim.md``. No ``monkeypatch.chdir``: this is the
security proof, so the working directory is real and the assertion is the
directory itself - same entry set, same sha256 per file, and no
``uploaded.json`` anywhere under the temp tree.

Before the guard, ``Path("")`` was the CWD: ``uploads-adopt --all --apply``
seeded a manifest from ``victim.md`` and ``upload`` wrote the file plus
``uploaded.json`` into the CWD. Every case below exits 1 with the config
error and changes nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent

VICTIM_BODY = b"# victim\n\nnot yours to adopt\n"


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot(root: Path) -> dict[str, str]:
    """Every file under ``root`` and its digest, relative to ``root``.

    Directories are included as ``"<dir>/"`` markers so a created empty
    directory (``corpora/``) fails the comparison too.
    """
    snap: dict[str, str] = {}
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root).as_posix()
        if entry.is_dir():
            snap[f"{rel}/"] = "dir"
        elif entry.is_symlink():
            snap[rel] = f"link:{os.readlink(entry)}"
        else:
            snap[rel] = _sha256(entry)
    return snap


def _write_config(tmp_path: Path, body: str) -> Path:
    cfg = tmp_path.parent / (tmp_path.name + "-guaipeca.yaml")
    cfg.write_text(body, encoding="utf-8")
    return cfg


def _blank_path_config(tmp_path: Path, *, data_dir: str | None = None) -> Path:
    data_dir = data_dir if data_dir is not None else str(tmp_path.parent / (tmp_path.name + "-data"))
    return _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: uploads\n"
        "    path: ''\n"
        "indexing:\n"
        f"  data_dir: {data_dir}\n"
        "upload:\n"
        "  allow: [uploads]\n",
    )


def _cwd_path_config(tmp_path: Path, spelling: str) -> Path:
    """Same config, but the corpus path is a spelling of the CWD instead of ''."""
    data_dir = str(tmp_path.parent / (tmp_path.name + "-data"))
    return _write_config(
        tmp_path,
        "corpora:\n"
        "  - name: uploads\n"
        f"    path: {json.dumps(spelling)}\n"
        "indexing:\n"
        f"  data_dir: {data_dir}\n"
        "upload:\n"
        "  allow: [uploads]\n",
    )


def _run(cwd: Path, cfg: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("GUAIPECA_AUTH_TOKEN", None)
    src = str(PROJECT_ROOT / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src
    return subprocess.run(
        [sys.executable, "-m", "guaipeca", "--config", str(cfg), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=180,
        check=False,
    )


def _assert_cwd_untouched(before: dict[str, str], cwd: Path, r: subprocess.CompletedProcess):
    assert _snapshot(cwd) == before, (
        f"the working directory changed\nstdout={r.stdout}\nstderr={r.stderr}"
    )
    manifests = list(cwd.parent.rglob("uploaded.json"))
    assert manifests == [], f"a manifest was written: {manifests}"


def _assert_refused(r: subprocess.CompletedProcess):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "corpora[0].path is empty" in r.stderr
    # The refusal is a config error, not a successful command that reported
    # nothing to do.
    assert "Adopt" not in r.stdout
    assert "Saved" not in r.stdout
    assert "Deleted" not in r.stdout


def _prepare(tmp_path: Path, cfg: Path | None = None) -> Path:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "victim.md").write_bytes(VICTIM_BODY)
    return cwd


# ---------------------------------------------------------------------------
# the five upload-family resolvers, at the CLI
# ---------------------------------------------------------------------------

def test_upload_refuses_blank_corpus_path_from_cwd(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    new_file = tmp_path / "new.md"
    new_file.write_text("# new\n", encoding="utf-8")
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "upload", str(new_file), "--corpus", "uploads", "--no-index")

    _assert_refused(r)
    _assert_cwd_untouched(before, cwd, r)
    assert not (cwd / "new.md").exists()


def test_delete_refuses_blank_corpus_path_from_cwd(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "delete", "victim.md", "--corpus", "uploads", "--no-index")

    _assert_refused(r)
    _assert_cwd_untouched(before, cwd, r)
    assert (cwd / "victim.md").read_bytes() == VICTIM_BODY


def test_uploads_status_refuses_blank_corpus_path(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "uploads-status", "--corpus", "uploads")

    _assert_refused(r)
    _assert_cwd_untouched(before, cwd, r)
    # Before the guard this reported victim.md as an orphan in the CWD.
    assert "victim.md" not in r.stdout


def test_uploads_status_json_refuses_blank_corpus_path(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)

    r = _run(cwd, cfg, "uploads-status", "--corpus", "uploads", "--json")

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "corpora[0].path is empty" in r.stderr
    assert r.stdout.strip() == ""


def test_uploads_prune_refuses_blank_corpus_path(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "uploads-prune", "--corpus", "uploads", "--apply")

    _assert_refused(r)
    _assert_cwd_untouched(before, cwd, r)
    assert "victim.md" not in r.stdout


def test_uploads_adopt_apply_refuses_and_writes_no_manifest(tmp_path):
    """Issue AC3: --all --apply from a CWD with a .md adopts nothing."""
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "uploads-adopt", "--corpus", "uploads", "--all", "--apply")

    _assert_refused(r)
    _assert_cwd_untouched(before, cwd, r)
    assert "victim.md" not in r.stdout
    assert not (cwd / "uploaded.json").exists()
    assert list(tmp_path.rglob("uploaded.json")) == []


# ---------------------------------------------------------------------------
# index and the blank indexing.data_dir instance
# ---------------------------------------------------------------------------

def test_index_refuses_blank_corpus_path(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "index")

    _assert_refused(r)
    _assert_cwd_untouched(before, cwd, r)
    assert not (cwd / "corpora").exists()


def test_index_refuses_blank_data_dir(tmp_path):
    cwd = _prepare(tmp_path)
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("hello", encoding="utf-8")
    cfg = _write_config(
        cwd,
        "corpora:\n"
        "  - name: uploads\n"
        f"    path: {docs}\n"
        "indexing:\n"
        "  data_dir: ''\n",
    )
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "index")

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "indexing.data_dir is empty" in r.stderr
    _assert_cwd_untouched(before, cwd, r)
    assert not (cwd / "corpora").exists()


# ---------------------------------------------------------------------------
# serve / ui: one Error line and the config validate hint, no traceback
# ---------------------------------------------------------------------------

def _assert_one_error_line(r: subprocess.CompletedProcess) -> None:
    assert r.returncode == 1, (r.stdout, r.stderr)
    error_lines = [line for line in r.stderr.splitlines() if line.startswith("Error:")]
    assert len(error_lines) == 1, r.stderr
    assert "corpora[0].path is empty" in error_lines[0]
    assert "config validate" in r.stderr
    assert "Traceback" not in r.stderr


def test_serve_refuses_blank_path_with_one_error_line(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "serve", "--transport", "stdio")

    _assert_one_error_line(r)
    _assert_cwd_untouched(before, cwd, r)


def test_ui_refuses_blank_path_with_one_error_line(tmp_path):
    cwd = _prepare(tmp_path)
    cfg = _blank_path_config(cwd)
    before = _snapshot(cwd)

    r = _run(cwd, cfg, "ui")

    _assert_one_error_line(r)
    _assert_cwd_untouched(before, cwd, r)


# ---------------------------------------------------------------------------
# non-regression: a relative path still means <cwd>/corpus, not <cwd>
# ---------------------------------------------------------------------------

def test_relative_corpus_path_still_writes_inside_the_corpus_dir(tmp_path):
    cwd = _prepare(tmp_path)
    corpus = cwd / "corpus"
    corpus.mkdir()
    (cwd / "victim.md").rename(corpus / "victim.md")
    cfg = _write_config(
        cwd,
        "corpora:\n"
        "  - name: uploads\n"
        "    path: corpus\n"
        "indexing:\n"
        f"  data_dir: {tmp_path / 'data'}\n"
        "upload:\n"
        "  allow: [uploads]\n",
    )

    r = _run(cwd, cfg, "uploads-adopt", "--corpus", "uploads", "--all", "--apply", "--json")

    assert r.returncode == 0, (r.stdout, r.stderr)
    assert json.loads(r.stdout)["adopted"] == ["victim.md"]
    assert (corpus / "uploaded.json").is_file()
    assert not (cwd / "uploaded.json").exists()


# ---------------------------------------------------------------------------
# the CWD-identity spellings: '.' and 'sub/..' are the same harm as '' (#144)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("spelling", [".", "sub/.."])
def test_adopt_with_a_cwd_spelling_writes_nothing(tmp_path, spelling):
    """Before the widened guard, '.' adopted victim.md and wrote uploaded.json
    into the CWD; 'sub/..' did the same with an intermediate directory."""
    cwd = _prepare(tmp_path)
    if spelling == "sub/..":
        (cwd / "sub").mkdir()
    before = _snapshot(cwd)
    cfg = _cwd_path_config(cwd, spelling)

    r = _run(cwd, cfg, "uploads-adopt", "--corpus", "uploads", "--all", "--apply")

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "corpora[0].path is the process working directory" in r.stderr
    assert "Adopt" not in r.stdout
    assert "victim.md" not in r.stdout
    _assert_cwd_untouched(before, cwd, r)
    # No manifest in the CWD, its parent, or anywhere else under the temp tree.
    assert not (cwd / "uploaded.json").exists()
    assert not (cwd.parent / "uploaded.json").exists()
    assert list(tmp_path.rglob("uploaded.json")) == []
    assert (cwd / "victim.md").read_bytes() == VICTIM_BODY


@pytest.mark.parametrize("spelling", [".", "sub/.."])
def test_upload_with_a_cwd_spelling_writes_nothing(tmp_path, spelling):
    cwd = _prepare(tmp_path)
    if spelling == "sub/..":
        (cwd / "sub").mkdir()
    before = _snapshot(cwd)
    victim_sha = _sha256(cwd / "victim.md")
    new_file = tmp_path / "new.md"
    new_file.write_text("# new\n", encoding="utf-8")
    cfg = _cwd_path_config(cwd, spelling)

    r = _run(cwd, cfg, "upload", str(new_file), "--corpus", "uploads", "--no-index")

    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "corpora[0].path is the process working directory" in r.stderr
    assert "Uploaded" not in r.stdout
    _assert_cwd_untouched(before, cwd, r)
    assert not (cwd / "new.md").exists()
    assert not (cwd / "uploaded.json").exists()
    assert not (cwd.parent / "uploaded.json").exists()
    assert _sha256(cwd / "victim.md") == victim_sha
