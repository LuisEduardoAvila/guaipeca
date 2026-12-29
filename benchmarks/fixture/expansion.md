# Related-evidence expansion — Phase A (#274)

Phase A asks one question: **given an original query and one alternate query appended to it, does the appended
set ever contain evidence the original top-k did not, and how often is an appended result a duplicate?**

This file records the fixture, the lint, the two recorded arms, the per-entry table, the five aggregate lines, the
overlap report, the provenance shape, and the conclusion in one of #274 A.4's three forms. Nothing in `src/` or in
the query path changed.

## Arms

| Arm | Query set | Record |
|---|---|---|
| A0 — original only | `benchmarks/fixture/expansion.yaml` | `benchmarks/fixture/records/expansion-a0.json` |
| A1 — alternate only | `benchmarks/fixture/expansion-alternates.yaml` | `benchmarks/fixture/records/expansion-a1.json` |

Both arms: mode `dense`, `--cutoffs 10` (so `top_k = max(cutoffs) = 10`), one index build (27 chunks / 27 vectors
in both records), 10 entries, one alternate per entry. `dense` is the arm because at this cut `bm25` returns a
varying number of rows (2..10), which would silently change the denominator of every "fraction of appended
results"; `hybrid` is a one-command re-run (`--modes hybrid`) if a second shape is wanted.

## Reproduce

From the repository root, with the repository venv and `TMPDIR` outside every checkout:

```bash
export TMPDIR=/tmp/p274
export PYTHONPATH=src

# 0 — generated-arm drift gate
.venv/bin/python tools/gen_expansion_alternates.py --check ; echo "exit=$?"

# 1 — lint only (no records, no index)
.venv/bin/python tools/compare_expansion.py --fixture benchmarks/fixture/expansion.yaml --lint ; echo "exit=$?"

# 2 — A0, the original arm, recorded
.venv/bin/python tools/eval_retrieval.py --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/expansion.yaml --modes dense --cutoffs 10 \
  --json benchmarks/fixture/records/expansion-a0.json --record-results ; echo "exit=$?"

# 3 — A0 again, /tmp only, determinism bound
.venv/bin/python tools/eval_retrieval.py --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/expansion.yaml --modes dense --cutoffs 10 \
  --json /tmp/p274/a0-repeat.json --record-results ; echo "exit=$?"

# 4 — A1, the alternate arm, recorded
.venv/bin/python tools/eval_retrieval.py --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/expansion-alternates.yaml --modes dense --cutoffs 10 \
  --json benchmarks/fixture/records/expansion-a1.json --record-results ; echo "exit=$?"

# 5 — compare, and write the table out
.venv/bin/python tools/compare_expansion.py --fixture benchmarks/fixture/expansion.yaml \
  --a0 benchmarks/fixture/records/expansion-a0.json \
  --a1 benchmarks/fixture/records/expansion-a1.json --md /tmp/p274/table.md ; echo "exit=$?"

# 6 — the drift gate: this report's table and aggregates against a fresh run
.venv/bin/python tools/compare_expansion.py --fixture benchmarks/fixture/expansion.yaml \
  --a0 benchmarks/fixture/records/expansion-a0.json \
  --a1 benchmarks/fixture/records/expansion-a1.json --check benchmarks/fixture/expansion.md \
  ; echo "exit=$?"
```

Exit codes from this fix round, run against the committed tree:

```
step 0  gen_expansion_alternates.py --check    exit=0
step 1  compare_expansion.py --lint            exit=0
step 5  compare_expansion.py --md /tmp/...md   exit=0
step 6  compare_expansion.py --check <report>  exit=0   "table and aggregates match a fresh run"
step 1' compare_expansion.py --lint on a draft naming 'troubleshooting'  exit=1  gate 2, no metric
step 6' compare_expansion.py --check on a drifted copy of this report     exit=1  per-entry table drifts
```

Steps 2–4 re-run the retrieval arms; this round did not re-run them, because a re-index on this machine
shares `~/.guaipeca/benchmark-data` with the artifacts it would check, and the two committed records are the
AC6 artifact. `verify.md` re-ran them at `628973c` and got byte-identical records apart from `generated_at`;
step 5 re-reads those records and reproduces the table and all six aggregate lines below.

## The fixture, and its grain (AC8)

`benchmarks/fixture/expansion.yaml` declares `evidence_grain: chunk`. Measured at `64e4183` against `config.yaml`'s
chunking parameters (`max_size: 2000`, `overlap: 200`, `table_aware: true`, `split_on_headings: true`):

