"""Model-free, network-free tests for the LIMIT harness and artifacts (issue #153).

This module exercises the pure parts of ``benchmarks/limit/run_limit.py`` (the
pins, the filename rule, the import surface, the per-query metric math, the
paired bootstrap, the headline rule, the comparison builder and the result
validator) and replays the committed artifacts: the four result pairs and the
committed comparison. It never imports ``mteb``, ``torch``,
``sentence_transformers``, ``datasets`` or ``huggingface_hub``, never loads a
model, never downloads data, and never touches the network.

A missing or doctored artifact is a failure, never a skip: these tests are the
gate that keeps the published LIMIT numbers reproducible. Test 18 deliberately
does not re-run the 10,000-resample bootstrap; determinism is proved at small
scale by ``test_paired_bootstrap_is_deterministic``, the observed means and
paired deltas are recomputed exactly, and a confidence interval is reproduced
by re-running ``run_limit.py compare``.
"""

from __future__ import annotations

import copy
import json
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
BGE_BASE = "BAAI/bge-base-en-v1.5"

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

#: The candidate matrix this change ships: three LIMIT-small models plus MiniLM
#: on LIMIT-full. The bge full runs are pending and deliberately absent; no
#: placeholder number is committed for them.
REQUIRED_PAIRS = (
    (MINI, "limit-small"),
    (BGE_SMALL, "limit-small"),
    (BGE_BASE, "limit-small"),
    (MINI, "limit-full"),
)
SMALL_MODELS = (MINI, BGE_SMALL, BGE_BASE)
REQUIRED_PAIR_IDS = [
    f"{model_id.split('/')[-1]}-{dataset_key}" for model_id, dataset_key in REQUIRED_PAIRS
]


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


# ---------------------------------------------------------------------------
# Committed artifacts (plan tests 4-12 and 18). Read-only replay: the recorded
# numbers are the evidence, so a missing pair fails rather than skips, and every
# aggregate is recomputed from the per-query JSONL. No mteb, no network.
# ---------------------------------------------------------------------------

RESULT_JSON_LIMIT_BYTES = 20 * 1024
PER_QUERY_JSONL_LIMIT_BYTES = 300 * 1024


def _result_path(model_id: str, dataset_key: str) -> Path:
    return rl.RESULTS_DIR / rl.result_filename(model_id, dataset_key)


def _jsonl_path(model_id: str, dataset_key: str) -> Path:
    return rl.RESULTS_DIR / rl.jsonl_filename(model_id, dataset_key)


def _fail_missing(path: Path) -> None:
    pytest.fail(f"the LIMIT artifact this change ships is missing: {path.relative_to(ROOT)}")


def _load_result(model_id: str, dataset_key: str) -> dict:
    path = _result_path(model_id, dataset_key)
    if not path.is_file():
        _fail_missing(path)
    return json.loads(path.read_text(encoding="utf-8"))


def _load_records(model_id: str, dataset_key: str) -> list[dict]:
    path = _jsonl_path(model_id, dataset_key)
    if not path.is_file():
        _fail_missing(path)
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _assert_no_prediction_files() -> None:
    stray = sorted(LIMIT_DIR.rglob("*_predictions.json"))
    assert stray == [], (
        "raw MTEB prediction files must never be committed: "
        f"{[str(path.relative_to(ROOT)) for path in stray]}"
    )


def _committed_models(dataset_key: str) -> dict[str, Path]:
    models: dict[str, Path] = {}
    for path in sorted(rl.RESULTS_DIR.glob(f"*-{dataset_key}.json")):
        if path.name.startswith("comparison-"):
            continue
        result = json.loads(path.read_text(encoding="utf-8"))
        models[result["model"]["hf_id"]] = path
    return models


@pytest.mark.parametrize(("model_id", "dataset_key"), REQUIRED_PAIRS, ids=REQUIRED_PAIR_IDS)
def test_required_artifacts_are_committed(model_id: str, dataset_key: str) -> None:
    for path in (_result_path(model_id, dataset_key), _jsonl_path(model_id, dataset_key)):
        if not path.is_file():
            _fail_missing(path)
    _assert_no_prediction_files()


