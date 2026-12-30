# Arm 4 — iterative navigation (#287)

Phase `implement` (arm 4). Branch `feat/287-agent-selected-scope`, continued
from `d3ead62`. `src/` untouched (`git diff --stat -- src/` empty). Every
number below is pasted from a command run in this phase; the commands are in
§7. The arm-3 report is untouched; this is a separate artifact so arm 3's
verified record does not move.

**The headline, with its composition stated first.** Arm 4 measures
**`hit@1 = 0.640` (16/25)** — two queries above unscoped's 0.560, below arm 3's
0.800 and the oracle's 0.920 — at **2.72 tool calls per query (68/25)** against
unscoped's 1.00. **No arm-4 rank cell is copied from a committed payload:** all
25 are measured by this run. Two cells (rows 20–21) are the terminal widen,
which is *by construction* an unscoped search, so they reproduce
`unscoped.json`'s ranks and are not independent evidence for scoping.
Seventeen cells equal `oracle.json`'s rank on the same row because the same
scoped search over the same member reproduces the oracle's rank — a
replication, not an inheritance. Seven cells are neither (rows 4, 6, 8, 9, 23
are wrong-scope misses; rows 12 and 25 are refine losses). The **answerability
cell is not measured**: no answerer credential exists in this environment, so
arm 4's answerable rate has no recording. The 0.958 baseline is *inherited*
from `benchmarks/answerable/report.json`. §4 states every cell's status before
the comparison.

**The pre-committed verdict, carried verbatim from `plan.md` §5.3 item 6:**

> **"No configuration of the iterative loop can pay for itself on this fixture.
> The unscoped pipeline already answers 23 of 24 queries, leaving 4.2 points of
> headroom, and arm 4 costs 2–6× the calls. The correct conclusion is that
> answerability cannot buy navigation here — not that navigation is
> ineffective; this fixture has no answerability headroom to measure it with."**

The rule that produces it, also verbatim from §5.3 item 5: **Win iff
`A_arm4 / C_arm4 > A_unscoped / C_unscoped`** — the arm must be a better
answer-per-call than the flat baseline, not merely a higher-accuracy one. At
`A_unscoped = 0.958`, `C_unscoped = 1`, the baseline efficiency is **0.958 per
call**. At the measured `C_arm4 = 2.72`, arm 4 would need
`A = 2.72 × 0.958 = 2.605`, which exceeds 1.000 and is therefore impossible.
**Any `C ≥ 2` is a "no" by arithmetic**: at `C = 2` the required answerability
is 1.916. The verdict is **no**, and the run below does not change it.

## 0. Handoff fields

- **phase** — `implement` (arm 4)
- **outcome** — **`implemented`**. The runner, trace, tests, payloads and this
  report are on the branch; the pre-committed verdict is carried; #287
  criterion 5 is **not** claimed as met (§6).
- **artifact path** — this file,
  `benchmarks/scope-runs/report-arm4.md`
