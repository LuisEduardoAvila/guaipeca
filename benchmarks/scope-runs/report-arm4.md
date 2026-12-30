# Arm 4 — iterative navigation (#287)

Phase `implement` (arm 4), with the arm-4 review fixes applied. Branch
`feat/287-agent-selected-scope`, continued from `d3ead62`. `src/` untouched
(`git diff --stat -- src/` empty). Every number below is pasted from a command
run in this phase; the commands are in §8. The arm-3 report is untouched; this
is a separate artifact so arm 3's verified record does not move.

**The headline, with its composition stated first.** Arm 4 measures
**`hit@1 = 0.640` (16/25)** — two queries above unscoped's 0.560, below arm 3's
0.800 and the oracle's 0.920 — at **2.72 tool calls per query (68/25)** against
unscoped's 1.00. **No arm-4 rank cell is copied from a committed payload:** all
25 are measured by this run. The 25 cells partition by provenance as **16
scoped cells that reproduce the oracle's rank and are not widen rows + row 21
(a widen row that also reproduces the oracle's rank) + row 20 (a widen row that
does not) + 7 cells that are neither = 25**. The two widen rows (20–21)
reproduce `unscoped.json` by construction and are not evidence for scoping.
Nine further non-widen rows also share unscoped's rank by coincidence (both
rank the answer first); this partition is by provenance, not literal rank
equality.
The 16 scoped-oracle cells are **replication, not independent evidence**: the
oracle searched the correct member by construction, so a scoped search over
that member reproducing its rank is the expected consequence, not a second
confirmation that scoping helps. The 7 "neither" cells are the misses: rows 4,
6, 8, 9, 23 are wrong-scope misses; rows 12 and 25 are refine losses (the final
step was a refine and the query missed). A different pair — rows **12 and 20** —
had the expected document at rank 1 in the scoped step and lost it to the
loop's own refine/widen; row 25's scoped rank-1 was `config_guide.md`, not the
expected file. The **answerability cell is not measured**: no answerer
credential exists in this environment, so arm 4's answerable rate has no
recording. The 0.958 baseline is *inherited* from
`benchmarks/answerable/report.json`. §4 states every cell's status before the
comparison.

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

**The plan's one designated possible win was built and run.** The 1-call
discovery-stop hybrid — stop after the discovery search when its rank-1 is the
expected file, else run the loop — measures **`hit@1 = 0.800` (20/25) at 1.84
calls/query (46/25)**. It is oracle-assisted (it uses `expect` to choose the
stop rows). It still fails the pre-registered win rule: at `C = 1.84`, even
`A = 1.000` gives `A/C = 0.543 < 0.958`; the rule needs `A ≥ 1.763`, which
answerability cannot reach. The "no configuration" verdict survives, now with
its only designated candidate measured rather than unexamined (§4.3).

## 0. Handoff fields

- **phase** — `implement` (arm 4)
- **outcome** — **`implemented`; arm-4 review fixes applied.** The runner,
  regenerated trace/summary, tests, the discovery-stop payloads and this report
  are on the branch; the pre-committed verdict is carried; #287 criterion 5's
  permitted "fixture cannot + size" form is given, but a numeric go/no-go is
  **not claimed** (§6).
- **artifact path** — this file,
  `benchmarks/scope-runs/report-arm4.md`
- **branch** — `feat/287-agent-selected-scope`, base for this arm `d3ead62`
- **head SHA** — the commit that adds this file; reported in the handoff
- **bindings** — `max_calls = 6` (reached on 2 queries, never exceeded;
  constructed cycle stops at 6); terminal widen (fired on rows 20–21; no
  successor); 8,000-char delivery budget (armed; **did not bind** in the live
  run — max delivered 3,534; constructed 100-char case truncates and produces a
  `delivery` miss); no-progress (armed; **did not fire** in the live run;
  constructed repeat-refine stops at call 5). `max_calls` and the terminal
  widen are the loop's two real terminators; the 51-refine "forever" case is a
  stub of an unbounded-refine variant the CLI cannot request, because the
  shipped refine list is `[:1]` (§1.2).
