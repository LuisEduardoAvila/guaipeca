"""Domain scope in the retrieval harness (#269, T4/T5/T6).

What is proven here:

* the golden loader carries ``domains`` and refuses the shapes that would turn
  a scoped row into a silent all-zero row (``[]``, a bare string) or a silent
  miss (an unknown key such as ``domain:``/``targets:``);
* the flag wins over the row field, both are passed only to
  ``searcher.search``, and bm25 is refused in both layers;
* a scoped ``--json`` payload claims schema 1.5 and carries the provenance
  block, while a flag-off payload keeps its 1.3 shape;
* the T8 scope-integrity gate refuses a taxonomy mutated after indexing.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

# ---------------------------------------------------------------------------
# Golden-set loader (T4)
# ---------------------------------------------------------------------------


def _golden(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "golden.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_domains_field_is_carried(tmp_path):
    path = _golden(
        tmp_path,
        'queries:\n'
        '  - query: "q"\n'
        '    expect: ["a.md"]\n'
        '    domains: [dom:ops@1, dom:reference@1]\n',
    )
    queries = er.load_golden_set(str(path))
    assert queries[0]["domains"] == ["dom:ops@1", "dom:reference@1"]


def test_absent_domains_is_none(tmp_path):
    path = _golden(
        tmp_path,
        'queries:\n  - query: "q"\n    expect: ["a.md"]\n',
    )
    assert er.load_golden_set(str(path))[0]["domains"] is None


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            'queries:\n  - query: "q"\n    domains: []\n',
            "empty list",
        ),
        (
            'queries:\n  - query: "q"\n    domains: "dom:ops@1"\n',
            "not a string",
        ),
        (
            'queries:\n  - query: "q"\n    domain: dom:ops@1\n',
            "unknown key",
        ),
        (
            'queries:\n  - query: "q"\n    targets: [gpc://benchmark-docs/document/doc-0123456789abcdef]\n',
            "unknown key",
        ),
        (
            'queries:\n  - query: "q"\n    target: gpc://benchmark-docs/document/doc-0123456789abcdef\n',
            "unknown key",
        ),
    ],
)
def test_scope_shapes_are_refused(tmp_path, body, message):
    path = _golden(tmp_path, body)
    with pytest.raises(SystemExit, match=message):
        er.load_golden_set(str(path))


def test_non_string_domain_id_is_refused(tmp_path):
    path = _golden(
        tmp_path,
        'queries:\n  - query: "q"\n    domains: [1]\n',
    )
    with pytest.raises(SystemExit, match="non-empty strings"):
        er.load_golden_set(str(path))


# ---------------------------------------------------------------------------
# evaluate_mode: resolution, source record and the bm25 boundary (T5)
# ---------------------------------------------------------------------------


class _ScopeSearcher:
    """Fake searcher that records how each call was narrowed."""

    class config:
        class search:
            toc_rerank = False

    def __init__(self):
        self.calls = []

    def search(self, query, top_k, corpora, hybrid, return_mode, **kwargs):
        self.calls.append(dict(kwargs))
        return {"results": [{"source_path": f"/docs/{query}.md", "chunk_id": "c"}]}

    def search_bm25(self, query, top_k, corpora):
        self.calls.append({"bm25": True})
        return {"results": []}

    def get_chunk(self, chunk_id):
        return {"text": "x" * 10}


def _queries(*domains):
    return [
        {
            "query": f"q{i}",
            "corpus": None,
            "expect": [f"q{i}.md"],
            "notes": "",
            "kind": "alpha",
            "evidence_grain": "chunk",
            "domains": domain,
        }
        for i, domain in enumerate(domains)
    ]


def test_row_domains_are_passed_and_recorded():
    searcher = _ScopeSearcher()
    rep = er.evaluate_mode(
        searcher,
        _queries(["dom:a@1"], ["dom:b@1"]),
        mode="hybrid",
        cutoffs=(5, 10),
        budget=8000,
    )
    assert [call["domains"] for call in searcher.calls] == [
        ["dom:a@1"],
        ["dom:b@1"],
    ]
    assert rep["scoped_rows"] == 2
    assert [pq["scope"] for pq in rep["per_query"]] == [
        {"source": "row", "domains": ["dom:a@1"]},
        {"source": "row", "domains": ["dom:b@1"]},
    ]


def test_flag_wins_over_the_row_field():
    searcher = _ScopeSearcher()
    rep = er.evaluate_mode(
        searcher,
        _queries(["dom:a@1"], ["dom:b@1"]),
        mode="hybrid",
        cutoffs=(5, 10),
        budget=8000,
        flag_domains=["dom:c@1"],
    )
    assert [call["domains"] for call in searcher.calls] == [
        ["dom:c@1"],
        ["dom:c@1"],
    ]
    assert {pq["scope"]["source"] for pq in rep["per_query"]} == {"flag"}
    assert rep["scoped_rows"] == 2


def test_no_scope_keeps_the_old_call_shape():
    searcher = _ScopeSearcher()
    rep = er.evaluate_mode(
        searcher,
        _queries(None, None),
        mode="hybrid",
        cutoffs=(5, 10),
        budget=8000,
    )
    # The keyword is absent, not merely None: an unscoped call stays the
    # existing call, argument for argument.
    assert searcher.calls == [{}, {}]
    assert "scoped_rows" not in rep
    assert all("scope" not in pq for pq in rep["per_query"])


@pytest.mark.parametrize(
    ("queries", "flag"),
    [
        (_queries(["dom:a@1"]), None),
        (_queries(None), ["dom:a@1"]),
    ],
)
def test_bm25_refusal_is_a_second_boundary(queries, flag):
    searcher = _ScopeSearcher()
    with pytest.raises(SystemExit, match="cannot scope the bm25"):
        er.evaluate_mode(
            searcher,
            queries,
            mode="bm25",
            cutoffs=(5, 10),
            budget=8000,
            flag_domains=flag,
        )
    assert searcher.calls == [], "no bm25 query may run when scope is requested"


# ---------------------------------------------------------------------------
# main: refusal before any index build, and the schema/provenance boundary
# ---------------------------------------------------------------------------


@pytest.fixture()
def _stub_deps():
    mock_config = MagicMock()
    mock_config.search.toc_rerank = False
    mock_config.search.hybrid = True
    mock_config.search.max_distance = None
    mock_config.search.rrf_k = 60
    mock_config.search.dense_weight = 1.0
    mock_config.search.bm25_weight = 1.0
    mock_config.search.fusion_alpha = 0.3
    mock_config.search.max_chars = 5000
    mock_config.embedding.model = "fake-model"
    mock_config.embedding.dimensions = 384
    mock_config.embedding.cache_dir = "/tmp/fake"
    mock_config.embedding.preprocess = False
    mock_config.embedding.cache_ttl_seconds = 0
    mock_config.embedding.cache_max_entries = 0
    mock_config.indexing.data_dir = "/tmp/fake-data"
    mock_config.corpora = []

    mock_cfg_cls = MagicMock()
    mock_cfg_cls.from_yaml.return_value = mock_config

    mock_searcher = MagicMock()
    mock_searcher.corpora = {}
    mock_searcher.config = mock_config
    mock_searcher.embedder.dimensions = 384
    mock_searcher.search.return_value = {"results": [], "total": 0}
    mock_searcher.search_bm25.return_value = {"results": [], "total": 0}
    mock_searcher.get_chunk.return_value = {"text": "x" * 10}

    mock_embedder = MagicMock()
    mock_embedder.model_name = "fake-model"
    mock_embedder.dimensions = 384

    with patch.dict(
        sys.modules,
        {
            "guaipeca.config": MagicMock(GuaipecaConfig=mock_cfg_cls),
            "guaipeca.converter": MagicMock(Converter=MagicMock()),
            "guaipeca.embedding": MagicMock(EmbeddingService=mock_embedder),
            "guaipeca.search": MagicMock(Searcher=MagicMock(return_value=mock_searcher)),
        },
    ):
        yield mock_searcher


def test_main_refuses_bm25_scope_before_index_work(tmp_path, _stub_deps, capsys):
    golden = _golden(
        tmp_path,
        'queries:\n  - query: "q"\n    expect: ["a.md"]\n    domains: [dom:ops@1]\n',
    )
    out = tmp_path / "out.json"
    with pytest.raises(SystemExit, match="cannot scope the bm25"):
        er.main(
            [
                "--queries",
                str(golden),
                "--config",
                str(tmp_path / "cfg.yaml"),
                "--modes",
                "bm25",
                "--json",
                str(out),
            ]
        )
    assert not out.exists(), "a refused run must leave no --json artifact"
    assert not _stub_deps.index_corpus.called


def test_main_scoped_payload_is_schema_1_7_with_applied_membership(
    tmp_path, _stub_deps
):
    golden = _golden(
        tmp_path,
        'queries:\n  - query: "q"\n    expect: ["a.md"]\n    domains: [dom:ops@1]\n',
    )
    # The scoped run must be able to count what the scope keeps (#297): a
    # searcher with no records is refused, not published.
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:ops@1"], "b.md": ["dom:ops@1"]}
    )
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    out = tmp_path / "out.json"
    assert er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    ) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.7"
    assert "provenance" in payload
    membership = payload["provenance"]["corpora"]["benchmark-docs"][
        "override"
    ]["membership"]
    assert membership["applied_sha256"] == membership["on_disk_sha256"]
    assert membership["documents"] == 2
    assert membership["mismatched"] == 0
    assert payload["reports"][0]["scoped_rows"] == 1
    assert payload["reports"][0]["per_query"][0]["scope"] == {
        "source": "row",
        "domains": ["dom:ops@1"],
    }
    # The scope keyword reached the search call.
    assert _stub_deps.search.call_args.kwargs["domains"] == ["dom:ops@1"]


def test_main_refuses_a_scoped_run_the_generation_cannot_evidence(
    tmp_path, _stub_deps, capsys
):
    """T3 (#297): "not evaluated" published at exit 0; now it refuses."""
    golden = _golden(
        tmp_path,
        'queries:\n  - query: "q"\n    expect: ["a.md"]\n    domains: [dom:ops@1]\n',
    )
    out = tmp_path / "out.json"
    code = er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "G3 refuses this run" in captured.err
    assert "no stored document records" in captured.err
    assert "--reindex" in captured.err
    assert "Guaipeca retrieval eval" not in captured.out
    assert not out.exists()


def test_main_refuses_a_scope_the_files_cannot_evidence(
    tmp_path, _stub_deps, capsys
):
    """#297: an override that does not parse refuses; it is not a pass."""
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]}
    )
    override = (
        tmp_path / "data" / "corpora" / "benchmark-docs" / "domains.override.yaml"
    )
    override.write_text("documents: [not: a mapping\n", encoding="utf-8")
    golden = _golden(
        tmp_path,
        'queries:\n  - query: "q"\n    expect: ["a.md"]\n    domains: [dom:a@1]\n',
    )
    out = tmp_path / "out.json"
    code = er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "G4 refuses this run" in captured.err
    assert "cannot be evidenced" in captured.err
    assert not out.exists()


