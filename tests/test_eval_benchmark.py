"""End-to-end tests for the fixture benchmark corpus (issue #118)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Ensure project root is on sys.path so tools/ imports work.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er  # noqa: E402
from guaipeca.config import CorpusConfig, GuaipecaConfig, IndexingConfig  # noqa: E402
from guaipeca.search import Searcher  # noqa: E402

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
    assert scored >= 18
    for q in queries:
        assert q["kind"] in {
            "exact_identifier",
            "table",
            "long_pdf",
            "lexical",
            "semantic",
            "distractor",
        }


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

    queries = er.load_golden_set(str(GOLDEN))
    for mode in ("dense", "bm25", "hybrid"):
        rep = er.evaluate_mode(searcher, queries, mode=mode, cutoffs=(5, 10))
        m = rep["metrics"]
        assert "recall@5" in m
        assert "recall@10" in m
        assert "mrr@10" in m
        assert "ndcg@10" in m
        assert "hit@1" in m
        assert rep["by_kind"]
        assert "exact_identifier" in rep["by_kind"]
        assert "table" in rep["by_kind"]
        assert "long_pdf" in rep["by_kind"]

    # At least one exact_identifier query should hit rank 1 in bm25
    bm25_rep = er.evaluate_mode(searcher, queries, mode="bm25", cutoffs=(5, 10))
    exact_ranks = []
    for pq in bm25_rep["per_query"]:
        if pq["kind"] == "exact_identifier":
            exact_ranks.append(pq["rank"])
    assert any(r == 1 for r in exact_ranks), (
        f"expected at least one exact_identifier rank==1 in bm25, got {exact_ranks}"
    )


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

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["model"] == "all-MiniLM-L6-v2"
    assert payload["dimensions"] == 384
    assert len(payload["reports"]) == 3
