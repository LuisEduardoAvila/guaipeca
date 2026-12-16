"""Model-free, network-free tests for the LIMIT harness (issue #153).

This module exercises only the pure parts of ``benchmarks/limit/run_limit.py``:
the pins, the filename rule, the import surface, the per-query metric math, the
paired bootstrap, the headline rule, the comparison builder and the result
validator. It never imports ``mteb``, ``torch``, ``sentence_transformers``,
``datasets`` or ``huggingface_hub``, never loads a model, never downloads data,
and never touches the network.

The artifact tests — the recorded result pairs and the committed comparison —
arrive with the recorded results in a later commit. They are deliberately
absent here: there is nothing to replay yet, and stubbing or skipping them
would turn a required artifact check into a green no-op.
"""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
LIMIT_DIR = ROOT / "benchmarks" / "limit"
sys.path.insert(0, str(LIMIT_DIR))

import run_limit as rl

MINI = "sentence-transformers/all-MiniLM-L6-v2"
BGE_SMALL = "BAAI/bge-small-en-v1.5"

# Deliberate locks, independent of the harness: a pin change fails these tests
# until they are bumped on purpose, the same way STAGE_B_* locks the answerable
# artifact inputs.
PINNED_DATASETS = {
    "limit-small": {
        "task": "LIMITSmallRetrieval",
        "name": "orionweller/LIMIT-small",
        "revision": "ff4a8f2476ae77476c1912f1f3cb5bb5f2d766d4",
        "corpus_file": "corpus.jsonl",
        "corpus_sha256": "ebc38fa10c96fa02e4501e41968edf586efffc6241b6cd10f1c8757c1854dc53",
        "documents": 46,
        "queries": 1000,
    },
    "limit-full": {
        "task": "LIMITRetrieval",
        "name": "orionweller/LIMIT",
        "revision": "48142cc741b04d0b4af370ade7e8b42430382670",
        "corpus_file": "corpus.jsonl",
        "corpus_sha256": "10209a6916e029c199676caec3349cb925e2a74451161899c30c36e1b9032f82",
        "documents": 50_000,
        "queries": 1000,
    },
}

PINNED_MODELS = {
    "sentence-transformers/all-MiniLM-L6-v2": "8b3219a92973c328a8e22fadcfa821b5dc75636a",
    "BAAI/bge-small-en-v1.5": "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
    "BAAI/bge-base-en-v1.5": "a5beb1e3e68b9ab74eb54cfd186867f64f240e1a",
}

EXPECTED_K_VALUES = (1, 2, 3, 5, 10, 20, 100, 1000)
EXPECTED_MAIN_SCORE = "recall_at_2"


def test_harness_pins_are_the_reviewed_literals() -> None:
    assert rl.MTEB_VERSION == "2.28.8"
    assert rl.DATASETS == PINNED_DATASETS
    assert rl.MODELS == PINNED_MODELS
    assert tuple(rl.K_VALUES) == EXPECTED_K_VALUES
    assert rl.MAIN_SCORE == EXPECTED_MAIN_SCORE
    assert rl.BOOTSTRAP_SEED == 153
    assert rl.BOOTSTRAP_RESAMPLES == 10_000
    assert rl.BOOTSTRAP_LEVEL == 0.95
    assert rl.HEADLINE_MIN_POINTS == 2.0
    assert rl.SCHEMA_RESULT == "limit/1"
    assert rl.SCHEMA_COMPARISON == "limit-comparison/1"
    assert rl.RESULTS_DIR.resolve() == (ROOT / "benchmarks" / "limit" / "results").resolve()

    requirements = (LIMIT_DIR / "requirements.txt").read_text(encoding="utf-8")
    lines = {line.strip() for line in requirements.splitlines()}
    assert "mteb==2.28.8" in lines
    assert "not a runtime dependency" in requirements.lower()


def test_result_filename_rule() -> None:
    assert rl.slug("sentence-transformers/all-MiniLM-L6-v2") == (
        "sentence-transformers__all-MiniLM-L6-v2"
    )
    assert "/" not in rl.slug("BAAI/bge-small-en-v1.5")
    assert rl.result_filename(MINI, "limit-small") == (
        "sentence-transformers__all-MiniLM-L6-v2-limit-small.json"
    )
    assert rl.jsonl_filename(MINI, "limit-small") == (
        "sentence-transformers__all-MiniLM-L6-v2-limit-small.jsonl"
    )
    assert rl.result_filename(BGE_SMALL, "limit-full") == "BAAI__bge-small-en-v1.5-limit-full.json"