@pytest.mark.parametrize(("model_id", "dataset_key"), REQUIRED_PAIRS, ids=REQUIRED_PAIR_IDS)
def test_artifact_sizes_stay_small(model_id: str, dataset_key: str) -> None:
    result_path = _result_path(model_id, dataset_key)
    jsonl_path = _jsonl_path(model_id, dataset_key)
    for path in (result_path, jsonl_path):
        if not path.is_file():
            _fail_missing(path)
    assert result_path.stat().st_size < RESULT_JSON_LIMIT_BYTES, (
        f"{result_path.name} is {result_path.stat().st_size} bytes; a result summary that large "
        "probably carries a prediction dump"
    )
    assert jsonl_path.stat().st_size < PER_QUERY_JSONL_LIMIT_BYTES, (
        f"{jsonl_path.name} is {jsonl_path.stat().st_size} bytes; the per-query file must hold "
        "four metrics per query, not doc scores"
    )


@pytest.mark.parametrize(("model_id", "dataset_key"), REQUIRED_PAIRS, ids=REQUIRED_PAIR_IDS)
def test_committed_results_match_the_filename(model_id: str, dataset_key: str) -> None:
    path = _result_path(model_id, dataset_key)
    result = _load_result(model_id, dataset_key)
    model = result["model"]
    dataset = result["dataset"]

    expected = f"{model['hf_id'].replace('/', '__')}-{dataset['key']}.json"
    assert path.name == expected, f"{path.name} records a model/dataset that implies {expected}"
    assert model["hf_id"] == model_id
    assert dataset["key"] == dataset_key
    assert result["task"] == PINNED_DATASETS[dataset_key]["task"]
    assert result["per_query"]["file"] == f"{model['hf_id'].replace('/', '__')}-{dataset['key']}.jsonl"


@pytest.mark.parametrize(("model_id", "dataset_key"), REQUIRED_PAIRS, ids=REQUIRED_PAIR_IDS)
def test_committed_results_have_full_provenance(model_id: str, dataset_key: str) -> None:
    result = _load_result(model_id, dataset_key)
    spec = PINNED_DATASETS[dataset_key]
    dataset = result["dataset"]
    model = result["model"]
    run = result["run"]
    per_query = result["per_query"]

    assert result["schema"] == "limit/1"
    assert result["mteb_version"] == "2.28.8"
    assert result["task"] == spec["task"]
    assert result["main_score"] == EXPECTED_MAIN_SCORE
    assert result["k_values"] == list(EXPECTED_K_VALUES)

    assert model["hf_id"] == model_id
    assert model["revision"] == PINNED_MODELS[model_id]
    assert isinstance(model["revision"], str)
    assert not model["revision"].startswith("no_revision"), (
        f"{model_id} records {model['revision']!r}; a revision-less result is not reproducible"
    )
    assert model["mteb_model_meta_revision"] == model["revision"]

    assert dataset["name"] == spec["name"]
    assert dataset["revision"] == spec["revision"]
    assert dataset["corpus_file"] == spec["corpus_file"]
    assert dataset["corpus_sha256"] == spec["corpus_sha256"]
    assert dataset["documents"] == spec["documents"]
    assert dataset["queries"] == spec["queries"]

    assert run["batch_size"] > 0
    assert math.isfinite(run["wall_seconds"]) and run["wall_seconds"] > 0
    assert math.isfinite(run["evaluate_seconds"]) and run["evaluate_seconds"] > 0
    environment = run["environment"]
    for key in ("python", "mteb", "torch", "sentence_transformers", "datasets", "numpy"):
        assert isinstance(environment.get(key), str) and environment[key].strip(), (
            f"run.environment is missing {key}"
        )

    assert per_query["file"] == rl.jsonl_filename(model_id, dataset_key)
    assert per_query["records"] == spec["queries"]
    digest = per_query["sha256"]
    assert isinstance(digest, str) and len(digest) == 64
    assert all(character in "0123456789abcdef" for character in digest)


