"""Regression tests for #117 (dead scoring path) and #118 (retrieval benchmark)."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# The tool lives outside the package; import it explicitly.
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er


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
    mock_searcher.embedder.dimensions = 384
    mock_searcher.search.return_value = {"results": [], "total": 0}
    mock_searcher.search_bm25.return_value = {"results": [], "total": 0}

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


# ---------------------------------------------------------------------------
# #117 regression
# ---------------------------------------------------------------------------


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
    assert payload["schema_version"] == "1.3"
    assert "golden_set" in payload
    assert "reports" in payload
    assert payload["budget"]["unit"] == "chars"
    assert payload["budget"]["value"] == 5000
    assert payload["budget"]["origin"] == "config"
    for rep in payload["reports"]:
        assert "macro" in rep
        assert rep["macro"]["n_kinds"] == len(rep["by_kind"])


def test_cli_answerable_writes_report_and_prints_ans(tmp_path, capsys):
    """--answerable adds a separate report and an Ans column; retrieval stays 1.3."""
    golden = ROOT / "benchmarks" / "fixture" / "golden.yaml"
    answers = ROOT / "benchmarks" / "fixture" / "answers.yaml"
    fixture = ROOT / "tests" / "fixtures"
    plain = tmp_path / "plain.json"
    combined = tmp_path / "combined.json"
    report = tmp_path / "answerable.json"
    cache = tmp_path / "cache"
    base_args = [
        "--queries",
        str(golden),
        "--config",
        str(tmp_path / "cfg.yaml"),
        "--modes",
        "dense,bm25,hybrid",
    ]

    # Run once without --answerable to capture the byte-level payload shape.
    assert er.main([*base_args, "--json", str(plain)]) == 0
    plain_stdout = capsys.readouterr().out
    assert "Ans" not in plain_stdout

    answerer = shlex.join(
        [sys.executable, str(fixture / "canned_answerer.py")]
    )
    judge = shlex.join([sys.executable, str(fixture / "canned_judge.py")])
    rc = er.main(
        [
            *base_args,
            "--json",
            str(combined),
            "--answerable",
            "--answers",
            str(answers),
            "--answerable-json",
            str(report),
            "--judge-cache",
            str(cache),
            "--answerer-cmd",
            answerer,
            "--answerer-id",
            "test:answerer@temp0",
            "--judge-cmd",
            judge,
            "--judge-id",
            "test:judge@temp0",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert (
        "answerable: test:answerer@temp0 -> test:judge@temp0" in out
    )
    assert "Ans" in out
    assert "Ans = answerable_rate" in out

    payload = json.loads(combined.read_text(encoding="utf-8"))
    baseline = json.loads(plain.read_text(encoding="utf-8"))

    # The retrieval payload is unchanged: same schema, no answerable key, and
    # identical apart from the generation timestamp.
    assert payload["schema_version"] == "1.3"
    assert "answerable" not in payload
    assert "answerable_rate" not in json.dumps(payload)
    assert payload["budget"] == baseline["budget"]
    assert {
        key: value for key, value in payload.items() if key != "generated_at"
    } == {
        key: value for key, value in baseline.items() if key != "generated_at"
    }

    # The answerable artifact has its own schema and the canned judge's single
    # designated miss shows up as 24/25.
    answerable = json.loads(report.read_text(encoding="utf-8"))
    assert answerable["schema"] == "answerable/1"
    assert [rep["mode"] for rep in answerable["reports"]] == [
        "dense",
        "bm25",
        "hybrid",
    ]
    for rep in answerable["reports"]:
        assert rep["n"] == 25
        assert rep["answerable_rate"] == pytest.approx(24 / 25)
    assert answerable["answers"] == "benchmarks/fixture/answers.yaml"


def test_answerable_top_k_is_validated_before_index_work(tmp_path):
    """--answerable-top-k 0 fails before a Searcher can build or retrieve (J12)."""
    golden = ROOT / "benchmarks" / "fixture" / "golden.yaml"
    answers = ROOT / "benchmarks" / "fixture" / "answers.yaml"
    search_module = sys.modules["guaipeca.search"]
    search_module.Searcher.reset_mock()
    with pytest.raises(SystemExit, match="--answerable-top-k must be >= 1"):
        er.main(
            [
                "--queries",
                str(golden),
                "--config",
                str(tmp_path / "cfg.yaml"),
                "--modes",
                "dense",
                "--answerable",
                "--answers",
                str(answers),
                "--answerable-json",
                str(tmp_path / "answerable.json"),
                "--judge-cache",
                str(tmp_path / "cache"),
                "--answerable-top-k",
                "0",
                "--answerer-cmd",
                "true",
                "--answerer-id",
                "test:answerer@temp0",
                "--judge-cmd",
                "true",
                "--judge-id",
                "test:judge@temp0",
            ]
        )
    assert not search_module.Searcher.called, (
        "the top-k check ran after the searcher was built"
    )


def test_answerable_pass_is_independent_of_cutoffs(tmp_path):
    """Two cutoff sets produce identical answerable records and rate (J6)."""
    golden = ROOT / "benchmarks" / "fixture" / "golden.yaml"
    answers = ROOT / "benchmarks" / "fixture" / "answers.yaml"
    fixture = ROOT / "tests" / "fixtures"
    answerer = shlex.join(
        [sys.executable, str(fixture / "canned_answerer.py")]
    )
    judge = shlex.join([sys.executable, str(fixture / "canned_judge.py")])

    def run(cutoffs: str, name: str) -> dict:
        report = tmp_path / f"answerable-{name}.json"
        rc = er.main(
            [
                "--queries",
                str(golden),
                "--config",
                str(tmp_path / "cfg.yaml"),
                "--modes",
                "dense,bm25,hybrid",
                "--cutoffs",
                cutoffs,
                "--answerable",
                "--answers",
                str(answers),
                "--answerable-json",
                str(report),
                "--judge-cache",
                str(tmp_path / f"cache-{name}"),
                "--answerer-cmd",
                answerer,
                "--answerer-id",
                "test:answerer@temp0",
                "--judge-cmd",
                judge,
                "--judge-id",
                "test:judge@temp0",
            ]
        )
        assert rc == 0
        return json.loads(report.read_text(encoding="utf-8"))

    narrow = run("5", "narrow")
    wide = run("50", "wide")

    assert narrow["cutoffs"] != wide["cutoffs"]
    for narrow_rep, wide_rep in zip(narrow["reports"], wide["reports"]):
        assert narrow_rep["mode"] == wide_rep["mode"]
        assert narrow_rep["per_query"] == wide_rep["per_query"]
        assert narrow_rep["answerable_rate"] == wide_rep["answerable_rate"]
        assert (
            narrow_rep["context_sufficient_rate"]
            == wide_rep["context_sufficient_rate"]
        )


def test_tilde_cli_paths_are_canonicalised(tmp_path, monkeypatch):
    """``~`` in --queries/--answers reads and records the same file (J11)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "golden.yaml").write_text(
        (ROOT / "benchmarks" / "fixture" / "golden.yaml").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    (tmp_path / "answers.yaml").write_text(
        (ROOT / "benchmarks" / "fixture" / "answers.yaml").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    report = tmp_path / "answerable.json"
    fixture = ROOT / "tests" / "fixtures"
    answerer = shlex.join(
        [sys.executable, str(fixture / "canned_answerer.py")]
    )
    judge = shlex.join([sys.executable, str(fixture / "canned_judge.py")])
    rc = er.main(
        [
            "--queries",
            "~/golden.yaml",
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--modes",
            "dense",
            "--answerable",
            "--answers",
            "~/answers.yaml",
            "--answerable-json",
            str(report),
            "--judge-cache",
            str(tmp_path / "cache"),
            "--answerer-cmd",
            answerer,
            "--answerer-id",
            "test:answerer@temp0",
            "--judge-cmd",
            judge,
            "--judge-id",
            "test:judge@temp0",
        ]
    )
    assert rc == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["answers"] == str((tmp_path / "answers.yaml").resolve())
    assert payload["golden_set"] == str((tmp_path / "golden.yaml").resolve())


def test_answerable_cli_rejects_missing_inputs_before_index_work(tmp_path):
    """Every answerable input is checked before the index is touched."""
    golden = tmp_path / "golden.yaml"
    golden.write_text(
        'queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8"
    )
    answers = tmp_path / "answers.yaml"
    answers.write_text(
        "schema: answerable-answers/1\n"
        "answers:\n"
        '  - query: "test"\n'
        '    answer: "A test answer."\n'
        "    key_points: [one, two, three]\n"
        '    evidence: ["foo.md:1"]\n',
        encoding="utf-8",
    )
    base = [
        "--queries",
        str(golden),
        "--config",
        str(tmp_path / "cfg.yaml"),
        "--answers",
        str(answers),
        "--answerable",
        "--answerer-cmd",
        "true",
        "--answerer-id",
        "a:b@temp0",
        "--judge-cmd",
        "true",
        "--judge-id",
        "c:d@temp0",
        "--judge-cache",
        str(tmp_path / "cache"),
    ]
    with pytest.raises(SystemExit, match="answers file not found"):
        er.main(
            [
                "--queries",
                str(golden),
                "--config",
                str(tmp_path / "cfg.yaml"),
                "--answers",
                str(tmp_path / "missing-answers.yaml"),
                "--answerable",
                "--answerer-cmd",
                "true",
                "--answerer-id",
                "a:b@temp0",
                "--judge-cmd",
                "true",
                "--judge-id",
                "c:d@temp0",
                "--judge-cache",
                str(tmp_path / "cache"),
            ]
        )
    with pytest.raises(SystemExit, match="--answerer-id"):
        er.main(
            [
                *base,
                "--answerer-id",
                "  ",
            ]
        )
    with pytest.raises(SystemExit, match="existing cache directory"):
        er.main(
            [
                "--queries",
                str(golden),
                "--config",
                str(tmp_path / "cfg.yaml"),
                "--answers",
                str(answers),
                "--answerable",
                "--answerer-id",
                "a:b@temp0",
                "--judge-id",
                "c:d@temp0",
                "--judge-cache",
                str(tmp_path / "absent-cache"),
                "--judge-cache-readonly",
            ]
        )


def test_no_args_exits_nonzero():
    """Without --queries or --calibrate main exits with a clear message."""
    with pytest.raises(SystemExit, match="--queries is required unless --calibrate is used"):
        er.main([])


def test_budget_value_defaults_to_config_max_chars(tmp_path):
    """Without a flag the budget comes from config and is marked as such."""
    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8")
    out = tmp_path / "out.json"
    rc = er.main(
        ["--queries", str(golden), "--json", str(out), "--config", str(tmp_path / "cfg.yaml")]
    )
    assert rc == 0
    budget = json.loads(out.read_text(encoding="utf-8"))["budget"]
    assert budget["value"] == 5000
    assert budget["origin"] == "config"
    assert budget["unit"] == "chars"
    assert budget["return_mode"] == "chunks"
    assert budget["evidence"] == "chunk_text"
    assert budget["rule"] == er.BUDGET_RULE


def test_budget_chars_flag_overrides_config(tmp_path):
    """--budget-chars wins over config and is marked as a flag override."""
    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8")
    out = tmp_path / "out.json"
    rc = er.main(
        [
            "--queries",
            str(golden),
            "--json",
            str(out),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--budget-chars",
            "500",
        ]
    )
    assert rc == 0
    budget = json.loads(out.read_text(encoding="utf-8"))["budget"]
    assert budget["value"] == 500
    assert budget["origin"] == "flag"


def test_budget_chars_rejects_non_positive_value(tmp_path):
    """--budget-chars 0 exits before any index work."""
    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="budget-chars"):
        er.main(["--queries", str(golden), "--budget-chars", "0"])


def test_budget_chars_rejected_with_calibrate():
    """--budget-chars is not a silent no-op under --calibrate."""
    with pytest.raises(SystemExit, match="budget-chars"):
        er.main(["--calibrate", "--on-topic", "x", "--budget-chars", "500"])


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


# ---------------------------------------------------------------------------
# Budget rule (#122)
# ---------------------------------------------------------------------------


def _docs(*names):
    return [{"source_path": f"/docs/{name}", "location": f"/docs/{name}"} for name in names]


def test_budget_walk_charges_in_rank_order():
    """Earlier results are charged, not only the matching result's own size."""
    results = _docs("a.md", "b.md", "c.md")
    assert er.budget_walk(
        results, ["c.md"], [10, 20, 30], 60, has_text=[True, True, True]
    ) == (60, 60, True)


def test_budget_walk_exact_budget_is_a_hit():
    """Cumulative chars equal to the budget still count (the ``<=``)."""
    results = _docs("a.md", "b.md")
    assert er.budget_walk(
        results, ["b.md"], [10, 20], 30, has_text=[True, True]
    ) == (30, 30, True)


def test_budget_walk_one_char_over_is_a_miss():
    """The same inputs, one char less budget, flip the verdict."""
    results = _docs("a.md", "b.md")
    assert er.budget_walk(
        results, ["b.md"], [10, 20], 29, has_text=[True, True]
    ) == (30, 30, False)


def test_budget_walk_absent_expect_is_a_miss():
    """No match and no expect entry: (None, delivered, False)."""
    results = _docs("a.md", "b.md", "c.md")
    assert er.budget_walk(
        results, [], [10, 20, 30], 999, has_text=[True, True, True]
    ) == (None, 60, False)


def test_budget_walk_rank1_chunk_larger_than_budget():
    """A rank-1 hit larger than the budget is a miss, not a partial hit."""
    results = _docs("a.md")
    assert er.budget_walk(
        results, ["a.md"], [1209], 500, has_text=[True]
    ) == (1209, 1209, False)


def test_budget_walk_missing_matched_chunk_is_a_miss():
    """Zero delivered evidence must not read as a full recall@budget hit."""
    results = _docs("a.md")
    assert er.budget_walk(
        results, ["a.md"], [0], 25, has_text=[False]
    ) == (0, 0, False)


def test_budget_walk_missing_earlier_chunk_is_a_miss():
    """A 0-charged earlier chunk must not understate the charge into a hit."""
    results = _docs("a.md", "b.md", "c.md")
    # The rank-1 chunk is absent; charging it 0 would otherwise leave only
    # 5 chars against a 25-char budget and call the query a hit.
    assert er.budget_walk(
        results, ["c.md"], [0, 0, 5], 25, has_text=[False, False, True]
    ) == (5, 5, False)


def test_budget_walk_missing_after_match_is_irrelevant():
    """Evidence after the matching result is not charged and cannot flip it."""
    results = _docs("a.md", "b.md", "c.md")
    assert er.budget_walk(
        results, ["a.md"], [10, 0, 0], 10, has_text=[True, False, False]
    ) == (10, 10, True)


def test_budget_walk_rejects_misaligned_sizes():
    """Sizes that do not align with results must not silently charge a chunk."""
    results = _docs("a.md", "b.md")
    with pytest.raises(ValueError, match="does not match"):
        er.budget_walk(
            results, ["b.md"], [10], 100, has_text=[True, True]
        )


def test_budget_walk_rejects_misaligned_evidence_mask():
    """An evidence mask that does not align must not mark the wrong chunk."""
    results = _docs("a.md", "b.md")
    with pytest.raises(ValueError, match="does not match"):
        er.budget_walk(
            results, ["b.md"], [10, 20], 100, has_text=[True]
        )


def test_budget_walk_rejects_incoherent_evidence_mask():
    """A mask flag without a positive charge is an incoherent delivery."""
    results = _docs("a.md")
    with pytest.raises(ValueError, match=r"has_text\[0\]"):
        er.budget_walk(
            results, ["a.md"], [0], 25, has_text=[True]
        )


def test_budget_walk_rejects_non_positive_or_non_int_budget():
    """A budget must be a positive int; bool is not silently 1 char."""
    results = _docs("a.md")
    for bad in (0, -1, True, False, 1.5, "10", None):
        with pytest.raises(ValueError, match="budget"):
            er.budget_walk(
                results, ["a.md"], [10], bad, has_text=[True]
            )


class _ChunkSearcher:
    def __init__(self, chunks):
        self.chunks = chunks

    def get_chunk(self, chunk_id):
        return self.chunks.get(chunk_id)


def test_result_char_sizes_uses_full_chunk_text_not_summary():
    """The evidence is the full chunk text, not the short summary."""
    searcher = _ChunkSearcher(
        {"docs:a": {"text": "x" * 40, "summary": "s" * 5}}
    )
    results = [{"chunk_id": "docs:a", "summary": "s" * 5}]
    sizes, missing, has_text = er.result_char_sizes(searcher, results)
    assert sizes == [40]
    assert missing == []
    assert has_text == [True]


def test_result_char_sizes_records_missing_or_empty_chunk():
    """Missing chunk_id, unknown id and empty text are all size 0 and recorded."""
    searcher = _ChunkSearcher(
        {
            "docs:empty": {"text": ""},
            # "docs:absent" is deliberately not present.
        }
    )
    results = [
        {"source_path": "/docs/a.md"},
        {"chunk_id": "docs:empty"},
        {"chunk_id": "docs:absent"},
    ]
    sizes, missing, has_text = er.result_char_sizes(searcher, results)
    assert sizes == [0, 0, 0]
    assert len(missing) == 3
    assert "docs:empty" in missing
    assert "docs:absent" in missing
    assert has_text == [False, False, False]


class _RaisingChunkSearcher:
    def get_chunk(self, chunk_id):
        raise RuntimeError("index closed mid-evaluation")


def test_result_char_sizes_treats_get_chunk_exception_as_missing():
    """One failing lookup is missing evidence, not an aborted evaluation."""
    searcher = _RaisingChunkSearcher()
    results = [{"chunk_id": "docs:a"}]
    sizes, missing, has_text = er.result_char_sizes(searcher, results)
    assert sizes == [0]
    assert missing == ["docs:a"]
    assert has_text == [False]


# ---------------------------------------------------------------------------
# Budget metric (#122)
# ---------------------------------------------------------------------------


def test_compute_metrics_adds_recall_budget():
    """Budget hits add recall@budget and leave every other key unchanged."""
    ranks = [1, 3, 7, None]
    hits = [True, False, True, False]
    base = er.compute_metrics(ranks, cutoffs=[5, 10])
    with_budget = er.compute_metrics(ranks, cutoffs=[5, 10], budget_hits=hits)
    assert with_budget[er.RECALL_BUDGET_KEY] == pytest.approx(0.5)
    assert set(with_budget) == set(base) | {er.RECALL_BUDGET_KEY}
    for key, value in base.items():
        assert with_budget[key] == value


def test_compute_metrics_without_budget_hits_omits_the_key():
    """No budget_hits means no key, not a silent zero."""
    m = er.compute_metrics([1, None], cutoffs=[5, 10])
    assert er.RECALL_BUDGET_KEY not in m
    assert er.RECALL_BUDGET_KEY not in er.compute_metrics([], cutoffs=[5, 10])


def test_compute_metrics_budget_length_mismatch_raises():
    """Budget verdicts must align with ranks."""
    with pytest.raises(ValueError, match="does not match"):
        er.compute_metrics([1, 2], cutoffs=[5, 10], budget_hits=[True])


def test_compute_metrics_rejects_budget_hit_without_rank():
    """A True verdict with no rank would make recall@budget exceed rank recall."""
    with pytest.raises(ValueError, match=r"budget_hits\[0\]"):
        er.compute_metrics([None], cutoffs=[5, 10], budget_hits=[True])


def test_compute_metrics_rejects_budget_hit_beyond_cutoff():
    """A True verdict past the max cutoff is incoherent with recall@K."""
    with pytest.raises(ValueError, match=r"budget_hits\[0\]"):
        er.compute_metrics([11], cutoffs=[5, 10], budget_hits=[True])


def test_recall_budget_diverges_from_rank_recall():
    """Holding ranks fixed, moving the budget changes only recall@budget."""
    ranks = [1]
    miss = er.compute_metrics(ranks, cutoffs=[5, 10], budget_hits=[False])
    hit = er.compute_metrics(ranks, cutoffs=[5, 10], budget_hits=[True])
    assert miss["recall@10"] == hit["recall@10"] == 1.0
    assert miss[er.RECALL_BUDGET_KEY] == 0.0
    assert hit[er.RECALL_BUDGET_KEY] == 1.0




# ---------------------------------------------------------------------------
# Kind parsing (#118)
# ---------------------------------------------------------------------------


def test_kind_parsing_precedence():
    """Explicit kind field beats notes regex beats default."""
    # explicit > notes regex
    assert er._extract_kind({"kind": "foo", "notes": "kind:bar"}) == "foo"
    # notes regex > default
    assert er._extract_kind({"notes": "kind:baz some text"}) == "baz"
    # default
    assert er._extract_kind({"notes": "no kind here"}) == "uncategorized"
    # empty explicit falls through to regex/default
    assert er._extract_kind({"kind": "", "notes": "kind:qux"}) == "qux"


def test_golden_queries_kinds_distribution():
    """The real golden file has the expected kind counts."""
    queries = er.load_golden_set(str(ROOT / "tools" / "golden_queries.yaml"))
    kinds = {}
    scored = 0
    for q in queries:
        kinds[q["kind"]] = kinds.get(q["kind"], 0) + 1
        if q["expect"]:
            scored += 1
    assert kinds.get("lexical") == 8
    assert kinds.get("semantic") == 14
    assert kinds.get("distractor") == 3
    assert kinds.get("ambiguous") == 2
    assert scored == 25


# ---------------------------------------------------------------------------
# evaluate_mode dispatch and by_kind (#118)
# ---------------------------------------------------------------------------


def test_evaluate_mode_dispatch_and_by_kind():
    """evaluate_mode calls the right Searcher method and aggregates by kind."""
    calls = []

    class FakeSearcher:
        class config:
            class search:
                toc_rerank = False

        def search(self, query, top_k, corpora, hybrid, return_mode="chunks"):
            calls.append(("search", query, top_k, corpora, hybrid))
            return {
                "results": [
                    {"source_path": "/docs/a.md", "location": "/docs/a.md"},
                ]
            }

        def search_bm25(self, query, top_k, corpora):
            calls.append(("search_bm25", query, top_k, corpora))
            return {
                "results": [
                    {"source_path": "/docs/b.md", "location": "/docs/b.md"},
                ]
            }

        def get_chunk(self, chunk_id):
            return {"text": "x" * 10}

    searcher = FakeSearcher()
    queries = [
        {"query": "q1", "corpus": None, "expect": ["a.md"], "notes": "", "kind": "lexical"},
        {"query": "q2", "corpus": None, "expect": ["b.md"], "notes": "", "kind": "semantic"},
    ]

    # dense mode
    rep = er.evaluate_mode(searcher, queries, mode="dense", cutoffs=(5, 10), budget=8000)
    assert rep["mode"] == "dense"
    assert any(c[0] == "search" and c[4] is False for c in calls)
    assert "by_kind" in rep
    assert "lexical" in rep["by_kind"]
    assert "semantic" in rep["by_kind"]
    calls.clear()

    # hybrid mode
    rep = er.evaluate_mode(searcher, queries, mode="hybrid", cutoffs=(5, 10), budget=8000)
    assert any(c[0] == "search" and c[4] is True for c in calls)
    calls.clear()

    # bm25 mode
    rep = er.evaluate_mode(searcher, queries, mode="bm25", cutoffs=(5, 10), budget=8000)
    assert any(c[0] == "search_bm25" for c in calls)


def test_evaluate_mode_rejects_invalid_budget():
    """The public boundary validates the budget before touching the searcher."""
    searcher = _RankSearcher({})
    for bad in (0, -1, True, 1.5, "8000"):
        with pytest.raises(ValueError, match="budget"):
            er.evaluate_mode(searcher, [], mode="dense", budget=bad)


class _RankSearcher:
    """FakeSearcher returning per-query results to pin first-hit ranks."""

    class config:
        class search:
            toc_rerank = False

    def __init__(self, results_by_query):
        self.results_by_query = results_by_query

    def search(self, query, top_k, corpora, hybrid, return_mode="chunks"):
        return {"results": self.results_by_query.get(query, [])}

    def search_bm25(self, query, top_k, corpora):
        return {"results": self.results_by_query.get(query, [])}

    def get_chunk(self, chunk_id):
        return {"text": "x" * 10}


def test_macro_is_unweighted_mean_over_kinds():
    """Macro averages kinds, not queries: unequal sizes and singletons count once."""
    searcher = _RankSearcher(
        {
            "a hit": [{"source_path": "/docs/a.md"}],
            "a miss": [{"source_path": "/docs/x.md"}],
            "b hit": [{"source_path": "/docs/b.md"}],
            "c hit": [{"source_path": "/docs/c.md"}],
        }
    )
    queries = [
        {"query": "a hit", "corpus": None, "expect": ["a.md"], "notes": "", "kind": "alpha"},
        {"query": "a miss", "corpus": None, "expect": ["a.md"], "notes": "", "kind": "alpha"},
        {"query": "b hit", "corpus": None, "expect": ["b.md"], "notes": "", "kind": "beta"},
        {"query": "c hit", "corpus": None, "expect": ["c.md"], "notes": "", "kind": "gamma"},
    ]

    rep = er.evaluate_mode(searcher, queries, mode="dense", cutoffs=(5, 10), budget=8000)

    assert rep["macro"]["n_kinds"] == 3
    # alpha (2 queries) averages 0.5 on recall@5; beta and gamma are 1.0 each.
    assert rep["macro"]["recall@5"] == pytest.approx((0.5 + 1.0 + 1.0) / 3)
    # Pooled is a query-weighted mean: (1 + 0 + 1 + 1) / 4 = 0.75.
    assert rep["metrics"]["recall@5"] == pytest.approx(0.75)
    assert rep["macro"]["recall@5"] != pytest.approx(rep["metrics"]["recall@5"])

    for key in rep["metrics"]:
        if key == "n_scored":
            continue
        expected = sum(
            m[key] for m in rep["by_kind"].values()
        ) / len(rep["by_kind"])
        assert rep["macro"][key] == pytest.approx(expected)


def test_macro_empty_when_nothing_scored():
    """No scored queries yields zeroed macro metrics and n_kinds 0, not a crash."""
    searcher = _RankSearcher({})
    queries = [
        {"query": "skip", "corpus": None, "expect": [], "notes": "", "kind": "alpha"},
    ]

    rep = er.evaluate_mode(searcher, queries, mode="dense", cutoffs=(5, 10), budget=8000)

    assert rep["by_kind"] == {}
    assert rep["macro"]["n_kinds"] == 0
    for key, value in rep["macro"].items():
        if key != "n_kinds":
            assert value == 0.0


class _ChunkSizeSearcher:
    """Fake returning per-query results plus chunk text of controlled size."""

    class config:
        class search:
            toc_rerank = False

    def __init__(self, results_by_query, texts):
        self.results_by_query = results_by_query
        self.texts = texts

    def search(self, query, top_k, corpora, hybrid, return_mode="chunks"):
        return {"results": self.results_by_query.get(query, [])}

    def search_bm25(self, query, top_k, corpora):
        return {"results": self.results_by_query.get(query, [])}

    def get_chunk(self, chunk_id):
        if chunk_id in self.texts:
            return {"text": self.texts[chunk_id]}
        return None


def test_evaluate_mode_reports_budget_fields_per_kind_and_macro():
    """Budget recall flows into metrics, by_kind and macro."""
    searcher = _ChunkSizeSearcher(
        {
            "a hit": [
                {"source_path": "/docs/a.md", "chunk_id": "docs:a"},
            ],
            "b miss": [
                {"source_path": "/docs/x.md", "chunk_id": "docs:x"},
                {"source_path": "/docs/y.md", "chunk_id": "docs:y"},
                {"source_path": "/docs/b.md", "chunk_id": "docs:b"},
            ],
        },
        {"docs:a": "a" * 10, "docs:x": "x" * 10, "docs:y": "y" * 10, "docs:b": "b" * 10},
    )
    queries = [
        {"query": "a hit", "corpus": None, "expect": ["a.md"], "notes": "", "kind": "alpha"},
        {"query": "b miss", "corpus": None, "expect": ["b.md"], "notes": "", "kind": "beta"},
    ]

    rep = er.evaluate_mode(
        searcher, queries, mode="dense", cutoffs=(5, 10), budget=25
    )

    key = er.RECALL_BUDGET_KEY
    assert rep["per_query"][0]["chars_to_expected"] == 10
    assert rep["per_query"][0]["budget_hit"] is True
    assert rep["per_query"][1]["rank"] == 3
    assert rep["per_query"][1]["chars_to_expected"] == 30
    assert rep["per_query"][1]["budget_hit"] is False
    assert rep["metrics"][key] == pytest.approx(0.5)
    assert rep["by_kind"]["alpha"][key] == 1.0
    assert rep["by_kind"]["beta"][key] == 0.0
    assert rep["macro"][key] == pytest.approx(0.5)
    for aggregate in (rep["metrics"], rep["by_kind"]["alpha"], rep["macro"]):
        assert key in aggregate


def test_evaluate_mode_flags_missing_chunk_text(capsys):
    """A missing chunk is charged 0, counted, reported, and scored a budget miss."""
    searcher = _ChunkSizeSearcher(
        {
            "q": [
                {"source_path": "/docs/a.md", "chunk_id": "docs:gone"},
            ],
        },
        {},
    )
    queries = [
        {"query": "q", "corpus": None, "expect": ["a.md"], "notes": "", "kind": "alpha"},
    ]

    rep = er.evaluate_mode(
        searcher, queries, mode="dense", cutoffs=(5, 10), budget=25
    )

    assert rep["budget_missing_chunks"] == 1
    assert rep["per_query"][0]["rank"] == 1
    assert rep["per_query"][0]["chars_to_expected"] == 0
    # Zero delivered evidence is a budget miss, not a full recall@budget hit.
    assert rep["per_query"][0]["budget_hit"] is False
    assert rep["metrics"][er.RECALL_BUDGET_KEY] == 0.0
    err = capsys.readouterr().err
    assert "warning" in err
    assert "docs:gone" in err


def test_evaluate_mode_counts_only_missing_chunks_in_charged_prefix(capsys):
    """Uncharged results (after the match, or with no match) are not counted."""
    searcher = _ChunkSizeSearcher(
        {
            "hit first": [
                {"source_path": "/docs/a.md", "chunk_id": "docs:a"},
                {"source_path": "/docs/x.md", "chunk_id": "docs:gone-after"},
            ],
            "no hit": [
                {"source_path": "/docs/x.md", "chunk_id": "docs:gone-no-hit"},
            ],
        },
        {"docs:a": "a" * 10},
    )
    queries = [
        {"query": "hit first", "corpus": None, "expect": ["a.md"], "notes": "", "kind": "alpha"},
        {"query": "no hit", "corpus": None, "expect": ["z.md"], "notes": "", "kind": "alpha"},
    ]

    rep = er.evaluate_mode(
        searcher, queries, mode="dense", cutoffs=(5, 10), budget=25
    )

    # The first query matches rank 1, so the second result is never charged;
    # the second query never matches, so nothing is charged at all.
    assert rep["budget_missing_chunks"] == 0
    assert "warning" not in capsys.readouterr().err


def test_evaluate_mode_counts_missing_chunks_inside_the_charged_prefix(capsys):
    """A missing chunk before the match is charged-prefix evidence and counts."""
    searcher = _ChunkSizeSearcher(
        {
            "q": [
                {"source_path": "/docs/x.md", "chunk_id": "docs:gone"},
                {"source_path": "/docs/b.md", "chunk_id": "docs:b"},
            ],
        },
        {"docs:b": "b" * 10},
    )
    queries = [
        {"query": "q", "corpus": None, "expect": ["b.md"], "notes": "", "kind": "alpha"},
    ]

    rep = er.evaluate_mode(
        searcher, queries, mode="dense", cutoffs=(5, 10), budget=25
    )

    assert rep["per_query"][0]["rank"] == 2
    assert rep["budget_missing_chunks"] == 1
    err = capsys.readouterr().err
    assert "warning" in err
    assert "docs:gone" in err


class _RaisingSearcher(_RankSearcher):
    def get_chunk(self, chunk_id):
        raise RuntimeError("index closed mid-evaluation")


def test_evaluate_mode_survives_get_chunk_exception(capsys):
    """A raising lookup is recorded as missing evidence, not an abort."""
    searcher = _RaisingSearcher({"q": [{"source_path": "/docs/a.md"}]})
    queries = [
        {"query": "q", "corpus": None, "expect": ["a.md"], "notes": "", "kind": "alpha"},
    ]

    rep = er.evaluate_mode(
        searcher, queries, mode="dense", cutoffs=(5, 10), budget=25
    )

    assert rep["per_query"][0]["rank"] == 1
    assert rep["per_query"][0]["budget_hit"] is False
    assert rep["budget_missing_chunks"] == 1
    assert "warning" in capsys.readouterr().err



def test_print_report_prints_macro_rows(capsys):
    """The macro block is labelled, uses macro/<mode>, and ends in k."""
    rep = {
        "mode": "dense",
        "cutoffs": [5, 10],
        "metrics": {
            "recall@5": 0.5,
            "recall@10": 0.75,
            "mrr@10": 0.5,
            "ndcg@10": 0.5,
            "hit@1": 0.5,
            "recall@budget": 0.25,
            "n_scored": 2,
        },
        "macro": {
            "recall@5": 0.6,
            "recall@10": 0.8,
            "mrr@10": 0.6,
            "ndcg@10": 0.6,
            "hit@1": 0.6,
            "recall@budget": 0.3,
            "n_kinds": 2,
        },
        "by_kind": {
            "alpha": {
                "recall@5": 0.5,
                "recall@10": 0.75,
                "mrr@10": 0.5,
                "ndcg@10": 0.5,
                "hit@1": 0.5,
                "recall@budget": 0.25,
                "n_scored": 2,
            },
        },
    }

    er.print_report(
        [rep], scored_total=2, model_name="fake-model", dimensions=384,
        config_path="fake.yaml", budget=500,
    )
    out = capsys.readouterr().out
    assert "budget: 500 chars" in out
    assert "B@500" in out
    assert "Macro average (each kind counts once; k = number of kinds)" in out
    macro_line = next(line for line in out.splitlines() if line.startswith("macro/dense"))
    assert macro_line.rstrip().endswith("2")
    assert "macro" not in next(
        line for line in out.splitlines() if line.startswith("dense ")
    )


def test_print_report_missing_budget_metric_exits():
    """A pre-1.3 report names the missing metric instead of raising KeyError."""
    rep = {
        "mode": "dense",
        "cutoffs": [5, 10],
        "metrics": {
            "recall@5": 0.5,
            "recall@10": 0.75,
            "mrr@10": 0.5,
            "ndcg@10": 0.5,
            "hit@1": 0.5,
            "n_scored": 2,
        },
        "by_kind": {},
    }

    with pytest.raises(SystemExit) as exc:
        er.print_report(
            [rep], scored_total=2, model_name="fake-model", dimensions=384,
            config_path="fake.yaml", budget=500,
        )
    message = str(exc.value)
    assert "dense" in message
    assert er.RECALL_BUDGET_KEY in message
    assert "1.3" in message


def test_print_per_query_marks_hit_budget_miss_and_miss(capsys):
    """A rank in budget prints bare, past budget prints ``!``, no rank prints ``.``."""
    rep = {
        "mode": "dense",
        "per_query": [
            {"query": "fits", "rank": 1, "budget_hit": True},
            {"query": "too big", "rank": 2, "budget_hit": False},
            {"query": "absent", "rank": None, "budget_hit": False},
        ],
    }

    er.print_per_query([rep])
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip().startswith("[")]
    assert "  1]" in lines[0]
    assert " 2!]" in lines[1]
    assert "  .]" in lines[2]
    assert "'!' = found but past the budget" in out


