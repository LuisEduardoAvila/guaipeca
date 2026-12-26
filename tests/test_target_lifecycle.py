"""Mint and the five lifecycle cases (guaipeca#259, T-4, R1#2–R1#7, R1#9).

Every case asserts the registry's handle count before and after, so a "mint a
second handle and hide one" bug fails here rather than passing on an id string
that happens to be stable.

The deletion observable uses **two** files: an emptied corpus is refused by the
empty-scan guard and the deletion would never be recorded (plan §2.5).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from guaipeca import layout
from guaipeca import target_id as tid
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


def build_index(root: Path, name: str = "alpha") -> CorpusIndex:
    root.mkdir(parents=True, exist_ok=True)
    return CorpusIndex(
        corpus=CorpusConfig(name=name, path=str(root), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(root.parent / f"data-{name}")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )


def registry(index: CorpusIndex) -> dict:
    return json.loads(layout.registry_path(index.index_dir).read_text(encoding="utf-8"))


def handle_count(index: CorpusIndex) -> int:
    return len(registry(index)["documents"])


def handle_for_path(index: CorpusIndex, path: Path) -> str:
    handle = registry(index)["paths"].get(str(path))
    assert handle is not None, f"no handle recorded for {path}"
    return handle


def doc_id(index: CorpusIndex, handle: str) -> str:
    return tid.format_target_id("document", index.corpus.name, handle)


REPORT = "# Report\n\nintro\n\n## Budget\n\none thousand\n"


# ---------------------------------------------------------------------------
# R1#2 — the same path mints exactly one handle
# ---------------------------------------------------------------------------


def test_one_path_mints_one_handle_across_forced_and_incremental_runs(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "report.md").write_text(REPORT, encoding="utf-8")
    index = build_index(docs)

    index.index(force=True)
    assert handle_count(index) == 1
    first = handle_for_path(index, docs / "report.md")

    index.index(force=True)
    assert handle_count(index) == 1
    assert handle_for_path(index, docs / "report.md") == first

    index.index()
    assert handle_count(index) == 1
    assert handle_for_path(index, docs / "report.md") == first
    assert index.resolve_target(doc_id(index, first))["state"] == "live"


# ---------------------------------------------------------------------------
# R1#3 — an unchanged move keeps the id, via an alias
# ---------------------------------------------------------------------------


def test_an_unchanged_move_keeps_the_id_and_reports_alias(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "report.md").write_text(REPORT, encoding="utf-8")
    index = build_index(docs)
    index.index()
    handle = handle_for_path(index, docs / "report.md")
    assert handle_count(index) == 1

    moved = docs / "moved" / "report.md"
    moved.parent.mkdir()
    (docs / "report.md").rename(moved)
    index.index()

    assert handle_count(index) == 1
    resolved = index.resolve_target(doc_id(index, handle))
    assert resolved["target_id"] == doc_id(index, handle)
    assert resolved["state"] == "live"
    assert resolved["resolved_via"] == "alias"
    assert handle_for_path(index, moved) == handle


# ---------------------------------------------------------------------------
# R1#4 — content change breaks continuity; an in-place edit does not
# ---------------------------------------------------------------------------


def test_an_in_place_edit_is_stale_before_reindex_and_live_after(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "report.md").write_text(REPORT, encoding="utf-8")
    index = build_index(docs)
    index.index()
    handle = handle_for_path(index, docs / "report.md")

    (docs / "report.md").write_text(REPORT + "\nextra paragraph\n", encoding="utf-8")

    before = index.resolve_target(doc_id(index, handle))
    assert before["target_id"] == doc_id(index, handle)
    assert before["state"] == "stale"

    index.index()
    after = index.resolve_target(doc_id(index, handle))
    assert after["target_id"] == doc_id(index, handle)
    assert after["state"] == "live"
    assert handle_count(index) == 1


def test_a_copy_mints_its_own_handle_and_the_original_keeps_its_own(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "report.md").write_text(REPORT, encoding="utf-8")
    index = build_index(docs)
    index.index()
    original = handle_for_path(index, docs / "report.md")

    (docs / "copy.md").write_text(REPORT, encoding="utf-8")
    index.index()

    assert handle_count(index) == 2
    copied = handle_for_path(index, docs / "copy.md")
    assert copied != original
    assert handle_for_path(index, docs / "report.md") == original
    # The old id does not address the copy.
    assert index.resolve_target(doc_id(index, original))["state"] == "live"
    assert index.resolve_target(doc_id(index, copied))["state"] == "live"


def test_a_move_whose_bytes_also_changed_mints_a_new_handle(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "report.md").write_text(REPORT, encoding="utf-8")
    index = build_index(docs)
    index.index()
    old_handle = handle_for_path(index, docs / "report.md")

    moved = docs / "moved" / "report.md"
    moved.parent.mkdir()
    moved.write_text("# Report\n\ndifferent bytes entirely\n", encoding="utf-8")
    (docs / "report.md").unlink()
    index.index()

    assert handle_count(index) == 2
    new_handle = handle_for_path(index, moved)
    assert new_handle != old_handle
    # The old id does not address the new bytes.
    assert index.resolve_target(doc_id(index, old_handle))["state"] == "missing"


# ---------------------------------------------------------------------------
# R1#6 — a cross-corpus move leaves the source missing and mints in the target
# ---------------------------------------------------------------------------


def test_a_cross_corpus_move_leaves_the_source_missing(tmp_path):
    source_docs = tmp_path / "source" / "docs"
    dest_docs = tmp_path / "dest" / "docs"
    source_docs.mkdir(parents=True)
    dest_docs.mkdir(parents=True)
    (source_docs / "report.md").write_text(REPORT, encoding="utf-8")
    # A companion file keeps the source corpus from being emptied by the move:
    # an emptied corpus is refused by the empty-scan guard (plan §2.5).
    (source_docs / "companion.md").write_text("# C\n\nstays put\n", encoding="utf-8")

    source = build_index(source_docs, name="source")
    destination = build_index(dest_docs, name="dest")
    source.index()
    old_handle = handle_for_path(source, source_docs / "report.md")

    (source_docs / "report.md").rename(dest_docs / "report.md")
    source.index()
    destination.index()

    assert source.resolve_target(doc_id(source, old_handle))["state"] == "missing"
    new_handle = handle_for_path(destination, dest_docs / "report.md")
    assert new_handle != old_handle
    assert destination.resolve_target(doc_id(destination, new_handle))["state"] == "live"


# ---------------------------------------------------------------------------
# R1#7 — a deleted source is missing, keeps its handle, and comes back
# ---------------------------------------------------------------------------


def _two_file_index(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text(REPORT, encoding="utf-8")
    (docs / "b.md").write_text("# B\n\nthe companion file\n", encoding="utf-8")
    index = build_index(docs)
    index.index()
    return index, docs


def test_a_deleted_source_is_missing_and_keeps_its_entry(tmp_path):
    index, docs = _two_file_index(tmp_path)
    deleted = handle_for_path(index, docs / "a.md")
    assert handle_count(index) == 2

    (docs / "a.md").unlink()
    stats = index.index()

    assert stats["published"] is True
    assert handle_count(index) == 2
    resolved = index.resolve_target(doc_id(index, deleted))
    assert resolved["target_id"] == doc_id(index, deleted)
    assert resolved["state"] == "missing"
    assert resolved["resolved_via"] == "id"
    # The entry is reserved rather than retired.
    entry = registry(index)["documents"][deleted]
    assert entry["state"] == "missing"
    assert entry["path"] == str(docs / "a.md")


def test_a_deleted_source_comes_back_live_at_the_same_path(tmp_path):
    index, docs = _two_file_index(tmp_path)
    handle = handle_for_path(index, docs / "a.md")
    (docs / "a.md").unlink()
    index.index()
    assert index.resolve_target(doc_id(index, handle))["state"] == "missing"

    (docs / "a.md").write_text(REPORT, encoding="utf-8")
    index.index()

    resolved = index.resolve_target(doc_id(index, handle))
    assert resolved["target_id"] == doc_id(index, handle)
    assert resolved["state"] == "live"
    assert handle_count(index) == 2


def test_a_deleted_source_comes_back_live_by_alias_at_another_path(tmp_path):
    index, docs = _two_file_index(tmp_path)
    handle = handle_for_path(index, docs / "a.md")
    (docs / "a.md").unlink()
    index.index()

    restored = docs / "restored" / "a.md"
    restored.parent.mkdir()
    restored.write_text(REPORT, encoding="utf-8")
    index.index()

    resolved = index.resolve_target(doc_id(index, handle))
    assert resolved["target_id"] == doc_id(index, handle)
    assert resolved["state"] == "live"
    assert resolved["resolved_via"] == "alias"
    assert handle_count(index) == 2
    assert handle_for_path(index, restored) == handle


# ---------------------------------------------------------------------------
# R1#9 — the registry survives a generation replacement
# ---------------------------------------------------------------------------


def test_every_live_id_survives_a_forced_rebuild(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text(REPORT, encoding="utf-8")
    (docs / "b.md").write_text("# B\n\nsecond\n", encoding="utf-8")
    index = build_index(docs)
    index.index()

    handles = sorted(registry(index)["documents"])
    generation_before = layout.read_pointer(index.index_dir)
    index.index(force=True)

    assert layout.read_pointer(index.index_dir) != generation_before
    assert sorted(registry(index)["documents"]) == handles
    for handle in handles:
        resolved = index.resolve_target(doc_id(index, handle))
        assert resolved["state"] == "live"
        assert resolved["target_id"] == doc_id(index, handle)
    for gen_dir in layout.list_generations(index.index_dir):
        assert not (gen_dir / layout.REGISTRY_FILENAME).exists()
