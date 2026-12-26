"""Section handles (guaipeca#259, T-9, R1#8).

A section target is ``sha256(<document handle> + ":" + <## heading>)[:16]``.
Because the document handle replaces the path it survives a move; a heading
rename yields a new handle and is aliased only when the section body, with the
``##`` heading line excluded, is unchanged.  The strip basis is asserted
directly: the chunk text *starts* with the heading line, so full-text equality
would always differ after a rename.
"""

from __future__ import annotations

import hashlib

import numpy as np
import pytest

from guaipeca import layout
from guaipeca import target_id as tid
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex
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
    def convert(self, path):
        with open(path, encoding="utf-8") as handle:
            return handle.read()


DOC = "# Report\n\n## Budget\n\none thousand\n\n## Travel\n\ntwo thousand\n"


def build(tmp_path, text=DOC) -> CorpusIndex:
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "report.md").write_text(text, encoding="utf-8")
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
        converter=StubConverter(),
    )


def handle_for(index: CorpusIndex, path) -> str:
    import json

    registry = json.loads(
        layout.registry_path(index.index_dir).read_text(encoding="utf-8")
    )
    return registry["paths"][str(path)]


def sections(index: CorpusIndex, target_id: str) -> dict[str, str]:
    return {
        item["heading"]: item["target_id"]
        for item in index.document_sections(target_id)
    }


def doc_target(index: CorpusIndex, path) -> str:
    handle = handle_for(index, path)
    return tid.format_target_id("document", index.corpus.name, handle)


# ---------------------------------------------------------------------------
# The formula
# ---------------------------------------------------------------------------


def test_the_section_id_is_the_documented_formula(tmp_path):
    index = build(tmp_path)
    index.index()
    target = doc_target(index, tmp_path / "docs" / "report.md")
    handle = target.rsplit("/", 1)[1]

    found = sections(index, target)
    assert set(found) == {"Budget", "Travel"}
    for heading, section_id in found.items():
        digest = hashlib.sha256((handle + ":" + heading).encode()).hexdigest()[:16]
        assert section_id == f"gpc://alpha/section/sec-{digest}"


def test_the_section_id_survives_a_file_move(tmp_path):
    index = build(tmp_path)
    index.index()
    docs = tmp_path / "docs"
    target = doc_target(index, docs / "report.md")
    before = sections(index, target)

    moved = docs / "moved" / "report.md"
    moved.parent.mkdir()
    (docs / "report.md").rename(moved)
    index.index()

    after = sections(index, target)
    assert after == before
    assert index.resolve_target(before["Budget"])["state"] == "live"


# ---------------------------------------------------------------------------
# Rename: a new handle, an alias only when the stripped body is unchanged
# ---------------------------------------------------------------------------


def test_a_heading_rename_replaces_the_section_id(tmp_path):
    index = build(tmp_path, "# Report\n\n## Budget\n\none thousand\n")
    index.index()
    docs = tmp_path / "docs"
    target = doc_target(index, docs / "report.md")
    before = sections(index, target)["Budget"]

    (docs / "report.md").write_text(
        "# Report\n\n## Finances\n\none thousand\n", encoding="utf-8"
    )
    index.index()

    after = sections(index, target)["Finances"]
    assert after != before


def test_a_rename_with_an_unchanged_body_is_aliased(tmp_path):
    index = build(tmp_path, "# Report\n\n## Budget\n\none thousand\n")
    index.index()
    docs = tmp_path / "docs"
    target = doc_target(index, docs / "report.md")
    old_section = sections(index, target)["Budget"]

    # The strip basis is real: the stored chunk text starts with the heading
    # line, so full text necessarily differs after a rename.
    index.list_documents()
    old_texts = {c.text for c in index._chunks if c.heading == "Budget"}
    assert old_texts and all(text.startswith("## Budget") for text in old_texts)

    (docs / "report.md").write_text(
        "# Report\n\n## Finances\n\none thousand\n", encoding="utf-8"
    )
    index.index()
    new_section = sections(index, target)["Finances"]

    stripped_old = {text.split("\n", 1)[1].strip() for text in old_texts}
    new_texts = {c.text for c in index._chunks if c.heading == "Finances"}
    stripped_new = {text.split("\n", 1)[1].strip() for text in new_texts}
    assert stripped_old == stripped_new

    resolved = index.resolve_target(old_section)
    assert resolved["target_id"] == new_section
    assert resolved["resolved_via"] == "alias"
    assert resolved["state"] == "live"


def test_a_rename_with_a_changed_body_is_not_aliased(tmp_path):
    index = build(tmp_path, "# Report\n\n## Budget\n\none thousand\n")
    index.index()
    docs = tmp_path / "docs"
    target = doc_target(index, docs / "report.md")
    old_section = sections(index, target)["Budget"]

    (docs / "report.md").write_text(
        "# Report\n\n## Finances\n\ncompletely different body\n", encoding="utf-8"
    )
    index.index()

    resolved = index.resolve_target(old_section)
    assert resolved["state"] == "missing"
    assert resolved["resolved_via"] == "id"
    source = str(docs / "report.md")
    fragment = old_section.rsplit("/", 1)[1]
    with pytest.raises(TargetError) as excinfo:
        index.resolve_target(descriptor=f"alpha:{source}#{fragment[4:]}")
    assert excinfo.value.code == "target_not_found"


# ---------------------------------------------------------------------------
# Duplicate ## headings mint no section target
# ---------------------------------------------------------------------------


def test_a_duplicate_heading_yields_no_section_target(tmp_path):
    text = "# Doc\n\n## Budget\n\none\n\n## Budget\n\ntwo\n"
    index = build(tmp_path, text)
    index.index()
    target = doc_target(index, tmp_path / "docs" / "report.md")

    assert sections(index, target) == {}

    handle = target.rsplit("/", 1)[1]
    would_be = tid.section_handle(handle, "Budget").split("-", 1)[1]
    with pytest.raises(TargetError) as excinfo:
        index.resolve_target(
            descriptor=f"alpha:{tmp_path / 'docs' / 'report.md'}#{would_be}"
        )
    assert excinfo.value.code == "target_not_found"