def _second_corpus(
    tmp_path: Path, name: str, assignments: dict[str, list[str]]
) -> _MainFakeCorpus:
    """A second corpus for the multi-corpus G4 arms (#297 F1).

    The caller writes ``domains.override.yaml`` into ``corpus.index_dir``, so
    every trigger class (unknown id, taxonomy version, unparseable YAML) reuses
    the same records and only the file changes.
    """
    corpus_dir = tmp_path / f"corpus-{name}"
    corpus_dir.mkdir()
    index_dir = tmp_path / "data" / "corpora" / name
    index_dir.mkdir(parents=True)
    records = {}
    documents = {}
    for i, (filename, members) in enumerate(assignments.items()):
        path = corpus_dir / filename
        path.write_text("x", encoding="utf-8")
        records[f"doc-{i}"] = {
            "source_path": str(path),
            "sha256": "0" * 64,
            "domains": [
                {
                    "id": member,
                    "taxonomy_version": 1,
                    "provenance": "authored",
                }
                for member in members
            ],
        }
        documents[f"doc-{i}"] = {"path": str(path)}
    return _MainFakeCorpus(corpus_dir, index_dir, records, documents)


def _write_broken_override(corpus: _MainFakeCorpus, trigger: str) -> None:
    """Write one of the three unloadable-override shapes (#297 F1)."""
    first = str(next(iter(corpus._records.values()))["source_path"])
    if trigger == "unknown-id":
        text = (
            "taxonomy_version: 1\n"
            "documents:\n"
            f'  "{first}":\n'
            "    domains: [dom:not-in-taxonomy@1]\n"
        )
    elif trigger == "taxonomy-version":
        text = (
            "taxonomy_version: 99\n"
            "documents:\n"
            f'  "{first}":\n'
            "    domains: [dom:a@1]\n"
        )
    else:
        text = "documents: [not: a mapping\n"
    (corpus.index_dir / "domains.override.yaml").write_text(
        text, encoding="utf-8"
    )


