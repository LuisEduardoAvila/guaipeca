"""Document record: write, zero-chunk case, read without conversion (T-5, T-6).

The read answers from what the last index run recorded — no conversion, no
filesystem check — which is what makes R2#1 satisfiable after the source is
deleted and R1#7's ``target_not_found`` gate apply only once a run has recorded
``missing``.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from guaipeca import layout
from guaipeca import target_id as tid
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.index import CorpusIndex
from guaipeca.search import Searcher
from guaipeca.targets import TargetError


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
    def __init__(self):
        self.fail = False

    def convert(self, path):
        if self.fail:
            raise RuntimeError("the read path must not convert")
        return Path(path).read_text(encoding="utf-8")


REPORT = "# Report\n\nintro paragraph\n\n## Budget\n\none thousand\n\n## Travel\n\ntwo thousand\n"


def build(tmp_path: Path, files: dict[str, str], name: str = "alpha"):
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for filename, text in files.items():
        path = docs / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    converter = StubConverter()
    index = CorpusIndex(
        corpus=CorpusConfig(name=name, path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=converter,
    )
    return index, docs, converter


def registry(index: CorpusIndex) -> dict:
    return json.loads(layout.registry_path(index.index_dir).read_text(encoding="utf-8"))


def record_file(index: CorpusIndex) -> Path:
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert gen_dir is not None
    return gen_dir / "document_records.json"


def handle_for(index: CorpusIndex, path: Path) -> str:
    return registry(index)["paths"][str(path)]


def doc_id(index: CorpusIndex, handle: str) -> str:
    return tid.format_target_id("document", index.corpus.name, handle)


# ---------------------------------------------------------------------------
# T-5 — the record is written in the per-file pass
# ---------------------------------------------------------------------------


def test_every_document_has_a_record_with_the_issue_fields(tmp_path):
    index, docs, _ = build(tmp_path, {"a.md": REPORT})
    index.index()

    tracked = {doc["source_path"] for doc in index.list_documents()}
    assert tracked == {str(docs / "a.md")}

    records = json.loads(record_file(index).read_text(encoding="utf-8"))
    assert len(records) == 1
    handle = handle_for(index, docs / "a.md")
    record = records[handle]

    for field in (
        "handle", "source_path", "aliases", "sha256", "text",
        "char_count", "chunk_count", "state", "indexed_at",
    ):
        assert field in record, field
    assert record["handle"] == handle
    assert record["source_path"] == str(docs / "a.md")
    assert record["state"] == "live"
    assert record["sha256"] == record["sha256"].lower()
    assert len(record["sha256"]) == 64


def test_the_stored_text_is_the_converted_body_not_a_chunk_join(tmp_path):
    index, docs, converter = build(tmp_path, {"a.md": REPORT})
    index.index()

    handle = handle_for(index, docs / "a.md")
    record = json.loads(record_file(index).read_text(encoding="utf-8"))[handle]
    assert record["text"] == converter.convert(docs / "a.md")
    assert record["char_count"] == len(record["text"])


def test_a_zero_chunk_document_has_a_record_and_a_handle(tmp_path):
    index, docs, _ = build(tmp_path, {"empty.md": ""})
    stats = index.index()

    assert stats["published"] is True
    assert stats["chunks_created"] == 0
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert json.loads((gen_dir / "metadata.json").read_text(encoding="utf-8")) == []

    handle = handle_for(index, docs / "empty.md")
    record = json.loads(record_file(index).read_text(encoding="utf-8"))[handle]
    assert record["text"] == ""
    assert record["char_count"] == 0
    assert record["chunk_count"] == 0

    resolved = index.resolve_target(doc_id(index, handle))
    assert resolved["state"] == "live"


def test_the_record_is_generation_scoped_and_the_handle_is_not(tmp_path):
    index, docs, _ = build(tmp_path, {"a.md": REPORT})
    index.index()
    handle = handle_for(index, docs / "a.md")
    first_generation = layout.read_pointer(index.index_dir)

    index.index(force=True)

    second_generation = layout.read_pointer(index.index_dir)
    assert second_generation != first_generation
    assert handle_for(index, docs / "a.md") == handle
    assert len(registry(index)["documents"]) == 1
    new_records = json.loads(record_file(index).read_text(encoding="utf-8"))
    assert new_records[handle]["handle"] == handle
    assert new_records[handle]["text"] == REPORT


def test_the_record_has_one_write_site():
    source = Path("src/guaipeca/index.py").read_text(encoding="utf-8")
    assert source.count('staging / "document_records.json"') == 1


# ---------------------------------------------------------------------------
# T-6 — the read does not convert and does not look at the filesystem
# ---------------------------------------------------------------------------


def test_the_record_reads_after_the_source_is_deleted_without_reindex(tmp_path):
    index, docs, _ = build(tmp_path, {"a.md": REPORT})
    index.index()
    handle = handle_for(index, docs / "a.md")
    stored = json.loads(record_file(index).read_text(encoding="utf-8"))[handle]

    (docs / "a.md").unlink()
    assert not (docs / "a.md").exists()

    record = index.read_document_record(doc_id(index, handle))
    assert record["text"] == stored["text"]
    assert record["text"] == REPORT
    assert record["char_count"] == stored["char_count"] == len(REPORT)
    assert record["state"] == "live"
    assert record["source_path"] == str(docs / "a.md")


def test_the_record_read_does_not_call_the_converter(tmp_path):
    index, docs, converter = build(tmp_path, {"a.md": REPORT})
    index.index()
    handle = handle_for(index, docs / "a.md")
    (docs / "a.md").unlink()

    converter.fail = True
    record = index.read_document_record(doc_id(index, handle))
    assert record["text"] == REPORT
    assert record["char_count"] == len(REPORT)


def test_the_read_fails_target_not_found_after_a_run_records_missing(tmp_path):
    index, docs, _ = build(
        tmp_path,
        {"a.md": REPORT, "b.md": "# B\n\ncompanion\n"},
    )
    index.index()
    handle = handle_for(index, docs / "a.md")

    (docs / "a.md").unlink()
    assert index.index()["published"] is True

    assert registry(index)["documents"][handle]["state"] == "missing"
    with pytest.raises(TargetError) as excinfo:
        index.read_document_record(doc_id(index, handle))
    assert excinfo.value.code == "target_not_found"
    # Resolution still answers with the state rather than raising.
    assert index.resolve_target(doc_id(index, handle))["state"] == "missing"


def test_a_fresh_object_reads_the_same_record(tmp_path):
    index, docs, _ = build(tmp_path, {"a.md": REPORT})
    index.index()
    handle = handle_for(index, docs / "a.md")
    first = index.read_document_record(doc_id(index, handle))

    second_index = CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )
    second = second_index.read_document_record(doc_id(index, handle))

    for field in (
        "text", "source_path", "sha256", "handle", "chunk_count", "char_count"
    ):
        assert second[field] == first[field], field


def test_searcher_get_document_still_returns_none_when_the_file_is_gone(tmp_path):
    index, docs, converter = build(tmp_path, {"a.md": REPORT})
    index.index()

    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
    )
    searcher = Searcher(config, embedding_service=StubEmbedder(), converter=converter)

    (docs / "a.md").unlink()
    assert searcher.get_document("alpha", str(docs / "a.md")) is None


# ---------------------------------------------------------------------------
# F-2 — a failed re-index must not advance the document to ``live``
# ---------------------------------------------------------------------------


def test_a_failed_conversion_after_an_edit_stays_stale_and_serves_the_old_text(
    tmp_path,
):
    """The scan hash is committed only for a file the run finished (F-2).

    The scan pre-pass runs before the per-file loop, so writing the new sha256
    there would mark a file indexed that the loop then skips on a conversion
    failure: the document would turn ``stale`` -> ``live`` while the previous
    version's chunks and record are what the generation still serves.
    """
    index, docs, converter = build(
        tmp_path, {"a.md": REPORT, "b.md": "# B\n\ncompanion\n"}
    )
    index.index()
    handle = handle_for(index, docs / "a.md")
    old_record = index.read_document_record(doc_id(index, handle))
    old_sha = registry(index)["documents"][handle]["sha256"]

    (docs / "a.md").write_text(REPORT + "\n## Extra\n\nmore\n", encoding="utf-8")
    converter.fail = True
    stats = index.index()
    assert any(error["file"] == str(docs / "a.md") for error in stats["errors"])

    # The hash the registry holds is still the one it last indexed, so the
    # document is stale, not live, and the served text is the previous version.
    assert registry(index)["documents"][handle]["sha256"] == old_sha
    assert index.resolve_target(doc_id(index, handle))["state"] == "stale"
    read = index.read_document_record(doc_id(index, handle))
    assert read["text"] == old_record["text"]
    assert read["sha256"] == old_sha

    # A successful run catches up: the same id is live again with the new text.
    converter.fail = False
    assert index.index()["published"] is True
    assert index.resolve_target(doc_id(index, handle))["state"] == "live"
    assert index.read_document_record(doc_id(index, handle))["text"] != read["text"]


# ---------------------------------------------------------------------------
# F-6 — resolution and the record read agree on an id with no record
# ---------------------------------------------------------------------------


def test_a_live_entry_with_no_record_is_missing_not_live(tmp_path):
    """``live`` in the registry with no record in the live generation (F-6).

    The note folds "no record exists" into ``missing`` and says so
    deliberately (``note:363-368``), so resolution must not report ``live``
    for the same id ``read_document_record`` refuses. The state is produced by
    a registry/generation divergence, simulated here by dropping the record.
    """
    index, docs, _ = build(tmp_path, {"a.md": REPORT})
    index.index()
    handle = handle_for(index, docs / "a.md")
    assert index.resolve_target(doc_id(index, handle))["state"] == "live"

    record_path = record_file(index)
    stored = json.loads(record_path.read_text(encoding="utf-8"))
    stored.pop(handle)
    record_path.write_text(json.dumps(stored), encoding="utf-8")

    assert registry(index)["documents"][handle]["state"] == "live"
    resolved = index.resolve_target(doc_id(index, handle))
    assert resolved["state"] == "missing"
    assert resolved["target_id"] == doc_id(index, handle)
    with pytest.raises(TargetError) as excinfo:
        index.read_document_record(doc_id(index, handle))
    assert excinfo.value.code == "target_not_found"


# ---------------------------------------------------------------------------
# F-11 — the one-time record backfill is attempted once per content
# ---------------------------------------------------------------------------


def test_a_failed_backfill_is_attempted_once_for_unchanged_content(tmp_path):
    """An unconvertible file is not re-converted on every incremental run (F-11).

    The backfill exists because a generation built before records existed holds
    hashes but no records. When its conversion fails the file is unchanged, so
    the next run takes the same skip branch; the failure is remembered against
    the content it failed for, so the retry waits for the file to change.
    """
    index, docs, converter = build(
        tmp_path, {"a.md": REPORT, "b.md": "# B\n\ncompanion\n"}
    )
    index.index()
    handle = handle_for(index, docs / "a.md")

    record_path = record_file(index)
    stored = json.loads(record_path.read_text(encoding="utf-8"))
    stored.pop(handle)
    record_path.write_text(json.dumps(stored), encoding="utf-8")

    calls: list[str] = []
    real_convert = converter.convert

    def counting_convert(path):
        calls.append(str(path))
        return real_convert(path)

    converter.convert = counting_convert
    converter.fail = True

    first = index.index()
    assert calls == [str(docs / "a.md")]
    assert any(error["file"] == str(docs / "a.md") for error in first["errors"])
    assert registry(index)["documents"][handle]["backfill_failure"]["sha256"]

    second = index.index()
    assert calls == [str(docs / "a.md")], "unchanged content must not be retried"
    assert any(error["file"] == str(docs / "a.md") for error in second["errors"])

    # Changing the file makes it a normal re-index, which succeeds and clears
    # the remembered failure.
    converter.fail = False
    (docs / "a.md").write_text(REPORT + "\n\nchanged\n", encoding="utf-8")
    assert index.index()["published"] is True
    assert "backfill_failure" not in registry(index)["documents"][handle]
    assert index.read_document_record(doc_id(index, handle))["text"].endswith(
        "changed\n"
    )
