# Arm 3 — agent-selected scope (#287)

Phase: `implement`, revision 2 (the arm-3 review fixes). Branch
`feat/287-agent-selected-scope`, from `feat/269-domain-scope-arm` @
`0aca487ea74ac2adb93bd99fa3ea0ce2955149b1`. Every number below is pasted from a
command run in this phase; the commands are in §10. `src/` is untouched
(`git diff --stat 0aca487 -- src/` is empty).

**Headline: `hit@1 = 0.800` (20/25) is a composition, not a retrieval
measurement.** 24 of the 25 rank cells are inherited from committed payloads:
the 18 member-correct rows carry `oracle.json`'s ranks (17 at rank 1, row 25 at
rank 2), the 6 abstentions carry `unscoped.json`'s ranks (3 at rank 1, rows 12,
15 and 24 below), and **row 5 is the only cell this arm measured**. Variant B
(`cue` only) produces the same members and the same abstentions as variant A,
so the label vector comes entirely from the `cue` column; `reason` changes no
decision. `0.800` therefore measures the
selector's **label accuracy** applied to two committed rank vectors, not
retrieval quality. The plan's arithmetic bound was `0.840`; the measurement
lands below it on row 5, where the plan used the oracle's rank as a proxy and
the true scoped search returns nothing. §4 states the composition beside the
table; §5 names the row.

**Strict abstention scoring: `17/25 = 0.680`** (an abstention is a miss against
the arm). Against `0.560` unscoped, the delta is **`+0.240`** — all 6 gained
rows are inside the 19 rows the selector scopes: unscoped `11/19`, arm 3
`17/19`, +6 on 25 rows. The `0.800` **level** is inflated by 3 abstentions that
land rank 1 under the unscoped search; the `+0.240` **delta** is not, because
the 6 abstention rows score identically in both arms. §7 states the
level/delta distinction.

---

## 1. The baseline guard — T1 pins and the T2 gate (G0)

### 1.1 What is pinned

`tests/test_scope_baseline_pins.py` pins the `sha256` of **twenty-four**
artifacts — the ten committed payloads (including the dense cross-check),
`golden.yaml`, `golden-domains.yaml`, `domains.yaml`,
`domains.rationale.yaml`, the deployment override, `config.yaml` and the eight
corpus documents — and asserts the `#286` report's four published digests
equal the pinned ones. `tools/check_baseline.py` (G0) enforces the same set as
a **refusal** before any arm-3 number is printed.

The four digests match `domains-scope-report.md` (`:58, 60, 160, 182, 187, 226`):

| artifact | sha256 | matches #286 |
|---|---|---|
| `domains.yaml` (taxonomy) | `b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d` | yes |
| `domains.rationale.yaml` | `436f0432003a7370c120271e3f235d2da7a094d4bcc8deea3ee954b11c621d17` | yes |
| `golden-domains.yaml` | `b3c8069c6c504c754f945120a397c63db12865405d475850197c97a45e56cea9` | yes |
| `domains.override.yaml` | `d3fae42d05975266de627eac73e667b85f86d221cc4a19bebd3d728d17142350` | yes |

`rows_sha256` in arm 3's payload is
`17da8c337e775831c561e932f37092fbdda8fad891b6857b58e79086f567f89d`, equal to
every other arm's — the questions did not move. The equality is now asserted
for arm 3 as well as the oracle (`test_arm3_rows_digest_is_unchanged`).

The ten payloads are unchanged. The check that survives the commit is
`git diff --name-status --diff-filter=M 0aca487..HEAD -- benchmarks/` → empty;
`git diff --name-status 0aca487..HEAD -- benchmarks/` shows additions only
(`A`). An earlier draft quoted `git diff --stat 0aca487 -- benchmarks/`
as empty, which was true only while the arm-3 files were untracked.