| grain | identities | made of |
|---|---|---|
| `file` | 8 | the 7 `.md` files + 1 `.pdf` |
| `section` | 26 | 18 `##` sections + 7 `#`-title preambles + 1 `unstructured:` identity for the whole PDF |
| `chunk` | **27** | 18 `##` sections + 7 `#`-title preambles + 2 PDF chunks |

`chunk` is finer than `section` by exactly one identity: the PDF's second chunk. The PDF is where `section`
collapses two chunks into one identity — that is where "the same information in a different chunk" actually hides
in this corpus. Every title preamble carries its own `section_id`, so preamble-vs-first-section *is* observable at
section grain; the chunk grain is chosen for the PDF chunk, which is the declared evidence of three of the ten
entries (00, 02, 04). That chunk is 1,776 of the document's 2,551 characters and spans chapters 1–9 in full plus
chapter 10's opening — coarser than nine of the document's ten chapters. Both records' `corpora[0]` read 27 chunks
/ 27 vectors.

**Honest limitation.** The seven markdown files are small enough that one `##` section is one chunk except where a
section exceeds 2000 characters, so most chunk-vs-section distinctions here are "section vs preamble", not "two
passages inside one section". This is a mechanism check on 27 identities, not a chunk-level result on long
documents.

## The lint — three gates, failures not warnings

`tools/compare_expansion.py --lint` implements three gates over the fixture text and needs no record and no index.
Exit 1, every offending entry named with its offending token, and no metric computed.

1. **Token disjointness.** `tokens(alternate) ∩ tokens(query) == ∅`.
2. **Corpus-token blacklist.** `(tokens(alternate) \ tokens(query)) ∩ corpus_tokens == ∅`, where `corpus_tokens`
   is derived at run time from every corpus filename (`_`/`-` and camel-case split), every `#` heading line in
   a `.md` file, and every `Chapter N · Title` line in the PDF's own text — 78 tokens at this commit, not a hand
   list.
3. **Length band.** `0.5 ≤ |A|/|Q| ≤ 1.5` and `|A| ≥ 3`.

`tokens()` is the retrieval path's own call, with the library defaults written out:
`bm25s.tokenize(s, lower=True, token_pattern=r"(?u)\b\w\w+\b", stopwords="english", stemmer=None)` — the same call
`src/guaipeca/index.py:599,842` makes with no override. There is no private stoplist: the gate must see exactly the
tokens BM25 scores, or it certifies nothing. `tests/test_compare_expansion.py` pins the stoplist behaviour
(`how long are old versions kept` keeps `how`; `the a an is are was of to in for` is empty; `installer` and
`installing` stay distinct).

### The lint was exercised against failing drafts first

Five drafts failed, one per failure shape; these are real output from the shipped lint against a draft copy of the
fixture (the failing strings are not in the committed file):

| entry | draft alternate | gate | offending token / count |
|---|---|---|---|
| 00 | `shell walkthrough for configuration file markup` | 2 | `configuration` (a corpus heading token) |
| 04 | `recreating the searchable catalogue from zero` | 1 | `from` (kept by the retrieval stoplist) |
| 05 | `ingest pipeline stages` | 3 | `|A|=3` vs `|Q|=8`, ratio 0.38 |
| 06 | `disable lexical matching to use embeddings alone` | 2 | `disable` (from `DisableLegacyMode`) |
| 09 | `retention duration of query activity` | 2 | `retention` (the answer file's own name) |

All ten shipped alternates pass: 10 of 10, `|A|/|Q|` between 0.57 and 1.00, no shared token, no corpus token.
`--check` gates the table and aggregate block this report hand-copies against a fresh run of step 5, so a
fixture or record change can no longer leave them stale silently.

**Known limit.** The blacklist covers the seven `.md` files' names and their `##`/`#` headings, and the PDF's
`Chapter N · Title` headings — 78 tokens at this commit. Filename stems are also split on camel-case boundaries,
but no shipped filename is camelCase, so that contributes nothing here. Heading text enters whole: the heading
`DisableLegacyMode` contributes only `disablelegacymode`, not `disable`, `legacy` or `mode`; `disable` is in the
vocabulary because `faq.md` has the heading "Can I disable BM25?". The blacklist does not cover corpus prose, and
it is not a stemmer, so an inflected form of a heading token (`installing` against `Installation`) passes. An
alternate could therefore name an answer sentence's body words without tripping gate 2, and gate 1 would not
catch it either (the original did not use them). That residue is a reviewer's read; every entry carries a
`notes:` line for it.

## Metric definitions

- `|R1|` = `len(per_query[i].results)` of the A1 record, raw — never a budget-charged prefix.
- `yield = |new| / |R1|`; micro yield is the headline (`Σ|new| / Σ|R1|`), macro (`mean(yield_i)`) is reported
  beside it.
- `dupe_orig_rate = |dupe_orig| / |R1|`; `dupe_app_rate = |dupe_app| / |R1|`, where "duplicate of other appended
  results" is first-occurrence-wins walking `R1` in rank order (a set computed after de-duplication would make it
  identically zero).
