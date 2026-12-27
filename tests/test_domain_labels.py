"""The id to label join, and what a stale stored id does (guaipeca#252, T2).

A label is not stored on an assignment (guaipeca#257 stores the id and its
provenance), so the join is against the taxonomy loaded at process start.
The load-bearing case is the one the issue's wording does not cover: a stored
id the active taxonomy no longer holds is **reported**, with no label, never
refused — one stale assignment must not deny a whole page.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.domains import labels_by_id, load_taxonomy
from guaipeca.search import Searcher

TAXONOMY = """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parent: dom:finance@1
  - id: dom:ops.procurement@1
    label: Procurement
  - id: dom:ops.records-retention@1
    label: Records retention
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
"""

WITHOUT_RETENTION = """
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parent: dom:finance@1
  - id: dom:ops.procurement@1
    label: Procurement
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
"""

OVERRIDE = """
taxonomy_version: 1
documents:
  "%s":
    domains: ["dom:ops.records-retention@1"]
"""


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


# ---------------------------------------------------------------------------
# AC2.1 — the three unit cases
# ---------------------------------------------------------------------------


def test_five_member_taxonomy_returns_five_pairs(tmp_path):
    path = tmp_path / "domains.yaml"
    path.write_text(TAXONOMY, encoding="utf-8")
    mapping = labels_by_id(load_taxonomy(path))
    assert mapping == {
        "dom:finance@1": "Finance",
        "dom:finance.consolidation@1": "Financial consolidation",
        "dom:ops.procurement@1": "Procurement",
        "dom:ops.records-retention@1": "Records retention",
        "dom:unknown@1": "Unclassified",
    }
    assert len(mapping) == 5


def test_no_taxonomy_is_an_empty_map():
    assert labels_by_id(None) == {}


def test_a_removed_member_has_no_entry(tmp_path):
    path = tmp_path / "domains.yaml"
    path.write_text(WITHOUT_RETENTION, encoding="utf-8")
    mapping = labels_by_id(load_taxonomy(path))
    assert "dom:ops.records-retention@1" not in mapping
    assert mapping["dom:unknown@1"] == "Unclassified"


# ---------------------------------------------------------------------------
# AC2.2 — a stored id absent from the active taxonomy: reported, not refused
# ---------------------------------------------------------------------------


def make_deployment(tmp_path, taxonomy: str):
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    document = docs / "report.md"
    document.write_text(
        "# Report\n\nintro\n\n## Retention\n\nkeep it\n", encoding="utf-8"
    )
    (tmp_path / "domains.yaml").write_text(taxonomy, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    override = tmp_path / "data" / "corpora" / "alpha"
    override.mkdir(parents=True, exist_ok=True)
    (override / "domains.override.yaml").write_text(
        OVERRIDE % document, encoding="utf-8"
    )
    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    return Searcher(config, embedding_service=StubEmbedder(),
                    converter=StubConverter()), document


def test_a_stored_id_absent_from_the_taxonomy_is_reported(tmp_path):
    searcher, _ = make_deployment(tmp_path, TAXONOMY)
    searcher.index_corpus("alpha")

    # The taxonomy loses the member the record was classified under. The
    # override would no longer validate against it, so it goes too — the
    # record already carries the assignment.
    (tmp_path / "domains.yaml").write_text(WITHOUT_RETENTION, encoding="utf-8")
    (tmp_path / "data" / "corpora" / "alpha" / "domains.override.yaml").unlink()
    searcher.refresh_domain_assigners()

    payload = searcher.list_targets(query="What are the retention requirements?")

    assert payload["total"] == 1
    assert payload["taxonomy_version"] == 1
    row = payload["targets"][0]
    stored = row["domains"]
    assert len(stored) == 1
    assert set(stored[0]) == {
        "id", "provenance", "confidence", "taxonomy_version", "assigned_at_unix",
    }
    assert stored[0]["id"] == "dom:ops.records-retention@1"
    assert stored[0]["provenance"] == "authored"
    # No label is reachable for that id, so nothing contributes to the match.
    assert row["reasons"] == []
    assert row["score"] == 0.0
    print(payload)
