# Answerable artifacts

This directory holds the answerable-rate artifacts for the fixture benchmark
(part of #123): the recorded report, its content-addressed cache, the prompts,
and the operator wrapper used to produce it.

## What it is for

The answerable rate measures the **pipeline**, not the retriever: the delivered
context is passed to an answerer, and a judge grades the answer against a
reviewed gold answer and key points. It answers "can the pipeline answer this
question from what it actually delivers?", which recall@k cannot.

- **Stage A** (the harness, #123) ships the protocol, the delivery walk, the
  cache, the report builder and replay, the gold answers in
  `benchmarks/fixture/answers.yaml`, and deterministic no-model tests.
- **Stage B** is the recorded run: one pinned model, temperature 0, checked in
  as `report.json` and `cache/`. The replay tests recompute every verdict and
  rate from those files and never call a model.

## The recorded run

Recorded on 2026-12-13 against the 25-query fixture, three modes, one pinned
identity for both stages (answers and grading):

    answerer: ollama-cloud:deepseek-v4.1-flash@temp0
    judge:    ollama-cloud:deepseek-v4.1-flash@temp0
    prompts:  prompts/answerer.md, prompts/judge.md (hashed in the report)

| mode   | answerable_rate | context_sufficient_rate |
|--------|-----------------|-------------------------|
| dense  | 0.800           | 0.840                   |
| bm25   | 0.880           | 0.920                   |
| hybrid | 1.000           | 1.000                   |

What the number says:

- **Hybrid saturates this fixture.** 8,000 characters of rank-order prefix over
  a ~30-document corpus covers all 25 questions, so hybrid cannot discriminate
  here. Dense and bm25 carry the signal: dense is weakest on `long_pdf`
  (0.400), where the answering page falls outside the delivered prefix; bm25 is
  weakest on `semantic` (0.600), where lexical matching misses the passage.
  `context_sufficient=false` on those queries confirms the failure is delivery,
  not answering.
- **`Maximum request body size in bytes` is ambiguous in the corpus.** The
  config guide gives both a `max_body` default (1,048,576) and a range
  (4,096–10,485,760). The gold treats the default as the answer; an answer that
  reports the range maximum is recorded as a contradiction. This is the one
  query whose verdict is a reading, not a fact.
- **Gold answers set the bar.** A key point must be a fact the question asks
  for; the first recording used 3–5 points per query and demanded parameter
  names and functions the questions never asked, which marked correct answers
  wrong. The minimum is now 1 point, and the entries state only what is asked.

## How to reproduce or re-record

```bash
export ANSWERABLE_BASE_URL='<openai-compatible base url>'   # e.g. https://ollama.com/v1
export ANSWERABLE_API_KEY='<token>'
PYTHONPATH=src python tools/eval_retrieval.py \
  --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/golden.yaml \
  --modes dense,bm25,hybrid \
  --answerable \
  --answers benchmarks/fixture/answers.yaml \
  --answerable-json benchmarks/answerable/report.json \
  --judge-cache benchmarks/answerable/cache \
  --answerer-cmd "python benchmarks/answerable/operator_chat.py --model deepseek-v4.1-flash" \
  --answerer-id 'ollama-cloud:deepseek-v4.1-flash@temp0' \
  --judge-cmd "python benchmarks/answerable/operator_chat.py --model deepseek-v4.1-flash" \
  --judge-id 'ollama-cloud:deepseek-v4.1-flash@temp0'
```

Re-running is cheap and resumable: a cache hit never runs a command, so a run
that fails mid-way continues where it stopped. To re-record deliberately,
delete the cache or change the id — the id is the model identity, so a floating
tag without a new id is an operator error. Changing `answers.yaml` or a prompt
invalidates the affected entries; the replay test fails until the report is
re-recorded.

The report records the two ids and the two prompt hashes, never the command,
the endpoint or a hostname.

## The operator wrapper

`operator_chat.py` maps the protocol to any OpenAI-compatible
`/chat/completions` endpoint: it reads one request on stdin, sends the prompt
as the system message and only the fields the prompt names as the user message
(`query`/`context` for the answerer; `query`/`gold`/`answer`/`context` for the
judge), asks for `temperature: 0`, and prints the reply's JSON object. It exits
non-zero on any transport, HTTP or parse failure so the harness aborts instead
of recording a bad verdict.

It is not imported by the harness, any test, or CI — the harness treats it as
an opaque command. It holds no endpoint or token.

Two provider behaviours it handles, both observed while recording: a reasoning
model can spend the whole token budget thinking and return an empty `content`
(it then falls back to the reasoning text, and retries up to three times only
when no JSON object is present), and replies can arrive in a fenced block.

## The cache

`cache/<stage>/<key>.json` is content-addressed by the canonical request, the
stage, the configured id and the prompt hash. A hit is re-validated before
reuse; `--judge-cache-readonly` never runs a command and errors on a miss. The
checked-in cache holds exactly the entries the report references.

## CI

No CI job runs an answerer or a judge, and no test touches the network. The
replay tests read only the report, the cache, `answers.yaml`, `golden.yaml` and
the two prompt files; a tampered rate, a tampered verdict or a hash mismatch
fails them.