- **attribution table and sum** — scope selection 5 (rows 4, 6, 8, 9, 23) +
  loop_loss 2 (rows 12, 20 — scoped rank-1 replaced by the loop's own
  refine/widen) + retrieval 2 (rows 15, 25) + discovery 0 + delivery 0 +
  answering 0 = **9 = the 9 misses**. §3.
- **cost table** — arm 4 `C = 2.72` measured, `A` not measured (upper bound
  1.000) → `A/C ≤ 0.368 < 0.958`; verdict **no**, verbatim sentence above. §4.
- **discovery-stop run** — the 1-call hybrid is **measured**, not inferred:
  `hit@1 = 0.800` (20/25), `C = 1.84` (46/25; 15 one-call stops), `A/C ≤ 0.543
  < 0.958`, required `A ≥ 1.763`. Oracle-assisted; still a "no". §4.3.
- **measured vs inherited** — arm-4 ranks/calls/inspections/chars/stop
  reasons/attribution **MEASURED**; unscoped `0.958` **INHERITED**; unscoped
  `0.560` **INHERITED** (`unscoped.json`); oracle `0.920` and arm 3 `0.800`
  **INHERITED**; arm-4 answerability and the answering stage **NOT MEASURED**.
  §4.2.
- **discovery limit** — unscoped `R@5 = 1.000` on 25/25, so step 1 never lacked
  the answer; **discovery was unexercised** and its 0 is structural. §3.3.
- **PDF limit** — `long_pdf.pdf` returns `structured=false` and holds 9 of 25
  answers (36%); the inspection-confirm path fires for **0 of the 9**
  `long_pdf` queries. **Two of the nine misses (rows 12 and 20) were rank-1 at
  the scoped step and were lost after inspection could not confirm them; both
  are long_pdf rows.** §3.2.
- **go/no-go** — #287 criterion 5's permitted "the fixture cannot, with the
  size that would" form is given; a numeric go/no-go is **not claimed**:
  `n=24`, one query = 4.2 points, the resolution floor is 3 queries (12.5), and
  a decision needs a fixture where one query is worth <1 point (≥100 queries).
  §6.
- **suite** — `2687 passed, 4 skipped` (§8.4 is the final run); `ruff check .`
  = **88** (equal to the base); arm-4 file `18 passed`.
- **`src/`** — `git diff --stat -- src/` empty; `git diff --stat -- src/`
  exit 0 with no output.
- **pinned payload digests** — the ten G0 payloads hash to their committed
  values (pasted in §8.4); G0 green at 24 artifacts. `arm4-run.json` and
  `arm4-trace.jsonl` were regenerated by the current runner (same retrieval
  outcomes, new attribution stage and summary fields); their new digests are
  the test constants.
- **limits respected** — no `src/` change; no pinned payload modified; no
  selector or taxonomy retune; no push and no PR; G0 not weakened (its pin set
  is unchanged, and the new arm-4 files are outputs, not baseline inputs).
- **stop-condition** — **not triggered.** The loop terminates
  deterministically (`max_calls` and the terminal widen; §1.2); attribution
  sums (§3.1); the discovery-stop configuration was built and run without a
  `src/` change. The answerability measurement needs no un-replayable model
  call because **it was not run** — the existing cache is replayed in CI, and
  arm 4's unmeasured cell is labelled rather than invented. No G0 pin was
  unpinned.

## 1. The loop, its terminators and its guards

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

### 1.2 Evidence that each terminator and guard binds

The full arm-4 test file passes (`18 passed`); these are the binding tests. The
stub values are printed by a validation-only script in `/tmp`, not committed.

