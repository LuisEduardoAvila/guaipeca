"""Acceptance tests for issue #84: adopt pre-existing corpus files.

The upload manifest only tracks files the server wrote, so on an existing
deployment every pre-existing file is foreign: ``uploads-status`` calls it an
orphan, and neither upload-over nor delete will touch it. ``uploads-adopt``
seeds the manifest from the index (``file_hashes.json``) or from a hash of the
corpus directory, dry-run by default.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os

import pytest

from guaipeca.config import (
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
    UploadConfig,
)
from guaipeca.uploads import (
    adopt_uploads,
    delete_upload,
    manifest_status,
    save_upload,
)

MANIFEST = "uploaded.json"


def _config(tmp_path, allowed_extensions=(".md", ".txt")) -> GuaipecaConfig:
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir(exist_ok=True)
    return GuaipecaConfig(
        corpora=[
            CorpusConfig(
                name="uploads",
                path=str(corpus_dir),
                extensions=list(allowed_extensions),
            )
        ],
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        upload=UploadConfig(
            allow=["uploads"],
            allowed_extensions=list(allowed_extensions),
            max_file_size=1024,
        ),
    )


def _relative_config(tmp_path) -> GuaipecaConfig:
    """Config whose corpus.path is relative, as the repo's own fixtures use."""
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir(exist_ok=True)
    return GuaipecaConfig(
        corpora=[
            CorpusConfig(
                name="uploads",
                path="corpus",
                extensions=[".md", ".txt"],
            )
        ],
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        upload=UploadConfig(
            allow=["uploads"],
            allowed_extensions=[".md", ".txt"],
            max_file_size=1024,
        ),
    )


def _write_index(config: GuaipecaConfig, mapping: dict[str, str]) -> None:
    d = config.data_dir / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    (d / "file_hashes.json").write_text(json.dumps(mapping), encoding="utf-8")


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _manifest(corpus_dir) -> dict:
    path = corpus_dir / MANIFEST
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def test_from_index_dry_run_reports_without_writing(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=False)

    assert result["dry_run"] is True
    assert result["would_adopt"] == ["a.md"]
    assert result["adopted"] == []
    assert _manifest(corpus) == {}
    assert manifest_status(config, "uploads")["orphan_files"] == ["a.md"]


def test_from_index_apply_adopts_and_status_reports_zero_orphans(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == ["a.md"]
    assert result["dry_run"] is False
    entry = _manifest(corpus)["a.md"]
    assert entry["sha256"] == _sha(b"hello")
    assert entry["size_bytes"] == 5
    assert manifest_status(config, "uploads")["orphan_files"] == []


def test_adopted_file_can_be_deleted_without_replace(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})

    refused = delete_upload(config, "uploads", "a.md", do_index=False)
    assert "error" in refused

    adopt_uploads(config, "uploads", "index", apply=True)
    deleted = delete_upload(config, "uploads", "a.md", do_index=False)

    assert deleted.get("deleted") is True
    assert not (corpus / "a.md").exists()
    assert "a.md" not in _manifest(corpus)


def test_adopted_file_can_be_uploaded_over_without_replace(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})

    refused = save_upload(config, "uploads", "a.md", b"new", do_index=False)
    assert "error" in refused

    adopt_uploads(config, "uploads", "index", apply=True)
    saved = save_upload(config, "uploads", "a.md", b"new", do_index=False)

    assert saved.get("saved") is True
    assert _manifest(corpus)["a.md"]["sha256"] == _sha(b"new")


def test_all_adopts_an_unindexed_file_and_reports_it(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "indexed.md").write_text("indexed", encoding="utf-8")
    (corpus / "added-later.md").write_text("later", encoding="utf-8")
    _write_index(config, {str(corpus / "indexed.md"): _sha(b"indexed")})

    result = adopt_uploads(config, "uploads", "all", apply=True)

    assert result["adopted"] == ["added-later.md", "indexed.md"]
    assert result["unindexed"] == ["added-later.md"]
    assert _manifest(corpus)["added-later.md"]["sha256"] == _sha(b"later")