def test_harness_imports_without_mteb() -> None:
    script = f"""
import sys
sys.path.insert(0, {str(LIMIT_DIR)!r})
import run_limit

assert run_limit.MTEB_VERSION == "2.28.8"
banned = [
    name
    for name in (
        "mteb",
        "torch",
        "sentence_transformers",
        "datasets",
        "huggingface_hub",
    )
    if name in sys.modules
]
assert not banned, banned
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr


def test_query_metrics_use_binary_ndcg_and_sorted_scores() -> None:
    # Twenty docs, scores descending; positives at rank 1 and rank 3.
    docs = [f"d{index:02d}" for index in range(20)]
    scores = {doc: 100.0 - index for index, doc in enumerate(docs)}
    relevant = {"d00", "d02"}

    expected_ndcg = 1.5 / rl.IDCG_AT_10
    metrics = rl.query_metrics(scores, relevant)
    assert metrics["ndcg_at_10"] == pytest.approx(expected_ndcg)
    assert metrics["recall_at_10"] == pytest.approx(1.0)
    assert metrics["recall_at_2"] == pytest.approx(0.5)

    # The prediction file is heap order, not rank order: insertion order must
    # not be trusted.
    adversarial = dict(reversed(list(scores.items())))
    assert rl.query_metrics(adversarial, relevant) == pytest.approx(metrics)

    # A positive at rank 11 is outside the k=10 cut.
    ranked = docs[:11]
    late = {"d00", "d10"}
    assert rl.ndcg_at_k(ranked, late, 10) == pytest.approx(1.0 / rl.IDCG_AT_10)
    assert rl.recall_at_k(ranked, late, 10) == pytest.approx(0.5)


def _bootstrap_records(count: int, shift: float) -> list[dict]:
    records = []
    for index in range(count):
        # ``shift`` scales with the query so the paired deltas vary: with a
        # constant delta every resample mean is identical and a seed change
        # could not be observed.
        ndcg = 0.3 + 0.01 * ((index * 3) % 7) + shift * (1 + index % 4)
        recall = 0.4 + 0.01 * ((index * 5) % 6) + shift * (index % 3)
        records.append(
            {
                "query_id": f"q{index:02d}",
                "ndcg_at_10": min(ndcg, 1.0),
                "recall_at_10": min(recall, 1.0),
            }
        )
    return records


def test_paired_bootstrap_is_deterministic() -> None:
    baseline = _bootstrap_records(50, 0.0)
    candidate = _bootstrap_records(50, 0.02)

    first = rl.paired_bootstrap(baseline, {"cand": candidate}, resamples=200)
    second = rl.paired_bootstrap(baseline, {"cand": candidate}, resamples=200)
    assert first == second

    other = rl.paired_bootstrap(baseline, {"cand": candidate}, resamples=200, seed=7)
    assert other["candidates"] != first["candidates"]

    for metric in ("ndcg_at_10", "recall_at_10"):
        stats = first["candidates"]["cand"][metric]
        low, high = stats["ci95"]
        assert math.isfinite(low) and math.isfinite(high)
        assert low <= high
        assert 0.0 <= stats["point"] <= 1.0


def _bootstrap_case_records(count: int = 5) -> list[dict]:
    return [
        {
            "query_id": f"q{index}",
            "ndcg_at_10": 0.1 * index,
            "recall_at_10": 0.05 * index,
        }
        for index in range(count)
    ]


def _case_differing_ids() -> tuple[list[dict], list[dict], str]:
    baseline = _bootstrap_case_records()
    candidate = _bootstrap_case_records()[:4] + [
        {"query_id": "q99", "ndcg_at_10": 0.5, "recall_at_10": 0.5}
    ]
    return baseline, candidate, "ndcg_at_10"


def _case_differing_lengths() -> tuple[list[dict], list[dict], str]:
    return _bootstrap_case_records(), _bootstrap_case_records()[:4], "ndcg_at_10"


def _case_duplicate_ids() -> tuple[list[dict], list[dict], str]:
    candidate = _bootstrap_case_records()
    candidate[1] = dict(candidate[0])
    return _bootstrap_case_records(), candidate, "ndcg_at_10"


def _case_nan() -> tuple[list[dict], list[dict], str]:
    baseline = _bootstrap_case_records()
    baseline[2]["ndcg_at_10"] = float("nan")
    return baseline, _bootstrap_case_records(), "ndcg_at_10"


def _case_above_one() -> tuple[list[dict], list[dict], str]:
    baseline = _bootstrap_case_records()
    baseline[2]["ndcg_at_10"] = 1.5
    return baseline, _bootstrap_case_records(), "ndcg_at_10"


@pytest.mark.parametrize(
    ("builder", "fragment"),
    [
        (_case_differing_ids, "differ"),
        (_case_differing_lengths, "differ"),
        (_case_duplicate_ids, "duplicate"),
        (_case_nan, "not finite"),
        (_case_above_one, "outside"),
    ],
    ids=["differing ids", "differing lengths", "duplicate ids", "nan", "above one"],
)
def test_paired_bootstrap_rejects_unpaired_inputs(builder, fragment: str) -> None:
    baseline, candidate, metric = builder()
    with pytest.raises(ValueError, match=fragment):
        rl.paired_deltas(baseline, candidate, metric)


@pytest.mark.parametrize(
    ("delta_points", "ci95_points", "expected", "reason"),
    [
        (1.9, [0.5, 3.0], False, "under 2 points"),
        (3.1, [-0.1, 3.0], False, "includes 0"),
        (3.0, [1.0, 4.0], True, None),
        (2.0, [0.5, 3.0], True, None),
    ],
)
def test_headline_rule(delta_points, ci95_points, expected, reason) -> None:
    worthy, reasons = rl.headline_verdict(delta_points, ci95_points)
    assert worthy is expected
    if reason is None:
        assert reasons == []
    else:
        assert any(reason in item for item in reasons)


def _synthetic_dataset() -> dict:
    return {
        "key": "limit-small",
        "name": rl.DATASETS["limit-small"]["name"],
        "revision": rl.DATASETS["limit-small"]["revision"],
        "corpus_file": rl.DATASETS["limit-small"]["corpus_file"],
        "corpus_sha256": rl.DATASETS["limit-small"]["corpus_sha256"],
        "documents": 4,
        "queries": 4,
    }


def _synthetic_records(rows: list[tuple[str, float, float, float]]) -> list[dict]:
    return [
        {
            "query_id": query_id,
            "ndcg_at_10": ndcg,
            "recall_at_10": recall,
            "recall_at_2": recall_at_2,
        }
        for query_id, ndcg, recall, recall_at_2 in rows
    ]


def test_build_comparison_recomputes_deltas_and_requires_a_candidate() -> None:
    baseline_records = _synthetic_records(
        [
            ("q0", 0.50, 0.50, 0.0),
            ("q1", 0.40, 0.50, 0.0),
            ("q2", 0.30, 1.00, 1.00),
            ("q3", 0.20, 0.50, 0.0),
        ]
    )
    candidate_records = _synthetic_records(
        [
            ("q0", 0.60, 0.50, 0.0),
            ("q1", 0.50, 1.00, 1.00),
            ("q2", 0.40, 1.00, 1.00),
            ("q3", 0.30, 0.50, 0.0),
        ]
    )
    result = {"dataset": _synthetic_dataset()}
    pairs = {
        MINI: (result, baseline_records),
        BGE_SMALL: (result, candidate_records),
    }

    comparison = rl.build_comparison(
        "limit-small", MINI, pairs, generated_at="2026-12-16T00:00:00+00:00"
    )
    assert comparison["schema"] == rl.SCHEMA_COMPARISON
    assert comparison["baseline"] == MINI
    assert comparison["queries"] == 4
    assert [row["model"] for row in comparison["rows"]] == [MINI, BGE_SMALL]
    assert comparison["bootstrap"]["seed"] == 153
    assert comparison["bootstrap"]["resamples"] == 10_000
    assert comparison["bootstrap"]["level"] == 0.95

    for row in comparison["rows"]:
        records = baseline_records if row["model"] == MINI else candidate_records
        means = rl.recompute_means(records)
        assert row["n"] == 4
        assert row["recall_at_2"] == pytest.approx(means["recall_at_2"])
        for metric in ("ndcg_at_10", "recall_at_10"):
            stats = row["metrics"][metric]
            assert stats["mean"] == pytest.approx(means[metric])
            if row["model"] == MINI:
                assert stats["delta"] == 0.0
                assert stats["not_headline_reason"] == ["baseline"]
                continue
            deltas = rl.paired_deltas(baseline_records, candidate_records, metric)
            expected = math.fsum(deltas) / len(deltas)
            assert stats["delta"] == pytest.approx(expected, abs=1e-15)
            assert stats["delta_points"] == pytest.approx(100.0 * expected, abs=1e-13)
            assert stats["ci95"][0] <= stats["ci95"][1]
            worthy, reasons = rl.headline_verdict(stats["delta_points"], stats["ci95_points"])
            assert stats["headline_worthy"] is worthy
            assert stats["not_headline_reason"] == reasons

    with pytest.raises(ValueError, match="nothing to compare"):
        rl.build_comparison("limit-small", MINI, {MINI: (result, baseline_records)})


def _validation_records(count: int = 1000) -> list[dict]:
    return [
        {
            "query_id": f"query_{index}",
            "ndcg_at_10": (index % 11) / 10.0,
            "recall_at_10": (index % 7) / 10.0,
            "recall_at_2": (index % 5) / 10.0,
        }
        for index in range(count)
    ]


def _make_result(model_id: str = MINI, dataset_key: str = "limit-small") -> dict:
    """A synthetic but fully valid ``limit/1`` artifact for the validator tests."""
    spec = rl.DATASETS[dataset_key]
    records = _validation_records()
    means = rl.recompute_means(records)
    scores = {metric: round(means[metric], 5) for metric in rl.MEASURED_METRICS}
    scores["main_score"] = scores["recall_at_2"]
    return {
        "schema": rl.SCHEMA_RESULT,
        "generated_at": "2026-12-16T00:00:00+00:00",
        "task": spec["task"],
        "dataset": {
            "key": dataset_key,
            "name": spec["name"],
            "revision": spec["revision"],
            "corpus_file": spec["corpus_file"],
            "corpus_sha256": spec["corpus_sha256"],
            "documents": spec["documents"],
            "queries": spec["queries"],
        },
        "model": {
            "hf_id": model_id,
            "revision": rl.MODELS[model_id],
            "mteb_model_meta_revision": rl.MODELS[model_id],
        },
        "mteb_version": rl.MTEB_VERSION,
        "k_values": list(rl.K_VALUES),
        "main_score": rl.MAIN_SCORE,
        "scores": scores,
        "per_query": {
            "file": rl.jsonl_filename(model_id, dataset_key),
            "records": len(records),
            "sha256": rl.sha256_bytes(rl.jsonl_bytes(records)),
            "metrics": means,
            "rule": "synthetic",
        },
        "relevance": {
            "type": "binary",
            "positives_per_query": 2,
            "idcg_at_10": rl.IDCG_AT_10,
        },
        "run": {
            "wall_seconds": 1.0,
            "evaluate_seconds": 1.0,
            "batch_size": 32,
            "cache": "none",
            "overwrite_strategy": "always",
            "prediction_queries": spec["queries"],
            "predictions": "synthetic",
            "environment": {"python": "3.12.3", "mteb": rl.MTEB_VERSION},
        },
        "measures": rl.MEASURES,
    }


def _drop_mteb_version(result: dict, records: list[dict]) -> None:
    del result["mteb_version"]


def _no_revision(result: dict, records: list[dict]) -> None:
    result["model"]["revision"] = "no_revision_available"


def _dataset_revision(result: dict, records: list[dict]) -> None:
    result["dataset"]["revision"] = "0" * 40


def _corpus_sha(result: dict, records: list[dict]) -> None:
    result["dataset"]["corpus_sha256"] = "0" * 64


def _dataset_queries(result: dict, records: list[dict]) -> None:
    result["dataset"]["queries"] = 999


def _score_bump(result: dict, records: list[dict]) -> None:
    result["scores"]["ndcg_at_10"] += 0.01


def _record_bump(result: dict, records: list[dict]) -> None:
    records[0]["ndcg_at_10"] = 1.0


def _drop_recall_at_2(result: dict, records: list[dict]) -> None:
    del result["scores"]["recall_at_2"]


def _swap_model(result: dict, records: list[dict]) -> None:
    result["model"]["hf_id"] = BGE_SMALL
    result["model"]["revision"] = rl.MODELS[BGE_SMALL]
    result["model"]["mteb_model_meta_revision"] = rl.MODELS[BGE_SMALL]


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (_drop_mteb_version, "mteb_version"),
        (_no_revision, "has no pinned revision"),
        (_dataset_revision, "pinned"),
        (_corpus_sha, "corpus_sha256"),
        (_dataset_queries, "queries"),
        (_score_bump, "does not reproduce"),
        (_record_bump, "sha256"),
        (_drop_recall_at_2, "missing recall_at_2"),
        (_swap_model, "filename"),
    ],
    ids=[
        "mteb version removed",
        "no revision",
        "dataset revision changed",
        "corpus sha zeroed",
        "query count changed",
        "aggregate bumped",
        "per-query value flipped",
        "recall_at_2 removed",
        "model swapped under the filename",
    ],
)
def test_validate_result_rejects_doctored_results(mutate, fragment: str) -> None:
    result = _make_result()
    records = _validation_records()
    path = rl.RESULTS_DIR / rl.result_filename(MINI, "limit-small")

    # The clean artifact passes; the negative control is the mutation only.
    rl.validate_result(result, records, path=path)

    mutate(result, records)
    with pytest.raises(ValueError, match=fragment):
        rl.validate_result(result, records, path=path)
