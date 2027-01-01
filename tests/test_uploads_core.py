"""Tests for the shared upload/delete core (src/guaipeca/uploads.py)."""

from __future__ import annotations

import os

import pytest

from guaipeca.config import CorpusConfig, GuaipecaConfig, UploadConfig
from guaipeca.uploads import delete_upload, list_upload_folders, save_upload


class FakeSearcher:
    """Minimal searcher stub recording index_corpus calls."""

    def __init__(self):
        self.calls: list[str] = []

    def index_corpus(self, corpus_name: str = "all", force: bool = False) -> dict:
        self.calls.append(corpus_name)
        return {
            "corpus": corpus_name,
            "files_indexed": 0,
            "chunks_created": 0,
            "files_skipped": 0,
            "errors": [],
            "duration_ms": 0,
            "generation": "gen-stub",
            "published": True,
            "previous_generation": None,
            "refused_reason": None,
            "registry_degradation": None,
        }


def _config(tmp_path, **upload_kwargs) -> GuaipecaConfig:
    return GuaipecaConfig(
        corpora=[CorpusConfig(name="uploads", path=str(tmp_path), extensions=[".md"])],
        upload=UploadConfig(
            allow=["uploads"],
            allowed_extensions=[".md"],
            max_file_size=upload_kwargs.pop("max_file_size", 1024),
            **upload_kwargs,
        ),
    )


def test_list_upload_folders_only_lists_allowed(tmp_path):
    config = _config(tmp_path)
    config.corpora.append(CorpusConfig(name="readonly", path=str(tmp_path)))
    result = list_upload_folders(config)
    assert result["total"] == 1
    assert result["folders"][0]["name"] == "uploads"
    assert result["allowed_extensions"] == [".md"]


def test_save_upload_writes_file(tmp_path):
    config = _config(tmp_path)
    result = save_upload(config, "uploads", "note.md", b"hello", do_index=False)
    assert result["saved"] is True
    assert result["indexed"] is False
    assert (tmp_path / "note.md").read_bytes() == b"hello"


def test_save_upload_rejects_disallowed_corpus(tmp_path):
    config = _config(tmp_path)
    result = save_upload(config, "readonly", "note.md", b"x", do_index=False)
    assert "error" in result


def test_save_upload_rejects_bad_extension(tmp_path):
    config = _config(tmp_path)
    result = save_upload(config, "uploads", "evil.exe", b"x", do_index=False)
    assert "error" in result
    assert not (tmp_path / "evil.exe").exists()


def test_save_upload_strips_path_traversal(tmp_path):
    config = _config(tmp_path)
    result = save_upload(config, "uploads", "../../escape.md", b"x", do_index=False)
    # basename is applied, so the file lands inside the corpus directory
    assert result["saved"] is True
    assert (tmp_path / "escape.md").exists()
    assert not (tmp_path.parent.parent / "escape.md").exists()


def test_save_upload_enforces_size_limit(tmp_path):
    config = _config(tmp_path, max_file_size=4)
    result = save_upload(config, "uploads", "big.md", b"too many bytes", do_index=False)
    assert "error" in result
    assert not (tmp_path / "big.md").exists()


def test_save_upload_indexes_when_requested(tmp_path):
    config = _config(tmp_path)
    searcher = FakeSearcher()
    result = save_upload(config, "uploads", "note.md", b"hello", do_index=True, searcher=searcher)
    assert result["indexed"] is True
    assert searcher.calls == ["uploads"]


@pytest.mark.parametrize("umask,expected", [(0o022, 0o644), (0o027, 0o640)])
def test_save_upload_honours_umask(tmp_path, umask, expected):
    """mkstemp creates 0600 and os.replace keeps it, so uploads ignored umask.

    A file delivered through the API should end up with the mode a normal
    create would produce under the process umask, not a private-mode artefact
    of the temp file used to write it atomically. The manifest is internal
    state and stays 0600.
    """
    config = _config(tmp_path)
    previous = os.umask(umask)
    try:
        result = save_upload(config, "uploads", "note.md", b"hello", do_index=False)
        assert result["saved"] is True

        mode = (tmp_path / "note.md").stat().st_mode & 0o777
        assert mode == expected, f"expected {oct(expected)}, got {oct(mode)}"

        manifest_mode = (tmp_path / "uploaded.json").stat().st_mode & 0o777
        assert manifest_mode == 0o600

        # The process umask must be restored, not left at 0.
        assert os.umask(umask) == umask
    finally:
        os.umask(previous)


def test_delete_upload_removes_file(tmp_path):
    config = _config(tmp_path)
    # The file must be server-uploaded first: deleting a file the server did
    # not upload (no manifest entry) is now refused.
    save_upload(config, "uploads", "note.md", b"hello", do_index=False)
    result = delete_upload(config, "uploads", "note.md", do_index=False)
    assert result["deleted"] is True
    assert not (tmp_path / "note.md").exists()


def test_delete_upload_missing_file(tmp_path):
    config = _config(tmp_path)
    result = delete_upload(config, "uploads", "nope.md", do_index=False)
    assert "error" in result


def test_delete_upload_reindexes_when_requested(tmp_path):
    config = _config(tmp_path)
    # Upload through the API first so the file has a manifest entry.
    save_upload(config, "uploads", "note.md", b"hello", do_index=False)
    searcher = FakeSearcher()
    result = delete_upload(config, "uploads", "note.md", do_index=True, searcher=searcher)
    assert result["indexed"] is True
    assert searcher.calls == ["uploads"]


def test_delete_upload_rejects_disallowed_corpus(tmp_path):
    config = _config(tmp_path)
    result = delete_upload(config, "readonly", "note.md", do_index=False)
    assert "error" in result
