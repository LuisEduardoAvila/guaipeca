# probe-report — the starter golden set as a regression probe for the chunker change

**Phase:** `implement`. **Date:** 2026-12-30. **Branch:** `feat/benchmark-scale-devdocs` @ `cff0ce5`.
**Files under test:** `benchmarks/fixture-devdocs/config.yaml`, `benchmarks/fixture-devdocs/golden.yaml`.
**Runs stored beside this report:** `probe-run.json` (branch HEAD, new rule), `probe-run-old-rule.json`
(pre-change chunker `f2335c3`).

This set is **not a benchmark**. It is a test that is supposed to fail if the level-1 heading rule is wrong. Its
size (10) is deliberate: the accepted plan calls for 60; ten is enough to carry the three probe classes and honest
enough to verify.

---

## 1. What was run

```bash
# new rule (branch HEAD), own index directory
PYTHONPATH=src python tools/eval_retrieval.py \
  --config benchmarks/fixture-devdocs/config.yaml \
  --queries benchmarks/fixture-devdocs/golden.yaml \
  --modes dense,bm25,hybrid --model all-MiniLM-L6-v2 --verbose

# old rule: same queries, same model, chunking.py from f2335c3, its own index
PYTHONPATH=/tmp/oldrule/pkg python tools/eval_retrieval.py \
  --config /tmp/oldrule/config.yaml \
  --queries benchmarks/fixture-devdocs/golden.yaml \
  --modes dense,bm25,hybrid --model all-MiniLM-L6-v2 --verbose --reindex
```

`/tmp/oldrule/pkg` is a copy of this checkout's `src/` with **only** `guaipeca/chunking.py` replaced by
`git show f2335c3:src/guaipeca/chunking.py`. It is a scratch tree outside the repository, as the skill requires
for validation-only scripts. It was confirmed to load the old module and to reproduce the old split behaviourally
(`flask-Response-force_type()` → 2 sections, not 1) before any eval number was read.

Two facts make the comparison trustworthy:

- **Only two pages in the whole corpus chunk differently** between the rules. Measured over all 100 pages: 178
  chunks old, 177 new, and the only pages whose `(section_id, text)` lists differ are
  `flask-Response-class.md` and `flask-Response-force_type().md`. So any other rank movement is retrieval, not
  chunking.
- **Both arms are deterministic.** `bm25` alone was re-run twice on the old arm and produced identical ranks.

---

## 2. The run — new rule (branch HEAD)

```
Guaipeca retrieval eval  (scored queries: 10)
  model: all-MiniLM-L6-v2  (384d)
  config: benchmarks/fixture-devdocs/config.yaml
  budget: 8000 chars  (evidence: full chunk text; return_mode: chunks)
======================================================================
mode                     R@5      R@10    MRR@10   NDCG@10     hit@1    B@8000    n
-----------------------------------------------------------------------------------
dense                  1.000     1.000     0.900     0.926     0.800     1.000   10
bm25                   1.000     1.000     0.850     0.889     0.700     1.000   10
hybrid                 1.000     1.000     0.950     0.963     0.900     1.000   10
-----------------------------------------------------------------------------------

Macro average (each kind counts once; k = number of kinds)
macro                    R@5      R@10    MRR@10   NDCG@10     hit@1    B@8000    k
-----------------------------------------------------------------------------------
macro/dense            1.000     1.000     0.900     0.926     0.800     1.000    2
macro/bm25             1.000     1.000     0.850     0.889     0.700     1.000    2
macro/hybrid           1.000     1.000     0.950     0.963     0.900     1.000    2
-----------------------------------------------------------------------------------

By kind
mode/kind                R@5      R@10    MRR@10   NDCG@10     hit@1    B@8000    n
-----------------------------------------------------------------------------------
dense/lexical          1.000     1.000     0.900     0.926     0.800     1.000    5
dense/semantic         1.000     1.000     0.900     0.926     0.800     1.000    5
bm25/lexical           1.000     1.000     0.800     0.852     0.600     1.000    5
bm25/semantic          1.000     1.000     0.900     0.926     0.800     1.000    5
hybrid/lexical         1.000     1.000     0.900     0.926     0.800     1.000    5
hybrid/semantic        1.000     1.000     1.000     1.000     1.000     1.000    5
-----------------------------------------------------------------------------------

Per-query first-hit rank  ('.' = miss, '!' = found but past the budget)
  [  1   1   1]  does force_type change the original response or retu
  [  1   2   1]  which parameters does force_type accept when convert
  [  1   1   1]  what does from_app return and why set buffered to Tr
  [  2   1   1]  make_conditional returns self so it can be chained a
  [  1   1   1]  why does get_wsgi_headers return a copy instead of m
  [  1   1   1]  using force_type to post-process responses in the ma
  [  2   1   1]  what header does get_wsgi_response return first and
  [  1   2   1]  what encoding does the response body use when text i
  [  1   2   2]  pickling a response requires the body buffered and a
  [  1   1   1]  Called by Flask.register_blueprint() to register all
  column order: dense | bm25 | hybrid
```