def test_print_per_query_missing_budget_hit_exits():
    """A pre-1.3 per-query row names the query and key instead of KeyError."""
    rep = {
        "mode": "dense",
        "per_query": [{"query": "no verdict", "rank": 1}],
    }

    with pytest.raises(SystemExit) as exc:
        er.print_per_query([rep])
    message = str(exc.value)
    assert "no verdict" in message
    assert "budget_hit" in message
    assert "1.3" in message


def test_unknown_mode_still_errors(tmp_path):
    """An invalid mode in --modes raises SystemExit."""
    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: "test"\n    expect: ["f.md"]\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="unknown mode"):
        er.main(["--queries", str(golden), "--modes", "dense,foobar"])


def test_toc_rerank_does_not_add_bm25(tmp_path):
    """--toc-rerank only adds variants for dense and hybrid, not bm25."""
    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: x\n    expect: []\n', encoding="utf-8")
    out = tmp_path / "out.json"
    rc = er.main(
        ["--queries", str(golden), "--modes", "bm25", "--toc-rerank", "--json", str(out)]
    )
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [r["mode"] for r in payload["reports"]] == ["bm25"]


def test_null_queries_golden_set_exits_cleanly(tmp_path):
    """A golden set with `queries:` null exits with the empty-set message."""
    golden = tmp_path / "golden.yaml"
    golden.write_text("queries:\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="golden set is empty"):
        er.main(["--queries", str(golden)])


def test_duplicate_modes_are_deduped(tmp_path):
    """--modes dense,DENSE evaluates dense once."""
    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: x\n    expect: []\n', encoding="utf-8")
    out = tmp_path / "out.json"
    rc = er.main(
        ["--queries", str(golden), "--modes", "dense,DENSE", "--json", str(out)]
    )
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [r["mode"] for r in payload["reports"]] == ["dense"]


def test_model_override_reaches_embedder_and_names_output(tmp_path):
    """--model overrides config and names the JSON / report output."""
    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: "t"\n    expect: ["f.md"]\n', encoding="utf-8")
    out = tmp_path / "out.json"
    rc = er.main(
        [
            "--queries",
            str(golden),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--model",
            "my-model",
            "--dimensions",
            "512",
            "--json",
            str(out),
        ]
    )
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["model"] == "my-model"
    assert payload["dimensions"] == 512


def test_dimension_mismatch_errors_clearly(tmp_path):
    """A FAISS dimension mismatch produces a clear SystemExit."""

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
    mock_config.embedding.dimensions = 768  # embedder says 768
    mock_config.embedding.cache_dir = "/tmp/fake"
    mock_config.embedding.preprocess = False
    mock_config.embedding.cache_ttl_seconds = 0
    mock_config.embedding.cache_max_entries = 0
    mock_config.indexing.data_dir = str(tmp_path / "data")
    mock_config.corpora = []

    mock_cfg_cls = MagicMock()
    mock_cfg_cls.from_yaml.return_value = mock_config

    # Build a fake corpus index with d=384
    fake_corpus = MagicMock()
    fake_corpus._faiss_index = MagicMock()
    fake_corpus._faiss_index.ntotal = 10
    fake_corpus._faiss_index.d = 384  # but embedder is 768
    fake_corpus._bm25_retriever = None
    fake_corpus._bm25_corpus_texts = []

    mock_searcher = MagicMock()
    mock_searcher.corpora = {"docs": fake_corpus}
    mock_searcher.embedder.dimensions = 768

    golden = tmp_path / "golden.yaml"
    golden.write_text('queries:\n  - query: "t"\n    expect: ["f.md"]\n', encoding="utf-8")

    with patch.dict(
        sys.modules,
        {
            "guaipeca.config": MagicMock(GuaipecaConfig=mock_cfg_cls),
            "guaipeca.converter": MagicMock(Converter=MagicMock()),
            "guaipeca.embedding": MagicMock(EmbeddingService=MagicMock()),
            "guaipeca.search": MagicMock(Searcher=MagicMock(return_value=mock_searcher)),
        },
    ), pytest.raises(SystemExit, match="dimension"):
        er.main(
            ["--queries", str(golden), "--config", str(tmp_path / "cfg.yaml")]
        )


# ---------------------------------------------------------------------------
# Output safety (PR #166 review, finding J4)
# ---------------------------------------------------------------------------


def test_check_output_paths_rejects_aliases(tmp_path):
    """An output may not alias an input, the cache, or the other output."""
    tracked = ROOT / "benchmarks" / "answerable" / "report.json"
    golden = tmp_path / "golden.yaml"
    config = tmp_path / "cfg.yaml"
    answers = tmp_path / "answers.yaml"
    for path in (golden, config, answers):
        path.write_text("x", encoding="utf-8")
    cache = tmp_path / "cache"
    cache.mkdir()

    common = {
        "queries": str(golden),
        "config": str(config),
        "answers": str(answers),
        "cache_dir": str(cache),
        "prompts": (),
    }

    # Output equals an input file.
    with pytest.raises(SystemExit, match="may not alias an input|is a tracked file"):
        er.check_output_paths(
            json_out=None, answerable_json=str(golden), **common
        )

    # Output and output collide.
    with pytest.raises(SystemExit, match="must be different paths"):
        er.check_output_paths(
            json_out=str(tmp_path / "same.json"),
            answerable_json=str(tmp_path / "same.json"),
            **common,
        )

    # Output inside the judge cache would pollute the content-addressed store.
    with pytest.raises(SystemExit, match="inside the judge cache"):
        er.check_output_paths(
            json_out=None,
            answerable_json=str(cache / "report.json"),
            **common,
        )

    # The checked-in artifact needs an explicit re-record switch.
    with pytest.raises(SystemExit, match="pass --force"):
        er.check_output_paths(
            json_out=None, answerable_json=str(tracked), **common
        )
    # --json is guarded too: a retrieval run must not clobber the reviewed
    # artifact with a schema-1.3 payload, with or without --answerable.
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.check_output_paths(
            json_out=str(tracked), answerable_json=None, **common
        )
    # --json may not overwrite the gold answers either, even when this run
    # did not ask for --answerable.
    with pytest.raises(SystemExit, match="may not alias an input|is a tracked file"):
        er.check_output_paths(
            json_out=str(answers), answerable_json=None, **common
        )
    # --force is the explicit re-record switch for --answerable-json, and a
    # readonly replay writes no report at all, so neither is refused.
    er.check_output_paths(
        json_out=None, answerable_json=str(tracked), force=True, **common
    )
    er.check_output_paths(
        json_out=None, answerable_json=str(tracked), readonly=True, **common
    )
    # --force is not a licence to write a schema-1.3 retrieval payload over
    # the answerable artifact: only --answerable-json may target it.
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.check_output_paths(
            json_out=str(tracked), answerable_json=None, force=True, **common
        )
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.check_output_paths(
            json_out=str(tracked),
            answerable_json=str(tracked.with_name("other.json")),
            force=True,
            **common,
        )


def test_tracked_outputs_are_refused_regardless_of_input_overrides(tmp_path):
    """An overridden input flag cannot legalise writing a checked-in artifact."""
    decoy = tmp_path / "answers.yaml"
    decoy.write_text("schema: answerable-answers/1\nanswers: []\n", encoding="utf-8")
    common = {
        "queries": str(tmp_path / "golden.yaml"),
        "config": str(tmp_path / "cfg.yaml"),
        "answerable_json": None,
        "cache_dir": None,
        "prompts": (),
    }

    # --answers points at a scratch file, so the old input-alias rule would
    # have allowed this; the tracked-file rule refuses it anyway.
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.check_output_paths(
            json_out=str(ROOT / "benchmarks" / "fixture" / "answers.yaml"),
            answers=str(decoy),
            **common,
        )
    # Not limited to the benchmark artifacts: any tracked file is refused.
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.check_output_paths(
            json_out=str(ROOT / "README.md"), answers=str(decoy), **common
        )
    # An untracked output is still allowed.
    er.check_output_paths(
        json_out=str(tmp_path / "out.json"), answers=str(decoy), **common
    )


def test_output_guard_fails_closed_only_inside_the_repo_without_git(
    tmp_path, monkeypatch
):
    """A git-less checkout refuses in-repo outputs, not scratch writes (J3)."""

    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(er, "_TRACKED_CACHE", None)
    monkeypatch.setattr(er, "_TRACKED_FAILED", False)
    monkeypatch.setattr(er.subprocess, "run", no_git)

    common = {
        "queries": str(tmp_path / "golden.yaml"),
        "config": str(tmp_path / "cfg.yaml"),
        "answers": str(tmp_path / "answers.yaml"),
        "cache_dir": None,
        "prompts": (),
    }

    # An output outside the checkout cannot alias a tracked file of this
    # checkout, so a scratch write still works in a container or a source
    # tarball (finding J3).
    er.check_output_paths(
        json_out=str(tmp_path / "out.json"),
        answerable_json=None,
        **common,
    )

    # A brand-new path inside the repository cannot be proven untracked
    # without git, so the run aborts rather than guessing and possibly
    # clobbering a checked-in file.
    with pytest.raises(SystemExit, match="git unavailable"):
        er.check_output_paths(
            json_out=str(ROOT / "scratch-output.json"),
            answerable_json=None,
            **common,
        )

    # The reviewed artifacts stay protected by a static list that needs no
    # git at all.
    for target in (
        ROOT / "benchmarks" / "answerable" / "report.json",
        ROOT / "benchmarks" / "fixture" / "answers.yaml",
        ROOT / "benchmarks" / "fixture" / "golden.yaml",
        ROOT / "benchmarks" / "answerable" / "prompts" / "answerer.md",
        ROOT / "benchmarks" / "answerable" / "prompts" / "judge.md",
    ):
        with pytest.raises(SystemExit, match="is a tracked file"):
            er.check_output_paths(
                json_out=str(target), answerable_json=None, **common
            )

    # The report keeps its explicit re-record switch, and --json may never
    # target it even with --force.
    report = ROOT / "benchmarks" / "answerable" / "report.json"
    with pytest.raises(SystemExit, match="pass --force"):
        er.check_output_paths(
            json_out=None, answerable_json=str(report), **common
        )
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.check_output_paths(
            json_out=str(report),
            answerable_json=None,
            force=True,
            **common,
        )
    # The documented --force re-record is cleared by an explicit switch and
    # must not be dead-ended by the missing tracked-file set (finding J3).
    er.check_output_paths(
        json_out=None,
        answerable_json=str(report),
        force=True,
        **common,
    )
    # --force-json is the matching explicit switch for a generated baseline.
    er.check_output_paths(
        json_out=str(ROOT / "benchmarks" / "baseline-scratch.json"),
        answerable_json=None,
        force_json=True,
        **common,
    )

    # A run that writes nothing has nothing to protect.
    er.check_output_paths(json_out=None, answerable_json=None, **common)


def test_tilde_and_git_env_cannot_smuggle_a_tracked_output(tmp_path, monkeypatch):
    """The guard and the writer canonicalise alike, and GIT_DIR is ignored."""
    tracked = ROOT / "benchmarks" / "answerable" / "report.json"
    common = {
        "queries": str(tmp_path / "golden.yaml"),
        "config": str(tmp_path / "cfg.yaml"),
        "answers": None,
        "cache_dir": None,
        "prompts": (),
    }

    # A literal ~ that expands to the tracked report must be refused, and the
    # writer must resolve it the same way (no guard/writer disagreement).
    tilde = "~/" + tracked.relative_to(Path.home()).as_posix()
    with pytest.raises(SystemExit, match="pass --force|tracked file"):
        er.check_output_paths(
            json_out=None, answerable_json=tilde, **common
        )
    assert er._canonical(tilde) == tracked.resolve()

    # GIT_DIR pointing at another repository must not hide this one's files.
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    with pytest.raises(SystemExit, match="tracked file"):
        er.check_output_paths(
            json_out=str(ROOT / "benchmarks" / "fixture" / "answers.yaml"),
            answerable_json=None,
            **common,
        )


def test_default_answers_path_is_repo_anchored(tmp_path, monkeypatch):
    """The default --answers must not move when the tool runs from another cwd."""
    default = Path(er.DEFAULT_ANSWERS_PATH)
    assert default.is_absolute()
    assert default == ROOT / "benchmarks" / "fixture" / "answers.yaml"

    # Run the guard from an unrelated directory with an absolute --json aimed
    # at the tracked answers. A cwd-relative default would resolve elsewhere
    # and the guard would miss the alias.
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="may not alias an input|is a tracked file"):
        er.check_output_paths(
            queries=str(tmp_path / "golden.yaml"),
            config=str(tmp_path / "cfg.yaml"),
            json_out=str(ROOT / "benchmarks" / "fixture" / "answers.yaml"),
            answerable_json=None,
            answers=er.DEFAULT_ANSWERS_PATH,
            cache_dir=None,
            prompts=(),
        )


