# Answerable artifacts (Stage A instrument)

This directory holds the answerable-rate artifacts for the fixture benchmark
(part of #123). It does not contain a recorded rate yet.

## What it is for

The answerable rate measures the **pipeline**, not the retriever: the delivered
context is passed to an answerer, and a judge grades the answer against a
reviewed gold answer and key points. It answers "can the pipeline answer this
question from what it actually delivers?", which recall@k cannot.

- **Stage A** (this PR) ships the instrument: the protocol, the delivery walk,
  the cache, the report builder and replay, the gold answers in
  `benchmarks/fixture/answers.yaml`, and deterministic no-model tests. There is
  **no recorded rate** here.
- **Stage B** (owner, with a pinned model) runs the commands once, checks in
  `report.json` and `cache/`, and lets the replay test freeze the per-query
  verdicts.

## How to run

Stage B writes into this directory. The command shape (flags land in the CLI
wiring that follows this instrument):

```bash
python tools/eval_retrieval.py \
  --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/golden.yaml \
  --answerable \
  --answers benchmarks/fixture/answers.yaml \
  --answerable-json benchmarks/answerable/report.json \
  --judge-cache benchmarks/answerable/cache \
  --answerer-cmd '<operator wrapper>' --answerer-id '<provider>:<model>@temp0' \
  --judge-cmd '<operator wrapper>' --judge-id '<provider>:<model>@temp0'
```

The model endpoint and token live in the command and environment. The report
records the ids and prompt hashes, never the command or a hostname.

## The cache

`cache/<stage>/<key>.json` is content-addressed by the canonical request, the
stage, the configured id and the prompt hash. A hit is re-validated before
reuse; `--judge-cache-readonly` never runs a command and errors on a miss. To
re-record, delete the entry or change the id: the id is the model identity, so a
floating tag without a new id is an operator error.
