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

import eval_helpers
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

    # The semantic evidence notes carry the concept, the answering passage and
    # the near misses; an empty or marker-less note means the review claim is
    # not backed by the golden set.
    for q in queries:
        if q["kind"] != "semantic":
            continue
        notes = q["notes"].strip()
        assert notes, f"semantic query {q['query']!r} has empty notes"
        for marker in ("concept:", "answer:"):
            assert marker in notes, (
                f"semantic query {q['query']!r} notes lack {marker!r}"
            )

    # An ``expect`` entry that names no corpus file can never score, so a typo
    # or a renamed file becomes a guaranteed miss that a re-record freezes in.
    # Use the same case-insensitive substring rule as ``_matches`` and name both
    # the offending entry and the files that do exist.
    basenames = sorted({path.name for path in eval_helpers.scan_corpus_files()})
    assert basenames, "fixture corpus has no indexable files"
    for q in queries:
        for entry in q["expect"]:
            assert any(
                er._matches({"filename": name}, entry) for name in basenames
            ), (
                f"{GOLDEN.name}: {q['query']!r} expects {entry!r}, which matches "
                f"none of the fixture corpus basenames {basenames}"
            )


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

    # ``files_indexed`` only counts files whose conversion and embedding did
    # not raise. A converter that returns empty text (an image-only PDF, or a
    # markitdown build that yields "" instead of raising) still bumps the
    # counter, and every query targeting that file then scores zero while the
    # new baselines look fine. Prove per-file coverage instead: every corpus
    # file must own at least one chunk, and the PDF (the only non-text source,
    # and therefore the only one with a conversion dependency) must be among
    # them.
    corpus_idx = searcher.corpora["benchmark-docs"]
    # Compare against the set the indexer actually scans, not every flat file
    # in the directory: the shared helper applies ``_scan_files``, which filters
    # by extension, recurses, honours ``exclude_dirs`` and skips oversized
    # files. A stray ``.DS_Store`` or a valid nested corpus file must not make a
    # correct index look incomplete.
    corpus_files = eval_helpers.scan_corpus_files()
    assert corpus_files, "fixture corpus has no indexable files"
    assert stats["files_indexed"] == len(corpus_files), stats
    for path in corpus_files:
        document = corpus_idx.get_document_text(str(path))
        assert document is not None, f"{path.name} was not indexed"
        assert document["chunk_count"] >= 1, (
            f"{path.name} produced no chunks (converter returned empty text?)"
        )

    # The checked-in baselines record how many chunks this corpus produced.
    # Counting files is not enough: adding, removing or changing an indexable
    # file can change the chunk set (and therefore every recorded rank) while
    # the per-file loop still passes. Compare the live chunk count to the
    # frozen baselines so a stale corpus state cannot stay green.
    live_chunks = len(corpus_idx._chunks)
    for baseline in BASELINES:
        payload = json.loads(baseline.read_text(encoding="utf-8"))
        recorded = {
            corpus["name"]: corpus["chunks"] for corpus in payload["corpora"]
        }
        assert recorded.get("benchmark-docs") == live_chunks, (
            f"{baseline.name} records {recorded.get('benchmark-docs')} chunks "
            f"but the fixture indexes {live_chunks}; re-record the baseline"
        )

    queries = er.load_golden_set(str(GOLDEN))
    golden_kinds = {q["kind"] for q in queries if q["expect"]}

    # The live run uses the MiniLM embedder fixture, so its pooled numbers must
    # stay close to the checked-in MiniLM baseline (see the tolerance below).
    minilm_path = ROOT / "benchmarks" / "baseline-all-MiniLM-L6-v2.json"
    minilm_baseline = json.loads(minilm_path.read_text(encoding="utf-8"))
    minilm_recorded = {
        r["mode"]: r["metrics"] for r in minilm_baseline["reports"]
    }

    for mode in ("dense", "bm25", "hybrid"):
        rep = er.evaluate_mode(
            searcher, queries, mode=mode, cutoffs=(5, 10), budget=8000
        )
        m = rep["metrics"]
        assert "recall@5" in m
        assert "recall@10" in m
        assert "mrr@10" in m
        assert "ndcg@10" in m
        assert "hit@1" in m
        assert er.RECALL_BUDGET_KEY in m
        assert m["n_scored"] == len(queries)
        # At the default 8000-char config budget this fixture never truncates,
        # so budget recall equals rank recall here. That equality is a property
        # of this corpus, not an invariant; require only the true-by-construction
        # bound so a future legitimate chunking change does not fail it.
        assert m[er.RECALL_BUDGET_KEY] <= m["recall@10"]
        assert rep["budget_missing_chunks"] == 0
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

        # Behavioural floor: require at least one actual hit per mode. Every
        # structural assertion above still passes on a zero-result run, where
        # all ranks are ``None``, all metrics are ``0``, the keys and counts
        # match and the macro averages are consistently zero.
        assert any(pq["rank"] is not None for pq in rep["per_query"]), (
            f"{mode}: no query hit anything; the retriever returned nothing"
        )

        # Compare the live pooled numbers to the checked-in baseline with a
        # tolerance rather than exact per-query rank equality: the ONNX runtime
        # build and platform can differ between the recording box and CI, and
        # near-ties can flip rank. A flaky gate would be worse than a loose one.
        # The ±0.2 band catches a large regression or a zero-result run, not a
        # swapped model: the two checked-in models differ by less than 0.2 on
        # every pooled metric. Model identity is pinned by the baseline metadata
        # test and the ``embedder`` fixture, not by this tolerance.
        assert abs(m["recall@10"] - minilm_recorded[mode]["recall@10"]) <= 0.2, (
            f"{mode}: recall@10 {m['recall@10']:.4f} deviates from the recorded "
            f"MiniLM baseline {minilm_recorded[mode]['recall@10']:.4f} by more "
            "than 0.2; re-record or investigate the model/runtime change"
        )
        assert abs(m["mrr@10"] - minilm_recorded[mode]["mrr@10"]) <= 0.2, (
            f"{mode}: mrr@10 {m['mrr@10']:.4f} deviates from the recorded "
            f"MiniLM baseline {minilm_recorded[mode]['mrr@10']:.4f} by more "
            "than 0.2; re-record or investigate the model/runtime change"
        )

        # Absolute floors well below the recorded baselines (recall@10
        # 0.84/0.96/1.00, MRR@10 0.708/0.787/0.750). Regression tripwires, not
        # quality targets.
        assert m["recall@10"] >= 0.5, (mode, m["recall@10"])
        assert m["mrr@10"] > 0, (mode, m["mrr@10"])