def test_answerable_cli_needs_force_and_readonly_writes_nothing(
    tmp_path, capsys
):
    """The tracked report is protected and a readonly replay writes nothing."""
    golden = tmp_path / "golden.yaml"
    golden.write_text(
        'queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8"
    )
    config = tmp_path / "cfg.yaml"
    config.write_text("corpora: []\n", encoding="utf-8")
    answers = tmp_path / "answers.yaml"
    answers.write_text(
        "schema: answerable-answers/1\n"
        "answers:\n"
        '  - query: "test"\n'
        '    answer: "A test answer."\n'
        "    key_points: [one]\n"
        '    evidence: ["foo.md:1"]\n',
        encoding="utf-8",
    )
    fixture = ROOT / "tests" / "fixtures"
    base = [
        "--queries", str(golden),
        "--config", str(config),
        "--modes", "dense",
        "--answerable",
        "--answers", str(answers),
        "--judge-cache", str(tmp_path / "cache"),
        "--answerer-cmd", shlex.join([sys.executable, str(fixture / "canned_answerer.py")]),
        "--answerer-id", "test:answerer@temp0",
        "--judge-cmd", shlex.join([sys.executable, str(fixture / "canned_judge.py")]),
        "--judge-id", "test:judge@temp0",
    ]

    # Default --answerable-json is the checked-in path: refused before any
    # index work unless --force says this is an explicit re-record.
    with pytest.raises(SystemExit, match="pass --force"):
        er.main(list(base))

    written = tmp_path / "recorded.json"
    assert er.main([*base, "--answerable-json", str(written)]) == 0
    assert written.is_file()

    readonly = tmp_path / "readonly.json"
    assert er.main(
        [
            *base,
            "--answerable-json", str(readonly),
            "--judge-cache-readonly",
        ]
    ) == 0
    assert not readonly.exists(), "readonly replay must not write a report"
    assert "not writing the answerable JSON" in capsys.readouterr().out


