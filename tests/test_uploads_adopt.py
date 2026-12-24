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
from pathlib import Path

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
    prune_orphans,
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


def _write_index(
    config: GuaipecaConfig, mapping: dict[str, str], generation: str = "gen-test-0001"
) -> None:
    """Publish a generation holding *mapping* as its ``file_hashes.json``.

    The shape ``guaipeca index`` leaves behind since guaipeca#193: a
    ``gen-<id>`` folder named by ``current.json``. Writing the flat path here
    would let ``--from-index`` keep its old, tautological test.
    """
    from guaipeca import layout

    corpus_dir = config.data_dir / "uploads"
    gen_dir = corpus_dir / generation
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "file_hashes.json").write_text(json.dumps(mapping), encoding="utf-8")
    layout.write_pointer(corpus_dir, generation)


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


def test_all_reports_a_changed_file_as_drifted(tmp_path):
    """--all must refuse a file whose bytes changed since indexing."""
    dry_root = tmp_path / "dry"
    dry_root.mkdir()
    config = _config(dry_root)
    corpus = dry_root / "corpus"
    (corpus / "changed.md").write_bytes(b"new")
    (corpus / "unread.md").write_bytes(b"never indexed")
    _write_index(config, {str(corpus / "changed.md"): _sha(b"old")})

    result = adopt_uploads(config, "uploads", "all", apply=False)

    assert [d["filename"] for d in result["skipped_drifted"]] == ["changed.md"]
    assert result["skipped_drifted"][0]["expected"] == _sha(b"old")
    assert result["skipped_drifted"][0]["actual"] == _sha(b"new")
    assert "changed.md" not in result["would_adopt"]
    assert "changed.md" not in result["unindexed"]
    assert result["unindexed"] == ["unread.md"]
    assert "changed.md" not in _manifest(corpus)

    apply_root = tmp_path / "apply"
    apply_root.mkdir()
    apply_config = _config(apply_root)
    apply_corpus = apply_root / "corpus"
    (apply_corpus / "changed.md").write_bytes(b"new")
    (apply_corpus / "unread.md").write_bytes(b"never indexed")
    _write_index(apply_config, {str(apply_corpus / "changed.md"): _sha(b"old")})

    applied = adopt_uploads(apply_config, "uploads", "all", apply=True)

    assert applied["adopted"] == ["unread.md"]
    assert "changed.md" not in _manifest(apply_corpus)
    assert "unread.md" in _manifest(apply_corpus)