def _two_corpus_run(tmp_path, _stub_deps, row: str, trigger: str = "unknown-id"):
    """Corpus A is coherent; corpus ``other``'s override cannot be loaded."""
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]}
    )
    other = _second_corpus(
        tmp_path, "other", {"z1.md": ["dom:a@1"], "z2.md": ["dom:a@1"]}
    )
    _write_broken_override(other, trigger)
    _stub_deps.corpora["other"] = other
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    golden = _golden(tmp_path, "queries:\n" + row)
    out = tmp_path / "out.json"
    code = er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    )
    return code, out


@pytest.mark.parametrize(
    "trigger", ["unknown-id", "taxonomy-version", "bad-yaml"]
)
def test_g4_reports_a_corpus_no_scoped_row_searches(
    tmp_path, _stub_deps, capsys, trigger
):
    """#297 F1: corpus B's broken override must not refuse a run scoring A."""
    code, out = _two_corpus_run(
        tmp_path,
        _stub_deps,
        '  - query: "qa"\n'
        '    corpus: benchmark-docs\n'
        '    expect: ["a.md"]\n'
        "    domains: [dom:a@1]\n",
        trigger,
    )
    captured = capsys.readouterr()

    assert code == 0
    assert out.exists()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.7"
    scored = payload["provenance"]["corpora"]["benchmark-docs"]["override"]
    assert scored["applied"] == "evaluated"
    assert scored["membership"]["mismatched"] == 0
    assert scored["membership"]["documents"] == 2
    reported = payload["provenance"]["corpora"]["other"]["override"]
    assert reported["applied"] == "not-evaluated"
    assert "membership" not in reported
    assert "applied_reason" in reported
    assert "warning: G4 did not evaluate corpus 'other'" in captured.err
    assert "G4 refuses this run" not in captured.err


def test_g4_refuses_when_the_scoped_corpus_cannot_be_evidenced(
    tmp_path, _stub_deps, capsys
):
    """#297 F1: a broken override on the corpus the row scores still refuses."""
    code, out = _two_corpus_run(
        tmp_path,
        _stub_deps,
        '  - query: "q"\n'
        "    corpus: other\n"
        '    expect: ["z1.md"]\n'
        "    domains: [dom:a@1]\n",
    )
    captured = capsys.readouterr()

    assert code == 1
    assert not out.exists()
    assert "G4 refuses this run" in captured.err
    assert "other:" in captured.err
    assert "cannot be evidenced" in captured.err
    assert "benchmark-docs:" not in captured.err


def test_g4_an_unscoped_row_searches_every_corpus(
    tmp_path, _stub_deps, capsys
):
    """#297 F1: no ``corpus:`` field means every corpus — the load-bearing case.

    A naive narrowing that reads only literal ``corpus:`` values would leave
    this row out and pass the broken corpus as a false green.
    """
    code, out = _two_corpus_run(
        tmp_path,
        _stub_deps,
        '  - query: "q"\n'
        '    expect: ["a.md"]\n'
        "    domains: [dom:a@1]\n",
    )
    captured = capsys.readouterr()

    assert code == 1
    assert not out.exists()
    assert "G4 refuses this run" in captured.err
    assert "other:" in captured.err
    assert "cannot be evidenced" in captured.err