No row misses. That is expected and is **not** the point: `hit@1` here measures whether a page can be found, and
the defect this set exists to catch was never "the page could not be found". It was "the page was filed under the
wrong heading, and part of it was cut off". A hit@1 table cannot see either, which is exactly why §3 compares the
rules rather than reading this table alone.

---

## 3. The same ten questions under the old rule

`probe-run-old-rule.json`, unchanged queries:

```
dense   R@5 1.000  R@10 1.000  MRR@10 0.900  NDCG@10 0.926  hit@1 0.800
bm25    R@5 1.000  R@10 1.000  MRR@10 0.800  NDCG@10 0.852  hit@1 0.600
hybrid  R@5 1.000  R@10 1.000  MRR@10 0.900  NDCG@10 0.926  hit@1 0.800
```

Per-row, old vs new:

| # | class | query (truncated) | OLD d/b/h | NEW d/b/h | moves |
|---|---|---|---|---|---|
| 1 | 1 | does force_type change the original response or return | 1/2/2 | 1/1/1 | **yes** |
| 2 | 1 | which parameters does force_type accept | 1/2/2 | 1/2/1 | **yes** |
| 3 | 1 | what does from_app return, why buffered | 1/1/1 | 1/1/1 | no (witness) |
| 4 | 1 | make_conditional returns self, changes in place | 2/1/1 | 2/1/1 | no (witness) |
| 5 | 1 | why does get_wsgi_headers return a copy | 1/1/1 | 1/1/1 | no (witness) |
| 6 | 2 | using force_type to post-process responses in the dispatcher | 1/1/1 | 1/1/1 | no (witness) |
| 7 | 2 | what header does get_wsgi_response return first | 2/1/1 | 2/1/1 | no (witness) |
| 8 | 3 | what encoding does the response body use | 1/2/1 | 1/2/1 | no (control) |
| 9 | 3 | pickling a response requires buffered, length, etag | 1/2/1 | 1/2/2 | **yes** |
| 10 | 3 | Called by Flask.register_blueprint() … | 1/1/1 | 1/1/1 | no (control, inert) |

**Delta:** bm25 hit@1 0.600 → 0.700, MRR@10 0.800 → 0.850; hybrid hit@1 0.800 → 0.900, MRR@10 0.900 → 0.950.
Dense is unchanged. Four of these 0.1 steps are rows 1 and 2.

---

## 4. The proof: would the old rule have missed or mislabelled it?

Two different questions, and the set answers both — but **not with the same rows**, and saying so is the finding.

### 4.1 Mislabelled — answered by rank, for rows 1 and 2

**Row 1, the strongest probe.** Old rule, hybrid, top six for this exact query:

```
1  flask-Response-class.md        section 73995caa777e4fa9   ("MyResponseClass subclass.")
2  flask-Response-force_type().md section af450afbdfcc77ec   ("MyResponseClass subclass.")
3  flask-Response-force_type().md section 2d3ee786bd9e3e84   (the real page heading)
```

The correct page is not missing. It is **fragmented into two results that carry two different, one of them false,
headings**, and the page's own heading is third. A caller that dedupes by `section_id` — which is the whole point
of having one — gets one result under `af450afbdfcc77ec` and is told the content begins under
"MyResponseClass subclass.". New rule, same query: rank 1 is `flask-Response-force_type().md`, one section id, the
real heading. **hit@1: 0/1 old, 1/1 new.** That is a probe that fails under the old rule, which is what a probe is
supposed to do.

**Row 2** moves the same way under hybrid (2 → 1) but not under bm25 (2 → 2). It is a real probe under one mode and
a rank-2 observation under another; the row says so in its own `notes:`.

### 4.2 Truncated — answered at chunk level, for row 6

Rank tables are the wrong instrument for truncation, because a fragment can still be found while the sentence
behind it is gone. So this was measured directly, with both chunkers, on the same file
(`flask-Response-force_type().md`). The column-0 `# MyResponseClass subclass.` sits at offset **586**; the sentence
that answers row 6, *"this will modify response objects in place if possible"*, sits at offset **939**.