- **branch** — `feat/287-agent-selected-scope`, base for this arm `d3ead62`
- **head SHA** — the commit that adds this file; reported in the handoff
- **bindings** — `max_calls = 6` (reached on 2 queries, never exceeded;
  constructed cycle stops at 6); terminal widen (fired on rows 20–21; no
  successor); 8,000-char delivery budget (armed; **did not bind** in the live
  run — max delivered 3,534; constructed 100-char case truncates and produces a
  `delivery` miss); no-progress (armed; **did not fire** in the live run;
  constructed repeat-refine stops at call 5, and the same loop with the rule
  disabled makes 51 refine calls before the test's guard raises). §1.
- **attribution table and sum** — scope selection 5 (rows 4, 6, 8, 9, 23) +
  retrieval 4 (rows 12, 15, 20, 25; of which 12 and 20 were scoped rank-1 and
  replaced by the loop's own refine/widen) + discovery 0 + delivery 0 +
  answering 0 = **9 = the 9 misses**. §3.
- **cost table** — arm 4 `C = 2.72` measured, `A` not measured (upper bound
  1.000) → `A/C ≤ 0.368 < 0.958`; verdict **no**, verbatim sentence above. §4.
- **measured vs inherited** — arm-4 ranks/calls/inspections/chars/stop
  reasons/attribution **MEASURED**; unscoped `0.958` **INHERITED**; unscoped
  `0.560` **INHERITED** (`unscoped.json`); oracle `0.920` and arm 3 `0.800`
  **INHERITED**; arm-4 answerability and the answering stage **NOT MEASURED**.
  §4.2.
- **discovery limit** — unscoped `R@5 = 1.000` on 25/25, so step 1 never lacked
  the answer; **discovery was unexercised** and its 0 is structural. §3.3.
- **PDF limit** — `long_pdf.pdf` returns `structured=false` and holds 9 of 25
  answers; inspection cannot see its sections. **Two of the nine misses (rows
  12 and 20) were rank-1 at the scoped step and were lost after inspection
  could not confirm them; both are long_pdf rows.** §3.2.
- **go/no-go** — **not met, and not claimed.** The fixture cannot carry one:
  `n=24`, one query = 4.2 points, the resolution floor is 3 queries (12.5), and
  a decision needs a fixture where one query is worth <1 point (≥100 queries).
  §6.
- **suite** — `2683 passed, 4 skipped` (§8.3 is the final run); `ruff check .`
  = **88** (equal to the base); arm-4 file `14 passed`.
- **`src/`** — `git diff --stat -- src/` empty; `git diff --stat -- src/`
  exit 0 with no output.
- **pinned payload digests** — the ten pinned payloads hash to their committed
  values (pasted in §7.3); G0 green at 24 artifacts.
- **limits respected** — no `src/` change; no pinned payload modified; no
  selector or taxonomy retune; no push and no PR; G0 not weakened (its pin set
  is unchanged, and the new arm-4 files are outputs, not baseline inputs).
- **stop-condition** — **not triggered.** The loop terminates
  deterministically (§1.2 has the forever case and its stop); attribution sums
  (§3.1); the answerability measurement needs no un-replayable model call
  because **it was not run** — the existing cache is replayed in CI, and arm 4's
  unmeasured cell is labelled rather than invented. No G0 pin was unpinned.

## 1. The loop and its four bindings

### 1.1 The state machine

Per query, driven through `GuaipecaMCPServer._handle_tool_call`:

1. **discover** — `search(query, top_k=5)` unscoped. One call.
2. **select** — map each returned document to its taxonomy member through
   `domains.rationale.yaml` (local join, no call). Pick the member holding the
   most distinct delivered candidates; on a tie the `select_scope` lexical
   choice decides (the plan's tie-break), and an abstaining selector falls back
   to the best-ranked tied candidate.
3. **scoped** — `search(query, domains=[member], top_k=5)`. One call. Accept
   when the scoped rank-1 document is one of the discovered candidates **and**
   its document-level score margin is ≥ `0.05`.
4. **inspect** — `get_toc(document=rank1)`; a query token in a heading accepts
   the scoped delivery. Otherwise `get_toc(corpus)` lists the sibling set. One
   call each, counted as inspections.
5. **refine** — `search(query, domains=[runner_up], top_k=5)` when a second
   member has candidates. The no-progress rule applies here.
6. **widen** — `search(query, top_k=5)` unscoped. **Terminal**: no edge back to
   step 1, so the state machine is acyclic and the trace's `step` is monotone.

`max_calls = 6`, `max_inspections = 3`, `budget_chars = 8000` (the harness's
answerer budget), `top_k = 5`, `margin_min = 0.05`. The margin floor and the
tie-break are the two values the plan leaves open; both are fixed in the runner
before the committed run, and §5 publishes their sensitivity.

### 1.2 Evidence that each binding binds

The full arm-4 test file passes (`14 passed`); these are the four binding
tests. The stub values are printed by a validation-only script in `/tmp`, not
committed.

| binding | armed at | live run | constructed evidence |
|---|---|---|---|
| **max_calls** | 6 per query | reached exactly on rows 20–21, never exceeded | a refine cycle that changes its document set every call stops with `stop_reason: "budget", cum_call: 6`; no trace line has `cum_call > 6` |
| **terminal widen** | step 6 is last | fired on rows 20–21 | `stop_reason: "widened", final_kind: "widen"`; the only step after the widen is the synthetic `deliver` line |
| **8,000-char budget** | 8,000 | **did not bind** (max final delivery 3,534) | a 100-char budget with a 120-char expected chunk: `final_rank: 1, delivery_hit: false, attribution: "delivery", final_delivery_chars: 0` |
| **no-progress** | any non-terminal retrieval equal to the previous set | **did not fire** | a refine that returns the scoped set stops at `cum_call: 5, stop_reason: "no_progress"`; with the rule disabled and `max_calls=10,000`, the same loop makes **51** refine calls and the stub's guard raises `RuntimeError: still looping after 50 refine calls` |

Raw output of the four constructed cases:

```
--- max_calls=6
stop_reason budget cum_call 6 cum_inspections 2 cum_chars 194 final_kind refine final_rank None delivery_hit False attribution retrieval
steps [(1, 'search', 'discover', None), (2, 'select', 'pick', None), (3, 'search', 'scoped', None), (4, 'get_toc', 'inspect_document', None), (5, 'get_toc', 'inspect_corpus', None), (6, 'search', 'refine', None), (7, 'search', 'refine', 'budget'), (8, 'deliver', 'deliver', 'budget')]
--- terminal widen
stop_reason widened cum_call 5 cum_inspections 2 cum_chars 174 final_kind widen final_rank 1 delivery_hit True attribution None
steps [(1, 'search', 'discover', None), (2, 'select', 'pick', None), (3, 'search', 'scoped', None), (4, 'get_toc', 'inspect_document', None), (5, 'get_toc', 'inspect_corpus', None), (6, 'search', 'widen', 'widened'), (7, 'deliver', 'deliver', 'widened')]
--- budget=100
stop_reason accepted cum_call 2 cum_inspections 0 cum_chars 240 final_kind scoped final_rank 1 delivery_hit False attribution delivery
steps [(1, 'search', 'discover', None), (2, 'select', 'pick', None), (3, 'search', 'scoped', 'accepted'), (4, 'deliver', 'deliver', 'accepted')]
--- no_progress ON
stop_reason no_progress cum_call 5 cum_inspections 2 cum_chars 184 final_kind refine final_rank None delivery_hit False attribution scope_selection
steps [(1, 'search', 'discover', None), (2, 'select', 'pick', None), (3, 'search', 'scoped', None), (4, 'get_toc', 'inspect_document', None), (5, 'get_toc', 'inspect_corpus', None), (6, 'search', 'refine', 'no_progress'), (7, 'deliver', 'deliver', 'no_progress')]
--- no_progress OFF
RuntimeError: still looping after 50 refine calls; refine calls made: 51
```

The last line is the case the brief asked for: a refine that keeps returning
the same document set would run forever without the rule. The rule stops it on
the first repeat; with the rule off, nothing in the loop stops it until the
test's own guard raises at 51 refine calls.

**What the live run did, stated without overclaiming:** `max_calls` was
*reached* on the two widen queries (6 calls each) and never exceeded; it did
not stop any query early. The terminal widen *fired* on rows 20–21. The
**budget did not bind** because the loop's final deliveries are small (max
3,534 of 8,000). The **no-progress rule did not fire** because no refine
returned the previous set. Those two are armed and proven by construction, not
by the live run; the report does not pretend otherwise.

### 1.3 Why the live run's stop reasons are what they are

```
accepted             19
accepted_refine       3
inspection_confirmed  1
widened               2
budget                 0
no_progress            0
no_scope_signal        0
```

19 queries accept at the scoped step (2 calls). Three are rescued by the
refine (5 calls). One is accepted by a heading match (3 calls) — and that one
is a **false positive** (row 9: query "Supported configuration field types"
matches the FAQ heading "What models are supported?", so the loop confirms a
usage page for a config-guide question; the selected member was already wrong).
Two reach the terminal widen (6 calls). There are **no abstentions**: the
majority pick always names a member, so the loop never falls back to unscoped
before the widen.

## 2. The trace

### 2.1 Shape

One JSONL line per step, one file per run
(`benchmarks/scope-runs/arm4-trace.jsonl`, 118 lines for 25 queries). Every
line carries:

```
query_idx, step, tool, args, args_sha256, scope, returned_documents,
returned_rank1, delivered_chars, cum_call, cum_inspections, cum_chars,
decision, stop_reason, latency_ms
```

plus `accept` on a retrieval that was tested, `selection` on the select step,
`heading_overlap` on a document inspection, and `truncated` on the synthetic
final `deliver` line. `args_sha256` is the digest of the canonical arguments,
so a re-run can be compared without trusting the path in `get_toc`'s
`document`. The summary payload (`arm4-run.json`) carries the per-query final
record, the aggregate and the trace digest.

### 2.2 One query's trace, step by step — row 12, the PDF path

Row 12 asks "What triggers a partial rebuild from the last known good state";
the expected file is `long_pdf.pdf`. This is the loop's complete failure path:

```
step tool      decision          scope             rank1                del  cum_call cum_insp cum_chars stop
1    search    discover          None              api_reference.md     2536 1        0        2536      -
2    select    pick              [dom:usage@1]     -                    0    1        0        2536      -
3    search    scoped            [dom:usage@1]     long_pdf.pdf         2748 2        0        5284      -
4    get_toc   inspect_document  None              -                    107  3        1        5391      -
5    get_toc   inspect_corpus    None              -                    1851 4        2        7242      -
6    search    refine            [dom:ops@1]       retention_policy.md  855  5        2        8097      accepted_refine
7    deliver   deliver           [dom:usage@1]     retention_policy.md  855  5        2        8097      accepted_refine
```

The scoped step found the expected document at rank 1 — but its document
margin was `0.010000000000000009`, below the `0.05` floor, so the loop did not
accept. `get_toc` on `long_pdf.pdf` returned `structured=false`: 107 characters
of response, an empty heading tree, `heading_overlap: []`. The loop inspected
the corpus (1,851 characters), refined into `dom:ops@1`, found
`retention_policy.md` (a discovery candidate, margin 0.42) and accepted it.
The final delivery has no `long_pdf.pdf`; the answer was at rank 1 one step
earlier. The attribution is `retrieval` with detail
`scoped_rank1_hit_replaced`.

### 2.3 Cumulative counters and the cost distribution

- `cum_call`: min 2, mean 2.72, max 6; histogram `2: 19, 3: 1, 5: 3, 6: 2`.
- `cum_inspections`: min 0, mean 0.44, max 2 (11 inspections over 6 queries).
- `cum_chars` (total fetched): min 1,633, mean 5,146.76, max 11,107; three
  queries fetch more than 8,000 (rows 7, 12, 20).
- `delivered_chars` (the final context): min 362, mean 1,905.52, max 3,534.
- `cum_chars` is **not** the delivery size: it is what the loop spent
  navigating. The delivery is the final retrieval plus the TOC notes, and it
  never exceeds 8,000 (the budget did not bind). The report publishes both
  because a call-only cost hides the 128,669 fetched characters.

The per-query table:

| # | stop | calls | insp | fetched | delivered | rank | member | attribution |
|---:|---|---:|---:|---:|---:|---:|---|---|
| 1 | accepted | 2 | 0 | 2540 | 1170 | 1 | `dom:reference@1` | — |
| 2 | accepted | 2 | 0 | 3397 | 1069 | 1 | `dom:reference@1` | — |
| 3 | accepted | 2 | 0 | 3771 | 1536 | 1 | `dom:usage@1` | — |
| 4 | accepted | 2 | 0 | 1633 | 362 | — | `dom:ops@1` | scope_selection |
| 5 | accepted | 2 | 0 | 5566 | 3534 | 1 | `dom:usage@1` | — |
| 6 | accepted | 2 | 0 | 7186 | 3055 | — | `dom:usage@1` | scope_selection |
| 7 | accepted_refine | 5 | 2 | 8682 | 1806 | 1 | `dom:usage@1` | — |
| 8 | accepted | 2 | 0 | 3944 | 1561 | — | `dom:usage@1` | scope_selection |
| 9 | inspection_confirmed | 3 | 1 | 6385 | 3186 | — | `dom:usage@1` | scope_selection |
| 10 | accepted | 2 | 0 | 5026 | 1784 | 1 | `dom:ops@1` | — |
| 11 | accepted | 2 | 0 | 4509 | 2289 | 1 | `dom:usage@1` | — |
| 12 | accepted_refine | 5 | 2 | 8097 | 855 | — | `dom:usage@1` | retrieval (scoped rank1 replaced) |
| 13 | accepted | 2 | 0 | 7161 | 3368 | 1 | `dom:usage@1` | — |
| 14 | accepted | 2 | 0 | 4406 | 2166 | 1 | `dom:usage@1` | — |
| 15 | accepted | 2 | 0 | 4993 | 2392 | 2 | `dom:usage@1` | retrieval (scoped rank>1) |
| 16 | accepted | 2 | 0 | 6653 | 3369 | 1 | `dom:usage@1` | — |
| 17 | accepted | 2 | 0 | 4415 | 1917 | 1 | `dom:ops@1` | — |
| 18 | accepted | 2 | 0 | 5169 | 2166 | 1 | `dom:usage@1` | — |
| 19 | accepted | 2 | 0 | 2791 | 1885 | 1 | `dom:usage@1` | — |
| 20 | widened | 6 | 2 | 11107 | 2721 | 2 | `dom:usage@1` | retrieval (scoped rank1 replaced) |
| 21 | widened | 6 | 2 | 7245 | 1199 | 1 | `dom:usage@1` | — |
| 22 | accepted | 2 | 0 | 1957 | 909 | 1 | `dom:usage@1` | — |
| 23 | accepted | 2 | 0 | 3126 | 1334 | — | `dom:reference@1` | scope_selection |
| 24 | accepted | 2 | 0 | 2561 | 1237 | 1 | `dom:reference@1` | — |
| 25 | accepted_refine | 5 | 2 | 6349 | 768 | — | `dom:ops@1` | retrieval (scoped rank>1) |

## 3. Failure attribution

### 3.1 The stage table, and the sum

The five stages are the plan's; a miss is a query where the final delivered
retrieval does not have the expected file at rank 1 with its text inside the
delivery budget. The stage is chosen once, first match wins:

1. **discovery** — the discovery step's documents do not contain the expected
   file.
2. **scope selection** — the loop delivered a scoped/refine retrieval whose
   selected member is not the expected file's member.
3. **delivery** — the expected file was rank 1 but its chunk did not fit the
   delivery budget (truncation).
4. **retrieval** — otherwise: the selected scope was right (or the final step
   was the unscoped widen) and the expected file was not rank 1 in the final
   retrieval.
5. **answering** — the answerer had the text and got it wrong. **Not measured**
   (no answerer; §4).

| stage | count | rows |
|---|---:|---|
| discovery | 0 | — (structurally unexercised; §3.3) |
| scope selection | 5 | 4, 6, 8, 9, 23 |
| retrieval | 4 | 12, 15, 20, 25 |
| delivery | 0 | — (budget did not bind; §1.2) |
| answering | 0 | — (not measured) |
| **sum** | **9** | **= the 9 misses** |

The 2×2 the plan asked for:

| | rank 1 | rank > 1 or none |
|---|---:|---:|
| **member correct** (19) | 15 | 4 (rows 12, 15, 20, 25) |
| **member wrong** (6) | 1 (row 7 — refine rescued it) | 5 (rows 4, 6, 8, 9, 23) |

The plan's reading of the cells: "member correct, rank > 1" is **retrieval**
(4); "member wrong, rank 1" is **scope selection was wrong but the answer
survived it** (1, row 7 — recorded, not counted as a retrieval win); "member
wrong, rank > 1" is **scope selection** (5). The sum is 9.

### 3.2 The two retrieval misses that were rank-1 at the scoped step

Rows 12 and 20 are not ranking failures. Their scoped step returned the
expected `long_pdf.pdf` at rank 1; the loop did not accept it (document margin
0.010 and 0.028, below the 0.05 floor), inspected it, got
`structured=false`, and then **replaced a correct delivery with a refine or a
widen**. Both are `long_pdf.pdf` rows. The retrieval count of 4 therefore
breaks down as:

- **2 `scoped_rank1_hit_replaced`** (rows 12, 20) — the loop's own
  inspect→refine/widen path lost a correct scoped answer. Both are the PDF.
- **2 `scoped_rank_gt1`** (rows 15, 25) — the final retrieval genuinely did
  not rank the expected document first.

That sub-attribution is in every per-query record as `attribution_detail`, so
the stage table above and this paragraph cannot drift apart. The PDF limit is
causal, not a footnote: **9 of 25 queries expect `long_pdf.pdf`, and 2 of the
9 misses are its blind spot.**

### 3.3 Discovery was unexercised, and the report says so here

Unscoped `R@5 = 1.000` on 25/25 (`unscoped.json`). Step 1's top-5 always
contained the expected file, so no later step could fail to discover it.
**The discovery stage scores 0 misses for a structural reason, not because
discovery is good.** A reader who takes "0 discovery failures" as evidence
about discovery would be drawing the opposite of the fixture's lesson: the
fixture has no headroom to exercise discovery at all.

### 3.4 Delivery and answering

The delivery budget never truncated: the largest final context is 3,534
characters, well under 8,000. The delivery stage is proven to bind by the
constructed 100-char case (§1.2), not by this run. The answering stage was not
measured: the answerable pass needs a model and there is no recording for
arm 4's contexts (§4.2). A trace that attributed a miss to answering without
an answerer would be inventing it; it does not.

## 4. Cost versus answerability

### 4.1 The pre-registered rule, verbatim

`plan.md` §5.3 item 5:

> **Win** iff arm 4's *answerability gained per call* exceeds the unscoped arm's:
> `(A_arm4 − A_unscoped) / (C_arm4 − C_unscoped) > A_unscoped / C_unscoped`,
> with `C` in calls per query and `A` from the same `n=24` pool. Rearranged, that is
> `A_arm4 / C_arm4 > A_unscoped / C_unscoped` — **the arm must be a better
> answer-per-call than the flat baseline, not merely a higher-accuracy one.**
>
> At the recorded baseline (`A = 0.958`, `C = 1`): unscoped efficiency `=
> 0.958` per call. Arm 4 at `C = 4` needs `A ≥ 4 × 0.958 = 3.83`, which
> **exceeds 1.000 and is therefore impossible**; at `C = 2` it needs
> `A ≥ 1.916`, also impossible. **The arithmetic says a 2× cost can never be
> paid back in answerability on this fixture, because answerability is bounded
> at 1.000 and the baseline is already 0.958** — 4.2 points of headroom against
> a ≥100 % cost increase.

### 4.2 Measured versus inherited, before the table

| cell | status | source |
|---|---|---|
| arm-4 per-query final ranks, calls, inspections, fetched/delivered chars, stop reasons, attribution | **MEASURED** | `benchmarks/scope-runs/arm4-run.json` and `arm4-trace.jsonl`, this run |
| unscoped answerable rate `0.958` (`n=24`) | **INHERITED** | `benchmarks/answerable/report.json` (recorded 2026-12-14) |
| unscoped `hit@1 0.560`, ranks, delivered chars | **INHERITED** | `benchmarks/scope-runs/unscoped.json` |
| oracle `hit@1 0.920` | **INHERITED** | `benchmarks/scope-runs/oracle.json` |
| arm 3 `hit@1 0.800` | **INHERITED** | `benchmarks/scope-runs/arm3-A.json` |
| unscoped cost `C = 1.00` calls/query | **INHERITED (structural)** | `evaluate_mode` issues one `search` per query; `unscoped.json` records 25 queries |
| arm-4 answerable rate | **NOT MEASURED** | no answerer credential or recording; contexts are not in the cache |
| oracle and arm-3 answerable rates | **NOT MEASURED** | no recording was made in those arms either |
| answering-stage misses | **NOT MEASURED** | depends on the answerable pass |

**What is cached and replayed:** the existing answerable cache has 75 answer
and 75 judge entries, keyed by `request_sha256` under
`benchmarks/answerable/cache/`. CI replays those entries and calls no model;
a changed prompt or context is a cache miss and a hard error. **Arm 4's
contexts are different deliveries and have no entries in that cache**, so arm
4's answerable rate would need a new recording (opt-in, new cache) and this
phase did not make one. The report therefore leaves `A_arm4` unmeasured rather
than substituting a proxy: `hit@1` cannot stand in (R@5 is saturated), and
delivered characters measure cost, not answerability.

### 4.3 The cost table

Cost is `C` in tool calls per query — the unit that is cleanly measurable. The
characters and inspections are reported beside it, not folded into a composite.

| arm | `A` (answerable, `n=24`) | `C` (calls/query) | `A/C` | cell status |
|---|---:|---:|---:|---|
| unscoped | **0.958** | 1.00 | **0.958** | A INHERITED; C inherited structural |
| oracle | not measured | 1.00 | — | A NOT MEASURED; C inherited |
| arm 3 (variant A) | not measured | 1.00 | — | A NOT MEASURED; C inherited |
| arm 4, committed (`margin_min=0.05`) | not measured; upper bound 1.000 | **2.72** (68/25) | **≤ 0.368** | C MEASURED; A NOT MEASURED |
| arm 4, sensitivity (`margin_min=0.0`) | not measured; upper bound 1.000 | **2.12** (53/25) | **≤ 0.472** | C MEASURED; A NOT MEASURED |

Arm 4's measured cost distribution: `2: 19, 3: 1, 5: 3, 6: 2`; **minimum 2
calls on every query.** There is no query at `C = 1`, so the one configuration
the plan names that *could* pass — a cheaper arm at equal answerability
(stop at 1 call where discovery already ranks the answer first) — **does not
occur on this fixture**: every query has a scope signal and pays for the
scoped search.

### 4.4 The verdict, carried verbatim and applied

> **"No configuration of the iterative loop can pay for itself on this
> fixture. The unscoped pipeline already answers 23 of 24 queries, leaving 4.2
> points of headroom, and arm 4 costs 2–6× the calls. The correct conclusion is
> that answerability cannot buy navigation here — not that navigation is
> ineffective; this fixture has no answerability headroom to measure it with."**

The arithmetic with the measured cost: `0.958 × 2.72 = 2.605 > 1.000`, so even
a perfect answerer could not reach the unscoped efficiency at this arm's cost.
At the observed minimum `C = 2`, the requirement is `1.916`; at the observed
maximum `C = 6`, it is `5.748`. **Every observed `C` is ≥ 2, so the verdict is
"no" by arithmetic whatever `A_arm4` turns out to be.** The 0.0-margin
sensitivity (`C = 2.12`) requires `A ≥ 2.031`, also impossible.

The verdict is **no**, and it is not a measurement of arm 4's answerability:
it is the pre-registered consequence of the baseline's 4.2-point headroom and
the loop's ≥2× call cost.

### 4.5 What the arm's retrieval number does and does not say

Arm 4's `hit@1 = 0.640` is **+0.080 over unscoped** (16 vs 14 queries) and
**−0.160 below arm 3** (0.800) and **−0.280 below the oracle** (0.920). It is a
retrieval number, not an answerability number. On the 19 rows the loop scoped
correctly it reaches 15/19 = 0.789, while the oracle on those same 19 rows is
17/19 = 0.944 — the 2-row gap is rows 12 and 20, both the PDF blind spot
(§3.2). On the 6 rows it scoped wrongly, 5 miss and 1 is rescued by the refine.
The 0.0-margin sensitivity reaches 17/25 = 0.680 at `C = 2.12`; it fixes rows
12 and 20 but loses row 7 to a wrong near-tie acceptance, a net +1.

## 5. Sensitivity: the two values the plan left open

- **`margin_min = 0.05`.** Chosen before the committed run as a small
  document-confidence floor. It costs rows 12 and 20 (margins 0.010 and 0.028)
  and is why the loop inspects and then refines on them. With `margin_min =
  0.0`, the same runner scores **17/25 = 0.680** at **2.12 calls/query**, 8
  misses: 6 scope selection and 2 retrieval (rows 15, 25). The sensitivity is
  reported, not committed; the committed arm is the 0.05 run.
- **Tie-break.** On a candidate-count tie the lexical selector decides (the
  plan's rule), and on row 2 it chose `dom:reference@1` outside the tied
  `ops`/`usage` pair; that choice is correct. Seventeen rows are decided by the
  count alone and eight by the selector tie-break. The `tie_rank` fallback
  (the best-ranked tied member, used only when the selector abstains) is never
  reached on this fixture. The rule is recorded in every select step's
  `selection.by` (`count`, `tie_selector`, `tie_rank`).

## 6. The go/no-go: not met, and not claimed

#287 criterion 5 asks for "a go/no-go the data can carry". **This report does
not claim it is met.** The fixture cannot carry one:

- `n = 24` (`max_body` is excluded as ambiguous in the recorded answerable
  pool), so one query moves the answerable rate by **4.2 points**.
- The pre-registered resolution floor is **3 queries = 12.5 points** to be
  claimable and **4 queries = 16.7 points** to be credible.
- A decision needs a fixture where one query is worth **<1 point**, i.e. at
  least **100 queries** — not this one.

The measured cost is 2.72 calls/query (minimum 2), and the pre-committed
verdict is no by arithmetic. The honest statement is the plan's: the fixture
has no answerability headroom to measure navigation with. That is a finding
about the fixture, not a licence to claim a result it cannot support.

## 7. What may and may not be claimed

**May claim:**

- The loop is built and deterministic: two full runs on fresh data dirs produce
  identical traces after dropping `latency_ms` and identical summaries (the
  reproducibility check is in §7.2).
- The four bindings are enforced: max calls, terminal widen, the shared
  character budget, and no-progress; each has a passing test, including the
  constructed forever case.
- The trace carries the cumulative counters and every one of the 9 misses is
  attributed to exactly one stage; the stage counts sum to 9.
- Arm 4's measured `hit@1` is 0.640 at 2.72 calls/query, +2 queries over the
  inherited unscoped 0.560, at 2.72× the calls.
- The pre-committed verdict is **no**, by arithmetic, for every observed
  `C ≥ 2`, independent of the unmeasured `A_arm4`.

**May not claim:**

- That arm 4's answerability is 0.958, or that it improves or worsens it. It
  is unmeasured.
- That the iterative loop is ineffective in general, or effective. The fixture
  has 4.2 points of answerability headroom; the test cannot resolve a
  navigation effect.
- That discovery works. It was unexercised (`R@5 = 1.000`).
- That the PDF is handled. `long_pdf.pdf` returns `structured=false`; 2 of the
  9 misses are its blind spot.
- That the 8,000-char budget or the no-progress rule **fired in the live run**.
  They did not; they are proven by constructed tests.
- That this is a go/no-go. Criterion 5 is not met (§6).

## 8. Reproduction and verification

### 8.1 The live run

```
python3 tools/run_navigation.py \
  --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/golden.yaml \
  --corpus benchmark-docs \
  --data-dir /tmp/arm4-run-data --reindex --scrub \
  --out-jsonl benchmarks/scope-runs/arm4-trace.jsonl \
  --out-json benchmarks/scope-runs/arm4-run.json
```

Output:

```
n=25 hit@1=0.64 (16/25) misses=9 calls mean=2.72 inspections mean=0.44 cum_chars mean=5146.76 delivered mean=1905.52
stop reasons: {'accepted': 19, 'accepted_refine': 3, 'inspection_confirmed': 1, 'widened': 2}
attribution: {'discovery': 0, 'scope_selection': 5, 'retrieval': 4, 'delivery': 0, 'answering': 0, 'sum': 9, ...}
```

The runner installs `benchmarks/scope-runs/domains.override.yaml` under the
data dir because the taxonomy alone assigns no document; `--no-override` skips
it and leaves scoped searches empty. Run from the repository root: the
fixture's corpus path is relative and the override's keys are the same
relative paths.

### 8.2 Reproducibility

A second run on a fresh `--data-dir` (`/tmp/arm4-run-data2`) gives:

```
trace equal after latency drop: True 118 118
aggregate equal: True
per_query equal: True
```

The trace's `latency_ms` is the only field that differs. `generated_at` is
scrubbed from the committed summary.

### 8.3 The suite, lint, `src/`, and the pins

```
$ python3 -m pytest -q -p no:cacheprovider
2683 passed, 4 skipped in 161.20s (0:02:41)

$ python3 -m pytest tests/test_arm4_navigation.py -v
14 passed

$ ruff check .
Found 88 errors.        # equal to the base's 88 (verify.md)
```

`git diff --stat -- src/` → empty. The ten pinned payloads still hash to their
pinned values:

```
unscoped.json                         1a1f247f31a143cd75e6f5965d6fa1bfc9584658ac808c8eaf3b40c2dbebb998
oracle.json                           add430d905b19c52e3ea080b583bd4413074b46e59a6b943409e9e7690544b22
wrong-ops.json                        e2f6f9ec903de1b637fe4101961741cbece5413f9e20600b4b3cb15c5c1f2176
wrong-reference.json                  ee3ebe4f7b1e2e93b192f534e548cfdf2310da6709bff864e13a5da8c9253424
wrong-usage.json                      e959c503c395bd44744b14fed353ae4975ccd7792595bafb1316f207fe6505bf
degenerate.json                       e68302c383d265c6ac08c9614e445fccfe308911fb3fa120a564146f28025693
sensitivity-2way.json                 64d4f00e49f6191d8ee03d30b9c002a569f19ee28075fe8d036b5fc31a797c26
sensitivity-long-pdf-ops.json         da275a781b2133fb93700f1daadd82926f0cbf1a4bb2494a87e5ccd37a4b1c0a
sensitivity-changelog-usage.json      d02b61bc755dea1837fd480da59cf0a7f6d1adbd83170a22b134656591235481
dense-scoped-ops.json                 2535d79a354dbd3d753bb25d25d1284045b7a487b8832871b5e6ea611c72ab5c
```

`python3 tools/check_baseline.py` → `G0: 24 artifacts match, 0 differences`,
exit 0. G0's pin set is unchanged; the arm-4 trace and summary are outputs, not
baseline inputs, so they are not added to G0 (adding a run record to the
baseline gate would freeze a run, not protect the baseline).

## 9. Limits

- **No answerer.** No `ANSWERABLE_BASE_URL`/`ANSWERABLE_API_KEY` in this
  environment, and arm 4's contexts are not in the recorded cache. The
  answerable rate is unmeasured; the verdict uses the inherited baseline and
  a measured cost, which is exactly the pre-registered arithmetic.
- **The fixture is the limit, not the arm.** 25 queries, one corpus, one
  model, 4.2 points of answerable headroom. `n=24` cannot resolve a navigation
  effect; the report says so in §6.
- **`latency_ms` is this machine's**, not a schedule; it is in the trace as a
  record and is excluded from the reproducibility comparison.
- **The PDF's structure is absent.** `long_pdf.pdf` is 9/25 of the answers and
  returns `structured=false`; inspection cannot distinguish its sections.
- **The margin floor and tie-break are choices the plan leaves open.** Their
  sensitivity is published (§5); the committed values were fixed before the
  committed run, and the 0.0-margin variant is reported, not substituted.
- **Arm 4's `A` is bounded, not observed.** The table says `≤ 1.000` because
  answerability cannot exceed 1; that bound is what makes the verdict
  arithmetic rather than empirical.

## 10. What changed

New files, all in this arm:

- `tools/run_navigation.py` — the runner (loop, trace, summary, CLI).
- `tests/test_arm4_navigation.py` — 14 tests: the four bindings, the
  forever case, the trace counters, the attribution sum, the committed-run
  pin and checks, and the 3-query CI smoke subset through `_handle_tool_call`.
- `benchmarks/scope-runs/arm4-trace.jsonl` — 118 step records.
- `benchmarks/scope-runs/arm4-run.json` — the per-query summary and aggregate.
- `benchmarks/scope-runs/report-arm4.md` — this report.

No existing file is modified. `src/` is untouched. The ten pinned payloads are
untouched. The arm-3 report and its verified artifacts are untouched.
