# LIMIT: an external embedding-model comparator

This directory holds the LIMIT harness (issue #153) and the results it has
recorded. `run_limit.py record` runs one pinned embedding model through MTEB's
LIMIT retrieval task and writes a result pair; `run_limit.py compare` runs a
paired bootstrap over the committed per-query evidence.

## What LIMIT is

LIMIT is Google DeepMind's retrieval stress test (`google-deepmind/limit`,
arXiv:2508.21038, "On the Theoretical Limitations of Embedding-Based
Retrieval"). It asks 1,000 queries against a corpus in which every query has
exactly two binary-relevance positives. There are two corpora: `limit-small`
with 46 documents and `limit-full` with 50,000. The datasets are
`orionweller/LIMIT-small` and `orionweller/LIMIT` on Hugging Face, licensed
CC-BY-4.0 there. MTEB's `TaskMetadata` labels both `apache-2.0`; that field is
wrong, but it does not affect execution.

## What this harness measures

`run_limit.py` invokes MTEB's `LIMITSmallRetrieval` / `LIMITRetrieval` tasks and
records what MTEB reports:

- `recall_at_2` is LIMIT's native metric and MTEB's `main_score`. It is the
  fraction of the two positives that appear in the top 2.
- `ndcg_at_10` and `recall_at_10` are recorded for continuity with the fixture
  vocabulary.

Relevance is binary with two positives per query, so the ideal DCG@10 is
`1 + 1/log2(3) ≈ 1.63093`. This is **not** the fixture's one-positive NDCG and
the two must not be compared.

## Why these numbers are not the fixture numbers

This is an external corpus, an external relevance model and 1,000 queries. The
numbers here are never put in the same table as `baseline-*.json`, never
subtracted from fixture metrics, and never described as recall@k on the
Guaipeca corpus. The result JSON carries the same rule in its `measures` field.

This harness uses the MTEB tasks, not LIMIT's own `code/` scripts. LIMIT's
requirements pin `mteb@w_limit`, a branch that no longer exists, and
`jax[cuda12]`, which cannot be installed on this CPU-only host.

## Install and record

One scratch venv, CPU torch first, then the benchmark-only pin. This is not a
Guaipeca install: no `PYTHONPATH=src`, no runtime dependency, no CI job.

```bash
python -m venv /tmp/limit-venv
. /tmp/limit-venv/bin/activate
pip install --index-url https://download.pytorch.org/whl/cpu torch
pip install -r benchmarks/limit/requirements.txt
python -c "import mteb; print(mteb.__version__)"   # 2.28.8
export OMP_NUM_THREADS=1
```

Record one model at a time (never concurrently; bge-base full peaks near this
host's memory limit), at batch 32:

```bash
python benchmarks/limit/run_limit.py record \
  --model sentence-transformers/all-MiniLM-L6-v2 --dataset limit-small
python benchmarks/limit/run_limit.py record \
  --model BAAI/bge-small-en-v1.5 --dataset limit-small
python benchmarks/limit/run_limit.py record \
  --model BAAI/bge-base-en-v1.5 --dataset limit-small
python benchmarks/limit/run_limit.py record \
  --model sentence-transformers/all-MiniLM-L6-v2 --dataset limit-full
```

Then build the comparison and the table of record:

```bash
python benchmarks/limit/run_limit.py compare --dataset limit-small \
  --baseline sentence-transformers/all-MiniLM-L6-v2
```

`compare` prints the markdown table to stdout and writes
`results/comparison-limit-small.json`, with its "wrote" line on stderr. The
artifact wins over prose: if a table in this README disagreed with the JSON,
the JSON is right.

## Pins

`mteb==2.28.8`, installed from the released wheel:

| item | value |
|---|---|
| wheel | `mteb-2.28.8-py3-none-any.whl` |
| wheel sha256 | `a3317d51a51185738ad4e5e3737098eca2e9e367b3ed74b8de4f8bb0889cbbb2` |
| sdist sha256 | `e8e41e2d0df4c7b2f151d3e1bf847b09863ab022f3a88192c8677534ca7361f4` |
| git tag `2.28.8` commit | `9e4c73ddedb9fce9f5eb949e44b1227db081a812` |

Datasets, at the revision MTEB pins:

| dataset | revision | `corpus.jsonl` sha256 | documents | queries |
|---|---|---|---:|---:|
| `orionweller/LIMIT-small` | `ff4a8f2476ae77476c1912f1f3cb5bb5f2d766d4` | `ebc38fa10c96fa02e4501e41968edf586efffc6241b6cd10f1c8757c1854dc53` | 46 | 1,000 |
| `orionweller/LIMIT` | `48142cc741b04d0b4af370ade7e8b42430382670` | `10209a6916e029c199676caec3349cb925e2a74451161899c30c36e1b9032f82` | 50,000 | 1,000 |

Model revisions, as recorded from the MTEB registry and the prediction file:

| model | revision |
|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` | `8b3219a92973c328a8e22fadcfa821b5dc75636a` |
| `BAAI/bge-small-en-v1.5` | `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a` |
| `BAAI/bge-base-en-v1.5` | `a5beb1e3e68b9ab74eb54cfd186867f64f240e1a` |

The revisions are read from `task.metadata.dataset["revision"]` and the MTEB
registry, never from `main`: Hugging Face `main` has moved to `21583402…` for
LIMIT and `956e57a6…` for LIMIT-small. `corpus.jsonl` is hashed at the pinned
revision, so a dataset that changes under the pin aborts the run.
`hf_hub_download` is called with `repo_type="dataset"`; omitting it yields a 401
that looks like a deleted dataset.

## Results

Recorded 2026-12-16. LIMIT-small, three models, batch 32, 1,000 queries, 46
documents. This is the output of `compare`, the table of record:

| model | NDCG@10 | R@10 | R@2 | ΔNDCG@10 vs all-MiniLM-L6-v2 [95% CI] | ΔR@10 vs all-MiniLM-L6-v2 [95% CI] | headline |
|---|---:|---:|---:|---|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` | 0.3136 | 0.4805 | 0.1620 | baseline | baseline | — |
| `BAAI/bge-base-en-v1.5` | 0.3289 | 0.4925 | 0.1715 | +1.52 [-0.72, +3.77]† | +1.20 [-1.70, +4.10]† | no |
| `BAAI/bge-small-en-v1.5` | 0.2267 | 0.3790 | 0.0955 | -8.69 [-10.68, -6.73] | -10.15 [-12.80, -7.55] | yes |

† not headline-worthy: |Δ| < 2 points or the 95% interval includes 0.

Cost of the same runs (wall includes model load; `evaluate` is MTEB's own
timer):

| model | wall (s) | evaluate (s) | batch |
|---|---:|---:|---:|
| `sentence-transformers/all-MiniLM-L6-v2` | 30.8 | 16.1 | 32 |
| `BAAI/bge-small-en-v1.5` | 49.7 | 35.6 | 32 |
| `BAAI/bge-base-en-v1.5` | 133.4 | 117.9 | 32 |

LIMIT-full is recorded for MiniLM only:

| model | NDCG@10 | R@10 | R@2 | documents | wall (s) | evaluate (s) | batch |
|---|---:|---:|---:|---:|---:|---:|---:|
| `sentence-transformers/all-MiniLM-L6-v2` | 0.0039 | 0.0060 | 0.0010 | 50,000 | 4663.2 | 4647.8 | 32 |

The unrounded per-query means are in each result's `per_query.metrics`; the
`scores` block holds MTEB's aggregate rounded to 5 dp. The full run takes about
78 minutes of CPU on this host, which is why it is a separate offline job.

## Pending runs

The bge LIMIT-full results are **not recorded**. No number is written for them
until a run has measured it; the harness refuses a subset, an unpinned revision
or a missing prediction file, so there is no shortcut.

Measured estimates from the 512-document timing probe: bge-small full is about
1.5–2 hours, bge-base full about 5.5–6 hours, roughly 8–9 hours together. Run
them offline, one at a time, then:

```bash
python benchmarks/limit/run_limit.py record \
  --model BAAI/bge-small-en-v1.5 --dataset limit-full
python benchmarks/limit/run_limit.py record \
  --model BAAI/bge-base-en-v1.5 --dataset limit-full
python benchmarks/limit/run_limit.py compare --dataset limit-full \
  --baseline sentence-transformers/all-MiniLM-L6-v2
```

Until both land, `compare --dataset limit-full` exits non-zero with "nothing to
compare". That is deliberate: a one-row comparison artifact would look like a
model comparison when it is not one.

## Noise and what counts as a difference

`compare` runs a paired percentile bootstrap on the mean per-query difference
(candidate minus baseline) for NDCG@10 and recall@10:

- unit: the query, paired; one draw applies both models' value for that query;
- seed 153, 10,000 resamples, one shared index draw per resample across metrics
  and candidates;
- interval: 95% percentile, linear interpolation at `q * (B - 1)`;
- means use `math.fsum`, so a Python version change cannot move the last digit.

A gap is headline-worthy only if the 95% interval excludes 0 **and** the point
estimate is at least 2 points. A row is headline-worthy only when both
bootstrapped metrics pass. On LIMIT-small, bge-base's +1.52-point NDCG@10 gap
crosses zero and is under the threshold, so it is not headline-worthy; bge-small
is about 8.7 points worse, with an interval that excludes zero.

Wall time is a cost, not a quality signal. Contention swung LIMIT-small wall
time between 10.6 s and 17.7 s in the premises runs without changing a score;
the recorded 30.8 s includes model load on a busy host. Keep
`OMP_NUM_THREADS=1`, never run candidates concurrently, and compare quality only
through the bootstrap rule above.

## What `record` refuses

`record` fails closed before it writes anything to `results/`. It runs MTEB first and
aborts when:

- the model is not one of the three pinned candidates, is absent from the MTEB
  registry, or its registry revision does not match the pin;
- the loaded model revision is missing, starts with `no_revision`, or differs
  from the registry pin;
- the task's dataset path/revision, `main_score`, `k_values` or `eval_splits`
  differ from the pins;
- `corpus.jsonl` cannot be downloaded, its sha256 differs from the pin, or its
  line count differs from the loaded corpus;
- the mteb version recorded by `TaskResult` is not `2.28.8`;
- the prediction file is missing or empty, or its recorded model metadata
  disagrees;
- any query has other than two positives;
- a per-query metric does not reproduce MTEB's 5-dp aggregate;
- *(not yet exercised end to end)* the prediction's query set differs from the
  qrels, or predictions, qrels or the split do not have exactly 1,000 queries.
  These clauses run against the pinned mteb 2.28.8 `RetrievalSplitData`; they
  have no automated test.
- `evaluation_time` is missing, so no measured duration would be recorded.

The per-query aggregate check proves *internal consistency*: `math.fsum` of the
JSONL, rounded to 5 dp, equals the recorded `scores`. It does **not** prove the
numbers came from MTEB, and it does not bind them to a particular model — a
doctored JSONL with recomputed means and shas is accepted. Provenance rests on
the recorded revision and the operator's process, not on this validator.

It writes the JSONL first and the JSON second, atomically. MTEB's raw
`*_predictions.json` goes to a temporary directory and is deleted on success;
no prediction matrix is committed. `cache=None` with
`overwrite_strategy="always"` is mandatory: MTEB's cache returns stale results
without validating the dataset revision or mteb version, and a cache hit writes
no prediction file at all.

## Tests

```bash
python -m pytest tests/test_limit_results.py -q
```

The suite is model-free and network-free. It checks the pins, the filename rule,
the import surface, the metric math and the bootstrap on synthetic data, and it
replays every committed artifact: both files of each required pair, the dataset
identity shared by the small models, the query-id pairing, and the comparison
artifact. It recomputes each per-query mean from the JSONL, asserts
`round(mean, 5)` equals the recorded aggregate, checks the JSONL sha256, and
recomputes the observed paired deltas and the headline flags from
`comparison-limit-small.json`.

What replay does **not** do: CI does not re-run the 10,000-resample bootstrap.
Determinism is proved at small scale by the bootstrap unit test, and the
observed means and deltas are recomputed exactly; a 95% interval is reproduced
by re-running `compare` (the `generated_at` timestamp moves, the numbers do
not). A missing or doctored artifact fails the suite; nothing is skipped.