def test_all_with_unaddressable_index_key_still_adopts_and_lists_unindexed(tmp_path):
    """No usable recorded digest: adopt the file and keep it ``unindexed``."""
    non_absolute_root = tmp_path / "non-absolute"
    non_absolute_root.mkdir()
    config = _config(non_absolute_root)
    corpus = non_absolute_root / "corpus"
    (corpus / "a.md").write_bytes(b"hello")
    _write_index(config, {"corpus/a.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", "all", apply=False)

    assert result["would_adopt"] == ["a.md"]
    assert result["unindexed"] == ["a.md"]
    assert result["skipped_non_absolute"] == ["a.md"]
    assert result["skipped_drifted"] == []

    nested_root = tmp_path / "nested"
    nested_root.mkdir()
    nested_config = _config(nested_root)
    nested_corpus = nested_root / "corpus"
    (nested_corpus / "target.md").write_bytes(b"hello")
    (nested_corpus / "sub").mkdir()
    os.symlink(nested_corpus / "target.md", nested_corpus / "sub" / "link.md")
    _write_index(
        nested_config, {str(nested_corpus / "sub" / "link.md"): _sha(b"hello")}
    )

    nested = adopt_uploads(nested_config, "uploads", "all", apply=False)

    assert nested["would_adopt"] == ["target.md"]
    assert nested["unindexed"] == ["target.md"]
    assert nested["skipped_drifted"] == []

    no_index_root = tmp_path / "no-index"
    no_index_root.mkdir()
    no_index_config = _config(no_index_root)
    (no_index_root / "corpus" / "x.md").write_bytes(b"hello")

    no_index = adopt_uploads(no_index_config, "uploads", "all", apply=False)

    assert no_index["index_available"] is False
    assert no_index["would_adopt"] == ["x.md"]
    assert no_index["unindexed"] == ["x.md"]
    assert no_index["skipped_drifted"] == []

    corrupt_root = tmp_path / "corrupt"
    corrupt_root.mkdir()
    corrupt_config = _config(corrupt_root)
    (corrupt_root / "corpus" / "y.md").write_bytes(b"hello")
    from guaipeca import layout

    gen_dir = corrupt_config.data_dir / "uploads" / "gen-test-0001"
    gen_dir.mkdir(parents=True)
    (gen_dir / "file_hashes.json").write_text("{not json", encoding="utf-8")
    layout.write_pointer(corrupt_config.data_dir / "uploads", "gen-test-0001")

    corrupt = adopt_uploads(corrupt_config, "uploads", "all", apply=False)

    assert corrupt["index_available"] is False
    assert corrupt["would_adopt"] == ["y.md"]
    assert corrupt["unindexed"] == ["y.md"]
    assert corrupt["skipped_drifted"] == []


def test_all_and_from_index_agree_on_a_changed_file(tmp_path):
    """--all and --from-index must report the same drift for the same file."""
    dry_root = tmp_path / "dry"
    dry_root.mkdir()
    config = _config(dry_root)
    corpus = dry_root / "corpus"
    (corpus / "a.md").write_bytes(b"new")
    _write_index(config, {str(corpus / "a.md"): _sha(b"old")})

    by_index = adopt_uploads(config, "uploads", "index", apply=False)
    by_all = adopt_uploads(config, "uploads", "all", apply=False)

    for result in (by_index, by_all):
        assert [d["filename"] for d in result["skipped_drifted"]] == ["a.md"]
        assert "a.md" not in result["would_adopt"]
        assert "a.md" not in result["adopted"]
    assert by_all["skipped_drifted"][0]["expected"] == by_index["skipped_drifted"][0]["expected"]
    assert by_all["skipped_drifted"][0]["actual"] == by_index["skipped_drifted"][0]["actual"]

    apply_root = tmp_path / "apply"
    apply_root.mkdir()
    apply_config = _config(apply_root)
    apply_corpus = apply_root / "corpus"
    (apply_corpus / "a.md").write_bytes(b"new")
    _write_index(apply_config, {str(apply_corpus / "a.md"): _sha(b"old")})

    applied_by_index = adopt_uploads(apply_config, "uploads", "index", apply=True)
    applied_by_all = adopt_uploads(apply_config, "uploads", "all", apply=True)

    for applied in (applied_by_index, applied_by_all):
        assert applied["adopted"] == []
        assert [d["filename"] for d in applied["skipped_drifted"]] == ["a.md"]
    assert "a.md" not in _manifest(apply_corpus)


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
    assert result["skipped_non_absolute"] == ["a.md"]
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
    assert result["skipped_non_absolute"] == ["a.md"]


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

    assert result["skipped_non_absolute"] == ["a.md"]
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

    assert result["skipped_non_absolute"] == ["a.md"]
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


def test_regular_manifest_lock_still_writes_both_entries(tmp_path):
    """Two sequential saves through a regular lock file both land.

    Pins that the lock round-trip does not lose a manifest entry. It is
    sequential on purpose, so it says nothing about mutual exclusion - the
    cross-process property is pinned by
    ``test_multiprocess_regular_manifest_lock_serialises_writers`` below
    (previously this test was named ``..._still_serialises_writers``, which
    overclaimed).
    """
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


# --- guaipeca#143 fix round: in-corpus symlink followed, outside refused ----


def _inside_markers(corpus_path):
    """Paths of the per-pid ``inside-<pid>`` markers in ``corpus_path``."""
    return [
        os.path.join(corpus_path, name)
        for name in os.listdir(corpus_path)
        if name.startswith("inside-")
    ]


def _hold_manifest_lock_in_child(corpus_path, results, start):
    """Child: enter ``_manifest_lock``, flag overlap, sleep, exit.

    Each child writes its own ``inside-<pid>`` marker and removes only that
    one. A shared marker deleted by whichever child releases first would let
    a later starter see an empty corpus and report ``exclusive`` even while
    another child is inside - i.e. the verdict would depend on scheduling.
    Per-pid markers make the verdict a property of the lock alone.
    """
    import time as _time

    from guaipeca.uploads import _manifest_lock

    marker = os.path.join(corpus_path, f"inside-{os.getpid()}")
    start.wait()
    with _manifest_lock(__import__("pathlib").Path(corpus_path)):
        open(marker, "a").close()
        # Any other child's marker means two children are inside at once. Our
        # own marker is excluded because only this child can create it.
        others = [path for path in _inside_markers(corpus_path) if path != marker]
        overlapped = bool(others)
        try:
            _time.sleep(0.25)
        finally:
            # Only this child ever removes this marker, so a stale marker
            # cannot be blamed on another child.
            try:
                os.remove(marker)
            except FileNotFoundError:
                pass
    results.append("overlapped" if overlapped else "exclusive")


def _contend_manifest_lock(corpus_path, workers=3):
    """Run ``workers`` children through ``_manifest_lock`` once each.

    Every child blocks on one shared event, so they contend: the event is the
    only synchronisation and it releases all of them together. Do not add
    per-child entry delays - offsetting the entries would make the children
    take the critical section one after another, which is exactly the state a
    mutual-exclusion assertion must forbid. A staggered variant of this test
    passed against a lock neutered to a bare ``yield``, so it was removed
    rather than tuned.
    """
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    results = ctx.Manager().list()
    start = ctx.Event()
    processes = [
        ctx.Process(
            target=_hold_manifest_lock_in_child,
            args=(str(corpus_path), results, start),
        )
        for _ in range(workers)
    ]
    for process in processes:
        process.start()
    start.set()
    for process in processes:
        process.join(timeout=30)
    assert all(not process.is_alive() for process in processes), "worker hung"
    assert all(process.exitcode == 0 for process in processes), [
        process.exitcode for process in processes
    ]
    return list(results)


@pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)
def test_multiprocess_regular_manifest_lock_serialises_writers(tmp_path):
    """A regular manifest lock excludes writers in other processes.

    Load-bearing for #143: the first cut of the fix made this degrade to the
    in-process ``threading.Lock`` without any test noticing. Children start
    together on one shared event; a lock neutered to a bare ``yield`` is
    reported as ``overlapped`` (verified RED before this test was kept).
    """
    _config(tmp_path)
    corpus = tmp_path / "corpus"
    corpus.mkdir(exist_ok=True)

    verdicts = _contend_manifest_lock(corpus)

    assert verdicts == ["exclusive"] * len(verdicts), verdicts


@pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)
def test_multiprocess_in_corpus_lock_symlink_serialises_writers(tmp_path):
    """A lock symlink resolving inside the corpus still locks across processes.

    This layout locked correctly before #143's ``no_follow``; the fix round
    must keep it working (the ``O_NOFOLLOW`` refusal is retried on the target
    only because the target is inside the corpus).
    """
    _config(tmp_path)
    corpus = tmp_path / "corpus"
    corpus.mkdir(exist_ok=True)
    (corpus / "locks").mkdir()
    real = corpus / "locks" / "manifest.lock"
    real.touch()
    (corpus / _MANIFEST_LOCK).symlink_to(real)

    verdicts = _contend_manifest_lock(corpus)

    assert verdicts == ["exclusive"] * len(verdicts)


@pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)
def test_in_corpus_lock_symlink_is_followed_not_refused(tmp_path, caplog):
    """An inside-corpus lock symlink is used, not bypassed with a warning."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    real = corpus / "real.lock"
    real.touch()
    (corpus / _MANIFEST_LOCK).symlink_to(real)

    with caplog.at_level(logging.WARNING, logger="guaipeca.file_lock"):
        result = save_upload(config, "uploads", "a.md", b"aaa", do_index=False)

    assert result.get("saved") is True
    assert _manifest(corpus)["a.md"]["sha256"] == _sha(b"aaa")
    assert os.path.islink(corpus / _MANIFEST_LOCK)
    assert not any(
        "Could not open lock" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)
@pytest.mark.parametrize("writer", ["save_upload", "delete_upload", "prune_orphans"])
def test_outside_corpus_lock_symlink_is_refused_for_every_writer(
    tmp_path, caplog, writer
):
    """No manifest writer may create a lock target outside the corpus.

    The CHANGELOG says the fix covers all four writers; this exercises the
    three that ``adopt_uploads`` is not (that one has its own test above).
    Each writer runs with ``outside-created-by-lock`` planted as the lock's
    symlink target, and the assertion is that the writer completes and the
    outside file is never created.
    """
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    outside = tmp_path / "outside-created-by-lock"

    # Seed the manifest through a *regular* lock, so each writer has a real
    # entry to act on, then swap in the symlink.
    (corpus / _MANIFEST_LOCK).touch()
    saved = save_upload(config, "uploads", "a.md", b"aaa", do_index=False)
    assert saved.get("saved") is True
    os.unlink(corpus / _MANIFEST_LOCK)
    (corpus / _MANIFEST_LOCK).symlink_to(outside)

    with caplog.at_level(logging.WARNING, logger="guaipeca.file_lock"):
        if writer == "save_upload":
            result = save_upload(config, "uploads", "b.md", b"bbb", do_index=False)
            assert result.get("saved") is True
            assert _manifest(corpus)["b.md"]["sha256"] == _sha(b"bbb")
        elif writer == "delete_upload":
            result = delete_upload(config, "uploads", "a.md", do_index=False)
            assert result.get("deleted") is True
            assert "a.md" not in _manifest(corpus)
        else:
            # A stale entry: the manifest records a.md but the file is gone.
            os.unlink(corpus / "a.md")
            result = prune_orphans(config, "uploads", apply=True)
            assert result.get("removed") == ["a.md"]
            assert _manifest(corpus) == {}

    assert not outside.exists()
    assert os.path.islink(corpus / _MANIFEST_LOCK)
    assert any(
        "Could not open lock" in record.getMessage()
        for record in caplog.records
    )


def test_apply_failure_does_not_echo_the_manifest_path(tmp_path, monkeypatch, caplog):
    """A write failure must not hand the MCP caller a server path."""
    from guaipeca import uploads

    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})

    def failing_write(corpus_path, manifest):
        raise OSError(f"cannot write {corpus_path / MANIFEST}")

    monkeypatch.setattr(uploads, "_write_manifest", failing_write)
    caplog.set_level(logging.ERROR, logger="guaipeca.uploads")

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert "adopted" not in result
    assert result["error"] == "Failed to adopt into upload manifest; see server log for details"
    assert str(corpus) not in result["error"]
    assert str(tmp_path) not in result["error"]
    # The operator still gets the detail, in the log.
    details = [
        record.getMessage()
        for record in caplog.records
        if record.name == "guaipeca.uploads" and record.levelno == logging.ERROR
    ]
    assert any(str(corpus) in message for message in details)


@pytest.mark.parametrize("source", ["index", "all"])
def test_escaping_relative_index_key_is_reported_as_a_basename(tmp_path, source):
    """A ../ key must not leak traversal segments into the report."""
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {"../../escape.md": _sha(b"hello")})

    result = adopt_uploads(config, "uploads", source, apply=False)

    assert result["skipped_non_absolute"] == ["escape.md"]
    reported = result["skipped_non_absolute"][0]
    assert ".." not in reported
    assert not os.path.isabs(reported)
    assert str(tmp_path) not in json.dumps(result)


def test_unaddressed_index_key_fallback_is_sanitised(tmp_path, monkeypatch):
    """The defensive (resolved, name) == (None, None) branch must not echo a key."""
    from guaipeca import uploads

    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    _write_index(config, {str(corpus / "a.md"): _sha(b"hello")})
    monkeypatch.setattr(uploads, "_address_index_key", lambda *args, **kwargs: (None, None, None))

    result = adopt_uploads(config, "uploads", "index", apply=False)

    assert result["would_adopt"] == []
    assert result["skipped_missing"] == ["a.md"]
    assert str(corpus) not in json.dumps(result)


# ---------------------------------------------------------------------------
# guaipeca#193 (Q2): the hash file is resolved through the corpus pointer
# ---------------------------------------------------------------------------


def test_from_index_ignores_a_flat_file_hashes_json(tmp_path):
    """The discriminator: a flat ``file_hashes.json`` is not the index.

    Before the generation layout, ``--from-index`` read the flat path, so this
    test could not fail. It must: a pre-upgrade leftover is not a published
    generation, and adopting from it would seed the manifest with hashes that
    describe no index the server can serve.
    """
    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")

    flat = config.data_dir / "uploads"
    flat.mkdir(parents=True, exist_ok=True)
    (flat / "file_hashes.json").write_text(
        json.dumps({str(corpus / "a.md"): _sha(b"hello")}), encoding="utf-8"
    )

    result = adopt_uploads(config, "uploads", "index", apply=False)

    assert "error" in result, result
    assert "No index hashes found" in result["error"]
    assert _manifest(corpus) == {}


def test_from_index_refuses_when_the_generation_has_no_hashes(tmp_path):
    """A pointer whose generation lacks ``file_hashes.json`` refuses cleanly."""
    from guaipeca import layout

    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")

    corpus_dir = config.data_dir / "uploads"
    (corpus_dir / "gen-test-0002").mkdir(parents=True)
    layout.write_pointer(corpus_dir, "gen-test-0002")

    before = _manifest(corpus)
    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert "error" in result, result
    assert "No index hashes found" in result["error"]
    assert _manifest(corpus) == before


def test_from_index_end_to_end_with_the_real_cli(tmp_path):
    """A corpus published by ``guaipeca index`` adopts the same file set."""
    import subprocess
    import sys

    config = _config(tmp_path)
    corpus = tmp_path / "corpus"
    (corpus / "a.md").write_text("hello", encoding="utf-8")
    (corpus / "b.md").write_text("world", encoding="utf-8")

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "corpora:\n"
        "  - name: uploads\n"
        f"    path: {corpus}\n"
        "    extensions: [.md, .txt]\n"
        "indexing:\n"
        f"  data_dir: {config.indexing.data_dir}\n"
        "embedding:\n"
        "  model: all-MiniLM-L6-v2\n"
        "  dimensions: 384\n"
        f"  cache_dir: {tmp_path / 'models'}\n"
        "upload:\n"
        "  allow: [uploads]\n"
        "  allowed_extensions: [.md, .txt]\n"
        "  max_file_size: 1024\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env.pop("GUAIPECA_AUTH_TOKEN", None)
    src = str(Path(__file__).resolve().parent.parent / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{inherited}" if inherited else src
    run = subprocess.run(
        [sys.executable, "-m", "guaipeca", "--config", str(config_path), "index"],
        capture_output=True,
        text=True,
        env=env,
        timeout=600,
        check=False,
    )
    assert run.returncode == 0, run.stderr

    from guaipeca import layout

    live = layout.live_generation_dir(config.data_dir / "uploads")
    assert live is not None and (live / "file_hashes.json").exists()

    result = adopt_uploads(config, "uploads", "index", apply=True)

    assert "error" not in result, result
    assert result["adopted"] == ["a.md", "b.md"]