- `overlap = |I0 ∩ I1| / |R1|` — **reported, never a gate**: gating the outcome would let the author rewrite
  alternates until the answer looked good.
- `evidence_rank_*` = the rank of the entry's declared `evidence` id in that arm's rows, or null. This is not
  `per_query[i].rank`, which is the rank of the expected *file*.
- `evidence_new` = 1 iff the declared evidence id is among `new`.
- `hit@1 A0` = 1 iff the harness recorded the first expected-file match at rank 1; `hit@1 concat` is computed
  independently on `R0 ++ new`. A difference is a pipeline defect (exit 3), not a result.
- The walk partitions `R1` exactly: `|new| + |dupe_orig| + |dupe_app| == |R1|`, asserted per entry.

The join is entry-wise by index, asserted on count, `expect` and `query` per arm. No identity field is a join key;
ordering is the recorded `rank`, never re-sorted.

## Per-entry table

| entry | query | alternate | expect | evidence | |R0| | |R1| | new | dupe_orig | dupe_app | yield | dupe_orig_rate | dupe_app_rate | overlap | evidence_rank_A0 | evidence_rank_A1 | evidence_new | hit@1 A0 | hit@1 concat | file_new | file_yield |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 00 | command line operations and YAML syntax | shell walkthrough for markup configs | long_pdf.pdf | benchmark-docs:d9cb8e2498882880 | 10 | 10 | 3 | 7 | 0 | 0.300 | 0.700 | 0.000 | 0.700 | 1 | 7 | 0 | 1 | 1 | 0 | 0.000 |
| 01 | worker thread count limits | maximum parallelism ceiling | config_guide.md | benchmark-docs:5fb4b3b72a86c26f | 10 | 10 | 3 | 7 | 0 | 0.300 | 0.700 | 0.000 | 0.700 | 1 | 3 | 0 | 1 | 1 | 0 | 0.000 |
| 02 | curl installer script bash | installing via shell as user | long_pdf.pdf | benchmark-docs:d9cb8e2498882880 | 10 | 10 | 4 | 6 | 0 | 0.400 | 0.600 | 0.000 | 0.600 | 1 | 1 | 0 | 1 | 1 | 0 | 0.000 |
| 03 | how do I convert documents to markdown and chunk them | turning files into sections for embedding | overview.md | benchmark-docs:f15778c92ecfdc45 | 10 | 10 | 3 | 7 | 0 | 0.300 | 0.700 | 0.000 | 0.700 | 2 | 1 | 0 | 0 | 0 | 1 | 0.100 |
| 04 | why should I rebuild the index from scratch | recreating the searchable catalogue anew | long_pdf.pdf | benchmark-docs:d9cb8e2498882880 | 10 | 10 | 1 | 9 | 0 | 0.100 | 0.900 | 0.000 | 0.900 |  |  | 0 | 0 | 0 | 0 | 0.000 |
| 05 | What are the main phases a document moves through to become searchable | sequence of steps applied before retrieval becomes possible | overview.md | benchmark-docs:f15778c92ecfdc45 | 10 | 10 | 3 | 7 | 0 | 0.300 | 0.700 | 0.000 | 0.700 | 1 | 1 | 0 | 1 | 1 | 1 | 0.100 |
| 06 | How do I turn off keyword search and rely only on vector search | switch the sparse half to dense embeddings exclusively | faq.md | benchmark-docs:bd9ba7a612afff21 | 10 | 10 | 4 | 6 | 0 | 0.400 | 0.600 | 0.000 | 0.600 | 1 | 3 | 0 | 1 | 1 | 1 | 0.100 |
| 07 | What should I check when search responses are slow | latency triage for retrieval requests | troubleshooting.md | benchmark-docs:5a1382ca14f186b6 | 10 | 10 | 4 | 6 | 0 | 0.400 | 0.600 | 0.000 | 0.600 | 1 | 7 | 0 | 1 | 1 | 2 | 0.200 |
| 08 | Can switching off the old routing behaviour be reversed later | legacy mode reversible at any time | api_reference.md | benchmark-docs:4583c846e94fa868 | 10 | 10 | 3 | 7 | 0 | 0.300 | 0.700 | 0.000 | 0.700 | 1 | 7 | 0 | 1 | 1 | 0 | 0.000 |
| 09 | How long does the system keep a record of searches | duration of stored query activity | retention_policy.md | benchmark-docs:1305e6e739e4cdee | 10 | 10 | 2 | 8 | 0 | 0.200 | 0.800 | 0.000 | 0.800 | 1 | 1 | 0 | 1 | 1 | 2 | 0.200 |