| terminator / guard | armed at | live run | constructed evidence |
|---|---|---|---|
| **max_calls** | 6 per query | reached exactly on rows 20–21, never exceeded | a refine cycle that changes its document set every call stops with `stop_reason: "budget", cum_call: 6`; no trace line has `cum_call > 6` |
| **terminal widen** | step 6 is last | fired on rows 20–21 | `stop_reason: "widened", final_kind: "widen"`; the only step after the widen is the synthetic `deliver` line |
| **8,000-char budget** | 8,000 | **did not bind** (max final delivery 3,534) | a 100-char budget with a 120-char expected chunk: `final_rank: 1, delivery_hit: false, attribution: "delivery", final_delivery_chars: 0` |
| **no-progress** (guard) | any non-terminal retrieval equal to the previous set | **did not fire** | a refine that returns the scoped set stops at `cum_call: 5, stop_reason: "no_progress"`; with the rule disabled **and an unbounded refine iterator the CLI cannot supply**, the stub makes **51** refine calls and its own guard raises `RuntimeError: still looping after 50 refine calls` |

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

**The last case is a stub of an unbounded-refine variant, not the shipped
loop.** The shipped refine list is `[...][:1]`: at most **one** refine per
query, and the committed trace confirms max 1 refine/query (rows 7, 12, 20, 21,
25). `max_calls` and the terminal widen are the loop's real terminators; the
no-progress rule is a guard on a single step and cannot cycle here. The
51-refine run requires `refine_attempts=itertools.repeat(...)`, which no CLI
path can request. It is evidence that the guard works, not evidence about how
the shipped loop stops.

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

19 queries accept at the scoped step (2 calls). Three accept a refine (5
calls), but only **one is a hit** (row 7); rows 12 and 25 accept a
wrong-member refine and miss. One is accepted by a heading match (3 calls) —
and that one is a **false positive** (row 9: query "Supported configuration
field types" matches the FAQ heading "What models are supported?", so the loop
confirms a usage page for a config-guide question; the selected member was
already wrong). The confirm gate is a single-token heading overlap — a weak
accept gate, and the mirror of rows 12/20's false negative (§3.2). Two reach
the terminal widen (6 calls). There are **no abstentions**: the majority pick
always names a member, so the loop never falls back to unscoped before the
widen.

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
earlier. The attribution is `loop_loss` with detail
`scoped_rank1_replaced_by_refine`. The refine accepted a **different member's**
rank-1: `retention_policy.md` is `dom:ops@1`, while the selected scope was
`dom:usage@1`. The accept test never checks that the refined member equals the
selected one.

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

| # | stop | calls | insp | fetched | delivered | rank | selected | final scope | attribution |
|---:|---|---:|---:|---:|---:|---:|---|---|---|
| 1 | accepted | 2 | 0 | 2540 | 1170 | 1 | `dom:reference@1` | `dom:reference@1` | — |
| 2 | accepted | 2 | 0 | 3397 | 1069 | 1 | `dom:reference@1` | `dom:reference@1` | — |
| 3 | accepted | 2 | 0 | 3771 | 1536 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 4 | accepted | 2 | 0 | 1633 | 362 | — | `dom:ops@1` | `dom:ops@1` | scope_selection |
| 5 | accepted | 2 | 0 | 5566 | 3534 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 6 | accepted | 2 | 0 | 7186 | 3055 | — | `dom:usage@1` | `dom:usage@1` | scope_selection |
| 7 | accepted_refine | 5 | 2 | 8682 | 1806 | 1 | `dom:usage@1` | `dom:ops@1` | — |
| 8 | accepted | 2 | 0 | 3944 | 1561 | — | `dom:usage@1` | `dom:usage@1` | scope_selection |
| 9 | inspection_confirmed | 3 | 1 | 6385 | 3186 | — | `dom:usage@1` | `dom:usage@1` | scope_selection |
| 10 | accepted | 2 | 0 | 5026 | 1784 | 1 | `dom:ops@1` | `dom:ops@1` | — |
| 11 | accepted | 2 | 0 | 4509 | 2289 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 12 | accepted_refine | 5 | 2 | 8097 | 855 | — | `dom:usage@1` | `dom:ops@1` | loop_loss (scoped rank1 → refine) |
| 13 | accepted | 2 | 0 | 7161 | 3368 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 14 | accepted | 2 | 0 | 4406 | 2166 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 15 | accepted | 2 | 0 | 4993 | 2392 | 2 | `dom:usage@1` | `dom:usage@1` | retrieval (scoped rank>1) |
| 16 | accepted | 2 | 0 | 6653 | 3369 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 17 | accepted | 2 | 0 | 4415 | 1917 | 1 | `dom:ops@1` | `dom:ops@1` | — |
| 18 | accepted | 2 | 0 | 5169 | 2166 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 19 | accepted | 2 | 0 | 2791 | 1885 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 20 | widened | 6 | 2 | 11107 | 2721 | 2 | `dom:usage@1` | unscoped | loop_loss (scoped rank1 → widen) |
| 21 | widened | 6 | 2 | 7245 | 1199 | 1 | `dom:usage@1` | unscoped | — |
| 22 | accepted | 2 | 0 | 1957 | 909 | 1 | `dom:usage@1` | `dom:usage@1` | — |
| 23 | accepted | 2 | 0 | 3126 | 1334 | — | `dom:reference@1` | `dom:reference@1` | scope_selection |
| 24 | accepted | 2 | 0 | 2561 | 1237 | 1 | `dom:reference@1` | `dom:reference@1` | — |
| 25 | accepted_refine | 5 | 2 | 6349 | 768 | — | `dom:ops@1` | `dom:usage@1` | retrieval (scoped rank>1) |

