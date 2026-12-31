# probe-report — the starter golden set as a regression probe for the chunker change

**Phase:** `implement`. **Date:** 2026-12-30. **Branch:** `feat/290-pandas-bundle` @ `5d4f698`.
**Files under test:** `benchmarks/fixture-devdocs/config.yaml`, `benchmarks/fixture-devdocs/golden.yaml`.
**Runs:** the live payloads are `probe-run.json` (branch `5d4f698`, new rule) and `probe-run-old-rule.json`
(detached worktree at `f2335c3`, old rule), both rebuilt on the 340-page corpus, plus `probe-run-detail.json` /
`probe-run-old-rule-detail.json` (per-row top-10 candidates, per mode). The first version of this report named
`probe-run.json` and `probe-run-old-rule.json` as stored runs **but never committed them** — no 100-page payload
exists in the repository. That is said here rather than quietly fixed: the 100-page numbers in §2–§6 are history,
not reproducible artifacts.

> **NOTE: `hit@1 0.900` (hybrid, new rule) reproduces on the grown corpus.** The first version of this report
> measured it on the 100-page flask-only corpus (branch `feat/benchmark-scale-devdocs` @ `cff0ce5`). The corpus has
> since grown to 340 pages (100 flask + 240 pandas, issue #290), and the same branch measures **hybrid hit@1 0.900
> on the grown corpus with an identical hybrid rank vector `[1,1,1,1,1,1,1,1,2,1]` — no hybrid row moves**. It is a
> genuine reproduction, not an offsetting coincidence. The composition still changed in the other modes: **dense
> fell 0.800 → 0.700 (row 2 inverts 1 → 3)** and **bm25 rose 0.700 → 0.800 (row 8 improves 2 → 1)**. Row 9's hybrid
> `1 → 2` belongs to the old-versus-new **arm** comparison (§10.3), not the 100-versus-340 comparison — row 9 is
> rank 2 at both corpus sizes. Every figure in §10 is the new measurement. §9 preserves the 100-page readings
> verbatim, because the history of the number is part of the evidence.

This set is **not a benchmark**. It is a test that is supposed to fail if the level-1 heading rule is wrong. Its
size (10) is deliberate: the accepted plan calls for 60; ten is enough to carry the three probe classes and honest
enough to verify.

---

## 1. What was run

*(§1–§8 are the 100-page record, kept for history. They are superseded by §10. Read §10 for current figures and
§9 for what each old number became.)*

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
| 9 | 3 | pickling a response requires buffered, length, etag | 1/2/1 | 1/2/2 | **yes** — but see §10.3: at 340 pages the same split is read as a witness, not a probe |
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
real heading. **hit@1: 0/0 old, 1/1 new.** That is a probe that fails under the old rule, which is what a probe is
supposed to do.

**Row 2** moves the same way under hybrid (2 → 1) but not under bm25 (2 → 2). It is a real probe under one mode and
a rank-2 observation under another; the row says so in its own `notes:`.

### 4.2 Truncated — answered at chunk level, for row 6

Rank tables are the wrong instrument for truncation, because a fragment can still be found while the sentence
behind it is gone. So this was measured directly, with both chunkers, on the same file
(`flask-Response-force_type().md`). The column-0 `# MyResponseClass subclass.` sits at offset **586**; the sentence
that answers row 6, *"this will modify response objects in place if possible"*, sits at offset **929**.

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

Under the old rule the class page's phantom section occupied hybrid ranks 2–4 with **three copies** of the same
short chunk; `freeze` itself was rank 1. Under the new rule the fix consolidates those three phantom fragments
into one long honest `Response` chunk, and that chunk takes rank 1, moving `freeze` to rank 2. So the control row
moved **because the defect was removed**, but in the direction that demotes the expected page, not because a flood
displaced it. It is recorded as what it is: a ranker effect from consolidating duplicate fragments, and an
argument for not calling row 9 a control. Row 10 carries the control duty alone.

---

## 5. Honest count of the probe set (100-page record — superseded by §10)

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
   shows the ranker's sensitivity to that duplication: under the old rule the three copies sat at ranks 2–4 behind
   `freeze`; after the fix one consolidated class chunk outranks `freeze`, moving it from rank 1 to 2. The corpus
   was measuring a ranker artefact, not a document's relevance.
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
- **No `src/` change**, no edit under `benchmarks/fixture/`, no push, no PR. `config.yaml` is committed at
  `5d4f698` and `golden.yaml` at `f7f3e2e`; both are tracked at HEAD.

---

## 9. What each 100-page number became on the 340-page corpus

Nothing in §2–§6 is deleted. This table is the audit trail from the old figure to the new one, so a reader who
quotes a number from an earlier draft can see exactly what replaced it and why.

| figure (100 pages) | now (340 pages) | status | why |
|---|---|---|---|
| new-rule **hybrid hit@1 0.900** | **0.900** | **reproduced (equal)** | Same aggregate, same rows: the 100-page hybrid rank vector is `[1,1,1,1,1,1,1,1,2,1]` and the 340-page vector is identical — no hybrid row moves, and row 9 is rank 2 in both (§10.2). This is a genuine reproduction. The composition did change in the other modes: dense 0.800 → 0.700 (row 2 inverts 1 → 3) and bm25 0.700 → 0.800 (row 8 improves 2 → 1). |
| new-rule **bm25 hit@1 0.700** | **0.800** | superseded | Row 2's bm25 rank is unchanged (2); **row 8's bm25 rank improved 2 → 1**. Row 1 was already rank 1 at 100 pages and stays there (its 2 → 1 is the old-rule-to-new-rule arm gain, not a corpus-size change). |
| new-rule **dense hit@1 0.800 / MRR@10 0.900** | **0.700 / 0.833** | superseded | Row 2 dense 1 → 3: two pandas pages now outrank the flask page. |
| new-rule hybrid MRR@10 0.950 / NDCG@10 0.963 | **0.950 / 0.963** | superseded (equal) | Same hybrid rank vector at both sizes (row 9 is rank 2 in both), so MRR and NDCG are unchanged. The old-arm movement behind the 100-page value (row 1 2 → 1, row 9 1 → 2) is §3's arm comparison, not a corpus-size change. |
| **old-rule hybrid hit@1 0.800 / MRR@10 0.900** | **0.800 / 0.900** | superseded (equal) | The old-arm hybrid vector is also identical at both sizes: rows 1–2 rank 2, row 9 rank 1. Equal because no hybrid row moves. |
| **old-rule dense hit@1 0.800** | **0.800** | superseded (equal) | Phantom section still ranks 1 for rows 1–2 under dense. |
| **old-rule bm25 hit@1 0.600 / MRR@10 0.800** | **0.700 / 0.850** | superseded | Old-arm bm25 ranks in this run are rows 1–10 = 2,2,1,1,1,1,1,1,2,1. At 100 pages the old record's bm25 columns give rows 1–10 = 2,2,1,1,1,1,1,2,2,1. Exactly one row changed: **row 8, bm25 2 → 1** (+0.1 hit@1, +0.05 MRR). Not a chunker effect (both arms now read 1) — see the note below. |
| **178 chunks over 100 pages; 2 pages affected** | **482 new / 483 old chunks over 340 pages (`devdocs`); still exactly 2 pages affected** | **re-measured, holds** | §10.1. The count is per index entry: the run's duplicate `devdocs-pandas` entry added 305 chunks per arm (787/788 across both entries) and has since been removed from `config.yaml`. The pandas bundle chunks identically under both rules. |
| **delta: bm25 hit@1 +0.1, MRR +0.05; hybrid hit@1 +0.1, MRR +0.05** | **bm25 hit@1 +0.1 (0.700 → 0.800), MRR +0.05; hybrid hit@1 +0.1 (0.800 → 0.900), MRR +0.05; dense hit@1 −0.1** | superseded | The bm25 delta survives, the hybrid delta survives from the same rows (1 and 2 improve 2 → 1, row 9 degrades 1 → 2), and dense gained a *negative* delta it did not have before. |
| rows 1, 2 "real" hybrid probes | row 1 real, **row 2 relabelled witness** | **relabelled** | §10.2, §10.3. |
| row 6 "real", chunk-level | **row 6 real, chunk-level — still holds** | re-confirmed | §10.3. |
| row 9 "moved by hybrid dilution" (the 100-page reading) | **plain `witness` — hybrid still moves 1 → 2, and the old arm still emits the phantom three times at ranks 2–4** | **relabelled `witness` in `golden.yaml`** | §10.3. The expected page ranks 1 under OLD and 2 under NEW: the fix consolidates the three `73995caa777e4fa9` phantom fragments into one longer `115360b4944ee947` chunk, and that chunk outranks `freeze`. The row still distinguishes the two arms, in the wrong direction for a probe, so it is a witness/mover, not evidence of a flood that disappeared. The history stays in §4.3; it is not a current probe. |

The old-rule bm25 change is **row 8** (`flask-Response-get_data()`, "what encoding does the response body use"),
bm25 rank 2 at 100 pages, 1 on the grown corpus, in the old arm. Both arms now read 1/1/1 for it, so it is not a
chunker effect in this run; it is the pandas pages shifting a bm25 neighbour. It is reported rather than smoothed
because it is the same class of movement that demoted row 2 — competition, not chunking — and a bm25 aggregate that
moves without a chunker change is exactly the kind of drift a probe set must not mistake for signal.

---

## 10. The re-proof — both arms, grown 340-page corpus

### 10.1 How the two arms were built (and why this comparison is sound)

The corpus gained 240 pandas pages (issue #290); the 100 flask pages are byte-identical. Both arms were rebuilt
from scratch with **separate worktrees, separate data dirs and separate index dirs**:

| arm | how | data dir | index generation |
|---|---|---|---|
| **NEW** (the branch) | `feat/290-pandas-bundle` @ `5d4f698`, the run worktree | `~/.guaipeca/devdocs-data` | `gen-20261230t181854-…-8b16` (devdocs), `…-3ea6` (devdocs-pandas) |
| **OLD** (the rule before) | **detached worktree** `git worktree add --detach /tmp/guaipeca-oldrule-f2335c3 f2335c3` — a checkout of the last commit before the rule changed, **not** a hand-edited copy of `src/` | `/tmp/oldrule-t5/data` | `gen-20261230t181857-…-e923` (devdocs), `…-1e06` (devdocs-pandas) |

The corpus and the golden set were **identical files in both arms** (`corpus/` copied, `golden.yaml` copied, so the
questions could not drift). Only `data_dir` differs in the OLD arm's `config.yaml`. The two configs are otherwise
the same file.

Index counts, both arms, both corpora:

| arm | devdocs chunks | devdocs files | devdocs section ids | devdocs-pandas chunks | files |
|---|---|---|---|---|---|
| NEW | **482** | 340 | 340 | 305 | 240 |
| OLD | **483** | 340 | **342** | 305 | 240 |

The `devdocs-pandas` column is the run's second entry: `devdocs` already contains the 240 pandas files, so the
second entry indexed them again under a different corpus name. No golden row searches it, and it has been removed
from `config.yaml`; the corpus totals are the `devdocs` column (340 files, 482 new / 483 old chunks).

Two facts that make any rank movement attributable to the rule rather than to the pandas pages:

- **Only two pages in the whole 340-page corpus chunk differently.** Diffing `(section_id, text)` per page across
  the two arms: `flask-Response-class.md` (13 chunks both arms, different section ids) and
  `flask-Response-force_type().md` (2 → 1 chunks). Every pandas page and every other flask page is byte-identical
  under both rules, so a pandas page appearing in a top-5 is *competition*, never chunking.
- **Both arms are deterministic here.** The OLD arm was run twice end to end (separate process, same index) and
  produced identical per-row ranks on all 10 rows in all 3 modes.

### 10.2 Per-mode metrics, both arms

NEW arm (branch `5d4f698`), separate index:

```
mode                     R@5      R@10    MRR@10   NDCG@10     hit@1    B@8000    n
dense                  1.000     1.000     0.833     0.876     0.700     1.000   10
bm25                   1.000     1.000     0.900     0.926     0.800     1.000   10
hybrid                 1.000     1.000     0.950     0.963     0.900     1.000   10
```

OLD arm (detached `f2335c3`), separate index:

```
mode                     R@5      R@10    MRR@10   NDCG@10     hit@1    B@8000    n
dense                  1.000     1.000     0.900     0.926     0.800     1.000   10
bm25                   1.000     1.000     0.850     0.889     0.700     1.000   10
hybrid                 1.000     1.000     0.900     0.926     0.800     1.000   10
```

Per-row first-hit rank, both arms, all three modes (d/b/h):

| # | class | query (truncated) | OLD d/b/h | NEW d/b/h | verdict on 340 pages |
|---|---|---|---|---|---|
| 1 | 1 | does force_type change the original response | **1/2/2** | **1/1/1** | **STILL MOVES** (bm25, hybrid) — probe |
| 2 | 1 | which parameters does force_type accept | **1/2/2** | **3/2/1** | hybrid moves 2 → 1 but dense inverts 1 → 3 — **witness (relabelled)** |
| 3 | 1 | what does from_app return, why buffered | 1/1/1 | 1/1/1 | no move — witness |
| 4 | 1 | make_conditional returns self | 2/1/1 | 2/1/1 | no move — witness |
| 5 | 1 | why does get_wsgi_headers return a copy | 1/1/1 | 1/1/1 | no move — witness |
| 6 | 2 | using force_type to post-process responses | 1/1/1 | 1/1/1 | ranks level; **still distinguishes at chunk level** — probe |
| 7 | 2 | what header does get_wsgi_response return first | 2/1/1 | 2/1/1 | no move — witness |
| 8 | 3 | what encoding does the response body use | 1/1/1 | 1/1/1 | no move now; bm25 moved between runs (2 → 1) — control, noted |
| 9 | 3 | pickling a response requires buffered… | 1/2/**1** | 1/2/**2** | moves hybrid 1 → 2; the old arm still emits the phantom at ranks 2–4 — witness/mover |
| 10 | 3 | Called by Flask.register_blueprint() … | 1/1/1 | 1/1/1 | inert — the control that still carries the duty |

### 10.3 The three rows that were the real probes at 100 pages

**Row 1 — still distinguishes. Rank-level, all three modes.**

OLD hybrid top 3: `1 flask-Response-class.md / 73995caa777e4fa9` (a phantom of the *class* page),
`2 flask-Response-force_type().md / af450afbdfcc77ec` ("MyResponseClass subclass."), `3 … / 2d3ee786bd9e3e84`
(the page's real heading). OLD bm25 is the same order.
NEW hybrid and bm25 top 1: `flask-Response-force_type().md / 2d3ee786bd9e3e84`.

So the defect is intact and *better* isolated than at 100 pages: the page is still fragmented into two
differently-headed results under the old rule, its own heading is still third, and under the new rule the page's
own section is first under bm25 and hybrid. Dense is 1 in both arms (the phantom section is itself the force_type
page, so a dense hit@1 was always 1/1 — dense could never see this defect, as §2 said).

**Row 2 — no longer a clean probe. Relabelled `witness` in `golden.yaml` (`reports[].per_query[].notes` in the
committed `probe-run.json` keeps the old label).**

OLD 1/2/2 → NEW 3/2/1. Hybrid still moves 2 → 1 (same mechanism as row 1, same page). But **dense inverted the
other way, 1 → 3**:

```
NEW dense, row 2:
  1 pandas-reference-api-pandas-api-extensions-extensiondtype-construct_from_string-class.md  b3edcd1fde6f6c94
  2 pandas-reference-api-pandas-api-types-is_unsigned_integer_dtype-class.md                   44fe085205ea489e
  3 flask-Response-force_type().md                                                             2d3ee786bd9e3e84   ← expect
```

On the 340-page corpus under OLD dense, the phantom sections `af450afbdfcc77ec` (rank 1) and `73995caa777e4fa9`
(rank 2) still sit above the pandas pages (ranks 3–4) and the expected flask page (rank 5), so the arm's dense
rank is 1 via the same page's phantom. At 100 pages there were no pandas pages at all; the row read 1 simply
because the phantom section ranked 1. The pandas competition is real on the grown corpus, but it was not "masked"
at 100 pages — it did not exist yet. The row's rank therefore improved under hybrid and degraded under dense **for
two different reasons, one a chunker effect and one a corpus effect** — the same movement a witness has. Relabelled
with the measurement, kept, not deleted. Row 1 carries the labelling probe alone, which is enough: it is the same
page and the same defect.

**Row 6 — ranks were never the probe, and it still holds at chunk level.**

Both arms 1/1/1 — as at 100 pages. The chunk-level fact, re-measured on the grown corpus, both chunkers, same file
(`flask-Response-force_type().md`, 1179 chars / 1183 B, `# MyResponseClass subclass.` at offset 586, the warning at
929):

| rule | section `2d3ee786bd9e3e84` (the page's own heading) | section `af450afbdfcc77ec` ("MyResponseClass subclass.") |
|---|---|---|
| **OLD** | 585 chars / 585 B — **does not contain the warning** | 593 chars / 597 B — contains it |
| **NEW** | 1179 chars / 1183 B — **contains the warning** | does not exist |

Unchanged. A reader who fetched the correctly-named section under the old rule still did not get the sentence the
question asks about. This row is not a rank probe and never was; its strength is that a fragment can rank 1 and
still be wrong, which is §2's whole point.

**Row 9 — still moves 1 → 2, in the wrong direction for a probe.** OLD 1/2/**1**, NEW 1/2/**2**. The movement is
the same as at 100 pages, and the old arm still emits the phantom class-page chunk three times — at ranks 2–4
behind `freeze`, which is rank 1:

```
OLD hybrid row 9: 1 freeze.md  2 class.md(73995caa777e4fa9)  3 class.md(73995caa777e4fa9)  4 class.md(73995caa777e4fa9)
NEW hybrid row 9: 1 class.md(115360b4944ee947)  2 freeze.md  3 make_conditional.md  4 class.md(115360b4944ee947)
```

The fix consolidates the three `73995caa777e4fa9` fragments into one longer `115360b4944ee947` chunk, and that
single chunk now outranks `freeze`; the expected page degrades from rank 1 to rank 2. So the row still
distinguishes the two arms — in the wrong direction for a probe: the old rule scores better — and it never fails
under the old rule. It is a witness (an anti-probe/mover), not evidence that a flood is gone.

### 10.4 Label diff (before → after), for the report's own reader

| row | before | after | measurement that forced the change |
|---|---|---|---|
| 2 | `strength: real — labelling` | `strength: witness — RELABELLED 2026-12-30` | OLD 1/2/2 → NEW 3/2/1; dense inverted |
| 9 | `control — but NOT inert` | `control — … now a plain witness` | OLD 1/2/1 → NEW 1/2/2; the expected page ranks 1 under OLD and 2 under NEW — the fix consolidates three phantom fragments into one chunk that outranks it |
| 1 | `real` | `real` (re-confirmed) | OLD 1/2/2 → NEW 1/1/1 |
| 6 | `real — truncation` | `real` (re-confirmed, offsets corrected 939 → 929) | chunk-level table above |
| 3, 4, 5, 7, 8, 10 | witness / control | unchanged | ranks identical between arms |

### 10.5 Is the probe stronger or weaker on the grown corpus?

**As strong on the probe, weaker as an aggregate, and harder to fake: two strong probes survive (row 1 by rank —
OLD 1/2/2 vs NEW 1/1/1, the same split as at 100 pages — and row 6 at chunk level, where the old arm's own section
is 585 chars / 585 B and misses the warning while the new arm's single 1179-char / 1183-B section contains it), one strong probe is lost
(row 2 demoted, OLD 1/2/2 → NEW 3/2/1 because dense inverted), and the set's headline numbers no longer carry a
clean chunker delta because 240 pandas pages moved dense hit@1 0.800 → 0.700 and bm25 0.700 → 0.800 while hybrid
rose 0.800 → 0.900.**

### 10.6 Limits of the re-proof

- **No `src/` change.** The OLD arm is a `git worktree` at `f2335c3`, verified by `git log -1` in that worktree and
  by the chunk diff (§10.1): the two arms produce different section ids on exactly the two pages the rule affects.
- **The OLD worktree's `benchmarks/fixture-devdocs/` is untracked** there (that commit predates the folder), which is
  how a detached worktree can carry the current corpus without editing the checkout. `git status` in that worktree
  shows only that untracked folder and nothing else modified.
- **Pandas pages are competitors, not probes.** No probe row has a pandas page as its `expect:`. The ten-row probe therefore measures
  how flask answers survive 240 new distractors; it does not test pandas chunking at all. (Nineteen of the 35 rows in
  `golden.yaml` do name a pandas page — the mixed-family rows, not the probe.)
- **Row 8's bm25 delta (2 → 1 between the 100-page run and this one) is unexplained beyond "competition"**, and is
  recorded as such rather than attributed to the rule. The two arms agree on it (1/1/1), so it cannot be a chunker
  effect in *this* run.
- **The `0.900` is a genuine reproduction, not a stability claim.** The hybrid rank vector is identical at both corpus
  sizes, while dense and bm25 both moved; quote the number only with that context. §9 carries the mapping.
