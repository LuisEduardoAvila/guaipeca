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

Recorded on 2026-12-13 local time against the 25-query fixture, three modes,
one pinned identity for both stages (answers and grading). The report's
`generated_at` is the same run in UTC (`2026-12-14T00:26:27.497257+00:00`):

    answerer: ollama-cloud:deepseek-v4.1-flash@temp0
    judge:    ollama-cloud:deepseek-v4.1-flash@temp0
    prompts:  prompts/answerer.md, prompts/judge.md (hashed in the report)

The **headline** rate leaves out the one gold answer whose verdict is a reading
rather than a fact (see the `max_body` bullet below). It is the number to
quote; the all-25 column is the same pool with that query counted.

| mode   | headline answerable_rate | headline context_sufficient_rate | all 25 answerable_rate |
|--------|--------------------------|----------------------------------|------------------------|
| dense  | 0.917 (22/24)            | 0.958 (23/24)                    | 0.920                  |
| bm25   | 0.917 (22/24)            | 0.917                            | 0.880                  |
| hybrid | 0.958 (23/24)            | 1.000                            | 0.960                  |

What the number says:

- **The budget binds, the cutoff does not.** The answerable pass draws from
  `--answerable-top-k` results (50), independent of `--cutoffs`, so the walk
  stops on the 8,000-character budget: all 25 dense and all 25 hybrid records
  stop with reason `budget`, delivering 6,227–8,000 and 6,306–8,000 characters
  across 22–26 chunks. bm25 legitimately stops at `end` (at most 4,981 chars):
  it returns fewer matching chunks than the budget needs. This is why the
  recorded dense rate is higher than a top-10 walk gives — the earlier top-10
  run delivered around 4,000 characters and stopped at `end` every time.
- **No mode saturates.** hybrid is weakest where the judge found the answer
  incomplete (`long_pdf` 0.800); dense is weakest on `exact_identifier` and
  `long_pdf` (0.800 each); bm25 is weakest on `semantic` (0.600), where lexical
  matching misses the passage and `context_sufficient=false` confirms the
  failure is delivery. Six verdicts fail in total: two dense, three bm25, one
  hybrid. The hybrid miss is the strict-gold case described below, so the
  saturation line holds for the recorded rubric, not for a relaxed reading of
  that gold.
- **Three of the six failures are delivery; three are answer-side.** These are
  the records with `context_sufficient=false`: dense `What triggers a partial
  rebuild…` (the sentence naming `E_RESTORE_77` as the trigger is in the first
  over-budget chunk, rank 25, not in the delivered text — the dense answer was
  right to say the context did not contain it), bm25
  `What are the main phases…` and bm25 `How long does the system keep a record
  of searches`. The other three were delivered enough context and still
  failed: dense `What is the EnablePelimNewLogic setting` calls it a public API
  function rather than the internal migration flag, hybrid `Where is the
  parameter defaults table documented` gives "Chapter 10 · Reference" and the
  heading but not the manual's title, and bm25 `Maximum request body size…` is
  the ambiguous gold below.
- **The manual's title is a required key point for the parameter table.** The
  `Where is the parameter defaults table documented` gold asks for Chapter 10
  *of the manual*, the chapter title and the table title. In this single-manual
  fixture corpus, "Chapter 10 · Reference" arguably locates the table without
  naming the manual, and relaxing the first key point to "It is in Chapter 10"
  would make the hybrid answer 24/24. The requirement is kept, so the hybrid
  miss above is scored as an answer-side miss; relaxing it needs a re-record
  because the gold is reviewed, hashed into the report and part of the judge
  request, and the recorded verdicts here are read against the strict
  requirement.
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
  --force \
  --answerer-cmd "python benchmarks/answerable/operator_chat.py --model deepseek-v4.1-flash" \
  --answerer-id 'ollama-cloud:deepseek-v4.1-flash@temp0' \
  --judge-cmd "python benchmarks/answerable/operator_chat.py --model deepseek-v4.1-flash" \
  --judge-id 'ollama-cloud:deepseek-v4.1-flash@temp0'