def test_main_flag_off_payload_stays_1_3(tmp_path, _stub_deps):
    golden = _golden(
        tmp_path,
        'queries:\n  - query: "q"\n    expect: ["a.md"]\n',
    )
    out = tmp_path / "out.json"
    assert er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    ) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.3"
    assert "provenance" not in payload
    assert "domains" not in _stub_deps.search.call_args.kwargs


# ---------------------------------------------------------------------------
# Provenance block and the T8 scope-integrity gate (T6)
# ---------------------------------------------------------------------------


class _FakeCorpus:
    def __init__(self, corpus_path: Path, index_dir: Path, records, documents):
        self.corpus = SimpleNamespace(path=str(corpus_path), weight=1.0)
        self.index_dir = index_dir
        self._records = records
        self._documents = documents

    def pinned_scope_snapshot(self):
        chunks = tuple(range(3))
        faiss = SimpleNamespace(ntotal=3)
        return (chunks, faiss, None), {
            "generation": "gen-test-1",
            "records": self._records,
            "documents": self._documents,
        }


def _fake_searcher(tmp_path: Path):
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "a.md").write_text("a", encoding="utf-8")
    (corpus_dir / "b.md").write_text("b", encoding="utf-8")
    index_dir = tmp_path / "data" / "corpora" / "benchmark-docs"
    index_dir.mkdir(parents=True)
    # Coherent with the records below (#297): the stored ids and the override's
    # entries are the same assignment, so a scoped run is a green arm.
    (index_dir / "domains.override.yaml").write_text(
        "taxonomy_version: 1\n"
        "documents:\n"
        f'  "{corpus_dir / "a.md"}":\n'
        "    domains: [dom:ops@1]\n"
        f'  "{corpus_dir / "b.md"}":\n'
        "    domains: []\n",
        encoding="utf-8",
    )
    (tmp_path / "domains.yaml").write_text(
        "taxonomy_version: 1\n"
        "domains:\n"
        "  - id: dom:ops@1\n"
        "    label: Ops\n"
        "  - id: dom:unknown@1\n"
        "    label: Unknown\n"
        "    reserved: true\n",
        encoding="utf-8",
    )
    records = {
        "doc-a": {
            "source_path": str(corpus_dir / "a.md"),
            "sha256": "a" * 64,
            "domains": [
                {
                    "id": "dom:ops@1",
                    "taxonomy_version": 1,
                    "provenance": "authored",
                }
            ],
        },
        "doc-b": {
            "source_path": str(corpus_dir / "b.md"),
            "sha256": "b" * 64,
            "domains": [],
        },
    }
    documents = {
        "doc-a": {"path": str(corpus_dir / "a.md")},
        "doc-b": {"path": str(corpus_dir / "b.md")},
    }
    config = SimpleNamespace(
        search=SimpleNamespace(
            hybrid=True,
            bm25_weight=1.0,
            dense_weight=1.0,
            rrf_k=60,
            toc_rerank=False,
            max_chars=8000,
        )
    )
    return SimpleNamespace(
        corpora={"benchmark-docs": _FakeCorpus(corpus_dir, index_dir, records, documents)},
        config=config,
    )


def _partition_searcher(tmp_path: Path, assignments: dict[str, list[str]]):
    """A searcher whose stored records carry the given member ids."""
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir(exist_ok=True)
    index_dir = tmp_path / "data" / "corpora" / "benchmark-docs"
    index_dir.mkdir(parents=True, exist_ok=True)
    records = {}
    documents = {}
    for i, (name, members) in enumerate(assignments.items()):
        path = corpus_dir / name
        path.write_text("x", encoding="utf-8")
        records[f"doc-{i}"] = {
            "source_path": str(path),
            "sha256": "0" * 64,
            "domains": [
                {
                    "id": member,
                    "taxonomy_version": 1,
                    "provenance": "authored",
                }
                for member in members
            ],
        }
        documents[f"doc-{i}"] = {"path": str(path)}
    return SimpleNamespace(
        corpora={
            "benchmark-docs": _FakeCorpus(
                corpus_dir, index_dir, records, documents
            )
        }
    )


def _partition_queries(pairs):
    return [
        {
            "query": f"q{i}",
            "corpus": "benchmark-docs",
            "expect": [document],
            "notes": "",
            "kind": "alpha",
            "evidence_grain": "chunk",
            "domains": [member],
        }
        for i, (document, member) in enumerate(pairs)
    ]


def test_partition_gate_refuses_one_document_per_row(tmp_path):
    """G3 fires on the verifier's lookup: one member per document."""
    searcher = _partition_searcher(
        tmp_path,
        {
            "a.md": ["dom:a@1"],
            "b.md": ["dom:b@1"],
            "c.md": ["dom:c@1"],
        },
    )
    queries = _partition_queries(
        [("a.md", "dom:a@1"), ("b.md", "dom:b@1"), ("c.md", "dom:c@1")]
    )
    gate = er.partition_gate(searcher, queries, flag_domains=None)
    assert gate["fires"] is True
    assert gate["histogram"] == {1: 3}
    assert gate["mean"] == 1.0
    assert gate["scoped_rows"] == 3
    assert "1 document: 3 rows" in er.format_partition_gate(gate)


