"""Report shape of ``--record-results`` (#275, AC3 and AC4).

Runs ``main`` twice over the same queries against a stubbed searcher: once
flag-off, once flag-on. The two documents are compared with a *computed*
recursive diff -- the expected added-key set is enumerated from the reference
document's own structure, never from a hard-coded list of field names. That is
the point of the AC4 control: a comparator that looks only for ``"results"`` in
each row stays green when some other key is added alongside it, while this test
reddens.

What each assertion pins, and the break it catches:

* flag-off has no ``results`` key anywhere and stays ``schema_version 1.3`` --
  a flag that leaks ``results: []`` into the off path.
* flag-on is ``1.4`` and adds *only* ``per_query[i].results``, with no removed
  and no changed value besides ``schema_version`` -- an extra key added with
  the flag, which AC4's "differs only by added keys" would otherwise miss.
* each row carries the issue's six fields in order, ranks 1..n, the declared
  grain, and an ``identity_id`` composed from that row's own chunk_id -- a row
  built from ``results[:5]`` or with a fabricated identity.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

CORPUS = "benchmark-docs"
ROW_FIELDS = ("rank", "identity_id", "grain", "source_path", "section_id", "chunk_id")

RESULTS = [
    {
        "chunk_id": f"{CORPUS}:aaaaaaaaaaaaaaaa",
        "section_id": "sec-one",
        "source_path": "benchmarks/fixture/corpus/api_reference.md",
        "corpus": CORPUS,
    },
    {
        "chunk_id": f"{CORPUS}:bbbbbbbbbbbbbbbb",
        "section_id": "unstructured:cccccccccccccccc",
        "source_path": "benchmarks/fixture/corpus/long_pdf.pdf",
        "corpus": CORPUS,
    },
]

GOLDEN = """\
queries:
  - query: "alpha"
    expect: ["api_reference.md"]
  - query: "beta"
    expect: ["long_pdf.pdf"]