**G0's coverage, and what remains (review F7/F8).** The value layer now
compares all four metrics (`hit@1`, `MRR@10`, `NDCG@10`, `R@5`) for the nine
scored payloads and `hit@1` for `dense-scoped-ops.json`; before this revision
it compared `hit@1` only, so a ranking change that held the top hit fixed would
not have been seen. `--json` now refuses the ten pinned payloads at the write
path (`_statically_protected_paths`), so the "baseline cannot move" claim is
enforced during a run, not only before one. The corpus and the eval config are
pinned, so editing a document that moves retrieval trips G0 even though the
payloads stay byte-identical. **What remains:** the embedder weights and the
built index under the data dir are environment, not repository artifacts, and
are not pinned; a model change would move retrieval without tripping G0, and
G0 compares published metric values, not the rank vectors behind them.

### 1.2 G0 green on the committed tree

```
$ python3 tools/check_baseline.py
G0: 24 artifacts match, 0 differences
  ok benchmarks/fixture/domains.rationale.yaml 436f0432…c621d17
  … (one line per artifact)
  ok benchmarks/scope-runs/wrong-usage.json e959c503…fe6505bf
exit=0
```

### 1.3 G0's negative control, both ways — `oracle.json` hit@1 0.920 → 0.919

**Red.** `oracle.json` copied aside, `reports[0].metrics.hit@1` set to `0.919`:

```
before: 0.92
after : 0.919
--- G0 with hit@1=0.919 ---
G0: BASELINE MOVED — refusing to measure. 2 difference(s):
  - benchmarks/scope-runs/oracle.json: sha256 084871be9a0c9c33d042acd9f6a2f7a14e372d4387d7fe4e9e62066ff96ad8df != pinned add430d905b19c52e3ea080b583bd4413074b46e59a6b943409e9e7690544b22
  - benchmarks/scope-runs/oracle.json: hit@1 0.919 != published 0.92
G0: no arm-3 number is printed.
exit=2
```

Both layers fired: the byte digest **and** the metric comparison. No pass line
was printed.

**Green after restore.**

```
restored hit@1: 0.92
--- G0 after restore ---
G0: 24 artifacts match, 0 differences
exit=0
```

`tests/test_scope_baseline_pins.py` drives the same red on a temp tree
(`test_g0_fires_on_a_flipped_hit_at_1`), plus a digest-only change
(`…_on_a_digest_only_change`) and a missing artifact
(`…_refuses_a_missing_artifact`). G0 is *seen* to close, not asserted to.

### 1.4 What the gate is not

G0 proves the baseline payloads, fixture inputs and corpus are byte-identical
and still carry the published metrics. It does **not** prove the harness reproduces them
— that is T9's unscoped regeneration, not this phase. Reported as such.

---

## 2. The selector and its refusal (T5)

In its lexical mode (the arm), `tools/select_scope.py` reads the query text
and `domains.rationale.yaml`'s `cue` and `reason` strings, and nothing else.
`--selector labels` (variant C) reads only the taxonomy's member `label`
strings, never `description`. The selector exits **1** and writes nothing when
handed a row carrying `expect:`, a `domains:` key, or a member description.

```
== 1. input carrying expect: ==
error: select_scope refuses this input: row 1: input carries 'expect' (list of length 1). The selector's input is the query text only; a row that also carries the expected file or a scope makes the arm an oracle in a new coat.
exit=1

== 2. input carrying domains: ==
error: select_scope refuses this input: row 4: input carries 'domains' (list of length 1). The selector's input is the query text only; a row that also carries the expected file or a scope makes the arm an oracle in a new coat.
exit=1

== 3. input carrying a member description ==
error: select_scope refuses this input: row 3: input carries a member description (description). A taxonomy description names documents; it is the answer in prose.
exit=1

== 4. the shipped golden set itself (carries expect:) ==
error: select_scope refuses this input: row 1: input carries 'expect' (list of length 1). The selector's input is the query text only; a row that also carries the expected file or a scope makes the arm an oracle in a new coat.
exit=1
```