def test_partition_gate_passes_a_partition_with_a_co_domained_row(tmp_path):
    """The real partition keeps 2-3 documents in most rows: no refusal."""
    searcher = _partition_searcher(
        tmp_path,
        {
            "a.md": ["dom:usage@1"],
            "b.md": ["dom:usage@1"],
            "c.md": ["dom:ref@1"],
        },
    )
    queries = _partition_queries(
        [("a.md", "dom:usage@1"), ("b.md", "dom:usage@1"), ("c.md", "dom:ref@1")]
    )
    gate = er.partition_gate(searcher, queries, flag_domains=None)
    assert gate["fires"] is False
    assert gate["histogram"] == {1: 1, 2: 2}
    assert gate["mean"] > er.PARTITION_MEAN_FLOOR


def test_partition_gate_flags_a_low_mean_without_refusing(tmp_path):
    searcher = _partition_searcher(
        tmp_path,
        {
            "a.md": ["dom:a@1"],
            "b.md": ["dom:b@1"],
            "c.md": ["dom:c@1"],
            "d.md": ["dom:c@1"],
        },
    )
    queries = _partition_queries(
        [("a.md", "dom:a@1"), ("b.md", "dom:b@1"), ("c.md", "dom:c@1")]
    )
    # Rows a/b keep one document each; row c keeps two: mean 1.33, no refusal.
    gate = er.partition_gate(searcher, queries, flag_domains=None)
    assert gate["fires"] is False
    assert gate["mean"] < er.PARTITION_MEAN_FLOOR


def test_partition_gate_flag_wins_over_the_row_field(tmp_path):
    searcher = _partition_searcher(
        tmp_path,
        {
            "a.md": ["dom:a@1"],
            "b.md": ["dom:a@1"],
            "c.md": ["dom:b@1"],
        },
    )
    queries = _partition_queries([("a.md", "dom:b@1"), ("c.md", "dom:b@1")])
    gate = er.partition_gate(searcher, queries, flag_domains=["dom:a@1"])
    assert gate["fires"] is False
    assert gate["histogram"] == {2: 2}


def test_partition_gate_cannot_judge_without_an_inventory():
    gate = er.partition_gate(SimpleNamespace(corpora={}), [], flag_domains=None)
    assert gate is None


def test_partition_gate_reports_a_dead_row_without_firing(tmp_path):
    """T5 (#297): a dead row leaves mean > 0 and fires False.

    That is why the count branches above cannot see it: the new refusal reads
    the row itself, and the row distinguishes "keeps zero" (0) from
    "unscoped" (None).
    """
    searcher = _partition_searcher(
        tmp_path,
        {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]},
    )
    queries = _partition_queries(
        [("a.md", "dom:a@1"), ("b.md", "dom:dead@1")]
    )
    gate = er.partition_gate(searcher, queries, flag_domains=None)
    assert gate["fires"] is False
    assert gate["mean"] == 1.0
    assert [row["documents"] for row in gate["rows"]] == [2, 0]


def test_main_refuses_a_dead_row_in_a_scoped_partition(
    tmp_path, _stub_deps, capsys
):
    """T5 (#297): one live row and one dead row must refuse, not publish."""
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]}
    )
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    golden = _golden(
        tmp_path,
        'queries:\n'
        '  - query: "qa"\n'
        '    corpus: benchmark-docs\n'
        '    expect: ["a.md"]\n'
        '    domains: [dom:a@1]\n'
        '  - query: "dead"\n'
        '    corpus: benchmark-docs\n'
        '    expect: ["b.md"]\n'
        '    domains: [dom:dead@1]\n',
    )
    out = tmp_path / "out.json"
    code = er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "G3 refuses this run" in captured.err
    assert "1 of 2 scored row(s) keep 0 in-scope documents" in captured.err
    assert "dead" in captured.err
    assert "dom:dead@1" in captured.err
    assert "Guaipeca retrieval eval" not in captured.out
    assert "Wrote JSON" not in captured.out
    assert not out.exists()


def test_partition_gate_reports_an_unscoped_row_as_none_not_zero(tmp_path):
    """#297 F2: a live scoped row beside an unscoped row is ``[2, None]``.

    The type split is the whole reason the dead-row guard tests ``== 0``:
    ``None`` means the row applies no scope, ``0`` means a scope that keeps
    nothing, and truthiness conflates them.
    """
    searcher = _partition_searcher(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]}
    )
    queries = _partition_queries([("a.md", "dom:a@1")])
    queries.append(
        {
            "query": "unscoped",
            "corpus": "benchmark-docs",
            "expect": ["b.md"],
            "notes": "",
            "kind": "alpha",
            "evidence_grain": "chunk",
            "domains": None,
        }
    )
    gate = er.partition_gate(searcher, queries, flag_domains=None)
    assert gate["fires"] is False
    assert [row["documents"] for row in gate["rows"]] == [2, None]
    assert gate["scoped_rows"] == 1
    assert gate["scored_rows"] == 2


def test_main_publishes_a_live_scoped_row_beside_an_unscoped_row(
    tmp_path, _stub_deps, capsys
):
    """#297 F2: ``documents: None`` must never be read as a dead row.

    This is the shape the dead-row guard exists for, and the one the truthiness
    mutant crashes on (``", ".join(None)``): a populated generation with one
    live scoped row and one row that applies no scope. The empty-inventory
    abstention test cannot reach it — ``partition_gate`` returns ``None``
    before any row exists.
    """
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:a@1"], "b.md": ["dom:a@1"]}
    )
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    golden = _golden(
        tmp_path,
        'queries:\n'
        '  - query: "qa"\n'
        '    corpus: benchmark-docs\n'
        '    expect: ["a.md"]\n'
        '    domains: [dom:a@1]\n'
        '  - query: "qb"\n'
        '    corpus: benchmark-docs\n'
        '    expect: ["b.md"]\n',
    )
    out = tmp_path / "out.json"
    code = er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    )
    captured = capsys.readouterr()

    assert code == 0
    assert out.exists()
    assert "G3 refuses this run" not in captured.err
    assert (
        "G3 partition gate: in-scope documents per scored row: "
        "2 documents: 1 row; mean 2.00"
    ) in captured.out
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.7"