## 3. Failure attribution

### 3.1 The stage table, and the sum

The six stages are the plan's five plus **loop_loss**, added by the review to
separate a correct scoped rank-1 the loop threw away from a ranking failure. A
miss is a query where the final delivered retrieval does not have the expected
file at rank 1 with its text inside the delivery budget. The stage is chosen
once, first match wins:

1. **discovery** — the discovery step's documents do not contain the expected
   file.
2. **scope selection** — the loop delivered a scoped/refine retrieval whose
   selected member is not the expected file's member.
3. **loop_loss** — the selected member was the expected member and the scoped
   step returned the expected file at rank 1, but the loop's own refine or
   widen replaced it (rows 12, 20).
4. **delivery** — the expected file was rank 1 but its chunk did not fit the
   delivery budget (truncation).
5. **retrieval** — otherwise: the selected scope was right (or the final step
   was the unscoped widen) and the expected file was not rank 1 in the final
   retrieval.
6. **answering** — the answerer had the text and got it wrong. **Not measured**
   (no answerer; §4).

| stage | count | rows |
|---|---:|---|
| discovery | 0 | — (structurally unexercised; §3.3) |
| scope selection | 5 | 4, 6, 8, 9, 23 |
| loop loss | 2 | 12, 20 |
| retrieval | 2 | 15, 25 |
| delivery | 0 | — (budget did not bind; §1.2) |
| answering | 0 | — (not measured) |
| **sum** | **9** | **= the 9 misses** |

The attribution sum is therefore **5 scope selection + 2 loop loss + 2
retrieval = 9**, and every per-query record carries the stage plus an
`attribution_detail` (`selected_member_mismatch`,
`scoped_rank1_replaced_by_refine`, `scoped_rank1_replaced_by_widen`,
`scoped_rank_gt1`).

The 2×2 the plan asked for, **recomputed on the member that produced the
delivered retrieval** rather than the initial pick (`matrix_member` in the
payload):

| | rank 1 | rank > 1 or none |
|---|---:|---:|
| **member correct** (18) | 16 | 2 (rows 15, 20) |
| **member wrong** (7) | 0 | 7 (rows 4, 6, 8, 9, 12, 23, 25) |

