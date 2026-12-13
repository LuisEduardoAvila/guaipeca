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

The **headline** rate leaves out the one gold answer whose verdict is a reading
rather than a fact (see the `max_body` bullet below). It is the number to
quote; the all-25 column is the same pool with that query counted.

| mode   | headline answerable_rate | headline context_sufficient_rate | all 25 answerable_rate |
|--------|--------------------------|----------------------------------|------------------------|
| dense  | 0.917 (22/24)            | 1.000                            | 0.920                  |
| bm25   | 0.917 (22/24)            | 0.917                            | 0.880                  |
| hybrid | 0.958 (23/24)            | 1.000                            | 0.960                  |

What the number says:

- **The budget binds, the cutoff does not.** The answerable pass draws from
  `--answerable-top-k` results (50), independent of `--cutoffs`, so the walk
  stops on the 8,000-character budget: all 25 dense and all 25 hybrid records
  stop with reason `budget`, delivering 6,227–8,000 and 6,306–8,000 characters
  across 24–26 chunks. bm25 legitimately stops at `end` (at most 4,981 chars):
  it returns fewer matching chunks than the budget needs. This is why the
  recorded dense rate is higher than a top-10 walk gives — the earlier top-10
  run delivered around 4,000 characters and stopped at `end` every time.
- **No mode saturates.** hybrid is weakest where the judge found the answer
  incomplete (`long_pdf` 0.800); dense is weakest on `exact_identifier` and
  `long_pdf` (0.800 each); bm25 is weakest on `semantic` (0.600), where lexical
  matching misses the passage and `context_sufficient=false` confirms the
  failure is delivery. Six verdicts fail in total: two dense, three bm25, one
  hybrid.
- **Two of the six failures are delivery; four are answer-side.** Only bm25
  `What are the main phases…` and `How long does the system keep a record of
  searches` have `context_sufficient=false` — the delivered chunks lack the
  answer. The rest were delivered enough context and still failed: dense
  `What triggers a partial rebuild…` answers "the context does not contain it"
  while the trigger is in the delivered text, dense `What is the
  EnablePelimNewLogic setting` calls it a public API function rather than the
  internal migration flag, hybrid `Where is the parameter defaults table
  documented` gives "Chapter 10 · Reference" and the heading but not the
  manual's title, and bm25 `Maximum request body size…` is the ambiguous gold
  below.
- **`Maximum request body size in bytes` is ambiguous in the corpus.** The
  config guide gives both a `max_body` default (1,048,576) and a range
  (4,096–10,485,760), so reporting either one as "the maximum" is defensible.
  The dense and hybrid answers state the default and pass; the bm25 answer
  reports only the range maximum and is recorded as a contradiction, so the
  mode totals depend on which reading the answer took. The entry
  therefore carries an `ambiguous` note in `answers.yaml` (the reviewed file,
  hashed into the report) and is kept out of the pooled headline; it stays in
  `per_query` and in each mode's `excluded` list with all three verdicts, and
  `n`/`by_kind` still count it. Nothing is re-read or re-judged: the headline is
  the same recorded pool minus that one query, so it cannot depend on which way
  the judge read it.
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
  --answerable-top-k 50 \
  --answerer-cmd "python benchmarks/answerable/operator_chat.py --model deepseek-v4.1-flash" \
  --answerer-id 'ollama-cloud:deepseek-v4.1-flash@temp0' \
  --judge-cmd "python benchmarks/answerable/operator_chat.py --model deepseek-v4.1-flash" \
  --judge-id 'ollama-cloud:deepseek-v4.1-flash@temp0'
```

Re-running is cheap and resumable: a cache hit never runs a command, so a run
that fails mid-way continues where it stopped. To re-record deliberately,
delete the cache or change the id — the id is the model identity, so a floating
tag without a new id is an operator error. Editing a gold answer or a prompt
invalidates the affected entries; the replay test fails until the report is
re-recorded. An `ambiguous` note is the exception: it is not part of the judge
request, so it changes only `answers_sha256` and the headline; the recorded
verdicts stand and no stage is re-run.

The report records the two ids and the two prompt hashes, never the command,
the endpoint or a hostname. Its `headline.rule` states the exclusion rule, and
`headline.excluded` names each flagged gold query with the note from
`answers.yaml`; replay refuses a report whose exclusions do not match the
hashed answers file.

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
stage, the mode, the configured id and the prompt hash. Including the mode is
what stops a record from being replayed under a mode that never produced it:
replay recomputes the key with the report entry's mode and requires the record
to name the same mode. A hit is re-validated before reuse;
`--judge-cache-readonly` never runs a command and errors on a miss. The
checked-in cache holds exactly the entries the report references.

## CI

No CI job runs an answerer or a judge, and no test touches the network. The
replay tests read only the report, the cache, `answers.yaml`, `golden.yaml` and
the two prompt files; a tampered rate, a tampered verdict or a hash mismatch
fails them. Replay also locks membership: every mode must record each golden
query exactly once, `n` must equal the recorded `queries` count and the golden
set size, and `queries` is required — so a dropped failing record, a duplicated
record or a deleted count is an error, not a smaller or larger pool. The
executed mode labels are recorded in the report's `modes` list and each must
appear exactly once in `reports`, so a whole mode cannot be dropped, renamed or
duplicated either.
