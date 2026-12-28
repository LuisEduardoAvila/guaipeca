# Diluted-query fixture

## What this is

`benchmarks/fixture/diluted.yaml` holds ten fixture queries — five `lexical`, five
`semantic` — rewritten by adding framing only; each keeps the original verbatim in
`control:` and its expected source in `expect:`. Arm B is that file (`kind: diluted`);
arm A is `benchmarks/fixture/diluted-controls.yaml` (`kind: control`), generated from
the `control:` values. An entry may carry `caveat:` when its framing is not framing-only.
Two runs, one metric per arm, and no harness change.

## What "diluted" means

A diluted query is the control plus framing that is not part of the information need.
The framing is not stripped: the query reaches one dense embedding of the whole string
(`src/guaipeca/embedding.py:383-395`) and one unfiltered BM25 token stream
(`src/guaipeca/index.py:842`), so every added word enters both scorers.

## The six categories

Every entry carries one label in `dilution:`, from this closed list.

| Category | Framing shape | Example entry |
|---|---|---|
| Interrogative / auxiliary framing | a second question clause wrapped around or after the content clause | `Can switching off the old routing behaviour be reversed later, and is there some way ...` |
| Social preamble | first-person context before a colon | `I've been at this for a while now ...: worker thread count limits?` |
| Procedural narration | why the asker is asking, or who told them to | `I was told to start here before going any further, so here goes: curl installer script bash` |
| Redundant tail | a closing clause that restates the motivation | `how do I convert documents to markdown and chunk them, so that we can finish this step ...` |
| Meta-commentary | commentary about the asker's audience or a comparison | `How long does the system keep a record of searches, since our compliance people ...` |
| Redundant restatement | the content clause repeated in other words, then a rhetorical closer | `why should I rebuild the index from scratch, what's the point of doing that at all ...` |

Ten entries across six labels means four labels carry two entries and two carry one;
a per-category row is 1–2 entries, an anecdote rather than a rate.

## Invariants

What dilution may never change:

- **Content terms** — nouns, verbs and identifiers of the answering sentence.
- **Negations** — `not`, `cannot`, `disable`, `without`; "turn off" must stay "turn off".
- **Quantities and units** — `30 days`, `8080`, `4096`; no ASCII digit may enter the framing.
- **Entities and identifiers** — `FAISS`, `bm25s`, `search.hybrid`; none may enter as framing.
- **Scope words** — `search history` vs `indexed documents`, `legacy mode` vs `hybrid search`.

The mechanical rule behind all five: the control is a contiguous, case-insensitive
substring after whitespace normalisation, and the query has strictly more words. Each
entry's `notes:` starts with its `dilution:` label and ends with either `. unchanged:
content terms, negations, quantities, entities, identifiers` or `. changed: scope words
(<label>). unchanged: negations, quantities, entities, identifiers`, so a changed claim
is visible in a diff.

## What a machine checks / what a reviewer checks

| Invariant | Machine | Reviewer |
|---|---|---|
| control is a contiguous substring of query | yes — normalised substring | — |
| the entry is really diluted | yes — more words than the control | — |
| `expect` and `corpus` unchanged | yes — equality against `golden.yaml`, corpus listed in `config.yaml` | — |
| unique queries and controls | yes — uniqueness only | — |
| `control` and `dilution` never scored | no — `control`/`dilution` are absent from the loader's five fields | yes — does the entry survive the loader unchanged? |
| each `notes:` starts with its label and ends with an invariant marker | yes — label prefix, and one of the two suffixes | yes — is the note true about the framing? |
| content terms unchanged | partly — the control survives as a contiguous phrase (framing only) | yes — does the framing add a content noun? |
| negations unchanged | no | yes — a negation about the asker can be valid framing |
| quantities and units unchanged | partly — no ASCII digit in the framing | yes — a spelled-out quantity needs reading |
| entities and identifiers unchanged | no | yes — no new entity slipped in |
| scope words preserved | no | yes — the near-miss distinction is a reading |
| the category label fits the framing | partly — label is one of six and each is used | yes — is this framing that category? |

The mechanical checks are necessary, not sufficient. They refuse string-shaped mistakes;
they cannot certify that a query is well diluted.

## The two commands

Run from the repository root with `PYTHONPATH=src` and the project's venv `python` on `PATH`
(`source .venv/bin/activate` per README Quick Start; in a linked worktree, use the main checkout's).

```bash
# Arm A: the generated control-only file. Its metric is the null.
PYTHONPATH=src python tools/eval_retrieval.py \
  --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/diluted-controls.yaml \
  --modes dense,bm25,hybrid --cutoffs 5,10 --verbose

# Arm B: the diluted file. Its metric is the diluted result.
PYTHONPATH=src python tools/eval_retrieval.py \
  --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/diluted.yaml \
  --modes dense,bm25,hybrid --cutoffs 5,10 --verbose
```

Regenerate arm A after editing `diluted.yaml`; never hand-edit it. `--check` fails on drift without writing.

```bash
PYTHONPATH=src python tools/gen_diluted_controls.py
```

## Reading the result

Both `--verbose` blocks print one rank line per entry in file order. Align them **by
position, not by text**: the printer truncates each query to 52 characters
(`tools/eval_retrieval.py:914`). Brackets are in `--modes` order, so hybrid is the third
column; the delta is `[rank_B] − [rank_A]`, positive when dilution pushed the answer down.

Dilution is **not monotone**: an entry whose diluted query ranks better is a finding,
not a defect, and a category with no effect is not a failure of the fixture. Ten entries
make a per-category read-out an anecdote; the instrument records what happened.

Before reading arm B, check arm A: its ten ranks are recorded in `benchmarks/baseline-all-MiniLM-L6-v2.json`
(`reports[mode=hybrid].per_query`, 25 rows); filter to the ten rows whose `query` equals a `query` in
`benchmarks/fixture/diluted-controls.yaml` — match on the exact string, not on position — and compare each
row's `rank` with arm A's hybrid column (the third). If they differ, the model or the index differs — fix that
first.

```bash
python - <<'PY'
import json, yaml
b = json.load(open("benchmarks/baseline-all-MiniLM-L6-v2.json"))
# filter the 25 baseline rows to arm A's ten queries by exact string
base = {r["query"]: r["rank"] for r in next(r for r in b["reports"] if r["mode"] == "hybrid")["per_query"]}
qs = [q["query"] for q in yaml.safe_load(open("benchmarks/fixture/diluted-controls.yaml"))["queries"]]
print([base[q] for q in qs])
PY
```

## Exclusions

`benchmarks/fixture/golden.yaml` is untouched: it is the 25-query, five-per-kind set
locked by `tests/test_eval_benchmark.py:381-430`; adding entries would invalidate both
recorded baselines (`benchmarks/README.md:143-148`). `benchmarks/baseline-all-MiniLM-L6-v2.json`
and `benchmarks/baseline-bge-small-en-v1.5.json` are untouched for the same reason;
re-recording takes `--force-json` (`benchmarks/README.md:36-40`).
`benchmarks/fixture/answers.yaml` is untouched: it is keyed by the exact 25 golden
queries with set equality enforced (`benchmarks/README.md:180-184`), so these files are
not `--answerable`-graded and passing `--answerable` is a hard error.

The 15 `exact_identifier`, `table` and `long_pdf` queries are deliberately excluded —
framing cannot dilute a rare identifier or a table cell — and the one `ambiguous` query
(`Maximum request body size in bytes`) is never diluted: its gold is a reading, not a
fixed target.