def test_budget_recall_fits_and_misses_in_every_mode(tmp_path, embedder):
    """Acceptance: at 500 chars a fitting hit lands, a rank-1 hit misses the budget."""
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
    assert not stats.get("errors"), stats.get("errors")

    queries = er.load_golden_set(str(GOLDEN))
    fit_query = "What is the EnablePelimNewLogic setting"
    miss_query = "Default port for the server"
    deep_query = "trie-based resolver flag name"
    names = {q["query"] for q in queries}
    assert {fit_query, miss_query, deep_query} <= names

    key = er.RECALL_BUDGET_KEY
    for mode in ("dense", "bm25", "hybrid"):
        rep = er.evaluate_mode(
            searcher, queries, mode=mode, cutoffs=(5, 10), budget=500
        )
        per_query = {pq["query"]: pq for pq in rep["per_query"]}

        fit = per_query[fit_query]
        assert fit["rank"] == 1, (mode, fit)
        assert fit["budget_hit"] is True, (mode, fit)
        assert fit["chars_to_expected"] <= 500, (mode, fit)

        miss = per_query[miss_query]
        assert miss["rank"] == 1, (mode, miss)
        assert miss["budget_hit"] is False, (mode, miss)
        assert miss["chars_to_expected"] > 500, (mode, miss)

        # The trie query is a retrieval hit whose chunk does not fit: dense
        # ranks it past the cutoff edge, so only assert it was found.
        deep = per_query[deep_query]
        assert deep["rank"] is not None, (mode, deep)
        assert deep["budget_hit"] is False, (mode, deep)
        assert deep["chars_to_expected"] > 500, (mode, deep)

        assert key in rep["metrics"]
        assert key in rep["macro"]
        for kind_metrics in rep["by_kind"].values():
            assert key in kind_metrics
        assert rep["metrics"][key] < rep["metrics"]["recall@10"], (mode, rep["metrics"])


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
            "--budget-chars",
            "500",
            "--json",
            str(out),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    # stdout should contain the three mode rows and the budget column
    assert "dense" in captured.out
    assert "bm25" in captured.out
    assert "hybrid" in captured.out
    assert "macro/dense" in captured.out
    assert "budget: 500 chars" in captured.out
    assert "B@500" in captured.out

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.3"
    assert payload["model"] == "all-MiniLM-L6-v2"
    assert payload["dimensions"] == 384
    budget = payload["budget"]
    assert budget["unit"] == "chars"
    assert budget["value"] == 500
    assert budget["origin"] == "flag"
    assert budget["return_mode"] == "chunks"
    assert budget["evidence"] == "chunk_text"
    assert budget["rule"]
    assert len(payload["reports"]) == 3
    key = er.RECALL_BUDGET_KEY
    for rep in payload["reports"]:
        assert "macro" in rep
        assert rep["macro"]["n_kinds"] == len(rep["by_kind"])
        assert key in rep["metrics"]
        assert key in rep["macro"]
        for kind_metrics in rep["by_kind"].values():
            assert key in kind_metrics