"""


def _config(tmp_path: Path) -> MagicMock:
    cfg = MagicMock()
    cfg.search.toc_rerank = False
    cfg.search.hybrid = False
    cfg.search.rrf_k = 60
    cfg.search.dense_weight = 1.0
    cfg.search.bm25_weight = 1.0
    cfg.search.fusion_alpha = 0.3
    cfg.search.max_distance = None
    cfg.search.max_chars = 5000
    cfg.embedding.model = "fake-model"
    cfg.embedding.dimensions = 384
    cfg.embedding.cache_dir = str(tmp_path / "models")
    cfg.embedding.preprocess = False
    cfg.embedding.cache_ttl_seconds = 0
    cfg.embedding.cache_max_entries = 0
    cfg.indexing.data_dir = str(tmp_path / "data")
    cfg.corpora = []
    return cfg


def _run(tmp_path: Path, *, record: bool, results=None) -> dict:
    """Run main() once with the flag off or on; return the parsed report.

    ``results`` overrides what every search stub returns, so a caller can make
    the searcher match nothing without restating the stubs below.
    """
    hits = [dict(r) for r in (RESULTS if results is None else results)]
    cfg = _config(tmp_path)
    cfg_cls = MagicMock()
    cfg_cls.from_yaml.return_value = cfg

    searcher = MagicMock()
    searcher.corpora = {}
    searcher.config = cfg
    searcher.embedder.dimensions = 384
    # A fresh list per call: _evaluate_mode_inner builds rows from what it gets.
    searcher.search.return_value = {"results": [dict(r) for r in hits], "total": len(hits)}
    searcher.search_bm25.return_value = {"results": [dict(r) for r in hits], "total": len(hits)}
    searcher.get_chunk.side_effect = lambda _cid: {"text": "x" * 40}
    embedder = MagicMock()
    embedder.dimensions = 384

    golden = tmp_path / "golden.yaml"
    golden.write_text(GOLDEN, encoding="utf-8")
    out = tmp_path / ("on.json" if record else "off.json")

    argv = [
        "--queries", str(golden),
        "--config", str(tmp_path / "cfg.yaml"),
        "--modes", "dense",
        "--json", str(out),
    ]
    if record:
        argv.append("--record-results")

    with patch.dict(
        sys.modules,
        {
            "guaipeca.config": MagicMock(GuaipecaConfig=cfg_cls),
            "guaipeca.converter": MagicMock(Converter=MagicMock()),
            "guaipeca.embedding": MagicMock(EmbeddingService=MagicMock(return_value=embedder)),
            "guaipeca.search": MagicMock(Searcher=MagicMock(return_value=searcher)),
        },
    ):
        assert er.main(argv) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    doc.pop("generated_at")
    return doc


def _diff(off, on, path=()) -> tuple[set, set, list]:
    """Recursive diff: added/removed key paths, changed scalar paths.

    Container-valued keys (a new ``results`` list) are reported as one added
    path at the key, and the walk still descends into both sides so a change
    inside a shared container is found.
    """
    added: set = set()
    removed: set = set()
    changed: list = []
    if isinstance(off, dict) and isinstance(on, dict):
        for key in on.keys() - off.keys():
            added.add(path + (key,))
        for key in off.keys() - on.keys():
            removed.add(path + (key,))
        for key in off.keys() & on.keys():
            a, r, c = _diff(off[key], on[key], path + (key,))
            added |= a
            removed |= r
            changed += c
        return added, removed, changed
    if isinstance(off, list) and isinstance(on, list):
        if len(off) != len(on):
            changed.append((path + ("<len>",), len(off), len(on)))
            return added, removed, changed
        for i, (a, b) in enumerate(zip(off, on)):
            x, r, c = _diff(a, b, path + (i,))
            added |= x
            removed |= r
            changed += c
        return added, removed, changed
    if off != on:
        changed.append((path, off, on))
    return added, removed, changed


def _results_key_count(node) -> int:
    """How many ``results`` keys appear anywhere in the document."""
    if isinstance(node, dict):
        return sum((1 if k == "results" else 0) + _results_key_count(v) for k, v in node.items())
    if isinstance(node, list):
        return sum(_results_key_count(v) for v in node)
    return 0


@pytest.fixture()
def reports(tmp_path):
    return _run(tmp_path, record=False), _run(tmp_path, record=True)


def test_flag_off_carries_no_results_key_and_stays_1_3(reports):
    """Flag-off writes no ``results`` key at all and claims no new schema.

    Break caught: emitting ``results: []`` (or the key with None) when the flag
    is off, which would move every flag-off byte and break every 1.3 pin.
    """
    off, _ = reports
    assert off["schema_version"] == "1.3"
    assert _results_key_count(off) == 0


def test_record_results_adds_only_the_results_key(reports):
    """Flag-on differs by added key paths, all of them ``...per_query[i].results``.

    Break caught: any *other* key added under the flag (a debug field, a
    duplicate id column). The expected set is enumerated from the reference
    document, so an extra added key cannot hide behind a "results present"
    check; and a removed or changed value is a separate failure.
    """
    off, on = reports
    assert on["schema_version"] == "1.4"

    added, removed, changed = _diff(off, on)
    expected = {
        ("reports", j, "per_query", i, "results")
        for j, rep in enumerate(off["reports"])
        for i, _ in enumerate(rep["per_query"])
    }
    assert added == expected, sorted(added ^ expected)
    assert removed == set()
    assert changed == [(("schema_version",), "1.3", "1.4")]
    assert all(path[-1] == "results" for path in added)


def test_recorded_rows_follow_the_naming_table(reports):
    """Every row: six fields in order, rank 1..n, declared grain, composed id.

    Break caught: rows truncated to ``results[:5]`` (rank coverage), a row
    whose identity comes from another grain's field, or a reordered/missing
    field against the issue's naming table.
    """
    _, on = reports
    grain = "chunk"
    for rep in on["reports"]:
        assert rep["per_query"], "fixture should have queries"
        for pq in rep["per_query"]:
            rows = pq["results"]
            assert len(rows) == len(RESULTS)
            assert [r["rank"] for r in rows] == list(range(1, len(RESULTS) + 1))
            for source, row in zip(RESULTS, rows):
                assert tuple(row) == ROW_FIELDS
                assert row["grain"] == grain
                assert row["chunk_id"] == source["chunk_id"]
                assert row["section_id"] == source["section_id"]
                assert row["source_path"] == source["source_path"]
                # chunk grain: the corpus prefix appears exactly once.
                assert row["identity_id"] == f"{CORPUS}:{source['chunk_id'].split(':', 1)[1]}"
                assert f"{CORPUS}:{CORPUS}:" not in row["identity_id"]


def test_zero_rows_still_claims_1_3(tmp_path):
    """A recording that wrote no row claims no new schema, though every query carries ``results``.

    Every search returns the empty *success* envelope (``search.py`` returns
    ``{"results": [], "total": 0, "query": ...}``, no ``error`` key, when the
    resolved corpus list is empty), with the flag on. The key is still written
    per query -- so the condition must test the list, not the key -- and the
    document must stay ``1.3``, as ``benchmarks/README.md`` requires: a run that
    returned no results says ``1.3`` rather than claiming a record it does not
    carry. Break caught: ``"results" in pq``, which is true on exactly this
    document.
    """
    doc = _run(tmp_path, record=True, results=[])
    per_query = [pq for rep in doc["reports"] for pq in rep["per_query"]]
    assert per_query, "fixture should have queries"
    assert all(pq["results"] == [] for pq in per_query)
    assert doc["schema_version"] == "1.3"
