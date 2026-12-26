"""Reclassification: an assignment-input edit is detected, a label is not (T7).

Criterion 4's first half — "re-indexing updates domain metadata consistently" —
cannot be scored while an authored edit is invisible, and the base detects
change by content hash only (premises §3.4: an unchanged second run makes zero
provider calls, so an override edit changes nothing). Ruling D5 settled the
shape: **detect and reclassify** through a per-record digest of this document's
assignment inputs, not "run with --force".

The digest is `(taxonomy_version, override entry)`: ids are in it because any
change that can alter a stored id must reclassify; labels are not, so a label
typo fix does not reindex a corpus. Both directions are asserted below, and the
second half of criterion 4 — a failed run must not half-write — is asserted too.

Each "run" builds its own ``Searcher``, which is what a CLI invocation does; the
one-``Searcher``-many-runs case (the MCP server indexing on upload) is covered by
``refresh_domain_assigners`` and exercised by the edit test's second run.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from guaipeca import domains, layout
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.search import Searcher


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
        self.fail: set[str] = set()

    def convert(self, path):
        if str(path) in self.fail:
            raise RuntimeError(f"cannot convert {path}")
        return Path(path).read_text(encoding="utf-8")


TAXONOMY = """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:ops.procurement@1
    label: Procurement
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
"""

REPORT = "# Report\n\nintro paragraph\n\n## Budget\n\none thousand\n"


@pytest.fixture
def seam_calls(monkeypatch):
    """Record every provider call, whichever assigner instance makes it.

    The assigner is rebuilt before each run (``refresh_domain_assigners``), so
    counting on one object would count nothing. Patching the class's ``__call__``
    counts the seam itself.
    """
    calls: list[str] = []
    original = domains.DomainAssigner.__call__

    def counting(self, handle, source_path):
        calls.append(source_path)
        return original(self, handle, source_path)

    monkeypatch.setattr(domains.DomainAssigner, "__call__", counting)
    return calls


def deploy(tmp_path, *ids: str, taxonomy: str = TAXONOMY) -> None:
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "a.md").write_text(REPORT, encoding="utf-8")
    (tmp_path / "domains.yaml").write_text(taxonomy, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    write_overrides(tmp_path, *ids)


def write_overrides(tmp_path, *ids: str, version: int = 1) -> None:
    corpus_dir = tmp_path / "data" / "corpora" / "alpha"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(json.dumps(domain_id) for domain_id in ids)
    (corpus_dir / "domains.override.yaml").write_text(
        f"taxonomy_version: {version}\n"
        "documents:\n"
        f'  "{tmp_path / "docs" / "a.md"}":\n'
        f"    domains: [{listed}]\n",
        encoding="utf-8",
    )


def build(tmp_path, converter: StubConverter) -> Searcher:
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(name="alpha", path=str(tmp_path / "docs"), extensions=[".md"])
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    return Searcher(config, embedding_service=StubEmbedder(), converter=converter)


def run(tmp_path, converter: StubConverter | None = None):
    converter = converter or StubConverter()
    searcher = build(tmp_path, converter)
    stats = searcher.index_corpus("alpha")
    return searcher, converter, stats


def metadata_records(index) -> list[dict]:
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert gen_dir is not None
    return json.loads((gen_dir / "metadata.json").read_text(encoding="utf-8"))


def records(index) -> dict[str, dict]:
    gen_dir = layout.live_generation_dir(index.index_dir)
    assert gen_dir is not None
    return json.loads(
        (gen_dir / "document_records.json").read_text(encoding="utf-8")
    )


def only_handle(index) -> str:
    (handle,) = records(index)
    return handle


def chunk_ids(index) -> list[str]:
    return [
        entry["id"] for entry in metadata_records(index)[0]["metadata"]["domains"]
    ]


def read_domains(index):
    return index.read_document_record(
        f"gpc://{index.corpus.name}/document/{only_handle(index)}"
    )["domains"]


# ---------------------------------------------------------------------------
# The edit is detected (red on the base: premises §3.4 makes zero calls)
# ---------------------------------------------------------------------------


def test_an_override_edit_without_a_content_change_reclassifies(
    tmp_path, seam_calls
):
    deploy(tmp_path, "dom:finance@1")
    searcher, _, first = run(tmp_path)
    assert first["files_indexed"] == 1
    assert chunk_ids(searcher.corpora["alpha"]) == ["dom:finance@1"]
    seam_calls.clear()

    # The same Searcher object, then a fresh one: both must see the edit. The
    # first call is the long-lived-process case (MCP server reindex on upload).
    write_overrides(tmp_path, "dom:finance@1", "dom:ops.procurement@1")
    stats = searcher.index_corpus("alpha")

    assert stats["files_indexed"] == 1
    assert stats["files_skipped"] == 0
    assert seam_calls == [str(tmp_path / "docs" / "a.md")]
    index = searcher.corpora["alpha"]
    assert chunk_ids(index) == ["dom:finance@1", "dom:ops.procurement@1"]
    assert [entry["id"] for entry in read_domains(index)] == [
        "dom:finance@1",
        "dom:ops.procurement@1",
    ]


def test_removing_an_assignment_is_detected_too(tmp_path, seam_calls):
    """The digest moves in both directions, not only towards "more domains"."""
    deploy(tmp_path, "dom:finance@1")
    _, _, first = run(tmp_path)
    assert first["files_indexed"] == 1
    seam_calls.clear()

    write_overrides(tmp_path)
    searcher, _, stats = run(tmp_path)

    assert stats["files_indexed"] == 1
    assert stats["files_skipped"] == 0
    assert seam_calls == [str(tmp_path / "docs" / "a.md")]
    index = searcher.corpora["alpha"]
    # An empty authored list is a claim, not an absence (§7.2): the stored list
    # is empty and reported as an empty array, while a document the file does
    # not mention at all is the one reported with the reserved default id.
    assert read_domains(index) == []
    assert metadata_records(index)[0]["metadata"]["domains"] == []


# ---------------------------------------------------------------------------
# …and the digest is not too broad: no gratuitous reindex
# ---------------------------------------------------------------------------


def test_an_identical_second_run_skips_and_calls_nothing(tmp_path, seam_calls):
    deploy(tmp_path, "dom:finance@1")
    _, _, first = run(tmp_path)
    assert first["files_indexed"] == 1
    seam_calls.clear()

    _, _, stats = run(tmp_path)

    assert stats["files_skipped"] == 1
    assert stats["files_indexed"] == 0
    assert seam_calls == []


def test_a_label_only_taxonomy_edit_does_not_reindex(tmp_path, seam_calls):
    deploy(tmp_path, "dom:finance@1")
    _, _, first = run(tmp_path)
    assert first["files_indexed"] == 1
    seam_calls.clear()

    (tmp_path / "domains.yaml").write_text(
        TAXONOMY.replace("label: Finance", "label: Finance and accounting"),
        encoding="utf-8",
    )
    _, _, stats = run(tmp_path)

    assert stats["files_skipped"] == 1
    assert stats["files_indexed"] == 0
    assert seam_calls == []


# ---------------------------------------------------------------------------
# Criterion 4's second half: a failed run does not half-write
# ---------------------------------------------------------------------------


def test_a_failed_reclassification_keeps_the_previous_assignment(tmp_path):
    deploy(tmp_path, "dom:finance@1")
    searcher, converter, first = run(tmp_path)
    assert first["files_indexed"] == 1
    index = searcher.corpora["alpha"]
    stored = records(index)[only_handle(index)]
    assert stored["domains"][0]["id"] == "dom:finance@1"

    write_overrides(tmp_path, "dom:finance@1", "dom:ops.procurement@1")
    converter.fail.add(str(tmp_path / "docs" / "a.md"))
    stats = searcher.index_corpus("alpha")

    assert stats["published"] is True
    assert any(
        error["file"] == str(tmp_path / "docs" / "a.md")
        for error in stats["errors"]
    )

    # The record still describes the chunks the generation still serves: the old
    # assignment with its old fingerprint, not a half-applied new one.
    carried = records(index)[only_handle(index)]
    assert [entry["id"] for entry in carried["domains"]] == ["dom:finance@1"]
    assert carried["assignment_fingerprint"] == stored["assignment_fingerprint"]
    assert chunk_ids(index) == ["dom:finance@1"]
    assert read_domains(index)[0]["id"] == "dom:finance@1"

    # And the next successful run applies the edit.
    converter.fail.clear()
    assert searcher.index_corpus("alpha")["published"] is True
    assert [entry["id"] for entry in read_domains(index)] == [
        "dom:finance@1",
        "dom:ops.procurement@1",
    ]