## Aggregates

```
micro yield: 30/100 = 0.300
macro yield (mean of per-entry yields): 0.300
micro dupe_orig_rate: 70/100 = 0.700
micro dupe_app_rate: 0/100 = 0.000
evidence_new: 0 of 10 entries named: none
reference yield (1 - k/U, k = |R1|, U = 27): 0.630
```

The reference line is the plan's addition beyond the issue's three metrics: with `U = 27` and `k = 10`, an
independent resample of 10 chunks is expected to bring ~6.3 new identities, so a yield near 0.63 means *nothing*.
It is a reference, not a null hypothesis with a p-value — dense retrieval is relevance-ordered, not uniform.

`hit@1` with appended results equals original-only `hit@1` for every one of the ten entries (column pair
`hit@1 A0` / `hit@1 concat`): 8 entries at 1, entries 03 and 04 at 0. A0's harness `hit@1` is 0.800, matching the
per-entry column. No append defect occurred.

## Overlap report (reported, never a gate)

```
entry 00: 0.700, entry 01: 0.700, entry 02: 0.600, entry 03: 0.700, entry 04: 0.900,
entry 05: 0.700, entry 06: 0.600, entry 07: 0.600, entry 08: 0.700, entry 09: 0.800
```

Entry 04 is the highest at 0.90 — nine of A1's ten rows are chunks A0 had already returned — while A0 itself
missed the expected file entirely (rank null). The alternate re-found nine of the ten original rows and added a
changelog section.

## Worked entry 00 (arithmetic by eye)

```
R0 = [benchmark-docs:d9cb8e2498882880, benchmark-docs:f15778c92ecfdc45,
      benchmark-docs:f8b1e43eccd844e4, benchmark-docs:4583c846e94fa868,
      benchmark-docs:f76021b104261d59, benchmark-docs:f2cbcce63059789d,
      benchmark-docs:c9e69236e506f119, benchmark-docs:e50e2ce0841fdcda,
      benchmark-docs:98b615384d7a6e9b, benchmark-docs:7cd94be6a3fae895]        (10)

R1 = [benchmark-docs:f2cbcce63059789d, benchmark-docs:f8b1e43eccd844e4,
      benchmark-docs:f15778c92ecfdc45, benchmark-docs:7cd94be6a3fae895,
      benchmark-docs:681848f1a816f9fe, benchmark-docs:4583c846e94fa868,
      benchmark-docs:d9cb8e2498882880, benchmark-docs:5b42b2d91e05c1cb,
      benchmark-docs:98b615384d7a6e9b, benchmark-docs:ff73d4741dc44199]        (10)

new      = [681848f1a816f9fe, 5b42b2d91e05c1cb, ff73d4741dc44199]              (3)
dupe_orig= [f2cbcce63059789d, f8b1e43eccd844e4, f15778c92ecfdc45,
            7cd94be6a3fae895, 4583c846e94fa868, d9cb8e2498882880,
            98b615384d7a6e9b]                                                 (7)
dupe_app = []                                                                 (0)
```

7 + 3 + 0 = 10 = `|R1|`; yield 3/10 = 0.300; dupe_orig 7/10 = 0.700. The three "new" chunks are the changelog
sections `[1.0.0]` and `[1.2.0]` and `overview.md`'s title chunk — none of them the entry's declared evidence
(`d9cb8e2498882880`, which A0 already returned at rank 1).

## Provenance (AC5)

`--json` and the markdown report carry one provenance object per appended row (`new`), 30 in total. Shape:

```json
{
  "entry_index": 0,
  "original_query": "command line operations and YAML syntax",
  "alternate_query": "shell walkthrough for markup configs",
  "source_arm": "A1",
  "trigger_result": null,
  "identity_id": "benchmark-docs:681848f1a816f9fe",
  "rank_in_A1": 5
}
```

`trigger_result` is `null` by construction: A1 has no trigger — the alternate is hand-authored with no dependence on
a result. The field is present and null so the shape is A2-ready; the script refuses a non-null value.

## Determinism

A0 was run a second time into `/tmp` and compared with the committed record after removing `generated_at`:

```
both schema: 1.4
corpora equal: True
equal minus generated_at: True
```

Both records share one index build (`chunks` 27, `vectors` 27); the comparison's precondition matches the records'
corpora names to the fixture and their `chunks`/`vectors` to each other — not their `model`, `dimensions` or
`config`.