class _MainFakeCorpus(_FakeCorpus):
    """The provenance fake plus the surface ``main``'s load path touches."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._rwlock = MagicMock()
        self.has_bm25_index = True
        self._chunks = tuple(range(3))
        self._faiss_index = SimpleNamespace(ntotal=3, d=384)
        self._bm25_retriever = None

    def _load(self):
        return None


def _stub_corpus(tmp_path: Path, assignments: dict[str, list[str]]) -> dict:
    """A ``main``-shaped fake corpus whose records and override agree (#297).

    The fixture is coherent on purpose: every stored id is also the id the
    override file on disk names for that path, so ``applied_sha256`` equals
    ``on_disk_sha256`` and a scoped ``main`` run is a genuine green arm.
    """
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir(exist_ok=True)
    index_dir = tmp_path / "data" / "corpora" / "benchmark-docs"
    index_dir.mkdir(parents=True, exist_ok=True)
    records = {}
    documents = {}
    lines = ["taxonomy_version: 1", "documents:"]
    for i, (name, members) in enumerate(assignments.items()):
        path = corpus_dir / name
        path.write_text("x", encoding="utf-8")
        records[f"doc-{i}"] = {
            "source_path": str(path),
            "sha256": "0" * 64,
            "domains": [
                {
                    "id": member,
                    "taxonomy_version": 1,
                    "provenance": "authored",
                }
                for member in members
            ],
        }
        documents[f"doc-{i}"] = {"path": str(path)}
        lines.append(f'  "{path}":')
        lines.append(f"    domains: [{', '.join(members)}]")
    (index_dir / "domains.override.yaml").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )
    taxonomy = ["taxonomy_version: 1", "domains:"]
    for member in sorted({m for members in assignments.values() for m in members}):
        taxonomy.append(f"  - id: {member}")
        taxonomy.append(f"    label: {member}")
    taxonomy.append("  - id: dom:unknown@1")
    taxonomy.append("    label: Unknown")
    taxonomy.append("    reserved: true")
    (tmp_path / "domains.yaml").write_text(
        "\n".join(taxonomy) + "\n", encoding="utf-8"
    )
    return {
        "benchmark-docs": _MainFakeCorpus(
            corpus_dir, index_dir, records, documents
        )
    }


def test_main_refuses_the_lookup_before_printing_a_headline(
    tmp_path, _stub_deps, capsys
):
    """Wiring: G3 fires inside the harness that prints the headline."""
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    index_dir = tmp_path / "data" / "corpora" / "benchmark-docs"
    index_dir.mkdir(parents=True)
    records = {}
    documents = {}
    for i, name in enumerate(("a.md", "b.md")):
        path = corpus_dir / name
        path.write_text("x", encoding="utf-8")
        records[f"doc-{i}"] = {
            "source_path": str(path),
            "sha256": "0" * 64,
            "domains": [
                {
                    "id": f"dom:{name[0]}@1",
                    "taxonomy_version": 1,
                    "provenance": "authored",
                }
            ],
        }
        documents[f"doc-{i}"] = {"path": str(path)}
    _stub_deps.corpora = {
        "benchmark-docs": _MainFakeCorpus(
            corpus_dir, index_dir, records, documents
        )
    }
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    golden = _golden(
        tmp_path,
        'queries:\n'
        '  - query: "qa"\n'
        '    corpus: benchmark-docs\n'
        '    expect: ["a.md"]\n'
        '    domains: [dom:a@1]\n'
        '  - query: "qb"\n'
        '    corpus: benchmark-docs\n'
        '    expect: ["b.md"]\n'
        '    domains: [dom:b@1]\n',
    )
    out = tmp_path / "out.json"
    code = er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "hybrid",
            "--json",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert (
        "G3 partition gate: in-scope documents per scored row: "
        "1 document: 2 rows; mean 1.00"
    ) in captured.out
    assert "G3 refuses this run" in captured.err
    assert "lookup, not a filter" in captured.err
    assert "Guaipeca retrieval eval" not in captured.out
    assert "Wrote JSON" not in captured.out
    assert not out.exists()


def test_provenance_block_carries_the_snapshot_and_partition(tmp_path):
    searcher = _fake_searcher(tmp_path)
    queries = er.load_golden_set(str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"))
    provenance = er._scope_provenance(
        searcher,
        config_path=str(tmp_path / "config.yaml"),
        queries_path=str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"),
        queries=queries,
        effective_modes=["hybrid"],
    )

    corpus = provenance["corpora"]["benchmark-docs"]
    assert corpus["generation"] == "gen-test-1"
    assert corpus["chunks"] == 3
    assert corpus["vectors"] == 3
    assert corpus["files_sha256"] == {"a.md": "a" * 64, "b.md": "b" * 64}
    assert corpus["search"] == {
        "hybrid": True,
        "modes": ["hybrid"],
        "bm25_weight": 1.0,
        "dense_weight": 1.0,
        "rrf_k": 60,
        "toc_rerank": False,
        "max_chars": 8000,
    }
    assert corpus["override"]["sha256"] == hashlib.sha256(
        (tmp_path / "data" / "corpora" / "benchmark-docs" / "domains.override.yaml").read_bytes()
    ).hexdigest()

    taxonomy = provenance["scope"]["taxonomy"]
    assert taxonomy["version"] == 1
    assert taxonomy["ids"] == ["dom:ops@1", "dom:unknown@1"]
    assert taxonomy["sha256"] == hashlib.sha256(
        (tmp_path / "domains.yaml").read_bytes()
    ).hexdigest()

    documents = provenance["scope"]["documents"]["benchmark-docs"]
    assert documents["a.md"]["domains"] == [
        {"id": "dom:ops@1", "taxonomy_version": 1, "provenance": "authored"}
    ]
    assert documents["b.md"]["domains"] == []

    golden = provenance["golden_set"]
    assert golden["sha256"] == hashlib.sha256(
        (ROOT / "benchmarks" / "fixture" / "golden-domains.yaml").read_bytes()
    ).hexdigest()
    assert len(golden["rows_sha256"]) == 64


def test_provenance_hybrid_is_the_per_call_argument(tmp_path):
    """F4: a dense scoped run must not inherit the config's ``hybrid: true``."""
    searcher = _fake_searcher(tmp_path)
    queries = er.load_golden_set(
        str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml")
    )
    dense = er._scope_provenance(
        searcher,
        config_path=str(tmp_path / "config.yaml"),
        queries_path=str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"),
        queries=queries,
        effective_modes=["dense"],
    )
    # ``_fake_searcher``'s config says hybrid=True; the call ran dense.
    assert dense["corpora"]["benchmark-docs"]["search"]["hybrid"] is False
    assert dense["corpora"]["benchmark-docs"]["search"]["modes"] == ["dense"]

    mixed = er._scope_provenance(
        searcher,
        config_path=str(tmp_path / "config.yaml"),
        queries_path=str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"),
        queries=queries,
        effective_modes=["dense", "hybrid"],
    )
    # One payload, two effective modes: no single boolean is true.
    assert mixed["corpora"]["benchmark-docs"]["search"]["hybrid"] is None
    assert mixed["corpora"]["benchmark-docs"]["search"]["modes"] == [
        "dense",
        "hybrid",
    ]


def test_rows_digest_ignores_the_scope_column(tmp_path):
    searcher = _fake_searcher(tmp_path)
    unscoped = er.load_golden_set(str(ROOT / "benchmarks" / "fixture" / "golden.yaml"))
    scoped = er.load_golden_set(str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"))
    one = er._scope_provenance(
        searcher,
        config_path=str(tmp_path / "config.yaml"),
        queries_path=str(ROOT / "benchmarks" / "fixture" / "golden.yaml"),
        queries=unscoped,
        effective_modes=["hybrid"],
    )
    two = er._scope_provenance(
        searcher,
        config_path=str(tmp_path / "config.yaml"),
        queries_path=str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"),
        queries=scoped,
        effective_modes=["hybrid"],
    )
    assert one["golden_set"]["sha256"] != two["golden_set"]["sha256"]
    assert one["golden_set"]["rows_sha256"] == two["golden_set"]["rows_sha256"]


def _gate_scope_integrity(payload: dict) -> list[str]:
    """The T8/G2 check, verbatim in shape in the report.

    Refuses when the active taxonomy is not the one the assignments were
    stored under, when a stored entry names an id outside it, or when a
    corpus/override is missing from the snapshot map.
    """
    problems: list[str] = []
    provenance = payload["provenance"]
    taxonomy = provenance["scope"]["taxonomy"]
    taxonomy_path = Path(taxonomy["path"])
    if not taxonomy_path.is_file():
        return ["taxonomy file is missing"]
    active_raw = taxonomy_path.read_bytes()
    if hashlib.sha256(active_raw).hexdigest() != taxonomy["sha256"]:
        problems.append("taxonomy sha256 changed since the run")
    active_version = yaml.safe_load(active_raw).get("taxonomy_version")
    if active_version != taxonomy.get("version"):
        problems.append("active taxonomy_version differs from the run")
    active_ids = {
        entry["id"] for entry in yaml.safe_load(active_raw).get("domains", [])
    }
    for documents in provenance["scope"]["documents"].values():
        for name, entry in documents.items():
            for stored in entry["domains"]:
                if stored["taxonomy_version"] != taxonomy.get("version"):
                    problems.append(f"{name}: stored taxonomy_version differs")
                if stored["id"] not in active_ids:
                    problems.append(f"{name}: stored id {stored['id']} is not active")
    for name, corpus in provenance["corpora"].items():
        if not corpus.get("generation"):
            problems.append(f"{name}: no generation id")
        if not corpus.get("files_sha256"):
            problems.append(f"{name}: no per-file sha256 map")
        override = corpus.get("override") or {}
        override_path = Path(override.get("path", ""))
        if not override_path.is_file() or hashlib.sha256(
            override_path.read_bytes()
        ).hexdigest() != override.get("sha256"):
            problems.append(f"{name}: override sha256 mismatch")
    return problems


def test_gate_accepts_the_run_and_refuses_a_mutated_taxonomy(tmp_path):
    searcher = _fake_searcher(tmp_path)
    queries = er.load_golden_set(str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"))
    provenance = er._scope_provenance(
        searcher,
        config_path=str(tmp_path / "config.yaml"),
        queries_path=str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"),
        queries=queries,
        effective_modes=["hybrid"],
    )
    payload = {"provenance": provenance}
    assert _gate_scope_integrity(payload) == []

    (tmp_path / "domains.yaml").write_text(
        "taxonomy_version: 2\n"
        "domains:\n"
        "  - id: dom:ops@2\n"
        "    label: Ops\n"
        "  - id: dom:unknown@2\n"
        "    label: Unknown\n"
        "    reserved: true\n",
        encoding="utf-8",
    )
    problems = _gate_scope_integrity(payload)
    assert any("sha256 changed" in problem for problem in problems)
    assert any("taxonomy_version differs" in problem for problem in problems)


# --- committed payloads (F7) -------------------------------------------------

SCOPE_RUNS = ROOT / "benchmarks" / "scope-runs"

# The report's §0 table, arm -> (hit@1, MRR@10, NDCG@10, R@5) from each
# committed payload's reports[0].metrics. Pinned here so a clone can check
# every published number without the scratch run directory.
PUBLISHED_METRICS = {
    "unscoped.json": (0.560, 0.750, 0.814, 1.000),
    "oracle.json": (0.920, 0.960, 0.970, 1.000),
    "wrong-ops.json": (0.280, 0.300, 0.305, 0.320),
    "wrong-reference.json": (0.160, 0.160, 0.160, 0.160),
    "wrong-usage.json": (0.480, 0.500, 0.505, 0.520),
    "degenerate.json": (0.560, 0.750, 0.814, 1.000),
    "sensitivity-2way.json": (0.760, 0.867, 0.901, 1.000),
    "sensitivity-long-pdf-ops.json": (0.840, 0.920, 0.941, 1.000),
    "sensitivity-changelog-usage.json": (0.920, 0.953, 0.965, 1.000),
}


@pytest.mark.parametrize("name", sorted(PUBLISHED_METRICS))
def test_committed_payload_matches_the_published_table(name):
    payload = json.loads((SCOPE_RUNS / name).read_text(encoding="utf-8"))
    metrics = payload["reports"][0]["metrics"]
    hit1, mrr, ndcg, r5 = PUBLISHED_METRICS[name]
    assert metrics["n_scored"] == 25
    assert metrics["hit@1"] == pytest.approx(hit1)
    # the report prints these to three decimals; compare at that precision
    assert metrics["mrr@10"] == pytest.approx(mrr, abs=5e-4)
    assert metrics["ndcg@10"] == pytest.approx(ndcg, abs=5e-4)
    assert metrics["recall@5"] == pytest.approx(r5)


def test_committed_payloads_carry_no_scratch_path():
    for path in SCOPE_RUNS.glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert "/tmp/" not in text, path.name
        assert "/home/" not in text, path.name


def test_long_pdf_sensitivity_moves_only_the_nine_rows():
    """The alternative the report publishes moves 9 rows and leaves the rest."""
    oracle = json.loads((SCOPE_RUNS / "oracle.json").read_text(encoding="utf-8"))
    moved = json.loads(
        (SCOPE_RUNS / "sensitivity-long-pdf-ops.json").read_text(encoding="utf-8")
    )
    oracle_rows = oracle["reports"][0]["per_query"]
    moved_rows = moved["reports"][0]["per_query"]
    assert len(oracle_rows) == len(moved_rows) == 25
    scoped = [
        i
        for i, (before, after) in enumerate(zip(oracle_rows, moved_rows), start=1)
        if before["scope"]["domains"] != after["scope"]["domains"]
    ]
    assert scoped == [5, 11, 12, 13, 14, 15, 16, 18, 20]
    assert all(moved_rows[i - 1]["scope"]["domains"] == ["dom:ops@1"] for i in scoped)
    changed_ranks = [
        (i, before["rank"], after["rank"])
        for i, (before, after) in enumerate(zip(oracle_rows, moved_rows), start=1)
        if before["rank"] != after["rank"]
    ]
    assert changed_ranks == [(9, 1, 2), (11, 1, 2), (15, 2, 1), (21, 1, 2)]
    assert sum(1 for row in moved_rows if row["rank"] == 1) == 21


def test_long_pdf_sensitivity_golden_keeps_the_questions():
    """The new golden set differs from the oracle only in the 9 scope rows."""
    oracle = er.load_golden_set(str(ROOT / "benchmarks" / "fixture" / "golden-domains.yaml"))
    moved = er.load_golden_set(str(SCOPE_RUNS / "golden-long-pdf-ops.yaml"))
    assert [row["query"] for row in oracle] == [row["query"] for row in moved]
    assert [row["expect"] for row in oracle] == [row["expect"] for row in moved]
    differs = [i for i, (a, b) in enumerate(zip(oracle, moved), start=1) if a["domains"] != b["domains"]]
    assert differs == [5, 11, 12, 13, 14, 15, 16, 18, 20]


def test_committed_override_is_the_headline_partition():
    """The override committed with the payloads is the one the headline used."""
    override = yaml.safe_load((SCOPE_RUNS / "domains.override.yaml").read_text(encoding="utf-8"))
    rationale = yaml.safe_load(
        (ROOT / "benchmarks" / "fixture" / "domains.rationale.yaml").read_text(encoding="utf-8")
    )
    assert set(override["documents"]) == {
        f"benchmarks/fixture/corpus/{name}" for name in rationale["documents"]
    }
    for name, entry in rationale["documents"].items():
        assert override["documents"][f"benchmarks/fixture/corpus/{name}"]["domains"] == entry["domains"]
