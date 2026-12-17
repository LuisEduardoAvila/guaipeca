"""LIMIT retrieval harness (issue #153): record and compare, standalone.

``record`` runs one pinned embedding model through MTEB's LIMIT task and writes a
committed result pair: a ``limit/1`` JSON summary plus a compact per-query JSONL.
``compare`` reads those pairs and runs a paired percentile bootstrap over the
per-query differences.

Design constraints, deliberately encoded:

* stdlib only at import time. ``mteb`` and ``huggingface_hub`` are imported
  inside :func:`cmd_record`, so CI (which installs neither) can import and test
  this module.
* never imports guaipeca: this is an external comparator, not a fixture run.
* ``record`` fails closed. A result is written only when the model revision,
  dataset revision, corpus hash, mteb version and per-query recomputation all
  agree with the pins below. ``cache=None`` plus
  ``overwrite_strategy="always"`` is mandatory: MTEB's result cache returns
  stale results without validating the dataset revision or mteb version, and a
  cache hit writes no predictions at all.
* ``compare`` is deterministic: seed 153, 10,000 resamples, one shared index
  draw per resample across every metric and candidate, ``math.fsum`` means and
  linear-interpolated percentiles. Unpaired query sets are refused, never
  truncated.

Run ``python benchmarks/limit/run_limit.py --help`` for the CLI.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import math
import os
import random
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Pins. These are the contract: change one deliberately, with a re-record.
# ---------------------------------------------------------------------------

SCHEMA_RESULT = "limit/1"
SCHEMA_COMPARISON = "limit-comparison/1"
MTEB_VERSION = "2.28.8"
K_VALUES = (1, 2, 3, 5, 10, 20, 100, 1000)
MAIN_SCORE = "recall_at_2"
BOOTSTRAP_SEED = 153
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_LEVEL = 0.95
HEADLINE_MIN_POINTS = 2.0

#: The per-query metrics this harness recomputes from MTEB's prediction file.
MEASURED_METRICS = ("ndcg_at_10", "recall_at_10", "recall_at_2")
#: The metrics the paired bootstrap runs on.
BOOTSTRAP_METRICS = ("ndcg_at_10", "recall_at_10")

QUERIES = 1000
POSITIVES_PER_QUERY = 2
IDCG_AT_10 = 1.0 + 1.0 / math.log2(3.0)

DATASETS = {
    "limit-small": {
        "task": "LIMITSmallRetrieval",
        "name": "orionweller/LIMIT-small",
        "revision": "ff4a8f2476ae77476c1912f1f3cb5bb5f2d766d4",
        "corpus_file": "corpus.jsonl",
        "corpus_sha256": "ebc38fa10c96fa02e4501e41968edf586efffc6241b6cd10f1c8757c1854dc53",
        "documents": 46,
        "queries": QUERIES,
    },
    "limit-full": {
        "task": "LIMITRetrieval",
        "name": "orionweller/LIMIT",
        "revision": "48142cc741b04d0b4af370ade7e8b42430382670",
        "corpus_file": "corpus.jsonl",
        "corpus_sha256": "10209a6916e029c199676caec3349cb925e2a74451161899c30c36e1b9032f82",
        "documents": 50_000,
        "queries": QUERIES,
    },
}

MODELS = {
    "sentence-transformers/all-MiniLM-L6-v2": "8b3219a92973c328a8e22fadcfa821b5dc75636a",
    "BAAI/bge-small-en-v1.5": "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
    "BAAI/bge-base-en-v1.5": "a5beb1e3e68b9ab74eb54cfd186867f64f240e1a",
}

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = REPO_ROOT / "benchmarks" / "limit" / "results"

PER_QUERY_RULE = (
    "binary relevance; two positives per query; IDCG@10 = 1 + 1/log2(3); "
    "means use math.fsum; MTEB rounds the aggregate to 5 dp"
)

MEASURES = (
    "external LIMIT ranking headroom under MTEB; not recall@k on the Guaipeca corpus "
    "and not comparable with benchmarks/baseline-*.json"
)


# ---------------------------------------------------------------------------
# Pure helpers: filenames, hashing, per-query metrics.
# ---------------------------------------------------------------------------


def slug(model_id: str) -> str:
    """Filename slug for a model id. The org is never stripped."""
    return model_id.replace("/", "__")


def result_filename(model_id: str, dataset_key: str) -> str:
    return f"{slug(model_id)}-{dataset_key}.json"


def jsonl_filename(model_id: str, dataset_key: str) -> str:
    return f"{slug(model_id)}-{dataset_key}.jsonl"


def jsonl_bytes(records: list[dict]) -> bytes:
    """Canonical per-query JSONL: compact, sorted keys, lexicographic query order."""
    lines = [
        json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        for record in sorted(records, key=lambda item: item["query_id"])
    ]
    return "".join(lines).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ranked_top(scores: dict[str, float], k: int = 10) -> list[str]:
    """Top-``k`` doc ids by score, ties broken by doc id.

    MTEB's prediction file is heap order, not rank order, so callers must sort.
    """
    if k < 1:
        raise ValueError("k must be positive")
    best = heapq.nsmallest(k, scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [doc for doc, _score in best]


def ndcg_at_k(ranked: list[str], relevant: set[str], k: int = 10) -> float:
    if not relevant:
        raise ValueError("query has no relevant documents; NDCG is undefined")
    dcg = sum(
        1.0 / math.log2(position + 2.0)
        for position, doc in enumerate(ranked[:k])
        if doc in relevant
    )
    ideal = sum(1.0 / math.log2(position + 2.0) for position in range(min(len(relevant), k)))
    return dcg / ideal


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    if not relevant:
        raise ValueError("query has no relevant documents; recall is undefined")
    return len(set(ranked[:k]) & relevant) / len(relevant)


def query_metrics(scores: dict[str, float], relevant: set[str]) -> dict[str, float]:
    ranked = ranked_top(scores, 10)
    return {
        "ndcg_at_10": ndcg_at_k(ranked, relevant, 10),
        "recall_at_10": recall_at_k(ranked, relevant, 10),
        "recall_at_2": recall_at_k(ranked, relevant, 2),
    }


def recompute_means(records: list[dict]) -> dict[str, float]:
    if not records:
        raise ValueError("no per-query records to average")
    return {metric: math.fsum(record[metric] for record in records) / len(records) for metric in MEASURED_METRICS}


# ---------------------------------------------------------------------------
# Result validation. Every check here is an abort condition in the plan.
# ---------------------------------------------------------------------------


def _validate_records(records: list[dict]) -> None:
    expected_keys = {"query_id", *MEASURED_METRICS}
    ids = []
    for record in records:
        if set(record) != expected_keys:
            raise ValueError(
                f"per-query record has keys {sorted(record)}, expected exactly {sorted(expected_keys)}"
            )
        query_id = record["query_id"]
        if not isinstance(query_id, str) or not query_id:
            raise ValueError(f"per-query record has no usable query_id: {query_id!r}")
        ids.append(query_id)
        for metric in MEASURED_METRICS:
            value = record[metric]
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
                or not 0.0 <= value <= 1.0
            ):
                raise ValueError(
                    f"per-query {metric} for {query_id!r} is not a finite value in [0, 1]: {value!r}"
                )
    if len(set(ids)) != len(ids):
        raise ValueError("per-query file has duplicate query ids")


def validate_result(result: dict, records: list[dict], *, path: Path | None = None) -> None:
    """Raise ``ValueError`` unless ``result`` is a reproducible ``limit/1`` artifact."""
    if result.get("schema") != SCHEMA_RESULT:
        raise ValueError(f"schema is {result.get('schema')!r}, expected {SCHEMA_RESULT!r}")

    key = result.get("dataset", {}).get("key")
    if key not in DATASETS:
        raise ValueError(f"dataset key {key!r} is not a pinned LIMIT dataset")
    spec = DATASETS[key]

    if result.get("task") != spec["task"]:
        raise ValueError(f"task is {result.get('task')!r}, expected {spec['task']!r}")

    dataset = result["dataset"]
    if dataset.get("name") != spec["name"] or dataset.get("revision") != spec["revision"]:
        raise ValueError(
            f"dataset is {dataset.get('name')!r}@{dataset.get('revision')!r}, "
            f"pinned {spec['name']!r}@{spec['revision']!r}"
        )
    if dataset.get("corpus_file") != spec["corpus_file"]:
        raise ValueError(
            f"corpus file is {dataset.get('corpus_file')!r}, expected {spec['corpus_file']!r}"
        )
    if dataset.get("corpus_sha256") != spec["corpus_sha256"]:
        raise ValueError(
            f"corpus_sha256 is {dataset.get('corpus_sha256')!r}, pinned {spec['corpus_sha256']!r}; "
            "dataset bytes changed under the pin"
        )
    if dataset.get("documents") != spec["documents"]:
        raise ValueError(
            f"documents is {dataset.get('documents')!r}, expected {spec['documents']!r}"
        )
    if dataset.get("queries") != spec["queries"]:
        raise ValueError(
            f"queries is {dataset.get('queries')!r}, expected {spec['queries']!r}; "
            "a subset run cannot be recorded"
        )

    model = result.get("model", {})
    model_id = model.get("hf_id")
    if model_id not in MODELS:
        raise ValueError(
            f"model {model_id!r} is not a pinned LIMIT candidate (pinned: {sorted(MODELS)})"
        )
    want_revision = MODELS[model_id]
    revision = model.get("revision")
    if not revision or not isinstance(revision, str) or revision.startswith("no_revision"):
        raise ValueError(
            f"{model_id} has no pinned revision (model_revision={revision!r}); "
            "a result without a commit sha is not reproducible"
        )
    if revision != want_revision:
        raise ValueError(
            f"{model_id} loaded at revision {revision}, expected the registry pin {want_revision}"
        )
    if model.get("mteb_model_meta_revision") != revision:
        raise ValueError(
            f"prediction file records {model.get('mteb_model_meta_revision')!r}, expected {revision!r}"
        )

    if path is not None:
        expected_name = result_filename(model_id, key)
        if Path(path).name != expected_name:
            raise ValueError(
                f"{path} records model {model_id!r} but its filename implies {expected_name!r}"
            )

    if result.get("mteb_version") != MTEB_VERSION:
        raise ValueError(
            f"mteb_version is {result.get('mteb_version')!r}, the harness pins {MTEB_VERSION}; "
            "bump requirements.txt and re-record every result deliberately"
        )

    if tuple(result.get("k_values") or ()) != K_VALUES:
        raise ValueError(
            f"task metadata changed: k_values={result.get('k_values')!r}, expected {list(K_VALUES)!r}"
        )
    if result.get("main_score") != MAIN_SCORE:
        raise ValueError(
            f"task metadata changed: main_score={result.get('main_score')!r}, expected {MAIN_SCORE!r}"
        )

    scores = result.get("scores", {})
    for metric in MEASURED_METRICS:
        if metric not in scores:
            raise ValueError(f"score entry is missing {metric}")
        value = scores[metric]
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or not 0.0 <= value <= 1.0
        ):
            raise ValueError(f"score {metric} is not a finite value in [0, 1]: {value!r}")
    if "main_score" not in scores:
        raise ValueError("score entry is missing main_score")
    if scores["main_score"] != scores["recall_at_2"]:
        raise ValueError(
            f"main_score {scores['main_score']!r} does not equal recall_at_2 {scores['recall_at_2']!r}"
        )

    relevance = result.get("relevance", {})
    if relevance.get("type") != "binary":
        raise ValueError(
            f"relevance type is {relevance.get('type')!r}, expected 'binary'; "
            "the IDCG rule assumes binary relevance"
        )
    if relevance.get("positives_per_query") != POSITIVES_PER_QUERY:
        raise ValueError(
            f"qrels positives per query is {relevance.get('positives_per_query')!r}, "
            f"expected {POSITIVES_PER_QUERY}; the IDCG rule assumes two"
        )
    try:
        idcg = float(relevance.get("idcg_at_10"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"relevance.idcg_at_10 is not a number: {relevance.get('idcg_at_10')!r}") from exc
    if abs(idcg - IDCG_AT_10) > 1e-12:
        raise ValueError(f"relevance.idcg_at_10 is {idcg!r}, expected {IDCG_AT_10!r}")

    run = result.get("run", {})
    evaluate_seconds = run.get("evaluate_seconds")
    if (
        not isinstance(evaluate_seconds, (int, float))
        or isinstance(evaluate_seconds, bool)
        or not math.isfinite(evaluate_seconds)
        or evaluate_seconds <= 0
    ):
        raise ValueError(
            "MTEB recorded no evaluation_time; refusing an artifact without a measured duration"
        )
    if run.get("prediction_queries") != spec["queries"]:
        raise ValueError(
            f"predictions have {run.get('prediction_queries')!r} queries, expected {spec['queries']}; "
            "a subset run cannot be recorded"
        )

    per_query = result.get("per_query", {})
    expected_jsonl = jsonl_filename(model_id, key)
    if per_query.get("file") != expected_jsonl:
        raise ValueError(
            f"per_query.file is {per_query.get('file')!r}, expected {expected_jsonl!r}"
        )
    if per_query.get("records") != len(records):
        raise ValueError(
            f"per-query file has {len(records)} records, expected {per_query.get('records')!r}"
        )
    if len(records) != spec["queries"]:
        raise ValueError(
            f"per-query file has {len(records)} records, expected {spec['queries']}"
        )

    _validate_records(records)

    got_sha = sha256_bytes(jsonl_bytes(records))
    if per_query.get("sha256") != got_sha:
        raise ValueError(f"per-query file sha256 {got_sha} != recorded {per_query.get('sha256')}")

    means = recompute_means(records)
    recorded_means = per_query.get("metrics", {})
    for metric in MEASURED_METRICS:
        if recorded_means.get(metric) != means[metric]:
            raise ValueError(
                f"{metric} recomputes to {means[metric]!r} but per_query.metrics records "
                f"{recorded_means.get(metric)!r}"
            )
        rounded = round(means[metric], 5)
        if rounded != scores[metric]:
            raise ValueError(
                f"{metric} recomputes to {means[metric]!r} (rounded {rounded!r}) but MTEB recorded "
                f"{scores[metric]!r}; refusing to publish per-query evidence that does not "
                "reproduce the aggregate"
            )


# ---------------------------------------------------------------------------
# Paired bootstrap and the comparison artifact.
# ---------------------------------------------------------------------------


def shared_dataset_identity(results: list[dict]) -> dict:
    """The dataset identity every result in one comparison must share."""
    if not results:
        raise ValueError("no results to compare")
    fields = ("key", "name", "revision", "corpus_sha256", "documents", "queries")
    first = results[0]["dataset"]
    identity = {field: first.get(field) for field in fields}
    for other in results[1:]:
        dataset = other["dataset"]
        for field in fields:
            if dataset.get(field) != identity[field]:
                raise ValueError(
                    f"dataset identity differs between results: {field} "
                    f"{identity[field]!r} vs {dataset.get(field)!r}"
                )
    return identity


def _metric_values(records: list[dict], metric: str, role: str) -> tuple[list[str], dict[str, float]]:
    if not records:
        raise ValueError(f"{role} has no per-query records")
    order: list[str] = []
    seen: set[str] = set()
    values: dict[str, float] = {}
    for record in records:
        query_id = record.get("query_id")
        if not isinstance(query_id, str) or not query_id:
            raise ValueError(f"{role} record has no usable query_id: {query_id!r}")
        if query_id in seen:
            raise ValueError(f"{role} has a duplicate query id {query_id!r}")
        seen.add(query_id)
        if metric not in record:
            raise ValueError(f"{role} record {query_id!r} is missing {metric}")
        value = record[metric]
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
        ):
            raise ValueError(f"{role} {metric} for {query_id!r} is not finite: {value!r}")
        if not 0.0 <= value <= 1.0:
            raise ValueError(
                f"{role} {metric} for {query_id!r} is outside [0, 1]: {value!r}"
            )
        order.append(query_id)
        values[query_id] = float(value)
    return order, values


def paired_deltas(baseline: list[dict], candidate: list[dict], metric: str) -> list[float]:
    """Per-query ``candidate - baseline`` in baseline order.

    Refuses an unpaired query set: same ids, same length, no duplicates.
    """
    base_order, base_values = _metric_values(baseline, metric, "baseline")
    cand_order, cand_values = _metric_values(candidate, metric, "candidate")
    if set(base_order) != set(cand_order):
        only_base = len(set(base_order) - set(cand_order))
        only_cand = len(set(cand_order) - set(base_order))
        raise ValueError(
            f"query sets differ: {only_base} only in baseline, {only_cand} only in candidate"
        )
    return [cand_values[query_id] - base_values[query_id] for query_id in base_order]


def percentile(sorted_values: list[float], q: float) -> float:
    """Percentile by linear interpolation at ``q * (n - 1)``."""
    if not sorted_values:
        raise ValueError("percentile of an empty sequence")
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"percentile q must be in [0, 1], got {q!r}")
    position = q * (len(sorted_values) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    fraction = position - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction


def paired_bootstrap(
    baseline: list[dict],
    candidates: dict[str, list[dict]],
    *,
    metrics: tuple[str, ...] = BOOTSTRAP_METRICS,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    level: float = BOOTSTRAP_LEVEL,
) -> dict:
    """Paired percentile bootstrap over the mean per-query difference.

    One index draw per resample, shared by every metric and every candidate
    (common random numbers), so a candidate cannot look better merely because it
    drew an easier resample.
    """
    if not candidates:
        raise ValueError("no candidate results; nothing to compare")
    if resamples < 1:
        raise ValueError("resamples must be positive")
    if not 0.0 < level < 1.0:
        raise ValueError("level must be strictly between 0 and 1")
    n = len(baseline)
    if n == 0:
        raise ValueError("baseline has no per-query records")

    deltas: dict[tuple[str, str], list[float]] = {}
    for model_id in sorted(candidates):
        for metric in metrics:
            values = paired_deltas(baseline, candidates[model_id], metric)
            if len(values) != n:
                raise ValueError(
                    f"candidate {model_id!r} has {len(values)} paired queries, baseline has {n}"
                )
            deltas[(model_id, metric)] = values

    rng = random.Random(seed)
    index_range = range(n)
    samples: dict[tuple[str, str], list[float]] = {key: [] for key in deltas}
    for _ in range(resamples):
        draw = rng.choices(index_range, k=n)
        for key, values in deltas.items():
            samples[key].append(math.fsum(values[index] for index in draw) / n)

    alpha = (1.0 - level) / 2.0
    output: dict = {
        "seed": seed,
        "resamples": resamples,
        "level": level,
        "n": n,
        "candidates": {},
    }
    for model_id in sorted(candidates):
        per_model: dict = {}
        for metric in metrics:
            values = deltas[(model_id, metric)]
            point = math.fsum(values) / n
            ordered = sorted(samples[(model_id, metric)])
            low = percentile(ordered, alpha)
            high = percentile(ordered, 1.0 - alpha)
            per_model[metric] = {"point": point, "ci95": [low, high]}
        output["candidates"][model_id] = per_model
    return output


def headline_verdict(
    delta_points: float,
    ci95_points: list[float],
    *,
    min_points: float = HEADLINE_MIN_POINTS,
) -> tuple[bool, list[str]]:
    """A gap is headline-worthy only when it is both large and excludes zero."""
    reasons: list[str] = []
    if abs(delta_points) < min_points:
        reasons.append(f"point estimate under {min_points:g} points")
    if ci95_points[0] <= 0.0 <= ci95_points[1]:
        reasons.append("95% interval includes 0")
    return (not reasons, reasons)


def build_comparison(
    dataset_key: str,
    baseline_id: str,
    pairs: dict[str, tuple[dict, list[dict]]],
    *,
    generated_at: str | None = None,
) -> dict:
    """Build the ``limit-comparison/1`` payload from loaded result pairs."""
    if dataset_key not in DATASETS:
        raise ValueError(f"dataset key {dataset_key!r} is not a pinned LIMIT dataset")
    if baseline_id not in pairs:
        expected = result_filename(baseline_id, dataset_key)
        raise ValueError(
            f"baseline {baseline_id} has no committed result for {dataset_key} "
            f"(expected results/{expected})"
        )
    candidates = {model_id: value for model_id, value in pairs.items() if model_id != baseline_id}
    if not candidates:
        raise ValueError(
            f"no candidate results for dataset {dataset_key} besides the baseline "
            f"{baseline_id}; nothing to compare"
        )

    identity = shared_dataset_identity([result for result, _ in pairs.values()])
    baseline_records = pairs[baseline_id][1]
    n = len(baseline_records)
    bootstrap = paired_bootstrap(
        baseline_records, {model_id: records for model_id, (_result, records) in candidates.items()}
    )

    def _row(model_id: str, records: list[dict]) -> dict:
        means = recompute_means(records)
        metrics: dict = {}
        all_worthy = True
        row_reasons: list[str] = []
        for metric in BOOTSTRAP_METRICS:
            if model_id == baseline_id:
                metrics[metric] = {
                    "mean": means[metric],
                    "delta": 0.0,
                    "delta_points": 0.0,
                    "ci95": [0.0, 0.0],
                    "ci95_points": [0.0, 0.0],
                    "headline_worthy": False,
                    "not_headline_reason": ["baseline"],
                }
                continue
            stats = bootstrap["candidates"][model_id][metric]
            delta = stats["point"]
            ci95 = stats["ci95"]
            delta_points = 100.0 * delta
            ci95_points = [100.0 * ci95[0], 100.0 * ci95[1]]
            worthy, reasons = headline_verdict(delta_points, ci95_points)
            all_worthy = all_worthy and worthy
            for reason in reasons:
                if reason not in row_reasons:
                    row_reasons.append(reason)
            metrics[metric] = {
                "mean": means[metric],
                "delta": delta,
                "delta_points": delta_points,
                "ci95": ci95,
                "ci95_points": ci95_points,
                "headline_worthy": worthy,
                "not_headline_reason": reasons,
            }
        if model_id == baseline_id:
            all_worthy = False
            row_reasons = ["baseline"]
        return {
            "model": model_id,
            "source": result_filename(model_id, dataset_key),
            "n": n,
            "recall_at_2": means["recall_at_2"],
            "metrics": metrics,
            "headline_worthy": all_worthy,
            "not_headline_reason": [] if all_worthy else row_reasons,
        }

    rows = [_row(baseline_id, baseline_records)]
    for model_id in sorted(candidates):
        rows.append(_row(model_id, candidates[model_id][1]))

    return {
        "schema": SCHEMA_COMPARISON,
        "generated_at": generated_at or datetime.now(UTC).isoformat(),
        "dataset": identity,
        "baseline": baseline_id,
        "queries": n,
        "bootstrap": {
            "statistic": "mean per-query difference (candidate - baseline)",
            "unit": "query",
            "paired": True,
            "resamples": BOOTSTRAP_RESAMPLES,
            "seed": BOOTSTRAP_SEED,
            "level": BOOTSTRAP_LEVEL,
            "interval": "percentile",
            "percentile_method": "linear interpolation at q*(B-1)",
        },
        "headline_rule": {
            "min_points": HEADLINE_MIN_POINTS,
            "requires_ci_excludes_zero": True,
            "rule": (
                "a metric gap is headline-worthy only if the 95% interval excludes 0 and "
                "|delta| is at least 2 points; a row is headline-worthy only if both "
                "bootstrapped metrics are"
            ),
        },
        "rows": rows,
    }


def render_markdown(comparison: dict) -> str:
    """The table of record, as pasted into the README."""
    baseline_id = comparison["baseline"]
    short = baseline_id.split("/")[-1]
    header = (
        f"| model | NDCG@10 | R@10 | R@2 | ΔNDCG@10 vs {short} [95% CI] | "
        f"ΔR@10 vs {short} [95% CI] | headline |"
    )
    lines = [
        header,
        "|---|---:|---:|---:|---|---|---|",
    ]
    for row in comparison["rows"]:
        model = f"`{row['model']}`"
        ndcg = row["metrics"]["ndcg_at_10"]
        r10 = row["metrics"]["recall_at_10"]
        if row["model"] == baseline_id:
            d_ndcg = d_r10 = "baseline"
            flag = "—"
        else:
            def _cell(stats: dict) -> str:
                delta_points = stats["delta_points"]
                low, high = stats["ci95_points"]
                cell = f"{delta_points:+.2f} [{low:+.2f}, {high:+.2f}]"
                return cell if stats["headline_worthy"] else cell + "†"

            d_ndcg = _cell(ndcg)
            d_r10 = _cell(r10)
            flag = "yes" if row["headline_worthy"] else "no"
        lines.append(
            f"| {model} | {ndcg['mean']:.4f} | {r10['mean']:.4f} | {row['recall_at_2']:.4f} | "
            f"{d_ndcg} | {d_r10} | {flag} |"
        )
    lines.append("")
    lines.append("† not headline-worthy: |Δ| < 2 points or the 95% interval includes 0.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# I/O: atomic writes and artifact loading.
# ---------------------------------------------------------------------------


def write_json(path: Path, payload) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_jsonl(path: Path, records: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = jsonl_bytes(records)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_pair(path: Path) -> tuple[dict, list[dict]]:
    """Load and validate one committed ``.json`` + ``.jsonl`` result pair."""
    path = Path(path)
    result = json.loads(path.read_text(encoding="utf-8"))
    jsonl_path = path.with_suffix(".jsonl")
    records: list[dict] = []
    for line_number, line in enumerate(jsonl_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{jsonl_path.name}:{line_number}: invalid JSON: {exc}") from exc
    validate_result(result, records, path=path)
    return result, records


# ---------------------------------------------------------------------------
# record
# ---------------------------------------------------------------------------


def _environment() -> dict[str, str]:
    import importlib.metadata
    import platform

    versions = {"python": platform.python_version()}
    packages = (
        ("mteb", "mteb"),
        ("torch", "torch"),
        ("sentence_transformers", "sentence-transformers"),
        ("datasets", "datasets"),
        ("numpy", "numpy"),
    )
    for key, distribution in packages:
        try:
            versions[key] = importlib.metadata.version(distribution)
        except importlib.metadata.PackageNotFoundError:
            versions[key] = "unknown"
    return versions


def _check_task_metadata(task, spec: dict) -> None:
    dataset = task.metadata.dataset
    wanted = {"path": spec["name"], "revision": spec["revision"]}
    if not isinstance(dataset, dict):
        raise SystemExit(f"error: task {spec['task']} reports dataset {dataset!r}, pinned {wanted!r}")
    if dataset.get("revision") != spec["revision"]:
        raise SystemExit(
            f"error: task {spec['task']} reports dataset revision {dataset.get('revision')}, "
            f"pinned {spec['revision']}"
        )
    if dataset.get("path") != spec["name"]:
        raise SystemExit(f"error: task {spec['task']} reports dataset {dataset!r}, pinned {wanted!r}")
    for field, got, expected in (
        ("name", task.metadata.name, spec["task"]),
        ("main_score", task.metadata.main_score, MAIN_SCORE),
        ("k_values", tuple(task.k_values), K_VALUES),
        ("eval_splits", list(task.metadata.eval_splits), ["test"]),
    ):
        if got != expected:
            raise SystemExit(
                f"error: task metadata changed: {field}={got!r}, expected {expected!r}"
            )


def cmd_record(args) -> int:
    """Run one pinned model through MTEB's LIMIT task and write the result pair."""
    import shutil
    import time

    import mteb
    from huggingface_hub import hf_hub_download

    model_id = args.model
    dataset_key = args.dataset
    if model_id not in MODELS:
        raise SystemExit(
            f"error: {model_id} is not a pinned LIMIT candidate (pinned: {sorted(MODELS)})"
        )
    if dataset_key not in DATASETS:
        raise SystemExit(f"error: {dataset_key} is not a pinned LIMIT dataset")
    spec = DATASETS[dataset_key]
    want_revision = MODELS[model_id]

    # --- preflight: fail in seconds, not after an hour of encoding -------------
    try:
        model_meta = mteb.get_model_meta(model_id)
    except KeyError as exc:
        raise SystemExit(
            f"error: {model_id} is not in the MTEB model registry; an unregistered model is "
            "fetched at mutable main and cannot be recorded"
        ) from exc
    if model_meta.revision != want_revision:
        raise SystemExit(
            f"error: {model_id} registry rev is {model_meta.revision}, harness pins "
            f"{want_revision}; bump MODELS deliberately"
        )

    task = mteb.get_task(spec["task"])
    _check_task_metadata(task, spec)

    try:
        corpus_path = hf_hub_download(
            spec["name"],
            spec["corpus_file"],
            revision=spec["revision"],
            repo_type="dataset",
        )
    except Exception as exc:
        raise SystemExit(
            f"error: could not read {spec['corpus_file']} at {spec['name']}@{spec['revision']}: {exc}"
        ) from exc
    try:
        corpus_data = Path(corpus_path).read_bytes()
    except OSError as exc:
        raise SystemExit(
            f"error: could not read {spec['corpus_file']} at {spec['name']}@{spec['revision']}: {exc}"
        ) from exc
    corpus_sha = sha256_bytes(corpus_data)
    if corpus_sha != spec["corpus_sha256"]:
        raise SystemExit(
            f"error: {spec['corpus_file']} at {spec['name']}@{spec['revision']} hashes to "
            f"{corpus_sha}, pinned {spec['corpus_sha256']}; dataset bytes changed under the pin"
        )
    corpus_lines = sum(1 for line in corpus_data.splitlines() if line.strip())
    if corpus_lines != spec["documents"]:
        raise SystemExit(
            f"error: {spec['corpus_file']} has {corpus_lines} lines but the pinned corpus has "
            f"{spec['documents']} documents"
        )

    # --- run: one evaluate call, one encode pass -------------------------------
    prediction_dir = Path(tempfile.mkdtemp(prefix="limit-preds-"))
    try:
        started = time.perf_counter()
        model = mteb.get_model(model_id)
        loaded = getattr(getattr(model, "mteb_model_meta", None), "revision", None)
        if loaded != want_revision:
            raise SystemExit(
                f"error: {model_id} loaded at revision {loaded}, expected the registry pin "
                f"{want_revision}"
            )
        # cache=None + "always": MTEB's cache returns stale results without
        # validation, and a cache hit writes no prediction file at all.
        result = mteb.evaluate(
            model,
            task,
            cache=None,
            overwrite_strategy="always",
            prediction_folder=prediction_dir,
            encode_kwargs={"batch_size": args.batch_size},
            show_progress_bar=False,
        )
        wall_seconds = time.perf_counter() - started

        if not result.task_results:
            raise SystemExit("error: MTEB returned no task result")
        task_result = result.task_results[0]

        revision = result.model_revision
        if not revision or revision.startswith("no_revision"):
            raise SystemExit(
                f"error: {result.model_name} has no pinned revision "
                f"(model_revision={revision!r}); a result without a commit sha is not reproducible"
            )
        if revision != want_revision:
            raise SystemExit(
                f"error: {model_id} loaded at revision {revision}, expected the registry pin "
                f"{want_revision}"
            )
        if task_result.mteb_version != MTEB_VERSION:
            raise SystemExit(
                f"error: mteb_version is {task_result.mteb_version!r}, the harness pins "
                f"{MTEB_VERSION}; bump requirements.txt and re-record every result deliberately"
            )
        if task_result.dataset_revision != spec["revision"]:
            raise SystemExit(
                f"error: task {spec['task']} reports dataset revision "
                f"{task_result.dataset_revision}, pinned {spec['revision']}"
            )
        if task_result.task_name != spec["task"]:
            raise SystemExit(
                f"error: MTEB evaluated task {task_result.task_name!r}, expected {spec['task']!r}"
            )

        try:
            entry = task_result.scores["test"][0]
        except (KeyError, IndexError, TypeError) as exc:
            raise SystemExit(
                f"error: task {spec['task']} returned no 'test' score entry: {exc}"
            ) from exc
        for metric in (*MEASURED_METRICS, "main_score"):
            if metric not in entry:
                raise SystemExit(f"error: score entry is missing {metric}")
        if entry["main_score"] != entry["recall_at_2"]:
            raise SystemExit(
                f"error: main_score {entry['main_score']!r} does not equal recall_at_2 "
                f"{entry['recall_at_2']!r}"
            )
        evaluation_time = getattr(task_result, "evaluation_time", None)
        if (
            not isinstance(evaluation_time, (int, float))
            or isinstance(evaluation_time, bool)
            or not math.isfinite(evaluation_time)
            or evaluation_time <= 0
        ):
            raise SystemExit(
                "error: MTEB recorded no evaluation_time; refusing an artifact without a "
                "measured duration"
            )

        predictions_path = prediction_dir / f"{spec['task']}_predictions.json"
        if not predictions_path.is_file():
            raise SystemExit(f"error: prediction file is missing: {predictions_path.name}")
        if predictions_path.stat().st_size == 0:
            raise SystemExit(f"error: prediction file is empty: {predictions_path.name}")
        predictions = json.loads(predictions_path.read_text(encoding="utf-8"))
        pred_meta = predictions.get("mteb_model_meta", {})
        if pred_meta.get("model_name") != model_id or pred_meta.get("revision") != want_revision:
            raise SystemExit(
                f"error: prediction file records {pred_meta!r}, expected model_name={model_id!r} "
                f"revision={want_revision!r}"
            )
        subsets = [key for key in predictions if key != "mteb_model_meta"]
        if subsets != ["default"] or list(predictions["default"]) != ["test"]:
            raise SystemExit(
                f"error: prediction file has subsets {subsets} splits "
                f"{list(predictions.get('default', {}))}, expected ['default'] / ['test']"
            )
        prediction_scores = predictions["default"]["test"]

        # --- the qrels MTEB just scored, not a second download -----------------
        task.load_data()
        try:
            split = task.dataset["default"]["test"]
            relevant_docs = split["relevant_docs"]
        except (KeyError, TypeError) as exc:
            raise SystemExit(f"error: task {spec['task']} exposed no qrels after evaluate: {exc}") from exc

        prediction_qids = set(prediction_scores)
        qrels_qids = set(relevant_docs)
        if prediction_qids != qrels_qids:
            raise SystemExit(
                f"error: prediction queries and qrels differ: "
                f"{len(prediction_qids - qrels_qids)} only in predictions, "
                f"{len(qrels_qids - prediction_qids)} only in qrels"
            )
        if len(prediction_scores) != spec["queries"]:
            raise SystemExit(
                f"error: predictions have {len(prediction_scores)} queries, expected "
                f"{spec['queries']}; a subset run cannot be recorded"
            )
        if len(relevant_docs) != spec["queries"]:
            raise SystemExit(
                f"error: qrels have {len(relevant_docs)} queries, expected {spec['queries']}; "
                "a subset run cannot be recorded"
            )
        loaded_queries = len(split["queries"])
        if loaded_queries != spec["queries"]:
            raise SystemExit(
                f"error: split has {loaded_queries} queries, expected {spec['queries']}; "
                "a subset run cannot be recorded"
            )
        loaded_documents = len(split["corpus"])
        if loaded_documents != corpus_lines:
            raise SystemExit(
                f"error: {spec['corpus_file']} has {corpus_lines} lines but the loaded corpus "
                f"has {loaded_documents} documents"
            )

        records: list[dict] = []
        for query_id in sorted(prediction_scores):
            relevant = {doc for doc, score in relevant_docs[query_id].items() if score > 0}
            if len(relevant) != POSITIVES_PER_QUERY:
                raise SystemExit(
                    f"error: qrels for {query_id!r} have {len(relevant)} positives, expected "
                    f"{POSITIVES_PER_QUERY}; the IDCG rule assumes two"
                )
            metrics = query_metrics(prediction_scores[query_id], relevant)
            records.append({"query_id": query_id, **metrics})

        means = recompute_means(records)
        for metric in MEASURED_METRICS:
            rounded = round(means[metric], 5)
            if rounded != entry[metric]:
                raise SystemExit(
                    f"error: {metric} recomputes to {means[metric]!r} (rounded {rounded!r}) but "
                    f"MTEB recorded {entry[metric]!r}; refusing to publish per-query evidence "
                    "that does not reproduce the aggregate"
                )

        payload = jsonl_bytes(records)
        jsonl_name = jsonl_filename(model_id, dataset_key)
        scores = {metric: entry[metric] for metric in MEASURED_METRICS}
        scores["main_score"] = entry["main_score"]
        artifact = {
            "schema": SCHEMA_RESULT,
            "generated_at": datetime.now(UTC).isoformat(),
            "task": spec["task"],
            "dataset": {
                "key": dataset_key,
                "name": spec["name"],
                "revision": spec["revision"],
                "corpus_file": spec["corpus_file"],
                "corpus_sha256": spec["corpus_sha256"],
                "documents": loaded_documents,
                "queries": len(prediction_scores),
            },
            "model": {
                "hf_id": model_id,
                "revision": revision,
                "mteb_model_meta_revision": pred_meta["revision"],
            },
            "mteb_version": task_result.mteb_version,
            "k_values": list(task.k_values),
            "main_score": MAIN_SCORE,
            "scores": scores,
            "per_query": {
                "file": jsonl_name,
                "records": len(records),
                "sha256": sha256_bytes(payload),
                "metrics": means,
                "rule": PER_QUERY_RULE,
            },
            "relevance": {
                "type": "binary",
                "positives_per_query": POSITIVES_PER_QUERY,
                "idcg_at_10": IDCG_AT_10,
            },
            "run": {
                "wall_seconds": wall_seconds,
                "evaluate_seconds": float(evaluation_time),
                "batch_size": args.batch_size,
                "cache": "none",
                "overwrite_strategy": "always",
                "prediction_queries": len(prediction_scores),
                "predictions": (
                    "written to a temporary directory, compacted to per_query.file, never committed"
                ),
                "environment": _environment(),
            },
            "measures": MEASURES,
        }

        validate_result(artifact, records)

        result_path = RESULTS_DIR / result_filename(model_id, dataset_key)
        jsonl_path = RESULTS_DIR / jsonl_name
        write_jsonl(jsonl_path, records)
        write_json(result_path, artifact)
    except BaseException:
        print(
            f"limit: kept the prediction directory for debugging: {prediction_dir}",
            file=sys.stderr,
        )
        raise

    shutil.rmtree(prediction_dir, ignore_errors=True)
    print(f"wrote {result_path.relative_to(REPO_ROOT)}", file=sys.stderr)
    print(f"wrote {jsonl_path.relative_to(REPO_ROOT)}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------


def cmd_compare(args) -> int:
    """Paired bootstrap across every committed result for one dataset."""
    dataset_key = args.dataset
    baseline_id = args.baseline
    if dataset_key not in DATASETS:
        raise SystemExit(f"error: {dataset_key} is not a pinned LIMIT dataset")

    pairs: dict[str, tuple[dict, list[dict]]] = {}
    paths = sorted(
        path
        for path in RESULTS_DIR.glob(f"*-{dataset_key}.json")
        if not path.name.startswith("comparison-")
    )
    for path in paths:
        result, records = load_pair(path)
        pairs[result["model"]["hf_id"]] = (result, records)

    comparison = build_comparison(dataset_key, baseline_id, pairs)
    comparison_path = RESULTS_DIR / f"comparison-{dataset_key}.json"
    write_json(comparison_path, comparison)

    print(render_markdown(comparison))
    print(f"wrote {comparison_path.relative_to(REPO_ROOT)}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_limit.py",
        description="Record and compare LIMIT retrieval results (issue #153).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    record = subparsers.add_parser("record", help="run one pinned model through MTEB's LIMIT task")
    record.add_argument("--model", required=True, choices=sorted(MODELS))
    record.add_argument("--dataset", required=True, choices=sorted(DATASETS))
    record.add_argument("--batch-size", type=int, default=32)
    record.set_defaults(func=cmd_record)

    compare = subparsers.add_parser("compare", help="paired bootstrap over committed results")
    compare.add_argument("--dataset", required=True, choices=sorted(DATASETS))
    compare.add_argument("--baseline", required=True, choices=sorted(MODELS))
    compare.set_defaults(func=cmd_compare)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from exc


if __name__ == "__main__":
    sys.exit(main())
