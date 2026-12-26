"""Legacy compatibility: an index built before this change still loads (T-7, R2#4).

The pre-change shape is produced by downgrading a real index: delete the
registry and the document records the change adds, and blank every chunk's
``metadata`` back to ``{}``.  That is exactly the shape ``metadata.json`` had at
the pin, and it is the shape the loader's defaults exist for.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from guaipeca import layout
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex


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


REPORT = "# Report\n\nintro\n\n## Budget\n\none thousand\n"


def build(tmp_path: Path, files: dict[str, str] | None = None) -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for filename, text in (files or {"a.md": REPORT}).items():
        (docs / filename).write_text(text, encoding="utf-8")
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )


def fresh_view(tmp_path: Path) -> CorpusIndex:
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(tmp_path / "docs"), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )


def downgrade(index: CorpusIndex) -> None:
    """Strip everything this change adds, leaving the pin's shape."""
    layout.registry_path(index.index_dir).unlink(missing_ok=True)
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert gen_dir is not None
    (gen_dir / "document_records.json").unlink(missing_ok=True)
    metadata = json.loads((gen_dir / "metadata.json").read_text(encoding="utf-8"))
    for record in metadata:
        record["metadata"] = {}
    (gen_dir / "metadata.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )


def test_a_pre_change_index_loads_without_error(tmp_path):
    index = build(tmp_path)
    index.index()
    downgrade(index)

    legacy = fresh_view(tmp_path)
    documents = legacy.list_documents()
    assert [doc["filename"] for doc in documents] == ["a.md"]
    # The loader's defaults still apply: an empty metadata dict on every chunk.
    assert legacy._chunks
    assert all(chunk.metadata == {} for chunk in legacy._chunks)


def test_a_chunk_record_without_the_new_fields_uses_the_loader_defaults(tmp_path):
    index = build(tmp_path)
    index.index()
    gen_dir = layout.live_generation_dir(index.index_dir)
    metadata = json.loads((gen_dir / "metadata.json").read_text(encoding="utf-8"))
    for record in metadata:
        record.pop("metadata", None)
        record.pop("heading_path", None)
        record.pop("section_id", None)
    (gen_dir / "metadata.json").write_text(
        json.dumps(metadata, indent=2), encoding="utf-8"
    )
    layout.registry_path(index.index_dir).unlink(missing_ok=True)

    legacy = fresh_view(tmp_path)
    assert legacy.list_documents()
    assert all(chunk.metadata == {} for chunk in legacy._chunks)
    assert all(chunk.heading_path == [] for chunk in legacy._chunks)
    assert all(chunk.section_id == "" for chunk in legacy._chunks)


def test_a_reindex_of_a_pre_change_index_populates_registry_and_records(tmp_path):
    """R2#4's second half on the default path: a plain ``index``, no ``--force``.

    ``incremental`` defaults to True, so this is what a bare ``guaipeca index``
    runs: both files are recognised by hash and skipped, and the previous
    generation has no record to carry forward. Before the fix the run published
    the registry with every handle and an empty ``document_records.json``.
    """
    texts = {"a.md": REPORT, "b.md": "# B\n\nsecond\n"}
    index = build(tmp_path, texts)
    index.index()
    downgrade(index)
    assert not layout.registry_path(index.index_dir).exists()

    stats = index.index()
    assert stats["published"] is True
    assert stats["files_skipped"] == 2

    registry = json.loads(
        layout.registry_path(index.index_dir).read_text(encoding="utf-8")
    )
    assert len(registry["documents"]) == 2
    assert all(entry["state"] == "live" for entry in registry["documents"].values())

    gen_dir = layout.live_generation_dir(index.index_dir)
    records = json.loads((gen_dir / "document_records.json").read_text(encoding="utf-8"))
    assert set(records) == set(registry["documents"])

    # Every document reads back, with the converted text - not a reassembly of
    # chunk texts, which drops the heading line and the trailing newline.
    chunk_counts = {"a.md": 2, "b.md": 1}
    for handle in registry["documents"]:
        record = index.read_document_record(f"gpc://alpha/document/{handle}")
        filename = Path(record["source_path"]).name
        assert record["text"] == texts[filename]
        assert record["char_count"] == len(texts[filename])
        assert record["chunk_count"] == chunk_counts[filename]
        assert record["state"] == "live"
        resolved = index.resolve_target(f"gpc://alpha/document/{handle}")
        assert resolved["state"] == "live"


def test_a_forced_reindex_of_a_pre_change_index_also_populates_records(tmp_path):
    """``--force`` rebuilds the generation and its records from the sources."""
    index = build(tmp_path, {"a.md": REPORT, "b.md": "# B\n\nsecond\n"})
    index.index()
    downgrade(index)

    stats = index.index(force=True)
    assert stats["published"] is True
    assert stats["files_skipped"] == 0

    registry = json.loads(
        layout.registry_path(index.index_dir).read_text(encoding="utf-8")
    )
    gen_dir = layout.live_generation_dir(index.index_dir)
    records = json.loads((gen_dir / "document_records.json").read_text(encoding="utf-8"))
    assert set(records) == set(registry["documents"])
    assert all(records[handle]["text"].startswith("#") for handle in records)


def test_a_newer_registry_beside_an_older_generation_degrades(tmp_path):
    index = build(tmp_path)
    index.index()

    # A registry from a hypothetical newer build must not stop the corpus loading.
    layout.registry_path(index.index_dir).write_text(
        json.dumps({"version": 999, "documents": {"doc-x": {}}}), encoding="utf-8"
    )

    legacy = fresh_view(tmp_path)
    assert legacy.list_documents()
    assert legacy.resolve_target("gpc://alpha/document/doc-0123456789abcdef")["state"] == "missing"
    # And a build still runs, rewriting the registry in the supported format.
    assert legacy.index(force=True)["published"] is True
    registry = json.loads(
        layout.registry_path(legacy.index_dir).read_text(encoding="utf-8")
    )
    assert registry["version"] == 1
    assert registry["documents"]


def test_a_malformed_registry_degrades(tmp_path):
    index = build(tmp_path)
    index.index()
    layout.registry_path(index.index_dir).write_text("{not json", encoding="utf-8")

    legacy = fresh_view(tmp_path)
    assert legacy.list_documents()
    assert legacy.resolve_target("gpc://alpha/document/doc-0123456789abcdef")["state"] == "missing"