@pytest.mark.parametrize(("model_id", "dataset_key"), REQUIRED_PAIRS, ids=REQUIRED_PAIR_IDS)
def test_committed_scores_are_finite_and_consistent(model_id: str, dataset_key: str) -> None:
    result = _load_result(model_id, dataset_key)
    scores = result["scores"]

    assert set(scores) == {"ndcg_at_10", "recall_at_10", "recall_at_2", "main_score"}
    for metric in rl.MEASURED_METRICS:
        value = scores[metric]
        assert isinstance(value, (int, float)) and not isinstance(value, bool)
        assert math.isfinite(value)
        assert 0.0 <= value <= 1.0, f"{model_id} {metric} is {value!r}, outside [0, 1]"
    assert scores["main_score"] == scores["recall_at_2"]

    assert result["per_query"]["records"] == 1000
    assert result["run"]["prediction_queries"] == 1000
    assert result["dataset"]["queries"] == 1000


@pytest.mark.parametrize(("model_id", "dataset_key"), REQUIRED_PAIRS, ids=REQUIRED_PAIR_IDS)
def test_committed_per_query_jsonl_recomputes_the_aggregate(
    model_id: str, dataset_key: str
) -> None:
    path = _jsonl_path(model_id, dataset_key)
    if not path.is_file():
        _fail_missing(path)
    raw = path.read_bytes()
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 1000, f"{path.name} has {len(lines)} lines, expected 1000"
    records = [json.loads(line) for line in lines]

    expected_keys = {"query_id", *rl.MEASURED_METRICS}
    for record in records:
        assert set(record) == expected_keys, (
            f"{path.name} record {record.get('query_id')!r} has keys {sorted(record)}, "
            f"expected exactly {sorted(expected_keys)}"
        )
        for metric in rl.MEASURED_METRICS:
            value = record[metric]
            assert isinstance(value, (int, float)) and not isinstance(value, bool)
            assert math.isfinite(value)
            assert 0.0 <= value <= 1.0
    query_ids = [record["query_id"] for record in records]
    assert len(set(query_ids)) == 1000
    assert query_ids == sorted(query_ids), f"{path.name} is not in lexicographic query order"

    result = _load_result(model_id, dataset_key)
    assert rl.sha256_bytes(raw) == result["per_query"]["sha256"]
    assert rl.jsonl_bytes(records) == raw, f"{path.name} is not in canonical JSONL form"

    means = rl.recompute_means(records)
    for metric in rl.MEASURED_METRICS:
        assert result["per_query"]["metrics"][metric] == means[metric]
        assert round(means[metric], 5) == result["scores"][metric], (
            f"{metric} recomputes to {means[metric]!r} (rounded {round(means[metric], 5)!r}) "
            f"but MTEB recorded {result['scores'][metric]!r}"
        )

    rl.validate_result(result, records)


def test_dataset_identity_is_shared_across_models() -> None:
    results = [_load_result(model_id, "limit-small") for model_id in SMALL_MODELS]
    spec = PINNED_DATASETS["limit-small"]

    identity = rl.shared_dataset_identity(results)
    assert identity == {
        "key": "limit-small",
        "name": spec["name"],
        "revision": spec["revision"],
        "corpus_sha256": spec["corpus_sha256"],
        "documents": spec["documents"],
        "queries": spec["queries"],
    }

    for field, value in (("revision", "0" * 40), ("corpus_sha256", "0" * 64)):
        doctored = [copy.deepcopy(result) for result in results]
        doctored[1]["dataset"][field] = value
        with pytest.raises(ValueError, match=field):
            rl.shared_dataset_identity(doctored)


def test_query_id_sets_are_identical_across_models() -> None:
    id_sets = [
        {record["query_id"] for record in _load_records(model_id, "limit-small")}
        for model_id in SMALL_MODELS
    ]
    for model_id, ids in zip(SMALL_MODELS, id_sets, strict=True):
        assert ids == id_sets[0], f"{model_id} has a different query set from {SMALL_MODELS[0]}"
    assert len(id_sets[0]) == 1000


def test_required_candidate_matrix() -> None:
    small = _committed_models("limit-small")
    full = _committed_models("limit-full")

    assert set(small) == set(SMALL_MODELS), (
        f"LIMIT-small must hold exactly the three reviewed candidates, found {sorted(small)}"
    )
    assert MINI in full, f"LIMIT-full must hold the recorded MiniLM baseline, found {sorted(full)}"

    for model_id, dataset_key in REQUIRED_PAIRS:
        committed = small if dataset_key == "limit-small" else full
        assert model_id in committed, f"the required pair {model_id} / {dataset_key} is missing"
        assert committed[model_id] == _result_path(model_id, dataset_key)

    _assert_no_prediction_files()