# ---------------------------------------------------------------------------
# Checked-in baselines
# ---------------------------------------------------------------------------

BASELINES = [
    ROOT / "benchmarks" / "baseline-all-MiniLM-L6-v2.json",
    ROOT / "benchmarks" / "baseline-bge-small-en-v1.5.json",
]

# Derive the expected embedding model from the baseline filename so a re-record
# with the wrong ``--model`` cannot stay green. The filename is the contract
# the README and the harness point at, so it is the right source of truth.
MODEL_BY_BASENAME = {
    "baseline-all-MiniLM-L6-v2.json": "all-MiniLM-L6-v2",
    "baseline-bge-small-en-v1.5.json": "BAAI/bge-small-en-v1.5",
}


@pytest.mark.parametrize("path", BASELINES, ids=lambda p: p.name)
def test_checked_in_baselines_are_current(path):
    """Both baselines use schema 1.3 and match the frozen golden set."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    queries = er.load_golden_set(str(GOLDEN))
    scored = [q for q in queries if q["expect"]]

    assert payload["schema_version"] == "1.3"
    assert payload["scored_queries"] == len(scored)
    assert len(payload["reports"]) == 3

    # The baselines were recorded at the config default, not a flag override.
    budget = payload["budget"]
    assert budget["unit"] == "chars"
    assert budget["value"] == 8000
    assert budget["origin"] == "config"
    assert budget["return_mode"] == "chunks"
    assert budget["evidence"] == "chunk_text"
    assert budget["rule"] == er.BUDGET_RULE

    # Recomputing the aggregates below only proves internal consistency: a
    # baseline re-recorded with the wrong model (or a swapped file) stays
    # self-consistent. Tying the metadata to the filename catches that.
    assert payload["model"] == MODEL_BY_BASENAME[path.name], (
        f"{path.name} records model {payload['model']!r}, expected "
        f"{MODEL_BY_BASENAME[path.name]!r}; re-record the baseline"
    )
    assert payload["dimensions"] == 384, (
        f"{path.name} records dimensions {payload['dimensions']!r}, expected 384"
    )
    assert payload["cutoffs"] == [5, 10], (
        f"{path.name} records cutoffs {payload['cutoffs']!r}, expected [5, 10]"
    )
    assert payload["golden_set"].endswith("benchmarks/fixture/golden.yaml"), (
        f"{path.name} records golden_set {payload['golden_set']!r}"
    )
    assert payload["config"].endswith("benchmarks/fixture/config.yaml"), (
        f"{path.name} records config {payload['config']!r}"
    )

    # Compare the frozen query text/expectation/kind/notes against the golden
    # set, not just the counts. Mutating a query's ``expect`` (or swapping its
    # kind/notes) changes what the recorded ranks mean while every count-based
    # assertion above stays green, so lock the tuples themselves.
    golden_tuples = [
        (q["query"], q["expect"], q["kind"], q["notes"]) for q in queries
    ]

    cutoffs = payload["cutoffs"]
    max_k = max(cutoffs)
    for rep in payload["reports"]:
        recorded_tuples = [
            (pq["query"], pq["expect"], pq["kind"], pq["notes"])
            for pq in rep["per_query"]
        ]
        assert recorded_tuples == golden_tuples, (
            f"{path.name} {rep['mode']} per_query does not match the golden set; "
            "re-record the baseline"
        )
        assert rep["metrics"]["n_scored"] == len(scored)
        assert len(rep["per_query"]) == len(queries)
        assert rep["budget_missing_chunks"] == 0, (
            f"{path.name} {rep['mode']} records missing chunk evidence; the "
            "budget recall is understated"
        )

        # Recompute the aggregates from the recorded per-query ranks and budget
        # verdicts, so a mutated rank or verdict cannot stay green just because
        # the tuple check above only compares text/expectation/kind/notes.
        ranks = []
        hits = []
        grouped: dict[str, list[int | None]] = {}
        grouped_hits: dict[str, list[bool]] = {}
        for pq, q in zip(rep["per_query"], queries):
            if not q["expect"]:
                continue
            rank = pq["rank"]
            assert rank is None or (
                isinstance(rank, int)
                and not isinstance(rank, bool)
                and 1 <= rank <= max_k
            ), (
                f"{path.name} {rep['mode']} {pq['query']!r} has invalid rank "
                f"{rank!r}; expected None or 1..{max_k}"
            )
            if rank is not None and rank <= len(pq["top_files"]):
                hit = pq["top_files"][rank - 1]
                assert any(er._matches({"filename": hit}, e) for e in q["expect"]), (
                    f"{path.name} {rep['mode']} {pq['query']!r} records rank {rank} "
                    f"but top_files[{rank - 1}]={hit!r} matches none of "
                    f"{q['expect']!r}"
                )

            # Per-query budget coherence: a rank and chars_to_expected appear
            # together, the charge never exceeds what was delivered, and the
            # verdict is exactly the rule at the recorded default.
            cte = pq["chars_to_expected"]
            delivered = pq["delivered_chars"]
            budget_hit = pq["budget_hit"]
            assert isinstance(delivered, int) and not isinstance(delivered, bool)
            assert delivered >= 0
            assert (cte is None) == (rank is None), (
                f"{path.name} {rep['mode']} {pq['query']!r} has rank {rank!r} "
                f"but chars_to_expected {cte!r}"
            )
            if cte is not None:
                assert isinstance(cte, int) and not isinstance(cte, bool)
                assert 0 <= cte <= delivered, (
                    f"{path.name} {rep['mode']} {pq['query']!r} charges {cte} "
                    f"against {delivered} delivered chars"
                )
            assert isinstance(budget_hit, bool)
            assert budget_hit == (cte is not None and cte <= budget["value"]), (
                f"{path.name} {rep['mode']} {pq['query']!r} records budget_hit "
                f"{budget_hit!r} for chars_to_expected {cte!r} at "
                f"{budget['value']}"
            )

            ranks.append(rank)
            hits.append(budget_hit)
            grouped.setdefault(q["kind"], []).append(rank)
            grouped_hits.setdefault(q["kind"], []).append(budget_hit)

        recomputed = er.compute_metrics(ranks, cutoffs, hits)
        assert set(recomputed) == set(rep["metrics"]), (
            f"{path.name} {rep['mode']} metrics keys do not match"
        )
        for key, value in recomputed.items():
            if key == "n_scored":
                assert rep["metrics"][key] == value, (
                    f"{path.name} {rep['mode']} {key} does not recompute"
                )
            else:
                assert rep["metrics"][key] == pytest.approx(value), (
                    f"{path.name} {rep['mode']} {key} does not recompute from "
                    "per_query ranks"
                )

        assert set(grouped) == set(rep["by_kind"]), (
            f"{path.name} {rep['mode']} by_kind kinds do not match the scored "
            "per_query kinds"
        )
        for kind, kind_ranks in grouped.items():
            kind_metrics = er.compute_metrics(
                kind_ranks, cutoffs, grouped_hits[kind]
            )
            recorded = rep["by_kind"][kind]
            assert set(kind_metrics) == set(recorded), (
                f"{path.name} {rep['mode']} by_kind[{kind!r}] keys do not match"
            )
            for key, value in kind_metrics.items():
                if key == "n_scored":
                    assert recorded[key] == value, (
                        f"{path.name} {rep['mode']} by_kind[{kind!r}] {key} "
                        "does not recompute"
                    )
                else:
                    assert recorded[key] == pytest.approx(value), (
                        f"{path.name} {rep['mode']} by_kind[{kind!r}] {key} does "
                        "not recompute from per_query ranks"
                    )

        assert rep["macro"]["n_kinds"] == len(rep["by_kind"])
        for key, value in rep["macro"].items():
            if key == "n_kinds":
                continue
            expected = (
                sum(kind[key] for kind in rep["by_kind"].values())
                / len(rep["by_kind"])
            )
            assert value == pytest.approx(expected)