Every refusal is test-enforced in `tests/test_select_scope.py` (including a
rationale carrying a member description, and a rationale missing `cue`), and
`test_selector_reads_no_ground_truth_source` checks the module has no other way
in.

**The residual exposure, stated plainly:** `cue` and `reason` were written by
someone who had seen the corpus, and `cue` contains corpus tokens
(`EnablePelimNewLogic`, `E_RESTORE_77`, `bm25s`). Arm 3 measures "*does a
query-side cue vocabulary select the right member?*", not "*can a naive agent do
it unaided?*".

### 2.1 The scope plan is enforced, not trusted (review F4)

`load_scope_plan` used to accept `chosen_member` verbatim: a hand-written plan
that carried the right query and rationale digests but assigned every row the
oracle's member loaded without objection. The reader now completes the digest
binding with **recomputation** — every `chosen_member`, `score`, `margin` and
abstention must equal `tools/select_scope.py`'s output for the same query text,
rationale and weighting — and refuses a member id that is not in the loaded
taxonomy. The digests bind the plan to the questions and the rationale; the
recomputation binds the decisions to a function of those two, which is what a
substituted plan cannot satisfy.

The reviewer's plan, replayed here (every row set to the member that holds
`expect:`, every abstention forced to a pick, correct digests, `selector`
disguised as the real tool):

```
error: --scope-plan row 3 is not the selector's decision for this query and rationale: the plan says chosen_member='dom:usage@1' abstain=False (score 0), tools/select_scope.py with weighting A returns chosen_member=None abstain=True (score 0). A plan is bound to the query text and the rationale, not trusted as a table.
exit=1
```

The committed `arm3-selection-A.json` still loads (25 rows, 6 abstentions,
weighting `A`), and a fresh selector run is byte-identical to it. The
anti-tautology guarantee is now a property of the harness, not of the
implementer having run the honest tool.

---

## 3. The plan's 23/25, measured — and variant C, never run before now

Measured with the committed selector over the 25 queries, ground truth joined
*after* selection to label correctness:

| variant | selector | correct | wrong | abstained |
|---|---|---:|---:|---:|
| **A (the arm)** | `cue×3 + reason×1` | **18** | 1 | 6 |
| B | `cue` only | 18 | 1 | 6 |
| R | `reason` only (mislabelled "C" in the first draft) | 7 | 3 | 15 |
| E | `cue×1 + reason×1` (payload `arm3-D.json`; the file's letter is historical) | 16 | 2 | 7 |
| **C (the plan's falsifier)** | **taxonomy labels only** | **1** | **1** | **23** |
| D (the plan's) | model selector | **not run** | — | — |

**I did not get 23/25. I get 18/25 — and the plan's own row table implies 18,
not 23.** Plan §3.2 claims 23 correct **and** 5 abstentions on 25 rows: 28
outcomes on 25 rows, arithmetically impossible. Its §3.7 row table lists rows 3,
12, 15, 16 and 24 as abstaining and rows 5 and 22 as wrong — **18 correct**,
which is what the selector produces. The measurement's split differs from
§3.7 only in row 22: the tie abstains instead of being a wrong pick, so the arm
has **6 abstentions and 1 wrong pick**, still 18 correct. The first draft of
this report repeated §3.2's total and invented a cause; that sentence is
withdrawn.

Two corrections to the sentence this paragraph replaces:

* The quote "came from a reading, not a harness run" is from the coordinator's
  brief (`briefs/02-implement-arm3.md:48`), not from the plan. Plan §3.2 says
  the opposite: "I ran the selector over the 25 queries".
* Rows **3 and 12 do share a token** with a cue column: `what` — `faq.md`'s cue
  is "can I, how do I, **what** happens if" and `overview.md`'s is "**what** is,
  architecture, …". The token is dropped because the shipped tokenizer adds
  long stopwords that the plan's rule ("drop stopwords of ≤3 chars", §3.3)
  does not list (`tools/select_scope.py:72-80`, whose comment admits the four
  long additions). Removing `what` from `STOPWORDS` gives **19 correct, 1
  wrong, 5 abstentions** (abstentions 15, 16, 22, 23, 24) and the **same 20/25
  rank-1**. Rows 3 and 12's abstentions are therefore an artifact of an
  undocumented tokenizer deviation, not evidence about the cue text. The
  deviation is defensible — it *lowers* member accuracy from 19 to 18 — but it
  should have been stated, and is now.

**Variant C is labels-only, and it was never run before this revision.** The
first draft's "C (labels alone) = 7/25" was the `reason`-only weighting. The
plan's C is the taxonomy-labels-only selector (plan §3.5), the
`list_targets(query=)` shape at member grain. It now runs over the 25 queries
reading only the member `label` strings of `domains.yaml` (never
`description`), and the record is committed as
`benchmarks/scope-runs/arm3-selection-C-labels.json`:

```
$ python3 tools/select_scope.py --queries <query-only.yaml> --selector labels \
      --json benchmarks/scope-runs/arm3-selection-C-labels.json
selector: tools/select_scope.py --selector labels   rows: 25   abstentions: 23
picks: row 6 -> dom:ops@1 (correct), row 16 -> dom:ops@1 (wrong)
```

**1/25 = 0.040 member accuracy** (1 correct, 1 wrong, 23 abstentions), against
the plan's prediction of ~0/25. The fixture's own labels do **not** carry the
selection, so the arm is not measuring a trivially easy labels-only selector.
The plan's variant D (a cached model selector) was **not run**; the payload
letter `arm3-D.json` is the lexical `cue×1 + reason×1` weighting, and this
report should have said so.

I did not re-tune the cue column or the weighting (both forbidden by the
brief); the discrepancy is reported, not smoothed.

---

## 4. Arm 3's runs

**Before the table: what the `0.800` is made of.** The arm's per-query rank
vector is `oracle.json`'s on every member-correct row and `unscoped.json`'s on
every abstention; row 5 is the only cell it measured.

| composition | rank cells |
|---|---:|
| `oracle.json`'s ranks on the 18 member-correct rows (17 rank-1, row 25 rank 2) | 18 |
| `unscoped.json`'s ranks on the 6 abstentions (3 rank-1, 3 below) | 6 |
| rows whose rank came from no committed payload (row 5, a miss) | 1 |
| **total** | **25** |

Of the 20 rank-1 cells, 17 are the oracle's and 3 are the unscoped arm's; none
comes from a confidently wrong scope. So `0.800` is the selector's label vector
applied to two committed rank vectors: it measures the selector's **label
accuracy**, not retrieval. Variant B (`cue` only) selects the **same members and
the same six abstentions** as variant A and scores the same; the `reason`
column changes no decision.

Variant A is the arm. B and E are the published lexical variants; C (labels
only) needs no retrieval and is `1/25` at member grain (§3); the plan's D
(model selector) was not run.

Scratch data dir `/tmp/dev287-run/data`, rebuilt with `--reindex` from the
fixture corpus with `domains.override.yaml` present. **The oracle reproduces
exactly on it** (`0.920 | 0.960 | 0.970 | 1.000`), which is what says the
environment matches `#286`'s.

| variant | hit@1 | MRR@10 | NDCG@10 | R@5 | payload |
|---|---:|---:|---:|---:|---|
| unscoped (bound) | 0.560 | 0.750 | 0.814 | 1.000 | `unscoped.json` |
| **arm 3 A** | **0.800** | 0.870 | 0.893 | 0.960 | `arm3-A.json` |
| arm 3 B | 0.800 | 0.870 | 0.893 | 0.960 | `arm3-B.json` |
| arm 3 E (`cue×1+reason×1`) | 0.760 | 0.830 | 0.853 | 0.920 | `arm3-D.json` |
| plan's arithmetic bound | 0.840 | — | — | — | plan §3.7 |
| oracle (ceiling) | 0.920 | 0.960 | 0.970 | 1.000 | `oracle.json` |

**Arm 3 lands below the 0.840 bound.** G3 passes (in-scope documents per scored
row: 2 documents in 4 rows, 3 in 15 rows, mean 2.79; 6 rows unscoped), and the
gate warns that it is not applicable to those 6.

---

## 5. Rows 5 and 22 — where the bound was a proxy, and what happened

The plan called `0.840` a bound because rows 5 and 22 are wrong-member rows
scored with the oracle's rank. Both were measured this phase:

| row | selected | expected | plan's proxy rank | **measured rank** | verdict |
|---:|---|---|---:|---:|---|
| 5 | `dom:reference@1` | `long_pdf.pdf` (`usage`) | 1 | **miss (not in top 5)** | proxy was optimistic |
| 22 | abstain (margin 0) | `faq.md` (`usage`) | 1 | **1** | proxy held, but see below |

**Row 5 is the entire gap.** Scoped to `dom:reference@1`, the top five are
`api_reference.md ×2, changelog.md ×3` — `long_pdf.pdf` is not there. The
plan's `0.840` assumed that row would land rank 1; it lands nowhere. So the
measured number is `0.800`, and the arithmetic is `21/25` (bound) − `1` (row 5)
= `20/25`.

Row 22's ranking agrees with the oracle's, but its scope does not: it abstains,
so it ran unscoped and the `usage` member is where the answer was anyway.

**How much of the number this arm measured: one cell.** Row 5 is a miss; row
22 is an abstention whose rank-1 is the unscoped search's, not the selector's
pick. Of the 20 rank-1 rows, **17** are the oracle's own ranks on rows the
selector got right (1, 2, 4, 6–11, 13, 14, 17–21, 23), **3** are the unscoped
arm's own ranks on abstentions (3, 16, 22 — §6), and none comes from a
confidently wrong scope. So **24 of the 25 rank cells are inherited from a
committed payload** — 18 from the oracle on member-correct rows and 6 from the
unscoped arm on abstentions — **and row 5 is the only cell this arm measured**.
The headline is a composition, which is what §4's table states.

---

## 6. The abstentions (rows 3, 12, 15, 16, 22, 24)

Six rows, not five. Each is a **decline**, not a wrong pick: the row ran
unscoped, exactly as the unscoped arm scores it.

| row | selector outcome | unscoped rank | arm-3 rank |
|---:|---|---:|---:|
| 3 | abstain (`score 0`) | 1 | 1 |
| 12 | abstain (`score 0`) | 2 | 2 |
| 15 | abstain (`score 0`) | 4 | 4 |
| 16 | abstain (`score 0`) | 1 | 1 |
| 22 | abstain (tie, margin 0) | 1 | 1 |
| 24 | abstain (`score 0`) | 2 | 2 |

Five of the six land exactly where the unscoped arm puts them (3, 16, 22 rank
1; 12, 24 rank 2) and one (15) at rank 4. **No abstention is scored as a scope
decision**, and none is credited to the selector. The two rows where the arm
falls below the oracle on an abstaining row are 12 and 24 — both rank 2 under
the unscoped search against the oracle's rank 1.

The arm is therefore "the unscoped arm, improved where the cue vocabulary
matched": 19 of 25 rows scoped, 6 unscoped.

---

## 7. The 2×2 attribution, and `hit@1 | member-correct`

| | rank 1 | rank > 1 or miss |
|---|---|---|
| **member correct (18 rows)** | **17** | 1 (row 25) |
| **member wrong (1 row)** | 0 | 1 (row 5) |
| *abstention (6 rows)* | 3, 16, 22 | 12, 15, 24 |

- **`hit@1 | member-correct = 17/18 = 0.944`.** The denominator is fair (18
  rows, not 25), and the one miss (row 25) is co-domained: `retention_policy.md`
  lands rank 2 under the oracle too. But the comparison to `0.920` is the wrong
  one: the **oracle restricted to the same 18 rows is also 17/18 = 0.944**,
  because arm 3's scope on those rows *is* the oracle's scope. Equality is the
  expected consequence of a correct scope with unchanged retrieval, not a win:
  on the rows it scopes the arm added nothing to retrieval, by design. The
  first draft's arithmetic was also wrong on its own terms:
  `0.944 − 0.920 = 0.024`, not one row (`0.056` is `1/18`). The plan states the
  falsifier two ways that disagree (§3.4 "below the oracle's `0.920` on the
  same rows" vs §3.6 "equal to `0.920` on all 23 rows"); the implement brief's
  stop condition is **numerically not triggered** (17/18 is not `0.920` on all
  member-correct rows), and its premise is disposed of by the equality above:
  where the arm scopes, it *is* the oracle, so the conditional number cannot
  show a retrieval gain. Variant C (labels only) is `1/25`, nothing like
  `0.920`.
- **The one retrieval miss on a correct member is row 25**: scoped to `ops`,
  `retention_policy.md` lands rank 2, exactly as it does under the oracle. That
  is `#286`'s co-domained-competitor miss mode, not a scope failure.
- **Zero rows are "scope selection was wrong, but the answer survived it."**
  The only wrong pick (row 5) lost the answer outright.

---

## 8. What may and may not be claimed

- **May claim:** on this fixture, a deterministic lexical selector over the
  shipped `cue` column scopes 19 of 25 queries and gets the member right on 18;
  applied to the two committed rank vectors it produces `hit@1 = 0.800`, or
  `0.680` strict (abstention = miss), against `0.560` unscoped. The **delta**
  is `+0.240` — 6 rows, `11/19 → 17/19` on the rows the selector scopes. It is
  the number that moves with the selector's *choice of rows*; the `0.800`
  **level** above is a composition. No model in the loop, reproducible
  byte-for-byte.
- **May not claim `0.800` as a retrieval measurement.** It inherits 24 of 25
  rank cells (18 oracle, 6 unscoped); row 5 is the only cell measured, and
  variant B (`cue` only) is identical to A.
- **May not claim the labels falsifier without its measured value.** It is
  `1/25`, not `0/25` and not `7/25`; the `7/25` was the reason-only weighting.
- **May not claim generalisation.** `n=25`, one corpus of 8 documents, one
  model, one taxonomy, and a `cue` column **written by someone who had seen the
  corpus**. Eight documents are not a distribution. This number says a
  query-side cue can select a member on *this* fixture; it says nothing about
  an unseen corpus, a larger one, or a cue vocabulary written without sight of
  the documents.
- **May not claim the plan's `0.840`.** The measurement is `0.800`, and the
  difference is a proxy the plan flagged as optimistic and asked to be replaced.
  It has been.
- **May not treat the abstentions as a result for the selector.** 6 of 25 rows
  are the unscoped arm.

---

## 9. Limits respected, and the plan's deliverable shapes

- `src/` unchanged. `git diff --stat 0aca487 -- src/` → empty.
- The ten committed payloads, `oracle.json`, `golden.yaml`, `golden-domains.yaml`,
  `domains.yaml`, `domains.rationale.yaml`, the override, `config.yaml` and the
  corpus: unchanged (`git diff --name-status --diff-filter=M 0aca487..HEAD --
  benchmarks/` → empty). The arm wrote six new payload/selection files; this
  revision adds `golden-arm3.yaml` and `arm3-selection-C-labels.json`.
- **The plan's deliverable shapes, stated rather than left implicit (review
  F11):**
  * `golden-arm3.yaml` (T8) now exists: the 25 questions in `golden.yaml`
    order, one `domains:` list per selected row, absent on the six
    abstentions. Its `rows_sha256` equals every other arm's and the test
    asserts it.
  * T6's `benchmarks/fixture/arm3-selection.yaml` is
    `benchmarks/scope-runs/arm3-selection-*.json` — JSON, not YAML; the
    header and per-row fields are the selector's output shape.
  * The per-row record T3 asked for (`scope: {… score, margin,
    member_correct}`) is `scope.plan: {plan_sha256, weighting, member,
    abstain}` plus the plan file that holds `score` and `margin`;
    `member_correct` is computed by the report's 2×2 (§7), not stored per row.
  * The plan's variant D (cached model selector) was not run; variant C is the
    labels-only falsifier, and the lexical `cue×1 + reason×1` variant keeps the
    historical payload name `arm3-D.json`.
- Arm 4 not built. No answerer/judge wiring. No push, no PR, no issue.
- The taxonomy and the `cue` column were not re-tuned. The weighting is plan
  variant A, fixed before the run and recorded in each payload.
- Scratch: `/tmp/dev287-run/` (config, data dir, plans) and
  `/tmp/dev287-measure/` (validation scripts). Nothing from either is in the
  tree; `git status --porcelain` lists only task paths.

## 10. Reproduction

```bash
# G0 before any number
python3 tools/check_baseline.py                       # exit 0 or 2

# the selector's plan (query-only input; the golden set itself is refused)
python3 tools/select_scope.py --queries <query-only.yaml> \
    --json benchmarks/scope-runs/arm3-selection-A.json

# variant C: the labels-only falsifier (taxonomy labels, no cue/reason)
python3 tools/select_scope.py --queries <query-only.yaml> --selector labels \
    --json benchmarks/scope-runs/arm3-selection-C-labels.json

# the arm
python3 tools/eval_retrieval.py --config <config> \
    --queries benchmarks/fixture/golden.yaml --modes hybrid \
    --scope-plan benchmarks/scope-runs/arm3-selection-A.json \
    --scrub-paths --json benchmarks/scope-runs/arm3-A.json

# the guards
pytest -q tests/test_scope_baseline_pins.py tests/test_select_scope.py \
          tests/test_arm3_plan.py
```

## 11. Suite

Full run in this phase:

```
1 failed, 2668 passed, 4 skipped in 162.76s
```

The one failure is **pre-existing and unrelated**:
`tests/test_mcp_sdk_stdio.py::test_stdio_initialize_then_tools_list` —
`tool set differs from the registry: missing=['list_targets']`. It reproduces
on a pristine `dc7fb59` export with none of this revision's changes applied,
and nothing this phase touched is imported by that test. Excluding it:

```
2668 passed, 4 skipped, 1 deselected in 165.60s
```

The three arm-3 files alone: `74 passed`. Branch baseline was `2595 passed, 4
skipped`; the arm added 51 tests (`test_scope_baseline_pins.py` 24,
`test_select_scope.py` 14, `test_arm3_plan.py` 13), and this revision adds 23.
`ruff check .` → `Found 88 errors`, equal to the branch base.

**The interrupted run, disclosed (review F9).** An intermediate full-suite run
during the arm-3 phase failed
`tests/test_document_record.py::test_a_failed_backfill_is_attempted_once_for_unchanged_content`
once; it passed in isolation, at file level and in later full runs, and §11 of
the first draft printed only the final green run. The test is pre-existing: the
file and every `src/` file are byte-identical between `0aca487` and `dc7fb59`
(`git diff --name-status` empty), it imports neither `tools/` module, and the
arm changed no `src/`. Per the reviewer's instruction to settle it by
repetition, the test was run **30 times** on this tree: **30 passed, 0
failed**. That does not explain the one failure; it records it as a flake, not
as a branch effect, and a separate issue is the right place to chase it.