def test_retrieval_json_cannot_overwrite_gold_answers_without_answerable(
    tmp_path,
):
    """--json is guarded even on a run that did not ask for --answerable (J1)."""
    for target in (
        ROOT / "benchmarks" / "fixture" / "answers.yaml",
        ROOT / "benchmarks" / "answerable" / "report.json",
    ):
        with pytest.raises(
            SystemExit,
            match="may not alias an input|is a tracked file",
        ):
            er.main(
                [
                    "--queries",
                    str(ROOT / "benchmarks" / "fixture" / "golden.yaml"),
                    "--config",
                    str(tmp_path / "cfg.yaml"),
                    "--json",
                    str(target),
                ]
            )


def test_force_never_lets_json_write_the_answerable_report(tmp_path):
    """--force re-records --answerable-json; --json can never target it (J2)."""
    tracked = ROOT / "benchmarks" / "answerable" / "report.json"
    before = tracked.read_bytes()
    golden = tmp_path / "golden.yaml"
    golden.write_text(
        'queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8"
    )
    config = tmp_path / "cfg.yaml"
    config.write_text("corpora: []\n", encoding="utf-8")
    answers = tmp_path / "answers.yaml"
    answers.write_text(
        "schema: answerable-answers/1\n"
        "answers:\n"
        '  - query: "test"\n'
        '    answer: "A test answer."\n'
        "    key_points: [one]\n"
        '    evidence: ["foo.md:1"]\n',
        encoding="utf-8",
    )
    fixture = ROOT / "tests" / "fixtures"
    base = [
        "--queries", str(golden),
        "--config", str(config),
        "--modes", "dense",
        "--answerable",
        "--answers", str(answers),
        "--judge-cache", str(tmp_path / "cache"),
        "--answerer-cmd", shlex.join([sys.executable, str(fixture / "canned_answerer.py")]),
        "--answerer-id", "test:answerer@temp0",
        "--judge-cmd", shlex.join([sys.executable, str(fixture / "canned_judge.py")]),
        "--judge-id", "test:judge@temp0",
    ]

    # --force is the answerable re-record switch, so it must not let a
    # schema-1.3 --json payload replace the reviewed artifact. The answerable
    # output points elsewhere so this is the re-record-plus-JSON case, not the
    # "two outputs are the same path" case.
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.main(
            [
                *base,
                "--json", str(tracked),
                "--answerable-json", str(tmp_path / "recorded.json"),
                "--force",
            ]
        )
    # Without --answerable there is no answerable output at all, and --force
    # still does not open the artifact to --json.
    with pytest.raises(SystemExit, match="is a tracked file"):
        er.main(
            [
                "--queries", str(golden),
                "--config", str(config),
                "--json", str(tracked),
                "--force",
            ]
        )
    assert tracked.read_bytes() == before, "the artifact must be untouched"


