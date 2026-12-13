"""End-to-end tests for the fixture benchmark corpus (issue #118)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# Ensure project root is on sys.path so tools/ imports work.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

from guaipeca.config import CorpusConfig, GuaipecaConfig
from guaipeca.search import Searcher

FIXTURE_DIR = ROOT / "benchmarks" / "fixture"
GOLDEN = FIXTURE_DIR / "golden.yaml"


# ---------------------------------------------------------------------------
# Fixture shape
# ---------------------------------------------------------------------------


def test_fixture_golden_set_shape():
    """The fixture golden set has the required counts and valid kinds."""
    queries = er.load_golden_set(str(GOLDEN))
    kinds = {}
    scored = 0
    for q in queries:
        kinds[q["kind"]] = kinds.get(q["kind"], 0) + 1
        if q["expect"]:
            scored += 1

    assert kinds.get("exact_identifier", 0) >= 5
    assert kinds.get("table", 0) >= 5
    assert kinds.get("long_pdf", 0) >= 5
    assert kinds.get("semantic", 0) >= 5
    assert len(queries) >= 25
    assert scored == len(queries)
    assert kinds.get("semantic", 0) * 5 >= len(queries)
    literal = sum(
        kinds.get(kind, 0) for kind in ("exact_identifier", "table", "lexical")
    )
    assert literal * 5 <= len(queries) * 3
    for q in queries:
        assert q["kind"] in {
            "exact_identifier",
            "table",
            "long_pdf",
            "lexical",
            "semantic",
        }
    assert len({q["query"] for q in queries}) == len(queries)


# ---------------------------------------------------------------------------
# Harness end-to-end
# ---------------------------------------------------------------------------


def test_harness_end_to_end_fixture(tmp_path, embedder):
    """Build the fixture index and evaluate dense/bm25/hybrid."""
    corpus_dir = FIXTURE_DIR / "corpus"
    cfg = GuaipecaConfig.from_yaml(str(FIXTURE_DIR / "config.yaml"))
    cfg.corpora = [
        CorpusConfig(
            name="benchmark-docs",
            path=str(corpus_dir),
            extensions=[".md", ".txt", ".pdf"],
            weight=1.0,
        )
    ]
    cfg.indexing.data_dir = str(tmp_path / "data")

    searcher = Searcher(config=cfg, embedding_service=embedder)
    stats = searcher.index_corpus(corpus_name="benchmark-docs", force=True)
    assert "error" not in stats, stats.get("error")
    # A corpus file that fails conversion is silently absent from the index, and
    # every query targeting it scores zero. Without MarkItDown's ``[pdf]`` extra
    # ``long_pdf.pdf`` is dropped here, which zeroes the whole ``long_pdf`` kind
    # as if the retriever had failed. Fail loudly instead; the checked-in
    # baselines are recorded with the PDF present.
    assert not stats.get("errors"), stats.get("errors")
    assert stats["files_indexed"] == len(
        [p for p in corpus_dir.iterdir() if p.is_file()]
    ), stats

    # ``files_indexed`` only counts files whose conversion and embedding did
    # not raise. A converter that returns empty text (an image-only PDF, or a
    # markitdown build that yields "" instead of raising) still bumps the
    # counter, and every query targeting that file then scores zero while the
    # new baselines look fine. Prove per-file coverage instead: every corpus
    # file must own at least one chunk, and the PDF (the only non-text source,
    # and therefore the only one with a conversion dependency) must be among
    # them.
    corpus_idx = searcher.corpora["benchmark-docs"]
    corpus_files = sorted(
        p
        for p in corpus_dir.iterdir()
        if p.is_file() and p.suffix.lower() in set(cfg.corpora[0].extensions)
    )
    assert corpus_files, "fixture corpus has no indexable files"
    for path in corpus_files:
        document = corpus_idx.get_document_text(str(path))
        assert document is not None, f"{path.name} was not indexed"
        assert document["chunk_count"] >= 1, (
            f"{path.name} produced no chunks (converter returned empty text?)"
        )

    queries = er.load_golden_set(str(GOLDEN))
    golden_kinds = {q["kind"] for q in queries if q["expect"]}
    for mode in ("dense", "bm25", "hybrid"):
        rep = er.evaluate_mode(searcher, queries, mode=mode, cutoffs=(5, 10))
        m = rep["metrics"]
        assert "recall@5" in m
        assert "recall@10" in m
        assert "mrr@10" in m
        assert "ndcg@10" in m
        assert "hit@1" in m
        assert m["n_scored"] == len(queries)
        assert set(rep["by_kind"]) == golden_kinds
        assert rep["macro"]["n_kinds"] == len(rep["by_kind"])
        assert set(rep["macro"]) == (set(m) - {"n_scored"}) | {"n_kinds"}
        for key in m:
            if key == "n_scored":
                continue
            expected = (
                sum(kind[key] for kind in rep["by_kind"].values())
                / len(rep["by_kind"])
            )
            assert rep["macro"][key] == pytest.approx(expected)
        assert len(rep["per_query"]) == len(queries)


# ---------------------------------------------------------------------------
# CLI end-to-end
# ---------------------------------------------------------------------------


def test_cli_fixture_runs(tmp_path, capsys):
    """The full CLI command runs against the fixture and produces JSON."""
    corpus_dir = FIXTURE_DIR / "corpus"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        f"corpora:\n"
        f"  - name: benchmark-docs\n"
        f"    path: {corpus_dir}\n"
        f"    extensions: [.md, .txt, .pdf]\n"
        f"embedding:\n"
        f"  model: all-MiniLM-L6-v2\n"
        f"  dimensions: 384\n"
        f"indexing:\n"
        f"  data_dir: {tmp_path / 'data'}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out.json"
    rc = er.main(
        [
            "--config",
            str(cfg_path),
            "--queries",
            str(GOLDEN),
            "--modes",
            "dense,bm25,hybrid",
            "--model",
            "all-MiniLM-L6-v2",
            "--reindex",
            "--json",
            str(out),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    # stdout should contain the three mode rows
    assert "dense" in captured.out
    assert "bm25" in captured.out
    assert "hybrid" in captured.out
    assert "macro/dense" in captured.out

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.2"
    assert payload["model"] == "all-MiniLM-L6-v2"
    assert payload["dimensions"] == 384
    assert len(payload["reports"]) == 3
    for rep in payload["reports"]:
        assert "macro" in rep
        assert rep["macro"]["n_kinds"] == len(rep["by_kind"])


# ---------------------------------------------------------------------------
# Checked-in baselines
# ---------------------------------------------------------------------------

BASELINES = [
    ROOT / "benchmarks" / "baseline-all-MiniLM-L6-v2.json",
    ROOT / "benchmarks" / "baseline-bge-small-en-v1.5.json",
]


@pytest.mark.parametrize("path", BASELINES, ids=lambda p: p.name)
def test_checked_in_baselines_are_current(path):
    """Both baselines use schema 1.2 and match the frozen golden set."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    queries = er.load_golden_set(str(GOLDEN))
    scored = [q for q in queries if q["expect"]]

    assert payload["schema_version"] == "1.2"
    assert payload["scored_queries"] == len(scored)
    assert len(payload["reports"]) == 3

    for rep in payload["reports"]:
        assert rep["metrics"]["n_scored"] == len(scored)
        assert len(rep["per_query"]) == len(queries)
        assert rep["macro"]["n_kinds"] == len(rep["by_kind"])
        for key, value in rep["macro"].items():
            if key == "n_kinds":
                continue
            expected = (
                sum(kind[key] for kind in rep["by_kind"].values())
                / len(rep["by_kind"])
            )
            assert value == pytest.approx(expected)
