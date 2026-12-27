"""Ranked ``list_targets``: the label join, one embed per call, BM25 ties (T3/T4).

The two embedding counters are the point of the file: a per-label or
per-candidate embed passes a plausibility check and fails these. The cosine
half runs the real local model, because a stub would only assert the arithmetic
the plan already measured; the counters use a stub so the batch sizes are
readable.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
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

WITHOUT_RETENTION = TAXONOMY.replace(
    "  - id: dom:ops.records-retention@1\n    label: Records retention\n", ""
)

WITHOUT_PROCUREMENT = TAXONOMY.replace(
    "  - id: dom:ops.procurement@1\n    label: Procurement\n", ""
)

QUESTION = "What are the retention requirements for customer records?"


class CountingEmbedder:
    """Counts the calls the plan's AC3.2/AC3.3 count, and captures batches."""

    dimensions = 8
    model_name = "stub"
    preprocess = False

    def __init__(self):
        self.batches: list[list[str]] = []
        self.queries: list[str] = []

    def embed(self, texts):
        self.batches.append(list(texts))
        return np.ones((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        self.queries.append(text)
        return np.ones(8, dtype=np.float32)

    def clear_cache(self):
        pass


class StubConverter:
    def convert(self, path):
        return Path(path).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def real_embedder():
    from guaipeca.embedding import EmbeddingService

    return EmbeddingService(
        model_name="all-MiniLM-L6-v2",
        cache_dir=os.path.expanduser("~/.guaipeca/models"),
        dimensions=384,
    )


def deployment(tmp_path, files, overrides, *, taxonomy=TAXONOMY, embedder=None):
    """A corpus with a taxonomy and one authored assignment per named file."""
    docs = tmp_path / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    for filename, text in files.items():
        (docs / filename).write_text(text, encoding="utf-8")
    (tmp_path / "domains.yaml").write_text(taxonomy, encoding="utf-8")
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    override_dir = tmp_path / "data" / "corpora" / "alpha"
    override_dir.mkdir(parents=True, exist_ok=True)
    lines = ["taxonomy_version: 1", "documents:"]
    for filename, ids in overrides.items():
        rendered = ", ".join(f'"{domain_id}"' for domain_id in ids)
        lines.append(f'  "{docs / filename}":')
        lines.append(f"    domains: [{rendered}]")
    (override_dir / "domains.override.yaml").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    config = GuaipecaConfig(
        corpora=[CorpusConfig(name="alpha", path=str(docs), extensions=[".md"])],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    embedder = embedder or CountingEmbedder()
    searcher = Searcher(config, embedding_service=embedder,
                        converter=StubConverter())
    searcher.index_corpus("alpha")
    return searcher, embedder


LABELLED = {
    "retention.md": "# Retention\n\nrecords retention schedule\n",
    "consolidation.md": "# Close\n\nquarterly close\n",
    "finance.md": "# Finance\n\nledger\n",
    "procurement.md": "# Vendors\n\nonboarding\n",
    "plain.md": "# Plain\n\nnothing\n",
}
LABELLED_OVERRIDES = {
    "retention.md": ["dom:ops.records-retention@1"],
    "consolidation.md": ["dom:finance.consolidation@1"],
    "finance.md": ["dom:finance@1"],
    "procurement.md": ["dom:ops.procurement@1"],
}


# ---------------------------------------------------------------------------
# AC3.1 — the measured cosine separates the retention label
# ---------------------------------------------------------------------------


def test_cosine_ranks_the_retention_label(tmp_path, real_embedder):
    searcher, _ = deployment(
        tmp_path, LABELLED, LABELLED_OVERRIDES, embedder=real_embedder
    )
    payload = searcher.list_targets(query=QUESTION)

    pairs = [
        (round(row["score"], 4), row["reasons"][0]["label"] if row["reasons"] else None)
        for row in payload["targets"]
    ]
    print("ordered:", pairs)

    top = payload["targets"][0]
    assert top["reasons"][0]["label"] == "Records retention"
    assert top["score"] >= 0.70
    assert payload["targets"][1]["score"] <= top["score"] - 0.3
    assert top["score"] == top["reasons"][0]["score"]


# ---------------------------------------------------------------------------
# AC3.2 — one query embed per call, one label batch per taxonomy refresh
# ---------------------------------------------------------------------------


def test_embedding_placement(tmp_path):
    searcher, embedder = deployment(tmp_path, LABELLED, LABELLED_OVERRIDES)
    embedder.batches.clear()
    embedder.queries.clear()

    searcher.list_targets(query=QUESTION)
    searcher.list_targets(query=QUESTION)

    assert len(embedder.batches) == 1
    assert len(embedder.batches[0]) == 5
    assert len(embedder.queries) == 2
    print(
        f"embed_batches={len(embedder.batches)} "
        f"embed_texts={len(embedder.batches[0])} "
        f"embed_query={len(embedder.queries)}"
    )

    searcher.refresh_domain_assigners()
    searcher.list_targets(query=QUESTION)
    assert len(embedder.batches) == 2
    print(f"after refresh: embed_batches={len(embedder.batches)}")


# ---------------------------------------------------------------------------
# AC3.3 — no document text is ever embedded
# ---------------------------------------------------------------------------


def test_no_document_text_is_embedded(tmp_path):
    files = {
        "retention.md": "# Retention\n\nSECRET-DOC-BODY retention\n",
        "plain.md": "# Plain\n\nSECRET-DOC-BODY other\n",
    }
    searcher, embedder = deployment(
        tmp_path, files, {"retention.md": ["dom:ops.records-retention@1"]}
    )
    embedder.batches.clear()
    searcher.list_targets(query=QUESTION)

    assert embedder.batches
    for batch in embedder.batches:
        assert len(batch) == 5
        assert not any("SECRET-DOC-BODY" in text for text in batch)
    print("captured batches:", embedder.batches)


# ---------------------------------------------------------------------------
# AC3.4 — an unlabelled candidate scores 0.0 and stays on the page
# ---------------------------------------------------------------------------


def test_unlabelled_candidate_scores_zero(tmp_path):
    files = {
        "retention.md": "# Retention\n\nrecords retention\n",
        "empty.md": "# Empty\n\nan authored empty list\n",
        "stale.md": "# Stale\n\nclassified, then removed\n",
    }
    overrides = {
        "retention.md": ["dom:ops.records-retention@1"],
        "empty.md": [],
        "stale.md": ["dom:ops.procurement@1"],
    }
    searcher, _ = deployment(tmp_path, files, overrides)

    # Remove the member `stale.md` was classified under and drop the override,
    # so its stored id has no label left.
    (tmp_path / "domains.yaml").write_text(
        WITHOUT_PROCUREMENT, encoding="utf-8"
    )
    override_path = tmp_path / "data" / "corpora" / "alpha" / "domains.override.yaml"
    text = override_path.read_text(encoding="utf-8").replace(
        f'  "{tmp_path / "docs" / "stale.md"}":\n'
        '    domains: ["dom:ops.procurement@1"]\n',
        "",
    )
    override_path.write_text(text, encoding="utf-8")
    searcher.refresh_domain_assigners()

    payload = searcher.list_targets(query=QUESTION)
    by_name = {
        Path(row["descriptor"].split(":", 1)[1]).name: row
        for row in payload["targets"]
    }
    for name in ("empty.md", "stale.md"):
        row = by_name[name]
        assert row["score"] == 0.0, name
        assert row["reasons"] == [], name
    print(
        {
            name: (row["score"], row["reasons"])
            for name, row in by_name.items()
        }
    )


# ---------------------------------------------------------------------------
# AC3.5 — no new dependency
# ---------------------------------------------------------------------------


def test_no_new_dependency():
    import subprocess

    root = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        ["git", "diff", "--stat", "e51e91c", "--", "pyproject.toml"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout.strip() == ""


# ---------------------------------------------------------------------------
# T4 — BM25 breaks a tie on the score; it never reorders a non-tied pair
# ---------------------------------------------------------------------------


class MappedEmbedder:
    """Exact text to vector: this is how a controlled tie is built."""

    dimensions = 4
    model_name = "mapped"
    preprocess = False

    def __init__(self, label_vectors: dict[str, list[float]],
                 query_vector: list[float]):
        self.label_vectors = {
            text: np.array(vector, dtype=np.float32)
            for text, vector in label_vectors.items()
        }
        self.query_vector = np.array(query_vector, dtype=np.float32)

    def embed(self, texts):
        default = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32)
        return np.array(
            [self.label_vectors.get(text, default) for text in texts],
            dtype=np.float32,
        )

    def embed_query(self, text):
        return self.query_vector

    def clear_cache(self):
        pass


def tied_deployment(tmp_path, filenames):
    files = {name: f"# {name}\n\nbody\n" for name in filenames}
    overrides = {name: ["dom:finance@1"] for name in filenames}
    embedder = MappedEmbedder(
        {"Finance": [1.0, 0.0, 0.0, 0.0]},
        [1.0, 0.0, 0.0, 0.0],
    )
    return deployment(tmp_path, files, overrides, embedder=embedder)


def test_a_duplicate_label_is_reported_as_ambiguous(tmp_path):
    searcher, _ = tied_deployment(tmp_path, ["records.md", "notes.md"])
    payload = searcher.list_targets(query="records")

    rows = payload["targets"]
    assert len(rows) == 2
    assert rows[0]["score"] == rows[1]["score"], "the scores must tie exactly"
    assert payload["match"]["ambiguous"] is True
    expected = [
        {"target_id": row["target_id"], "descriptor": row["descriptor"]}
        for row in rows
    ]
    assert payload["match"]["candidates"] == expected
    print(json.dumps(payload["match"], indent=2))


def test_the_tie_is_broken_by_bm25_then_by_id(tmp_path):
    searcher, _ = tied_deployment(tmp_path, ["records.md", "notes.md"])
    payload = searcher.list_targets(query="records")
    descriptors = [row["descriptor"] for row in payload["targets"]]
    # The descriptor that carries the query token comes first.
    assert Path(descriptors[0].split(":", 1)[1]).name == "records.md"
    print("bm25 order:", descriptors)

    searcher, _ = tied_deployment(
        tmp_path / "same", ["retention-a.md", "retention-b.md"]
    )
    payload = searcher.list_targets(query="retention")
    rows = payload["targets"]
    assert rows[0]["score"] == rows[1]["score"]
    assert [row["target_id"] for row in rows] == sorted(
        row["target_id"] for row in rows
    )
    print("id order:", [row["target_id"] for row in rows])


def test_bm25_is_computed_only_for_a_tie(tmp_path, monkeypatch):
    from guaipeca import discovery

    calls: list[list[str]] = []

    def recording(query, texts):
        calls.append(list(texts))
        return [0.0] * len(texts)

    monkeypatch.setattr(discovery, "_bm25_scores", recording)

    distinct = []
    for index in range(50):
        row = {"target_id": f"gpc://a/document/doc-{index:016x}",
               "descriptor": f"a:/p/file{index}.md"}
        candidate = discovery.Candidate(row, "a")
        candidate.attach_reasons(1.0 - index / 100.0, [])
        distinct.append(candidate)
    discovery.order(distinct, query="anything")
    assert calls == []

    tied = []
    for index in range(2):
        row = {"target_id": f"gpc://a/document/doc-{index:016x}",
               "descriptor": f"a:/p/same{index}.md"}
        candidate = discovery.Candidate(row, "a")
        candidate.attach_reasons(1.0, [])
        tied.append(candidate)
    discovery.order(tied, query="same")
    assert len(calls) == 1
    assert len(calls[0]) == 2
    print(f"tie groups tokenised: {len(calls)} batches, {len(calls[0])} texts")


def test_a_non_tied_call_is_not_ambiguous(tmp_path, real_embedder):
    searcher, _ = deployment(
        tmp_path, LABELLED, LABELLED_OVERRIDES, embedder=real_embedder
    )
    payload = searcher.list_targets(query=QUESTION)
    assert payload["match"]["ambiguous"] is False
    assert payload["match"]["candidates"] == []
    assert payload["match"]["query"] == QUESTION


def test_bm25_is_the_existing_dependency():
    root = Path(__file__).resolve().parent.parent
    text = (root / "src" / "guaipeca" / "discovery.py").read_text(encoding="utf-8")
    assert "import bm25s" in text
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert "bm25s" in pyproject
