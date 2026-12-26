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


def section_aliases(index: CorpusIndex) -> dict[str, str]:
    import json

    return json.loads(
        layout.registry_path(index.index_dir).read_text(encoding="utf-8")
    )["section_aliases"]


def set_section_aliases(index: CorpusIndex, aliases: dict[str, str]) -> None:
    import json

    path = layout.registry_path(index.index_dir)
    registry = json.loads(path.read_text(encoding="utf-8"))
    registry["section_aliases"] = aliases
    path.write_text(json.dumps(registry), encoding="utf-8")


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


# ---------------------------------------------------------------------------
# F-1 — a recycled heading must not be shadowed by a stale alias
# ---------------------------------------------------------------------------


def test_a_re_minted_heading_does_not_shadow_through_a_stale_alias(tmp_path):
    """``## Budget`` -> ``## Spending`` -> a NEW ``## Budget`` (F-1, R1#5).

    The second rename aliases the old Budget handle to Spending because the
    body is unchanged.  When the heading ``## Budget`` comes back as a
    *different* section, the formula re-mints the original string, so the id a
    caller stored for Budget names a current section target again.  Resolving
    it must answer with that current Budget section - ``state: live``,
    ``resolved_via: "id"`` - and never with Spending, whose alias hop is dead.
    """
    index = build(tmp_path, "# Report\n\n## Budget\n\none thousand\n")
    index.index()
    docs = tmp_path / "docs"
    target = doc_target(index, docs / "report.md")
    old_budget = sections(index, target)["Budget"]

    (docs / "report.md").write_text(
        "# Report\n\n## Spending\n\none thousand\n", encoding="utf-8"
    )
    index.index()
    spending = sections(index, target)["Spending"]
    # The rename was body-preserving, so the old id follows it - correctly.
    assert index.resolve_target(old_budget)["target_id"] == spending

    (docs / "report.md").write_text(
        "# Report\n\n## Spending\n\none thousand\n\n## Budget\n\na new body\n",
        encoding="utf-8",
    )
    index.index()
    current = sections(index, target)
    assert current["Budget"] == old_budget  # the formula re-mints the string
    assert current["Spending"] == spending

    resolved = index.resolve_target(old_budget)
    assert resolved["state"] == "live"
    assert resolved["resolved_via"] == "id"
    assert resolved["target_id"] == old_budget
    assert resolved["target_id"] != spending


def test_an_alias_cycle_reports_missing_not_live(tmp_path):
    """A cyclic alias edge never answers live, and never lands on another section.

    adjudicate §3.4 case b: ``## Budget`` -> ``## Finances`` -> ``## Budget``
    with the same body.  The rename back is a body-preserving rename of
    Finances, so ``sec-Finances -> sec-Budget`` is a legitimate alias; the
    reverse edge - whose source is a current handle again - is dead by
    construction and must not be stored, or the two-way cycle makes the
    current Budget id report ``missing``.

    A cycle that still exists at rest (a hand-edited registry) must not answer
    ``live`` either: an id with no current holder reports ``missing`` and its
    descriptor ``target_not_found`` - never a hop to the third, live section.
    """
    index = build(
        tmp_path,
        "# Report\n\n## Budget\n\none thousand\n\n## Travel\n\ntwo thousand\n",
    )
    index.index()
    docs = tmp_path / "docs"
    target = doc_target(index, docs / "report.md")
    initial = sections(index, target)
    budget, travel = initial["Budget"], initial["Travel"]

    (docs / "report.md").write_text(
        "# Report\n\n## Finances\n\none thousand\n\n## Travel\n\ntwo thousand\n",
        encoding="utf-8",
    )
    index.index()
    finances = sections(index, target)["Finances"]
    assert index.resolve_target(budget)["target_id"] == finances

    (docs / "report.md").write_text(
        "# Report\n\n## Budget\n\none thousand\n\n## Travel\n\ntwo thousand\n",
        encoding="utf-8",
    )
    index.index()
    back = sections(index, target)
    assert back["Budget"] == budget
    assert back["Travel"] == travel

    budget_handle = budget.rsplit("/", 1)[1]
    finances_handle = finances.rsplit("/", 1)[1]
    aliases = section_aliases(index)
    assert aliases.get(finances_handle) == budget_handle
    assert budget_handle not in aliases  # no edge from a current handle
    assert aliases.get(finances_handle) != finances_handle

    resolved = index.resolve_target(budget)
    assert resolved["state"] == "live"
    assert resolved["resolved_via"] == "id"
    assert resolved["target_id"] == budget

    # A cycle at rest, between two handles that are not current sections.
    set_section_aliases(
        index,
        {
            "sec-00000000000000aa": "sec-00000000000000bb",
            "sec-00000000000000bb": "sec-00000000000000aa",
        },
    )
    dangling = tid.format_target_id("section", "alpha", "sec-00000000000000aa")
    resolved = index.resolve_target(dangling)
    assert resolved["state"] == "missing"
    assert resolved["target_id"] == dangling
    assert resolved["target_id"] != travel
    fragment = dangling.rsplit("/", 1)[1][4:]
    with pytest.raises(TargetError) as excinfo:
        index.resolve_target(descriptor=f"alpha:{docs / 'report.md'}#{fragment}")
    assert excinfo.value.code == "target_not_found"
