"""``list_targets``: the listing surface, its rows and its page (guaipeca#252).

T1 pins the row shape, the descriptor round-trip, the read cost (one registry
read and one record read, zero conversions) and the deterministic order. T5
adds the gates and the cursor; T11/T12 add the boundedness and C5's four data
shapes. The tests read payloads, never internals, except where the plan's own
criterion is a counter.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from guaipeca import target_id as tid
from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.index import CorpusIndex
from guaipeca.search import Searcher


class StubEmbedder:
    """A deterministic stand-in: every vector is the same, so scores tie."""

    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        return np.ones((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        return np.ones(8, dtype=np.float32)

    def clear_cache(self):
        pass


class CountingConverter:
    def __init__(self):
        self.calls = 0

    def convert(self, path):
        self.calls += 1
        return Path(path).read_text(encoding="utf-8")


REPORT = "# Report\n\nintro paragraph\n\n## Retention\n\nkeep it\n\n## Destruction\n\nshred it\n"
NOTES = "# Notes\n\nplain notes\n"
PLAIN = "# Plain\n\nnothing here\n"


def deployment(tmp_path, files=None, *, corpora=None):
    """A corpus with no taxonomy, indexed once; returns (searcher, converter)."""
    files = files or {"report.md": REPORT, "notes.md": NOTES, "plain.md": PLAIN}
    converter = CountingConverter()
    corpus_specs = corpora or [("alpha", files)]
    configs = []
    for name, corpus_files in corpus_specs:
        docs = tmp_path / name / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        for filename, text in corpus_files.items():
            path = docs / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        configs.append(
            CorpusConfig(name=name, path=str(docs), extensions=[".md"])
        )
    (tmp_path / "guaipeca.yaml").write_text("corpora: []\n", encoding="utf-8")
    config = GuaipecaConfig(
        corpora=configs,
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(tmp_path / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=StubEmbedder(), converter=converter
    )
    for name, _ in corpus_specs:
        searcher.index_corpus(name)
    return searcher, converter


def handles(searcher, corpus="alpha") -> list[str]:
    snapshot = searcher.corpora[corpus].target_snapshot()
    return list(snapshot["documents"])


# ---------------------------------------------------------------------------
# AC1.1 — the exact row key set, for every kind
# ---------------------------------------------------------------------------


def test_shape(tmp_path):
    searcher, _ = deployment(tmp_path)
    expected = {
        "target_id", "kind", "descriptor", "state", "chunk_count",
        "last_indexed", "domains",
    }
    for kind in ("document", "section", "corpus"):
        payload = searcher.list_targets(kind=kind)
        assert payload["targets"], kind
        for row in payload["targets"]:
            assert set(row) == expected, (kind, sorted(row))
        print(kind, sorted(set(payload["targets"][0])))


def test_shape_matches_the_documented_row(tmp_path):
    searcher, _ = deployment(tmp_path)
    payload = searcher.list_targets()
    assert set(payload) == {
        "targets", "total", "next_cursor", "taxonomy_version", "match",
    }
    assert set(payload["match"]) == {
        "query", "ambiguous", "no_match", "candidates",
    }


# ---------------------------------------------------------------------------
# AC1.2 — every descriptor resolves back to its own target
# ---------------------------------------------------------------------------


def test_descriptor_round_trip(tmp_path):
    searcher, _ = deployment(tmp_path)
    index = searcher.corpora["alpha"]
    rows = []
    for kind in ("document", "section"):
        rows.extend(searcher.list_targets(kind=kind)["targets"])
    assert rows
    for row in rows:
        resolved = index.resolve_target(descriptor=row["descriptor"])
        assert resolved["target_id"] == row["target_id"], row
        if row["kind"] == "section":
            assert (
                row["descriptor"].rsplit("#", 1)[1]
                == row["target_id"].rsplit("/", 1)[1][4:]
            )
    print(f"{len(rows)}/{len(rows)} rows round-tripped")


# ---------------------------------------------------------------------------
# AC1.3 — one registry read, one record read, zero conversions
# ---------------------------------------------------------------------------


def test_one_registry_read_one_record_read_no_conversion(tmp_path, monkeypatch):
    searcher, converter = deployment(tmp_path)

    registry_loads = 0
    records_loads = 0
    original_registry = CorpusIndex._load_registry
    original_records = CorpusIndex._load_document_records

    def counting_registry(self):
        nonlocal registry_loads
        registry_loads += 1
        return original_registry(self)

    def counting_records(self):
        nonlocal records_loads
        records_loads += 1
        return original_records(self)

    monkeypatch.setattr(CorpusIndex, "_load_registry", counting_registry)
    monkeypatch.setattr(
        CorpusIndex, "_load_document_records", counting_records
    )
    converter.calls = 0

    payload = searcher.list_targets()

    assert payload["total"] == 3
    assert converter.calls == 0
    assert registry_loads == 1
    assert records_loads == 1
    print(
        f"conversions={converter.calls} registry_loads={registry_loads} "
        f"records_loads={records_loads}"
    )


# ---------------------------------------------------------------------------
# AC1.4 — the stale overlay is computed once per document candidate
# ---------------------------------------------------------------------------


def test_document_state_called_once_per_candidate(tmp_path, monkeypatch):
    searcher, _ = deployment(tmp_path)

    from guaipeca import hashing

    original = hashing.sha256_file
    calls = 0

    def counting_sha256_file(path):
        nonlocal calls
        calls += 1
        return original(path)

    monkeypatch.setattr(hashing, "sha256_file", counting_sha256_file)
    searcher.list_targets()
    assert calls == 3
    print(f"sha256_file calls={calls}")


# ---------------------------------------------------------------------------
# AC1.5 — stable across calls and across processes of the same corpus
# ---------------------------------------------------------------------------


def test_stable_across_calls_and_searchers(tmp_path):
    searcher, _ = deployment(tmp_path)
    first = json.dumps(searcher.list_targets()["targets"], sort_keys=True)
    second = json.dumps(searcher.list_targets()["targets"], sort_keys=True)
    assert first == second

    rebuilt = Searcher(
        searcher.config,
        embedding_service=StubEmbedder(),
        converter=CountingConverter(),
    )
    third = json.dumps(rebuilt.list_targets()["targets"], sort_keys=True)
    assert first == third
    print("stable across 2 calls and 1 rebuilt searcher")


# ---------------------------------------------------------------------------
# AC1.6 — kind: corpus reads no registry and refuses a domain filter
# ---------------------------------------------------------------------------


def test_corpus_kind_reads_no_registry(tmp_path, monkeypatch):
    searcher, _ = deployment(tmp_path)
    registry_loads = 0
    original = CorpusIndex._load_registry

    def counting(self):
        nonlocal registry_loads
        registry_loads += 1
        return original(self)

    monkeypatch.setattr(CorpusIndex, "_load_registry", counting)
    payload = searcher.list_targets(kind="corpus")

    assert registry_loads == 0
    assert payload["total"] == 1
    row = payload["targets"][0]
    assert row["target_id"] == tid.format_target_id("corpus", "alpha")
    assert row["descriptor"] == "alpha"
    assert row["kind"] == "corpus"
    assert row["state"] == "live"
    assert row["chunk_count"] == searcher.corpora["alpha"].stats["total_chunks"]

    from guaipeca.discovery import DiscoveryError

    with pytest.raises(DiscoveryError) as excinfo:
        searcher.list_targets(kind="corpus", domains=["dom:ops@1"])
    assert excinfo.value.code == "invalid_argument"
    print(f"registry_loads={registry_loads}")


# ---------------------------------------------------------------------------
# Determinism of the unranked order: (corpus, target_id) with no query
# ---------------------------------------------------------------------------


def test_unranked_order_is_corpus_then_target_id(tmp_path):
    searcher, _ = deployment(
        tmp_path,
        corpora=[
            ("beta", {"b.md": "# B\n\nbody\n"}),
            ("alpha", {"a.md": "# A\n\nbody\n"}),
        ],
    )
    payload = searcher.list_targets()
    order = [(row["descriptor"].split(":", 1)[0], row["target_id"])
             for row in payload["targets"]]
    assert order == sorted(order)
    assert [corpus for corpus, _ in order] == ["alpha", "beta"]