**What changes from the initial-pick 2×2 (19/6 to 18/7):** row 7 moves from
member-wrong/rank-1 to member-correct/rank-1 because its rescue refine
delivered the expected member; rows 12 and 25 move from member-correct to
member-wrong because their accepting refine delivered a different member
(`retention_policy.md` from `ops`; `faq.md` from `usage`). Rows 20–21 end in
the terminal unscoped widen, which has no member; their member cell is the
loop's selected scope (correct), and row 20's delivered rank-1 is
`troubleshooting.md` (`ops`) at rank 2 — its miss is the widen's rank, not a
wrong scope. The cells no longer map one-to-one onto the stage table: the
stage table is attribution, the 2×2 is the scope-vs-rank cross-tab. The sum is
still 9 (**2 member-correct/rank>1 misses + 7 member-wrong/rank>1 misses**).

### 3.2 The loop-loss misses, the protected/unprotected distinction, and the PDF blind spot

Rows 12 and 20 are not ranking failures. Their scoped step returned the
expected `long_pdf.pdf` at rank 1 (`scoped_rank1_is_expected: true`); the loop
did not accept it — document margins 0.010 and 0.028, below the 0.05 floor —
inspected it, got `structured=false` (`heading_overlap: []`), and then
**replaced a correct answer with a refine (row 12) or a widen (row 20)**. They
are the `loop_loss` stage, not `retrieval`: the plan defines retrieval as the
expected document **not** being rank 1 in the scoped step, which is false for
both.

The remaining retrieval count is 2 (rows 15, 25), where the final retrieval
genuinely did not rank the expected document first:

- row 15's scoped search returned `faq.md` at rank 1 and `long_pdf.pdf` at
  rank 2;
- row 25's scoped search returned `config_guide.md` at rank 1 and
  `retention_policy.md` at rank 2, and its later refine delivered `faq.md`.

