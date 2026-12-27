"""Corpus-level registry store and the resolution surface (guaipeca#259, T-2/T-3).

Two pinning facts are asserted here rather than assumed:

* the registry lives beside ``current.json``, never inside a ``gen-<id>`` folder,
  and its name is read from the layout constant (not a literal);
* resolution returns a state for a recorded-but-absent document and never a
  successor id, while a malformed value and a descriptor naming a section with
  no section target fail with distinct codes.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from guaipeca import layout
from guaipeca import target_id as tid
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex
from guaipeca.targets import TargetError, TargetRegistry

# The tools that existed before guaipeca#252 (D1 added ``list_targets`` only).
PRE_EXISTING_13 = frozenset({
    "search", "get_chunk", "get_document", "list_documents", "index", "status",
    "list_folders", "upload", "get_toc", "delete", "uploads_status",
    "uploads_prune", "uploads_adopt",
})


class StubEmbedder:
    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        return np.ones((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        return np.ones(8, dtype=np.float32)

    def clear_cache(self):
        pass


class StubConverter:
    def convert(self, path):
        return Path(path).read_text(encoding="utf-8")


def make_index(tmp_path, name="alpha", files=None) -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for filename, text in (files or {"report.md": "# Report\n\nbody\n"}).items():
        path = docs / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return CorpusIndex(
        corpus=CorpusConfig(name=name, path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )


def read_registry(index: CorpusIndex) -> dict:
    return json.loads(layout.registry_path(index.index_dir).read_text(encoding="utf-8"))


def document_id(handle: str, corpus: str = "alpha") -> str:
    return tid.format_target_id("document", corpus, handle)


# ---------------------------------------------------------------------------
# T-2 — the artefact lives at corpus level and is written with the primitive
# ---------------------------------------------------------------------------


def test_registry_is_at_corpus_level_and_in_no_generation(tmp_path):
    index = make_index(tmp_path)
    index.index()

    registry = layout.registry_path(index.index_dir)
    assert registry.is_file()
    assert registry.name == layout.REGISTRY_FILENAME

    generations = layout.list_generations(index.index_dir)
    assert generations, "a published generation should exist"
    for gen_dir in generations:
        assert not (gen_dir / layout.REGISTRY_FILENAME).exists()


def test_registry_name_is_not_a_generation_artefact(tmp_path):
    forbidden = {"metadata.json", "faiss_index.fai", "file_hashes.json", "bm25_index"}
    assert layout.REGISTRY_FILENAME not in forbidden
    assert not layout.GEN_DIR_RE.match(layout.REGISTRY_FILENAME)
    assert not layout.REGISTRY_FILENAME.startswith(layout.GEN_DIR_PREFIX)


def test_registry_write_reuses_the_atomic_json_primitive(tmp_path, monkeypatch):
    index = make_index(tmp_path)
    written: list[Path] = []
    original = CorpusIndex._atomic_write_json

    def recording(path, data):
        written.append(Path(path))
        return original(path, data)

    monkeypatch.setattr(CorpusIndex, "_atomic_write_json", staticmethod(recording))
    index.index(force=True)

    registry = layout.registry_path(index.index_dir)
    assert registry in written
    # And it is written nowhere inside a generation folder.
    for path in written:
        if path == registry:
            continue
        assert layout.REGISTRY_FILENAME not in path.name


def test_a_fresh_corpus_with_no_registry_loads_and_writes(tmp_path):
    index = make_index(tmp_path)
    assert not layout.registry_path(index.index_dir).exists()

    stats = index.index()
    assert stats["published"] is True
    assert layout.registry_path(index.index_dir).is_file()


def test_a_corpus_with_a_generation_but_no_registry_degrades(tmp_path):
    index = make_index(tmp_path)
    index.index()
    layout.registry_path(index.index_dir).unlink()

    # Loading is not an error: the corpus simply has no target memory yet.
    assert index.list_documents()
    resolved = index.resolve_target(document_id("doc-0123456789abcdef"))
    assert resolved["state"] == "missing"

    # And a reindex repopulates it rather than refusing.
    stats = index.index(force=True)
    assert stats["published"] is True
    assert read_registry(index)["documents"]


def test_the_registry_survives_a_generation_replacement(tmp_path):
    index = make_index(tmp_path)
    index.index()
    before = read_registry(index)
    handle = next(iter(before["documents"]))
    generations_before = {gen.name for gen in layout.list_generations(index.index_dir)}

    index.index(force=True)

    after = read_registry(index)
    assert handle in after["documents"]
    assert after["documents"][handle]["state"] == "live"
    generations_after = {gen.name for gen in layout.list_generations(index.index_dir)}
    assert generations_before != generations_after
    for gen_dir in layout.list_generations(index.index_dir):
        assert not (gen_dir / layout.REGISTRY_FILENAME).exists()


# ---------------------------------------------------------------------------
# T-3 — the resolution surface
# ---------------------------------------------------------------------------


def test_resolution_result_shape_and_no_successor(tmp_path):
    index = make_index(tmp_path)
    index.index()
    handle = next(iter(read_registry(index)["documents"]))

    resolved = index.resolve_target(document_id(handle))

    assert set(resolved) == {
        "target_id", "kind", "state", "resolved_via", "generation"
    }
    assert resolved["target_id"] == document_id(handle)
    assert resolved["kind"] == "document"
    assert resolved["state"] == "live"
    assert resolved["resolved_via"] == "id"
    assert resolved["generation"] == layout.read_pointer(index.index_dir)
    assert not any("successor" in key or "replacement" in key for key in resolved)


def test_resolution_by_descriptor_reports_descriptor(tmp_path):
    index = make_index(tmp_path)
    index.index()
    handle = next(iter(read_registry(index)["documents"]))
    source = read_registry(index)["documents"][handle]["path"]

    resolved = index.resolve_target(descriptor=f"alpha:{source}")

    assert resolved["kind"] == "document"
    assert resolved["target_id"] == document_id(handle)
    assert resolved["resolved_via"] == "descriptor"
    assert resolved["state"] == "live"


def test_resolution_by_id_reports_id(tmp_path):
    index = make_index(tmp_path)
    index.index()
    handle = next(iter(read_registry(index)["documents"]))
    assert index.resolve_target(document_id(handle))["resolved_via"] == "id"


def test_a_registry_alias_is_reported_as_alias(tmp_path):
    index = make_index(tmp_path)
    index.index()
    handle = next(iter(read_registry(index)["documents"]))

    source = Path(read_registry(index)["documents"][handle]["path"])
    moved = source.parent / "moved" / "report.md"
    moved.parent.mkdir()
    source.rename(moved)
    index.index()

    resolved = index.resolve_target(document_id(handle))
    assert resolved["target_id"] == document_id(handle)
    assert resolved["state"] == "live"
    assert resolved["resolved_via"] == "alias"


def test_an_unknown_id_is_a_missing_state_not_an_exception(tmp_path):
    index = make_index(tmp_path)
    index.index()

    resolved = index.resolve_target(document_id("doc-fedcba9876543210"))
    assert resolved["state"] == "missing"
    assert resolved["target_id"] == document_id("doc-fedcba9876543210")
    assert resolved["resolved_via"] == "id"


def test_a_duplicate_heading_descriptor_fails_target_not_found(tmp_path):
    text = "# Doc\n\n## Budget\n\none\n\n## Budget\n\ntwo\n"
    index = make_index(tmp_path, files={"dup.md": text})
    index.index()
    handle = next(iter(read_registry(index)["documents"]))
    source = read_registry(index)["documents"][handle]["path"]
    wanted = tid.section_handle(handle, "Budget").split("-", 1)[1]

    with pytest.raises(TargetError) as excinfo:
        index.resolve_target(descriptor=f"alpha:{source}#{wanted}")
    assert excinfo.value.code == "target_not_found"


def test_a_malformed_value_is_invalid_argument(tmp_path):
    index = make_index(tmp_path)
    index.index()

    with pytest.raises(TargetError) as excinfo:
        index.resolve_target("gpc://alpha/document/not-a-handle")
    assert excinfo.value.code == "invalid_argument"

    with pytest.raises(TargetError) as excinfo:
        index.resolve_target(descriptor="alpha:")
    assert excinfo.value.code == "invalid_argument"


def test_an_id_from_another_corpus_is_not_found(tmp_path):
    index = make_index(tmp_path)
    index.index()
    with pytest.raises(TargetError) as excinfo:
        index.resolve_target(document_id("doc-0123456789abcdef", corpus="beta"))
    assert excinfo.value.code == "target_not_found"


def test_no_mcp_tool_was_added():
    """#252 added exactly ``list_targets``; nothing target-resolving did.

    The intent this test was written for — no ``resolve_target`` tool — is
    kept. The count is 14 now because D1 authorised that one addition, and the
    set assertion is what makes a second addition fail.
    """
    from guaipeca.mcp_server import TOOLS

    assert len(TOOLS) == 14, (
        f"Expected 14 tools, got {len(TOOLS)}: {[t['name'] for t in TOOLS]}"
    )
    names = {tool["name"] for tool in TOOLS}
    assert names == PRE_EXISTING_13 | {"list_targets"}
    assert "resolve_target" not in names
    assert not any("resolve" in name for name in names)


def test_resolving_a_corpus_target(tmp_path):
    index = make_index(tmp_path)
    index.index()
    resolved = index.resolve_target(tid.format_target_id("corpus", "alpha"))
    assert resolved["kind"] == "corpus"
    assert resolved["state"] == "live"
    assert resolved["target_id"] == "gpc://alpha/corpus/alpha"


# ---------------------------------------------------------------------------
# F-4 — the registry is durable before a generation goes live
# ---------------------------------------------------------------------------


def test_a_failed_registry_write_refuses_the_publish(tmp_path, monkeypatch):
    """A registry that cannot be written is not left behind a live generation (F-4)."""
    index = make_index(tmp_path)
    index.index()
    generation_before = layout.read_pointer(index.index_dir)
    registry_before = layout.registry_path(index.index_dir).read_text(
        encoding="utf-8"
    )
    registry_path = layout.registry_path(index.index_dir)
    original = CorpusIndex._atomic_write_json

    def failing(path, data):
        if Path(path) == registry_path:
            raise OSError(28, "No space left on device")
        return original(path, data)

    monkeypatch.setattr(CorpusIndex, "_atomic_write_json", staticmethod(failing))
    stats = index.index(force=True)

    assert stats["published"] is False
    assert stats["refused_reason"] == "registry_write_failed"
    assert stats["generation"] is None
    assert layout.read_pointer(index.index_dir) == generation_before
    assert registry_path.read_text(encoding="utf-8") == registry_before


def test_the_registry_is_written_before_the_generation_is_published(
    tmp_path, monkeypatch
):
    """One recovery story: the ids are durable before they go live (F-4)."""
    index = make_index(tmp_path)
    order: list[str] = []
    original_write = CorpusIndex._atomic_write_json
    original_publish = CorpusIndex._build_and_publish
    registry_path = layout.registry_path(index.index_dir)

    def recording_write(path, data):
        if Path(path) == registry_path:
            order.append("registry")
        return original_write(path, data)

    def recording_publish(self, previous=None):
        order.append("publish")
        return original_publish(self, previous)

    monkeypatch.setattr(
        CorpusIndex, "_atomic_write_json", staticmethod(recording_write)
    )
    monkeypatch.setattr(CorpusIndex, "_build_and_publish", recording_publish)

    assert index.index()["published"] is True
    assert "registry" in order and "publish" in order
    assert order.index("registry") < order.index("publish")


# ---------------------------------------------------------------------------
# F-5 — one accept/refuse rule for a target id's corpus segment
# ---------------------------------------------------------------------------


def test_a_document_record_read_refuses_a_foreign_corpus_id(tmp_path):
    index = make_index(tmp_path)
    index.index()
    handle = next(iter(read_registry(index)["documents"]))

    with pytest.raises(TargetError) as excinfo:
        index.read_document_record(document_id(handle, corpus="beta"))
    assert excinfo.value.code == "target_not_found"


def test_document_sections_refuses_a_foreign_corpus_id(tmp_path):
    index = make_index(tmp_path)
    index.index()
    handle = next(iter(read_registry(index)["documents"]))

    with pytest.raises(TargetError) as excinfo:
        index.document_sections(document_id(handle, corpus="beta"))
    assert excinfo.value.code == "target_not_found"


# ---------------------------------------------------------------------------
# F-8 — a corpus id's handle is the corpus name
# ---------------------------------------------------------------------------


def test_a_corpus_id_whose_handle_is_not_the_corpus_name_is_refused(tmp_path):
    index = make_index(tmp_path)
    index.index()

    with pytest.raises(TargetError) as excinfo:
        index.resolve_target("gpc://alpha/corpus/beta")
    assert excinfo.value.code == "invalid_argument"

    assert index.resolve_target("gpc://alpha/corpus/alpha")["state"] == "live"


# ---------------------------------------------------------------------------
# F-3 — a damaged registry degrades loudly: the build publishes and the run
# says which ids it re-minted, and a file that can still be read keeps what
# it holds instead of being thrown away
# ---------------------------------------------------------------------------


def test_a_malformed_registry_publishes_and_names_the_degradation(tmp_path):
    index = make_index(
        tmp_path, files={"a.md": "# A\n\none\n", "b.md": "# B\n\ntwo\n"}
    )
    index.index()
    registry_path = layout.registry_path(index.index_dir)
    registry_path.write_text("{not json", encoding="utf-8")

    stats = index.index(force=True)

    # A damaged sidecar does not stop a build (the backcompat test pins that).
    assert stats["published"] is True
    # But the run cannot be silent about the ids it re-minted.
    degradation = stats["registry_degradation"]
    assert degradation["reason"] == "malformed"
    assert degradation["handles_recovered"] == 0
    assert degradation["handles_minted"] == 2
    assert any(
        err["file"] == str(registry_path) and "re-minted" in err["error"]
        for err in stats["errors"]
    ), stats["errors"]
    assert read_registry(index)["documents"]


def test_a_damaged_registry_keeps_the_entries_it_could_read(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    kept_handle = "doc-0123456789abcdef"
    layout.registry_path(data_dir).write_text(
        json.dumps(
            {
                "version": 999,
                "documents": {
                    kept_handle: {
                        "path": "/docs/a.md",
                        "aliases": ["/docs/old.md"],
                        "sha256": "0" * 64,
                        "state": "live",
                        "sections": {},
                    },
                    "doc-ffffffffffffffff": "not a mapping",
                },
                "paths": {"/docs/a.md": kept_handle},
                "section_aliases": {},
            }
        ),
        encoding="utf-8",
    )

    registry = TargetRegistry.load(data_dir)

    assert registry.degradation["reason"] == "unsupported_version"
    assert registry.degradation["handles_recovered"] == 1
    assert registry.handle_for_path("/docs/a.md") == kept_handle
    assert registry.document(kept_handle)["aliases"] == ["/docs/old.md"]
    assert registry.document("doc-ffffffffffffffff") is None


def test_a_registry_that_loads_whole_reports_no_degradation(tmp_path):
    index = make_index(tmp_path)
    index.index()

    stats = index.index()

    assert stats["registry_degradation"] is None
    assert stats["errors"] == []