## What the numbers say

Micro yield is **0.300** — 30 of 100 appended rows carry a chunk identity absent from the original top-10 — while
70 of 100 repeat an identity the original already returned and none repeats another appended row. The 0.300 sits
*below* the 0.630 an unrelated query's 10-row resample would produce by arithmetic at `k = 10`, `U = 27`: the
alternate is re-finding the original's evidence, not reaching past it.

The 30 new identities are padding, not answers, on this corpus:

| kind of new chunk | count |
|---|---|
| changelog sections | 9 |
| title/preamble chunks (six of them 21–28 characters; one 292) | 7 |
| the PDF's overlapping second chunk (`c9e69236e506f119`, whose first characters are the tail of the chunk A0 returned) | 3 |
| other sections, none the entry's declared evidence | 11 |

The count of entries where the alternate newly delivered the entry's declared answer passage, `evidence_new`, is
**0 of 10 entries** — one observation, not ten. Nine of the ten already had their declared evidence inside the
original top-10 (rank 1 on eight, rank 2 on entry 03), so for those the zero is structural under `new = R1 \ R0`
rather than a finding. Entry 04 is the only one that could have flipped: A0 did not carry its declared evidence at
all (`evidence_rank_A0` null, and the harness's own file-level hit is also null), and there the alternate did not
deliver it either (`evidence_rank_A1` null); its one new row is a changelog section.

### Conclusion — **Duplication only**, at document grain

Appended results exist on every entry: 100 appended rows over 10 entries, one pass, `trigger_result: null` on all
30 provenance objects.

At chunk identity — the grain `expansion.yaml` declares — 70 of the 100 repeat an identity already in `R0`, 22 are
a different chunk of a document `R0` already returned, and 8 come from a document `R0` never returned. At document
grain 92 of 100 add no document; at chunk grain 30 of 100 add an identity the original top-10 did not carry, on
every entry, with the 8 new-document rows on entries 03, 05, 06, 07 and 09.

None of the 30 new identities is its own entry's declared answer passage (`evidence_new` 0 of 10). Four of them
are another entry's declared answer passage: `4583c846…` (entry 08's) in entry 05, `1305e6e…` (entry 09's) in
entries 07 and 08, `5fb4b3b…` (entry 01's) in entry 09.

`evidence_new` can discriminate on one entry only: for nine entries the declared passage was already in `R0` — at
rank 1 on eight, rank 2 on entry 03 — so `new = R1 \ R0` cannot contain it. Entry 04 is the only entry where the
original arm did not carry it; there the alternate did not deliver it either, and entry 04 is the most duplicative
of the ten (0.90).

Outcome 1 is excluded by A.4's own criterion — the appended set does add identities the first did not carry — not
by the appended set being non-empty. `evidence_new` measures the declared answer passage, which is not one of
A.3's three metrics; the 0.300 yield and the 0/10 count answer different questions and the conclusion must say
which one it rests on.

Read at document grain, where "evidence" in this sentence means the document an appended row comes from and not
its chunk identity, this is A.4's outcome 2: 92 of 100 appended rows add no document, and the 70 that return the
identical chunk are a stronger form of the same phenomenon, which A.4's wording ("a different chunk") does not
name. The cost of expansion on this corpus is dominated by its dedupe rule, not by its trigger. The conclusion
rests on the 0.300 yield's composition (the 70 identical-chunk rows and the 22 same-document rows), not on the
0/10.

## What this does not say

- It is an anecdote, not a rate: 10 hand-authored alternates on an 8-file corpus. A1 is a paraphrase control — the
  issue's A.2 "reformulate" line — not a context-conditioned arm; its 0.60–0.90 overlap shows the alternates are
  close by design, and it re-found 70 of 100 rows identically while delivering no entry's answer passage. That is
  an argument against a Phase B whose rules only rephrase the question, and it is silent about a Phase B that
  builds its alternate from a trigger result's context: that alternate is further from the query, may retrieve
  more new identities, and whether any of them is an answer passage is untested here. If Phase B is rules-only
  and its rules do no more than rephrase, A1's numbers are the best available expectation for it — an
  expectation, not a bound.
- It does not generalise beyond `dense` at `--cutoffs 10` on this index build.
- It does not settle the grain for #267. The `chunk` declaration is Phase A's own judgement, stated with its
  reason and its measured coarseness; the identity values are #275's composed shape, not #267's annotation.
- It does not gate on overlap, and an entry with overlap 1.0 would have been reported, not dropped. Entry 04's
  0.90 is reported for the same reason.