def test_documented_baseline_commands_use_the_force_json_switch(tmp_path):
    """The tracked-file guard must not block the README's baseline commands (J2)."""
    readme = (ROOT / "benchmarks" / "README.md").read_text(encoding="utf-8")
    blocks = [
        block
        for block in readme.split("```")
        if "--json benchmarks/baseline-" in block
    ]
    assert len(blocks) == 2, "the README still documents both baseline commands"

    targets = []
    for block in blocks:
        assert "--force-json" in block, (
            "every documented baseline command must carry the explicit switch"
        )
        targets.append(block.split("--json ", 1)[1].split()[0])

    common = {
        "queries": str(tmp_path / "golden.yaml"),
        "config": str(tmp_path / "cfg.yaml"),
        "answerable_json": None,
        "answers": str(tmp_path / "answers.yaml"),
        "cache_dir": None,
        "prompts": (),
    }
    tracked = er._tracked_paths()
    assert tracked is not None
    for rel in targets:
        target = (ROOT / rel).resolve()
        assert target in tracked, f"{rel} is documented as a tracked baseline"
        # Without the explicit switch the guard still refuses the generated
        # baseline, so the overwrite is never accidental.
        with pytest.raises(SystemExit, match="is a tracked file"):
            er.check_output_paths(json_out=str(target), **common)
        # The documented command works with it.
        er.check_output_paths(
            json_out=str(target), force_json=True, **common
        )

    # The switch is scoped to --json targets: it never unlocks the reviewed
    # answerable report or the gold data, and it is not a general override for
    # an arbitrary tracked file.
    for rel in (
        "benchmarks/answerable/report.json",
        "benchmarks/fixture/answers.yaml",
        "benchmarks/fixture/golden.yaml",
        "README.md",
    ):
        with pytest.raises(SystemExit, match="is a tracked file"):
            er.check_output_paths(
                json_out=str(ROOT / rel), force_json=True, **common
            )