def test_drifted_file_is_reported_not_adopted(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("changed on disk", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"old content")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == []
    assert [d["filename"] for d in result["skipped_drifted"]] == ["a.md"]
    assert "a.md" not in _manifest(corpus)


def test_existing_manifest_entry_is_not_overwritten(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    (corpus / MANIFEST).write_text(
        json.dumps({"a.md": {"sha256": "0" * 64, "size_bytes": 5}}),
        encoding="utf-8",
    )
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == []
    assert result["skipped_existing"] == ["a.md"]
    assert _manifest(corpus)["a.md"]["sha256"] == "0" * 64


def test_from_index_skips_dotfiles_reserved_and_disallowed(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    files = {
        "keep.md": b"keep",
        ".hidden.md": b"hidden",
        ".guaipeca-note.md": b"reserved",
        "note.csv": b"csv",
    }
    for name, content in files.items():
        (corpus / name).write_bytes(content)
    _write_index(config, {str(corpus / name): _sha(c) for name, c in files.items()})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == ["keep.md"]
    assert set(result["skipped_reserved"]) == {".hidden.md", ".guaipeca-note.md"}
    assert result["skipped_extension"] == ["note.csv"]


def test_all_skips_dotfiles_reserved_and_disallowed(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    for name, content in {
        "keep.md": b"keep",
        ".hidden.md": b"hidden",
        ".guaipeca-note.md": b"reserved",
        "note.csv": b"csv",
    }.items():
        (corpus / name).write_bytes(content)

    result = adopt_uploads(config, "uploads", "all", apply=True)

    assert result["adopted"] == ["keep.md"]


def test_index_key_outside_corpus_is_reported_not_adopted(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    _write_index(config, {str(outside): _sha(b"outside")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == []
    assert result["skipped_outside"] == [outside.name]
    assert _manifest(corpus) == {}


def test_index_key_in_subdirectory_is_reported_not_adopted(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "sub").mkdir()
    nested = corpus / "sub" / "nested.md"
    nested.write_text("nested", encoding="utf-8")
    _write_index(config, {str(nested): _sha(b"nested")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == []
    assert result["skipped_nested"] == ["sub/nested.md"]
    assert _manifest(corpus) == {}


def test_relative_index_key_is_reported_not_adopted(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {"corpus/a.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == []
    assert result["skipped_non_absolute"] == ["corpus/a.md"]
    assert _manifest(corpus) == {}


def test_relative_corpus_path_index_key_is_adopted(tmp_path, monkeypatch):
    """A relative corpus.path must not make every index key unmatchable."""
    monkeypatch.chdir(tmp_path)
    config = _relative_config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {"corpus/a.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == ["a.md"]
    assert result["skipped_non_absolute"] == []
    assert _manifest(corpus)["a.md"]["sha256"] == _sha(b"hello")


def test_relative_corpus_path_all_does_not_report_indexed_file(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    config = _relative_config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {"corpus/a.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "all", apply=False)

    assert result["unindexed"] == []
    assert result["skipped_non_absolute"] == []


def test_relative_key_under_another_path_is_reported(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = _relative_config(tmp_path)
    (tmp_path / "corpus" / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {"elsewhere/a.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=False)

    assert result["would_adopt"] == []
    assert result["skipped_non_absolute"] == ["elsewhere/a.md"]


def test_missing_corpus_directory_is_an_error(tmp_path):
    config = _config(tmp_path)
    (tmp_path / "corpus").rmdir()

    result = adopt_uploads(config, "uploads", "all", apply=False)

    assert "Corpus directory not found" in result["error"]
    assert "'uploads'" in result["error"]
    assert str(tmp_path) not in result["error"]


def test_missing_index_file_errors(tmp_path):
    config = _config(tmp_path)
    (tmp_path / "corpus" / "a.md").write_text("hello", encoding="utf-8")

    result = adopt_uploads(config, "uploads", "index", apply=False)

    assert "No index hashes" in result["error"]


def test_invalid_source_errors(tmp_path):
    config = _config(tmp_path)

    result = adopt_uploads(config, "uploads", "bogus", apply=False)

    assert "Invalid source" in result["error"]


def test_corpus_must_be_in_upload_allow(tmp_path):
    config = _config(tmp_path)

    result = adopt_uploads(config, "other", "all", apply=False)

    assert "does not accept uploads" in result["error"]


def test_escaping_symlink_is_not_an_orphan_and_not_adopted(tmp_path):
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    os.symlink(outside, corpus / "link.md")

    # status and adoption must agree: a file the API cannot address is not an
    # orphan waiting to be adopted.
    assert manifest_status(config, "uploads")["orphan_files"] == []
    result = adopt_uploads(config, "uploads", "all", apply=True)

    assert result["adopted"] == []
    assert _manifest(corpus) == {}


def test_all_dry_run_writes_nothing(tmp_path):
    """--all without apply reports candidates and leaves the corpus untouched."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")

    result = adopt_uploads(config, "uploads", "all", apply=False)

    assert result["dry_run"] is True
    assert result["would_adopt"] == ["a.md"]
    assert result["adopted"] == []
    assert _manifest(corpus) == {}


def test_non_boolean_apply_is_rejected(tmp_path):
    """A truthy non-boolean apply must not be read as consent to write."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")

    result = adopt_uploads(config, "uploads", "all", apply="false")

    assert "apply must be a boolean" in result["error"]
    assert _manifest(corpus) == {}


def test_symlinked_entry_uses_the_entry_name_extension(tmp_path):
    """Adoption checks the name delete/upload will use, not the link target."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    (corpus / "target.bin").write_bytes(b"bin")
    os.symlink(corpus / "a.md", corpus / "note.csv")
    os.symlink(corpus / "target.bin", corpus / "link.md")
    _write_index(
        config,
        {
            str(corpus / "note.csv"): _sha(b"hello"),
            str(corpus / "link.md"): _sha(b"bin"),
        },
    )

    result = adopt_uploads(config, "uploads", "index", apply=True)

    # note.csv is not an allowed entry name even though it points at a.md.
    assert result["skipped_extension"] == ["note.csv"]
    assert "note.csv" not in _manifest(corpus)
    # link.md is an allowed entry name, so it is adopted with the target's hash.
    assert result["adopted"] == ["link.md"]
    assert _manifest(corpus)["link.md"]["sha256"] == _sha(b"bin")


def test_relative_index_key_reports_an_actionable_note(tmp_path):
    """Refusing a relative key must explain the fix, not only the refusal."""
    config = _config(tmp_path)
    (tmp_path / "corpus" / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {"corpus/a.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=False)

    assert result["skipped_non_absolute"] == ["corpus/a.md"]
    assert any("corpus.path absolute" in note for note in result["notes"])


def test_cli_requires_a_source_and_maps_the_flags():
    """--from-index / --all are required and map to the core source values."""
    import pytest

    from guaipeca.cli import build_parser

    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["uploads-adopt", "--corpus", "c"])

    all_args = parser.parse_args(["uploads-adopt", "--corpus", "c", "--all"])
    assert all_args.from_index is False

    index_args = parser.parse_args(["uploads-adopt", "--corpus", "c", "--from-index"])
    assert index_args.from_index is True


def test_mcp_handler_rejects_non_boolean_apply(tmp_path, monkeypatch):
    """The adapter must refuse before the core is reached, not rely on it."""
    from guaipeca import mcp_server
    from guaipeca.mcp_server import GuaipecaMCPServer

    calls = []

    def fake_adopt(*args, **kwargs):
        calls.append((args, kwargs))
        return {}

    monkeypatch.setattr(mcp_server, "adopt_uploads", fake_adopt)

    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")

    server = object.__new__(GuaipecaMCPServer)
    server.config = config
    response = server._handle_tool_call(
        {
            "name": "uploads_adopt",
            "arguments": {
                "corpus": "uploads",
                "source": "all",
                "apply": "false",
            },
        }
    )

    assert response.get("isError") is True
    assert "apply must be a boolean" in response["content"][0]["text"]
    # If the core's guard were the only defense, this call would have run.
    assert calls == []
    assert _manifest(corpus) == {}


def test_mcp_handler_forwards_source_and_apply(tmp_path, monkeypatch):
    """The handler forwards the call and a true apply writes the manifest."""
    from guaipeca import mcp_server
    from guaipeca.mcp_server import GuaipecaMCPServer

    seen = {}
    real_adopt = mcp_server.adopt_uploads

    def spy(config, corpus, source, apply):
        seen.update(corpus=corpus, source=source, apply=apply)
        return real_adopt(config, corpus, source, apply)

    monkeypatch.setattr(mcp_server, "adopt_uploads", spy)

    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")

    server = object.__new__(GuaipecaMCPServer)
    server.config = config
    response = server._handle_tool_call(
        {
            "name": "uploads_adopt",
            "arguments": {
                "corpus": "uploads",
                "source": "all",
                "apply": True,
            },
        }
    )

    assert "isError" not in response
    assert seen == {"corpus": "uploads", "source": "all", "apply": True}
    assert _manifest(corpus)["a.md"]["sha256"] == _sha(b"hello")


def test_all_with_relative_index_key_warns_about_unindexed(tmp_path):
    """--all must not call an indexed file unindexed on a relative key."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {"corpus/a.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "all", apply=False)

    assert result["skipped_non_absolute"] == ["corpus/a.md"]
    assert any("corpus.path absolute" in note for note in result["notes"])


def test_subdirectory_symlink_into_root_is_nested_not_adopted(tmp_path):
    """A subdir key that resolves to the root must not adopt corpus/<name>."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "target.md").write_text("hello", encoding="utf-8")
    (corpus / "sub").mkdir()
    os.symlink(corpus / "target.md", corpus / "sub" / "link.md")
    _write_index(config, {str(corpus / "sub" / "link.md"): _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["would_adopt"] == []
    assert result["skipped_nested"] == ["sub/link.md"]
    assert _manifest(corpus) == {}


def test_root_symlink_to_nested_file_is_nested_not_adopted(tmp_path, monkeypatch):
    """A relative root link into a subdirectory must not be dry-run-adopted."""
    monkeypatch.chdir(tmp_path)
    config = _relative_config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "sub").mkdir()
    (corpus / "sub" / "target.md").write_text("hello", encoding="utf-8")
    os.symlink(corpus / "sub" / "target.md", corpus / "link.md")
    _write_index(config, {"corpus/link.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["would_adopt"] == []
    assert result["skipped_nested"] == ["link.md"]
    assert _manifest(corpus) == {}


def test_all_does_not_treat_subdir_symlink_as_root_index_entry(tmp_path):
    """--all must not mark a root file indexed because a subdir link points to it."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "target.md").write_text("hello", encoding="utf-8")
    (corpus / "link.md").write_text("different", encoding="utf-8")
    (corpus / "sub").mkdir()
    os.symlink(corpus / "target.md", corpus / "sub" / "link.md")
    _write_index(config, {str(corpus / "sub" / "link.md"): _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "all", apply=False)

    assert "link.md" in result["unindexed"]


def test_symlink_loop_index_entry_is_skipped_not_crash(tmp_path):
    """A self-referential index entry is reported, not an uncaught traceback."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    loop = corpus / "loop.md"
    os.symlink(loop, loop)
    _write_index(config, {str(loop): _sha(b"x")})

    result = adopt_uploads(config, "uploads", "index", apply=False)

    assert result["would_adopt"] == []
    assert result["skipped_missing"] == ["loop.md"]


# --- guaipeca#143: a planted manifest lock symlink must not be followed -----

_MANIFEST_LOCK = ".guaipeca-manifest.lock"


@pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)
def test_symlinked_manifest_lock_does_not_create_target_outside_corpus(
    tmp_path, caplog
):
    """adopt must complete under the in-process lock, not write outside."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})
    outside = tmp_path / "outside-created-by-lock"
    (corpus / _MANIFEST_LOCK).symlink_to(outside)

    with caplog.at_level(logging.WARNING, logger="guaipeca.file_lock"):
        result = adopt_uploads(config, "uploads", "index", apply=True)

    assert result["adopted"] == ["a.md"]
    assert not outside.exists()
    assert os.path.islink(corpus / _MANIFEST_LOCK)
    assert _manifest(corpus)["a.md"]["sha256"] == _sha(b"hello")
    assert any(
        "Could not open lock" in record.getMessage()
        for record in caplog.records
    )


def test_regular_manifest_lock_still_serialises_writers(tmp_path):
    """Two saves through a regular lock file both land in the manifest."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"

    (corpus / _MANIFEST_LOCK).touch()
    assert not os.path.islink(corpus / _MANIFEST_LOCK)

    first = save_upload(config, "uploads", "a.md", b"aaa", do_index=False)
    second = save_upload(config, "uploads", "b.md", b"bbb", do_index=False)

    assert first.get("saved") is True
    assert second.get("saved") is True
    manifest = _manifest(corpus)
    assert manifest["a.md"]["sha256"] == _sha(b"aaa")
    assert manifest["b.md"]["sha256"] == _sha(b"bbb")
