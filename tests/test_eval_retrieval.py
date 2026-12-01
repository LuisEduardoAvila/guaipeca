"""Regression tests for #117 (dead scoring path) and #118 (retrieval benchmark)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# The tool lives outside the package; import it explicitly.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er  # noqa: E402


@pytest.fixture(autouse=True)
def _stub_deps():
    """Patch production dependencies so main() can run without a real model."""
    mock_config = MagicMock()
    mock_config.search.toc_rerank = False
    mock_config.search.hybrid = False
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
    mock_searcher.search.return_value = {"results": [], "total": 0}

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
        yield


def test_queries_mode_scores_and_prints(tmp_path, capsys):
    """--queries reaches the scoring path and prints the eval header."""
    golden = tmp_path / "golden.yaml"
    golden.write_text(
        'queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8"
    )
    rc = er.main(["--queries", str(golden), "--config", str(tmp_path / "cfg.yaml")])
    assert rc == 0
    captured = capsys.readouterr()
    assert "Guaipeca retrieval eval" in captured.out


def test_queries_json_writes_scoring_payload(tmp_path):
    """--json writes a scoring payload without UnboundLocalError."""
    golden = tmp_path / "golden.yaml"
    golden.write_text(
        'queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8"
    )
    out = tmp_path / "out.json"
    rc = er.main(
        ["--queries", str(golden), "--json", str(out), "--config", str(tmp_path / "cfg.yaml")]
    )
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert "golden_set" in payload
    assert "reports" in payload


def test_no_args_exits_nonzero():
    """Without --queries or --calibrate main exits with a clear message."""
    with pytest.raises(SystemExit, match="--queries is required unless --calibrate is used"):
        er.main([])


def test_calibrate_writes_calibration_json(tmp_path):
    """--calibrate --json writes the calibration report, not scoring."""
    out = tmp_path / "cal.json"
    rc = er.main(
        [
            "--calibrate",
            "--on-topic",
            "alpha",
            "--off-topic",
            "beta",
            "--json",
            str(out),
            "--config",
            str(tmp_path / "cfg.yaml"),
        ]
    )
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert "corpora" in payload


# ---------------------------------------------------------------------------
# Pure metrics (#118)
# ---------------------------------------------------------------------------


def test_compute_metrics_hand_computed():
    """Hand-computed sanity check for all metric formulas."""
    ranks = [1, 3, 7, 12, None, 2, 5, 5, 10, None]
    m = er.compute_metrics(ranks, cutoffs=[5, 10])
    assert m["recall@5"] == pytest.approx(0.5)
    assert m["recall@10"] == pytest.approx(0.7)
    assert m["mrr@10"] == pytest.approx(0.247619)
    assert m["ndcg@10"] == pytest.approx(0.352703, rel=1e-5)
    assert m["hit@1"] == pytest.approx(0.1)
    assert m["n_scored"] == 10


def test_compute_metrics_empty():
    """Empty input returns zeros for every field."""
    m = er.compute_metrics([], cutoffs=[5, 10])
    assert m["recall@5"] == 0.0
    assert m["recall@10"] == 0.0
    assert m["mrr@10"] == 0.0
    assert m["ndcg@10"] == 0.0
    assert m["hit@1"] == 0.0
    assert m["n_scored"] == 0