**Protected vs unprotected.** `accepted`, `accepted_refine` and
`inspection_confirmed` are protected by `StopLoop`: once one fires, no later
step can overwrite `best_results`. An **unconfirmable-but-ranked** answer —
`scoped_rank1_is_expected` true, margin below the floor, `structured=false` —
has no such protection. The refine overwrites `best_results` unconditionally
and accepts **any member's** rank-1 that is a discovery candidate with margin
≥ the floor (the refine loop in `tools/run_navigation.py`'s `run_query`). That
is the design defect at the centre of the arm: the loop can throw away a
correct rank-1 because inspection could not confirm it, and then accept a
wrong-member answer. The fix is to keep the best-so-far (a scoped rank-1 hit
survives unless a later step returns the expected at rank 1) and/or refuse a
refine result from a member other than the selected one; this arm measures the
defect, it does not fix it.

The same gate fails in the other direction: row 9's `inspection_confirmed`
rests on a single-token heading overlap, `heading_overlap=['supported']`, and
confirms the FAQ page for a config-guide question. A one-token overlap is a
weak accept gate — the mirror of rows 12/20's false negative.

**PDF blind spot, quantified.** `long_pdf.pdf` holds **9 of 25** answers (36%).
The inspection-confirm path fires for **0 of those 9 queries**: rows 12 and 20
are the only `long_pdf` rows that reach inspection, and both return
`structured=false` with an empty heading overlap; the other seven accept at the
scoped step or miss by rank. Inspection is therefore blind on **36% of the
fixture's answers**, and its only firing in the whole run was row 9's
single-token false positive. The 2 of 9 misses that are its blind spot are
rows 12 and 20.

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
| arm 4, 1-call discovery-stop hybrid (oracle-assisted) | not measured; upper bound 1.000 | **1.84** (46/25) | **≤ 0.543** | C MEASURED; A NOT MEASURED |

Arm 4's measured cost distribution: `2: 19, 3: 1, 5: 3, 6: 2`; **minimum 2
calls on every query** in the committed run. The one configuration the plan
names — a cheaper arm at equal answerability, stopping at 1 call where
discovery already ranks the answer first — **was built and run**, not declared
absent. `--discovery-stop` produces `hit@1 = 0.800` (20/25) at **1.84
calls/query (46/25)**: 15 one-call stops (`1: 15, 2: 6, 3: 1, 5: 2, 6: 1`) plus
the loop's 31 calls on the other 10 rows. It is **oracle-assisted**: it uses
`expect` to choose the stop rows, so it is the ceiling of a policy with that
information, not a shippable online policy.

Its `A/C` against the threshold: at `C = 1.84`, even `A = 1.000` gives
`1 / 1.84 = 0.543 < 0.958`. The win rule needs `A ≥ 1.84 × 0.958 = 1.763`,
which exceeds 1.000 and is impossible. **The cheapest configuration the plan
designated still fails the pre-registered rule.** The committed loop is not
the cheapest point the loop admits, but the cheaper point does not pass
either; the verdict "no" is not an artifact of leaving the configuration
unexamined.

### 4.4 The verdict, carried verbatim and applied

> **"No configuration of the iterative loop can pay for itself on this
> fixture. The unscoped pipeline already answers 23 of 24 queries, leaving 4.2
> points of headroom, and arm 4 costs 2–6× the calls. The correct conclusion is
> that answerability cannot buy navigation here — not that navigation is
> ineffective; this fixture has no answerability headroom to measure it with."**

The arithmetic with the measured cost: `0.958 × 2.72 = 2.605 > 1.000`, so even
a perfect answerer could not reach the unscoped efficiency at this arm's cost.
At the observed minimum `C = 2`, the requirement is `1.916`; at the observed
maximum `C = 6`, it is `5.748`. **Every `C` observed in the committed arm is
≥ 2, so the verdict is "no" by arithmetic whatever `A_arm4` turns out to be.**
The 0.0-margin sensitivity (`C = 2.12`) requires `A ≥ 2.031`, also impossible;
the 1-call discovery-stop hybrid (`C = 1.84`) requires `A ≥ 1.763`, also
impossible.

The verdict is **no**, and it is not a measurement of arm 4's answerability:
it is the pre-registered consequence of the baseline's 4.2-point headroom and
the loop's ≥2× call cost.

### 4.5 What the arm's retrieval number does and does not say

Arm 4's `hit@1 = 0.640` is **+0.080 over unscoped** (16 vs 14 queries) and
**−0.160 below arm 3** (0.800) and **−0.280 below the oracle** (0.920). It is a
retrieval number, not an answerability number. On the 18 rows whose delivered
retrieval came from the expected member it reaches 16/18 = 0.889, while the
oracle on those same 18 rows is 17/18 = 0.944 — the one-row gap is row 20, the
widen that placed the expected file at rank 2. On the 7 member-wrong rows it
hits 0. The 0.0-margin sensitivity reaches 17/25 = 0.680 at `C = 2.12`; it
fixes rows 12 and 20 but loses row 7 to a wrong near-tie acceptance, a net +1.

**The arm-3-vs-arm-4 comparison is confounded by a selector swap.** Arm 3 used
the lexical cue selector (`select_scope`); arm 4 replaced it with the plan's
count rule (the member holding the most discovered candidates). The two
selectors disagree on **13 rows**. On the six rows the count rule decided and
got wrong — **4, 6, 7, 8, 9, 23** — arm 3's selector chose the correct member
on all six; row 7 is rescued by the refine, the other five are the
scope-selection misses. Conversely, on the six rows where arm 3 abstained
(3, 12, 15, 16, 22, 24), the count rule chose the correct member, and on row 5
the cue selector chose `dom:reference@1` while the count rule chose
`dom:usage@1`, the correct member. Arm 4's `0.640` is therefore **depressed by
replacing a selector that was right on the five scope-miss rows**, and the
`0.640`-vs-`0.800` gap is **not evidence that the query-side cue signal
failed** — it is confounded by the selector swap. A clean comparison would run
arm 3's selector inside arm 4's loop.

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

## 6. The go/no-go: the permitted "fixture cannot" form, not a numeric claim

#287 criterion 5 asks for "a go/no-go the data can carry". This report gives
criterion 5's permitted "the fixture cannot, with the size that would" form; it
does **not** claim a numeric go/no-go. The fixture cannot carry one:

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
  identical traces after dropping `latency_ms` and identical `aggregate` /
  `per_query` summaries (the reproducibility check is in §8.3); the payload's
  `provenance.trace_sha256` differs only because it hashes `latency_ms`.
- The two real terminators (`max_calls`, terminal widen) and the two guards
  (character budget, no-progress) are enforced, each with a passing test. The
  no-progress "forever" case is a stub of an unbounded-refine variant the CLI
  cannot request; it does not describe the shipped loop.
- The trace carries the cumulative counters and every one of the 9 misses is
  attributed to exactly one stage; the stage counts (5 scope selection + 2 loop
  loss + 2 retrieval) sum to 9.
- Arm 4's measured `hit@1` is 0.640 at 2.72 calls/query, +2 queries over the
  inherited unscoped 0.560, at 2.72× the calls.
- The 1-call discovery-stop hybrid measures 0.800 at 1.84 calls/query
  (oracle-assisted) and still fails the win rule (`A/C ≤ 0.543 < 0.958`).
- The pre-committed verdict is **no**, by arithmetic, for every observed
  `C ≥ 2` and for the discovery-stop hybrid at `C = 1.84`, independent of the
  unmeasured `A_arm4`.

**May not claim:**

- That arm 4's answerability is 0.958, or that it improves or worsens it. It
  is unmeasured.
- That the iterative loop is ineffective in general, or effective. The fixture
  has 4.2 points of answerability headroom; the test cannot resolve a
  navigation effect.
- That discovery works. It was unexercised (`R@5 = 1.000`).
- That the PDF is handled. `long_pdf.pdf` returns `structured=false`; the
  inspection-confirm path fires for 0 of its 9 queries and inspection is blind
  on 36% of the fixture's answers.
- That `0.640` vs `0.800` isolates the query-side cue signal. The selector swap
  confounds it: arm 3's cue selector was right on the five count-rule
  scope-miss rows, and arm 4 replaced it with the count rule (§4.5).
- That the 8,000-char budget or the no-progress rule **fired in the live run**.
  They did not; they are proven by constructed tests.
- That this is a numeric go/no-go. Criterion 5's permitted "fixture cannot +
  size" form is given; no numeric claim is made (§6).

## 8. Reproduction and verification

### 8.1 The live run

```
PYTHONPATH=src /home/vpsusr/.openclaw/workspace/repos/guaipeca/.venv/bin/python tools/run_navigation.py \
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
attribution: {'discovery': 0, 'scope_selection': 5, 'loop_loss': 2, 'retrieval': 2, 'delivery': 0, 'answering': 0, 'sum': 9, ...}
```

The project venv is used because the system `python3` lacks `faiss`/`numpy`;
`PYTHONPATH=src` makes the worktree's code win over the venv's installed copy.
The runner installs `benchmarks/scope-runs/domains.override.yaml` under the
data dir because the taxonomy alone assigns no document; `--no-override` skips
it and leaves scoped searches empty. Run from the repository root: the
fixture's corpus path is relative and the override's keys are the same
relative paths.

### 8.2 The 1-call discovery-stop run

```
PYTHONPATH=src /home/vpsusr/.openclaw/workspace/repos/guaipeca/.venv/bin/python tools/run_navigation.py \
  --config benchmarks/fixture/config.yaml \
  --queries benchmarks/fixture/golden.yaml \
  --corpus benchmark-docs \
  --data-dir /tmp/arm4-discovery-stop-data --reindex --scrub \
  --discovery-stop \
  --out-jsonl benchmarks/scope-runs/arm4-discovery-stop-trace.jsonl \
  --out-json benchmarks/scope-runs/arm4-discovery-stop.json
```

Output:

```
n=25 hit@1=0.8 (20/25) misses=5 calls mean=1.84 inspections mean=0.28 cum_chars mean=3679.32 delivered mean=2151.28
stop reasons: {'accepted': 6, 'discovery_stop': 15, 'inspection_confirmed': 1, 'accepted_refine': 2, 'widened': 1}
attribution: {'discovery': 0, 'scope_selection': 1, 'loop_loss': 2, 'retrieval': 2, 'delivery': 0, 'answering': 0, 'sum': 5, ...}
```

The 15 `discovery_stop` rows are 3, 4, 6, 7, 8, 13, 14, 16, 17, 18, 19, 21,
22, 23, 24; the histogram is `1: 15, 2: 6, 3: 1, 5: 2, 6: 1` (46 calls). The
policy uses `expect` to decide where to stop, which is why it is labelled
oracle-assisted. Its `A/C` against the threshold is `≤ 1/1.84 = 0.543 <
0.958`; the rule needs `A ≥ 1.763`, above the 1.000 ceiling.

### 8.3 Reproducibility

A second run on a fresh `--data-dir` (`/tmp/arm4-run-data2`) gives:

```
trace equal after latency drop: True 118 118
aggregate equal: True
per_query equal: True
```

The trace's `latency_ms` is the only field that differs; `provenance.trace_sha256`
also differs because it hashes the raw trace including `latency_ms`.
`generated_at` is scrubbed from the committed summary.

### 8.4 The suite, lint, `src/`, and the pins

Run with the §8.1 venv on `PATH` and `PYTHONPATH=src` (the system interpreter
lacks `faiss`/`numpy`):

```
$ python3 -m pytest -q -p no:cacheprovider
2687 passed, 4 skipped in 165.61s (0:02:45)

$ python3 -m pytest tests/test_arm4_navigation.py -v
18 passed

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
  returns `structured=false`; the inspection-confirm path fires for 0 of those
  9 queries, so inspection is blind on 36% of the fixture's answers.
- **The margin floor and tie-break are choices the plan leaves open.** Their
  sensitivity is published (§5); the committed values were fixed before the
  committed run, and the 0.0-margin variant is reported, not substituted.
- **The discovery-stop hybrid is oracle-assisted.** It uses the golden set's
  `expect` list to choose the stop rows; it is an upper bound on a policy with
  that information, not an online policy that can ship.
- **The 2×2's member cell for the terminal widen rows (20–21) is the selected
  scope**, because the unscoped widen has no member. Row 20's delivered rank-1
  is `troubleshooting.md` (`ops`) at rank 2; the table calls its scope correct
  and its rank wrong, which is what happened (§3.1).
- **Arm 4's `A` is bounded, not observed.** The table says `≤ 1.000` because
  answerability cannot exceed 1; that bound is what makes the verdict
  arithmetic rather than empirical.

## 10. What changed

The arm's files, changed in this phase:

- `tools/run_navigation.py` — the runner (loop, trace, summary, CLI), now with
  `--discovery-stop`, the `loop_loss` attribution stage, and the
  delivered-member/2×2 fields.
- `tests/test_arm4_navigation.py` — 18 tests: the terminators and guards
  (including the unbounded-refine stub), the discovery-stop policy, loop loss,
  the trace counters, the attribution sum, the delivered-member 2×2, the
  committed-run pin and checks, and the 3-query CI smoke subset through
  `_handle_tool_call`.
- `benchmarks/scope-runs/arm4-trace.jsonl` — regenerated; 118 step records, the
  same retrieval steps as the first run (only `latency_ms` differs).
- `benchmarks/scope-runs/arm4-run.json` — regenerated; adds the `loop_loss`
  attribution and the delivered-member fields, same `hit@1` and cost.
- `benchmarks/scope-runs/arm4-discovery-stop-trace.jsonl` and
  `arm4-discovery-stop.json` — **new** payloads for the 1-call configuration.
- `benchmarks/scope-runs/report-arm4.md` — this report.

`src/` is untouched. The ten G0 payloads are untouched (G0 green at 24
artifacts). The arm-3 report and its verified artifacts are untouched.