def test_force_json_lets_the_documented_baseline_command_through(
    tmp_path, monkeypatch
):
    """--force-json parses and reaches the writer for a tracked baseline (J2)."""
    tracked = ROOT / "benchmarks" / "baseline-all-MiniLM-L6-v2.json"
    before = tracked.read_bytes()
    golden = tmp_path / "golden.yaml"
    golden.write_text(
        'queries:\n  - query: "test"\n    expect: ["foo.md"]\n', encoding="utf-8"
    )
    argv = [
        "--queries",
        str(golden),
        "--config",
        str(tmp_path / "cfg.yaml"),
        "--json",
        str(tracked),
    ]

    written = []
    monkeypatch.setattr(
        er, "_write_json", lambda path, payload: written.append(path)
    )

    with pytest.raises(SystemExit, match="force-json"):
        er.main(list(argv))
    assert written == [], "the guard must refuse before any index work"

    assert er.main([*argv, "--force-json"]) == 0
    assert written == [str(tracked)]
    assert tracked.read_bytes() == before, "the test writer must not touch it"


def test_write_json_is_atomic_and_leaves_no_temp_file(tmp_path):
    """A report write goes through temp + replace, not a truncating write."""
    target = tmp_path / "out.json"
    er._write_json(str(target), {"a": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1}
    er._write_json(str(target), {"a": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["out.json"]
