"""H2: an empty scan over a populated index refuses (guaipeca#193, T7).

Zero files scanned is only benign when there is nothing to lose. Over a live
generation with chunks it means the path is wrong, unmounted or
extension-mismatched, and publishing would replace a good index with an empty
one. The builder refuses before the pointer moves; the CLI exits 1.

Deliberately empty corpora and ``--force`` over a genuinely emptied folder
still publish and still exit 0.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _config(tmp_path: Path, docs: Path) -> Path:
    cfg = {
        "corpora": [{"name": "docs", "path": str(docs), "extensions": [".md"]}],
        "indexing": {"data_dir": str(tmp_path / "data")},
        "embedding": {"cache_dir": str(tmp_path / "models")},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return path


def _run(config_path: Path, *extra: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    inherited = env.get("PYTHONPATH")
    src = str(PROJECT_ROOT / "src")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src
    return subprocess.run(
        [sys.executable, "-m", "guaipeca", "--config", str(config_path), "index", *extra],
        capture_output=True,
        text=True,
        env=env,
        timeout=600,
        check=False,
    )


def _corpus_dir(tmp_path: Path) -> Path:
    return tmp_path / "data" / "corpora" / "docs"


def test_populated_corpus_refuses_an_empty_scan(tmp_path):
    from guaipeca import layout

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    config_path = _config(tmp_path, docs)

    first = _run(config_path)
    assert first.returncode == 0, first.stderr

    corpus_dir = _corpus_dir(tmp_path)
    pointer_before = (corpus_dir / "current.json").read_bytes()
    live_before = layout.read_pointer(corpus_dir)

    # The path still exists but no longer holds an indexable file: a typo, an
    # unmounted share, or a wiped folder.
    (docs / "a.md").unlink()

    second = _run(config_path)

    assert second.returncode == 1, second.stdout + second.stderr
    message = second.stderr
    assert "0 files scanned" in message
    assert "chunks" in message
    assert str(docs) in message
    assert "--force" in message

    # The pointer did not move and the previous generation still loads.
    assert (corpus_dir / "current.json").read_bytes() == pointer_before
    assert layout.read_pointer(corpus_dir) == live_before


def test_force_publishes_an_empty_generation(tmp_path):
    from guaipeca import layout

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    config_path = _config(tmp_path, docs)
    assert _run(config_path).returncode == 0

    (docs / "a.md").unlink()
    result = _run(config_path, "--force")

    assert result.returncode == 0, result.stderr
    corpus_dir = _corpus_dir(tmp_path)
    live = layout.live_generation_dir(corpus_dir)
    assert live is not None
    assert json.loads((live / "metadata.json").read_text()) == []
    assert "Published generation:" in result.stdout


def test_never_populated_corpus_still_warns_and_exits_0(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "notes.xyz").write_text("not an indexed extension\n", encoding="utf-8")
    config_path = _config(tmp_path, docs)

    result = _run(config_path)

    assert result.returncode == 0, result.stderr
    assert "0 files matched" in result.stderr


def test_a_normal_publish_reports_the_generation(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    config_path = _config(tmp_path, docs)

    result = _run(config_path)

    assert result.returncode == 0, result.stderr
    assert "Published generation: gen-" in result.stdout
    assert "(previous: none)" in result.stdout

    second = _run(config_path, "--force")
    assert second.returncode == 0, second.stderr
    assert "(previous: gen-" in second.stdout


def test_json_output_carries_the_generation_keys(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# A\n\nalpha content\n", encoding="utf-8")
    config_path = _config(tmp_path, docs)

    result = _run(config_path, "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    # ``index`` without a named corpus aggregates, so the keys sit per entry.
    stats = payload["corpora"][0]
    assert stats["published"] is True
    assert stats["generation"].startswith("gen-")
    assert stats["previous_generation"] is None
    assert stats["refused_reason"] is None