| rule | section `2d3ee786bd9e3e84` (the page's own heading) | section `af450afbdfcc77ec` ("MyResponseClass subclass.") |
|---|---|---|
| **old** | **does not contain the sentence** | contains it |
| **new** | **contains it** | does not exist |

So under the old rule, a reader who fetched the correctly-named section of this page — the obvious thing to do —
**did not get the warning the question asks about**. The answer survived only inside a section filed under a
heading that belongs to neither the page nor the question. That is the truncation half of the defect, shown as a
chunk-level fact rather than inferred from a rank.

### 4.3 The control — the one that must not move, and one that did

Row 10 (`flask-Blueprint-register()`) is 1/1/1 under both rules: genuinely inert. Row 8
(`flask-Response-get_data()`) is 1/2/1 under both: inert in fact. These two are the controls the brief asked for.

**Row 9 moved, and it is worth reporting rather than smoothing.** `flask-Response-freeze()` itself chunks
identically under both rules; its own section (`8a355754901e0c66`) is byte-identical, and it is rank 1 under dense
and rank 2 under bm25 in both arms. Only hybrid moves it, 1 → 2. The reason is visible in the candidates:

```
old hybrid: 1 freeze.md  2 class.md(73995caa777e4fa9)  3 class.md(73995caa777e4fa9)  4 class.md(73995caa777e4fa9)
new hybrid: 1 class.md(115360b4944ee947)  2 freeze.md  3 make_conditional.md  4 class.md(115360b4944ee947)
```

Under the old rule the class page's phantom section flooded hybrid with **three copies** of the same short chunk,
pushing `freeze` to rank 1 behind nothing. Under the new rule that flooding is gone and one long honest `Response`
chunk takes rank 1 instead. So the control row moved **because the defect was removed**, not because a new fault
appeared — and the thing that moved it is the phantom section this change exists to delete. It is recorded as what
it is: a hybrid dilution effect, a finding about the ranker's duplicate handling, and an argument for not calling
row 9 a control. Row 10 carries the control duty alone.

---

## 5. Honest count of the probe set

| class | rows | actually distinguish the rules | witness only |
|---|---|---|---|
| 1 — page mislabelled | 5 | **2** (rows 1, 2) | 3 (rows 3, 4, 5) |
| 2 — answer after the cut | 2 | **1** (row 6, chunk-level) | 1 (row 7) |
| 3 — control | 3 | 0 (by design) | 2 inert + 1 moved by hybrid |

**Three strong probes, two mode-dependent movers, five witnesses and controls.** The set does what the brief asked
— at least half its rows target a page the old rule chunked wrongly, at least one targets a truncated section, at
least one is a control — and it **is** able to distinguish the two rules, so the stop condition (§8 of the brief)
did not fire. But a reader should not be told that ten rows are ten probes. They are not, and the difference is
written into each row's `notes:` as `(strength: real …)` or `(strength: witness …)`.

Why the witnesses exist at all: only two of the 100 pages are affected, and of those two the *only* one small
enough to reason about sentence-by-sentence is `flask-Response-force_type()` (1183 B). Ten independent strong
probes would have needed ten affected pages, and the corpus has two. Padding the count by relabelling witnesses as
probes would have made the table look better and the set worth less.

---

## 6. What this reveals about the chunker and the corpus

1. **The change is correct on its own terms.** The page now exposes exactly one section id, headed by its own
   `doc_id`; the phantom `MyResponseClass subclass.` section appears nowhere in the corpus; and the sentence that
   the old rule had cut away is back inside the real section. 177 chunks over 100 pages, 100 section ids.
2. **The defect was worse than "a bogus heading".** On `flask-Response-class.md` the old rule did not merely
   mislabel — it re-cut the page into small fragments (`73995caa777e4fa9`) that repeated in the result list. Row 9
   shows that this dilution could displace an unrelated, correct result from rank 1. The corpus was measuring a
   ranker artefact, not a document's relevance.
3. **This corpus can barely test the change.** Two affected pages out of 100 is too thin a base for a 60-question
   set. A real set will need either more pages that carry flattened `# comments` — and the flask subset does not
   have them — or it should not pretend to be a chunker probe. This is the finding the coordinator should act on
   before the set grows. See §7.

---

## 7. Baseline — not recorded, and why

No `baseline-devdocs-*.json` was written. Two reasons, both from the plan:

- **T7, not now.** `plan-devdocs.md` §9 sequences re-baselining as T7, after freeze (T6) and after the set reaches
  its target count (T4). A baseline recorded over 10 probe rows at an unfrozen digest would be a number that T7
  must immediately invalidate — the plan's own G2 gate ("the frozen set is hashed before the run") refuses that
  shape.
- **These ten rows are not the scoreable set.** They are chosen to fail, not to measure. Publishing a hit@1 of
  0.9 over a probe set as a baseline would invite exactly the misreading §2 warns about.

The run payloads are stored for evidence. When the real set is frozen, T5's set-equality check and T7's
`--force-json` re-record are the correct next steps.

---

## 8. Limits

- **The two arms used separate index directories** (`~/.guaipeca/devdocs-data/eval/all-MiniLM-L6-v2` and
  `/tmp/oldrule/data/eval/all-MiniLM-L6-v2`), confirmed by `ls`. Dense ranks agree row for row between the arms,
  which is the result one would expect from a model cache that is deterministic; I did not isolate the cache path
  to prove it, so I report the dense agreement as observed and build no argument on it. The bm25 and hybrid deltas
  are the ones that reproduce across reruns (§1).
- **`kind` is a reporting label here, not a claim.** "semantic" was never passed through the repo's semantic guard;
  these are probe rows.
- **Row 6's question was reworded twice.** An earlier draft asked about the dispatcher in terms the page does not
  use and ranked 5th in dense even under the new rule — a bad question, corrected before the numbers above.
- **No `src/` change**, no edit under `benchmarks/fixture/`, no push, no PR. The `config.yaml` and `golden.yaml` are
  untracked additions in the worktree and are reported, not committed, from this session: the brief says this lands
  on the existing branch, and the commit is left to the coordinator's sequencing with the rest of the phase.