```

`--answerable-json` defaults to the checked-in `report.json`, so the write is
refused unless `--force` says this is an explicit re-record. The rule is
structural: **no output may point at a file git tracks**, whatever inputs the run
was given and whatever the working directory — the only exceptions are the
answerable report under `--answerable-json --force` and a generated
`benchmarks/baseline-*.json` under `--json --force-json`. Overriding `--answers` or
running from another directory therefore cannot widen it, and `--json` can never
replace the answerable artifact with a schema-1.3 payload. `--judge-cache-readonly`
writes no report at all. Outputs are checked against every input and the cache
before any index work, and the report is written to a temporary file and
renamed, so an interrupted run cannot truncate the published artifact.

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
when no JSON object is present), and replies can arrive in a fenced block. A
reply that merely repeats a JSON example from the prompt (the answerer schema
shows `{"answer": "<your answer>"}`) is not an answer: it is retried and then
refused, so a reasoning trace that quotes the schema cannot be recorded as the
model's response.

It also refuses to send the bearer token anywhere it should not go:

- the base URL must be `https://`, or `http://` only when its host is a numeric
  loopback address (`127.0.0.1` or `[::1]`); a hostname such as `localhost` is
  refused because it is resolved at connect time and a `/etc/hosts` entry or
  resolver could point it at a non-loopback address, sending the token in
  clear text;
- HTTP redirects are refused rather than followed, so a 302 cannot re-send
  `Authorization` to another host;
- `http_proxy`, `https_proxy` and `all_proxy` are ignored, so an operator's
  environment proxy never receives the token, even for a loopback endpoint.

## The cache

`cache/<stage>/<key>.json` is content-addressed by the canonical request, the
stage, the mode, the configured id and the prompt hash. Including the mode is
what stops a record from being replayed under a mode that never produced it:
replay recomputes the key with the report entry's mode and requires the record
to name the same mode. A hit is re-validated before reuse;
`--judge-cache-readonly` never runs a command and errors on a miss, and it
writes no report. The checked-in cache holds exactly the entries the report
references.

The judge entry also carries the walk's `delivery` block — the delivered
`{ordinal, text}` context, `chunk_ids`, `delivered_chars`, `stop` and
`missing_chunk`. Replay recomputes the delivery record from that block instead
of trusting the report: `context_sha256` and `delivered_chars` are recomputed,
the chunk list must be the same length as the delivered context, a `budget` or
`missing` stop must sit at `len(chunk_ids) + 1`, `missing_chunk` may only be set
on a `missing` stop, and both stage requests are rebuilt from the stored context
and must hash to the recorded request hashes and cache keys. A shortened chunk
list, a fabricated stop, a zeroed hash or an entry without the block fails the
replay.

That is a consistency check, not an attestation. The cache is unsigned and
`replay_answerable_report` reads only local files, so replay proves that the
published numbers are the numbers the checked-in cache implies and that the
delivery record is the one the cached verdict was produced from — it cannot
prove that a model produced the entries, and a contributor who fabricates a
whole consistent cache plus report can still make replay pass. Treat the two
recorded ids and the prompt hashes as the provenance claim, and the cache as
the audit trail of the delivery and the verdicts.

## CI

No CI job runs an answerer or a judge, and no test touches the network. The
replay tests read only the report, the cache, `answers.yaml`, `golden.yaml` and
the two prompt files; an edited rate, verdict, delivery record or hash that no
longer matches the cache fails them (a coordinated edit of both does not — see
above). Replay also locks membership: every mode
must record each golden query exactly once, `n` must equal the recorded
`queries` count and the golden set size, and `queries` is required — so a
dropped failing record, a duplicated record or a deleted count is an error, not
a smaller or larger pool. The executed mode labels are recorded in the report's
`modes` list and each must appear exactly once in `reports`, so a whole mode
cannot be dropped, renamed or duplicated either.

Those checks are necessary but, on their own, self-referential: the report names
its own answers and golden files and records their hashes, so a report rewired
to a trimmed pool would still be internally consistent. The checked-in replay
test therefore pins the canonical Stage B mode set and the sha256 of the
reviewed `benchmarks/fixture/answers.yaml` and `golden.yaml`, and passes them to
`replay_answerable_report`. Editing the report together with its data files
cannot shrink the pool or remove a mode from both lists; doing either requires
deliberately bumping the test's lock, which a reviewer sees.

**Replay proves consistency, not authenticity.** The report, the cache and every
hash sit in the same commit. A coordinated edit — change a cached verdict, edit
the report record that cites it and recompute the aggregates — replays cleanly,
because nothing outside the commit says what the model actually returned. What
replay does prove is that the recorded number is reproducible from its inputs
and that no single-sided edit (a rate, a verdict, a delivery record, a mode, a
membership, a hash) survives. Authenticity would need a signature whose key is
not in the repository, or CI-held expected values; both are out of scope for
this change.