def test_committed_comparison_matches_the_results() -> None:
    path = rl.RESULTS_DIR / "comparison-limit-small.json"
    if not path.is_file():
        _fail_missing(path)
    comparison = json.loads(path.read_text(encoding="utf-8"))
    spec = PINNED_DATASETS["limit-small"]

    assert comparison["schema"] == "limit-comparison/1"
    assert comparison["baseline"] == MINI
    assert comparison["queries"] == 1000
    bootstrap = comparison["bootstrap"]
    assert bootstrap["seed"] == rl.BOOTSTRAP_SEED == 153
    assert bootstrap["resamples"] == rl.BOOTSTRAP_RESAMPLES == 10_000
    assert bootstrap["level"] == rl.BOOTSTRAP_LEVEL == 0.95
    assert bootstrap["paired"] is True
    assert bootstrap["unit"] == "query"
    assert bootstrap["statistic"] == "mean per-query difference (candidate - baseline)"
    assert bootstrap["interval"] == "percentile"
    assert bootstrap["percentile_method"] == "linear interpolation at q*(B-1)"
    assert comparison["headline_rule"]["min_points"] == rl.HEADLINE_MIN_POINTS == 2.0
    assert comparison["headline_rule"]["requires_ci_excludes_zero"] is True

    results = {model_id: _load_result(model_id, "limit-small") for model_id in SMALL_MODELS}
    records = {model_id: _load_records(model_id, "limit-small") for model_id in SMALL_MODELS}
    identity = rl.shared_dataset_identity([results[model_id] for model_id in SMALL_MODELS])
    assert comparison["dataset"] == identity
    assert comparison["dataset"]["key"] == "limit-small"
    assert comparison["dataset"]["revision"] == spec["revision"]

    rows = comparison["rows"]
    assert [row["model"] for row in rows] == [MINI, *sorted([BGE_SMALL, BGE_BASE])]

    for row in rows:
        model_id = row["model"]
        assert row["n"] == 1000
        assert row["source"] == rl.result_filename(model_id, "limit-small")

        means = rl.recompute_means(records[model_id])
        assert row["recall_at_2"] == means["recall_at_2"]

        metric_worthy: list[bool] = []
        expected_row_reasons: list[str] = []
        for metric in ("ndcg_at_10", "recall_at_10"):
            stats = row["metrics"][metric]
            assert stats["mean"] == means[metric]
            if model_id == MINI:
                assert stats["delta"] == 0.0
                assert stats["delta_points"] == 0.0
                assert stats["ci95"] == [0.0, 0.0]
                assert stats["ci95_points"] == [0.0, 0.0]
                assert stats["headline_worthy"] is False
                assert stats["not_headline_reason"] == ["baseline"]
                metric_worthy.append(False)
                continue

            deltas = rl.paired_deltas(records[MINI], records[model_id], metric)
            expected_delta = math.fsum(deltas) / len(deltas)
            assert stats["delta"] == pytest.approx(expected_delta, abs=1e-12)
            assert stats["delta_points"] == pytest.approx(100.0 * expected_delta, abs=1e-12)

            low, high = stats["ci95"]
            assert low <= high
            assert stats["ci95_points"] == pytest.approx([100.0 * low, 100.0 * high], abs=1e-12)

            worthy, reasons = rl.headline_verdict(stats["delta_points"], stats["ci95_points"])
            assert stats["headline_worthy"] is worthy
            assert stats["not_headline_reason"] == reasons
            metric_worthy.append(worthy)
            for reason in reasons:
                if reason not in expected_row_reasons:
                    expected_row_reasons.append(reason)

        assert row["headline_worthy"] is all(metric_worthy)
        if model_id == MINI:
            assert row["not_headline_reason"] == ["baseline"]
        else:
            assert row["not_headline_reason"] == expected_row_reasons

    by_model = {row["model"]: row for row in rows}
    # The recorded conclusion: bge-base is a sub-2-point, zero-crossing gap;
    # bge-small is a real regression. Both follow from the flags above.
    assert by_model[BGE_BASE]["headline_worthy"] is False
    assert by_model[BGE_SMALL]["headline_worthy"] is True
