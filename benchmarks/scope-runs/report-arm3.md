# Arm 3 — agent-selected scope (#287)

Phase: `implement`. Branch `feat/287-agent-selected-scope`, from
`feat/269-domain-scope-arm` @ `0aca487ea74ac2adb93bd99fa3ea0ce2955149b1`.
Every number below is pasted from a command run in this phase; the commands are
in §8. `src/` is untouched (`git diff --stat 0aca487 -- src/` is empty).

**Headline: arm 3 measures `hit@1 = 0.800` (20/25).** The plan's arithmetic
bound was `0.840` and the measurement lands **below** it, for one row: row 5,
where the plan used the oracle's rank as a proxy and the true scoped search
returns nothing. §5 names the rows.

---

## 1. The baseline guard — T1 pins and the T2 gate (G0)

### 1.1 What is pinned

`tests/test_scope_baseline_pins.py` pins the `sha256` of fifteen artifacts —
the ten committed payloads (including the dense cross-check), `golden.yaml`,
`golden-domains.yaml`, `domains.yaml`, `domains.rationale.yaml` and the
deployment override — and asserts the `#286` report's four published digests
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
every other arm's — the questions did not move.

The ten payloads are unchanged (`git diff --stat 0aca487 -- benchmarks/` is
empty; arm 3 wrote new files only).

### 1.2 G0 green on the committed tree

```
$ python3 tools/check_baseline.py
G0: 15 artifacts match, 0 differences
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
G0: 15 artifacts match, 0 differences
exit=0
```

`tests/test_scope_baseline_pins.py` drives the same red on a temp tree
(`test_g0_fires_on_a_flipped_hit_at_1`), plus a digest-only change
(`…_on_a_digest_only_change`) and a missing artifact
(`…_refuses_a_missing_artifact`). G0 is *seen* to close, not asserted to.

### 1.4 What the gate is not

G0 proves the baseline payloads and fixture inputs are byte-identical and still
carry the published metrics. It does **not** prove the harness reproduces them
— that is T9's unscoped regeneration, not this phase. Reported as such.

---

## 2. The selector and its refusal (T5)

`tools/select_scope.py` reads the query text and `domains.rationale.yaml`'s
`cue` and `reason` strings, and nothing else. It exits **1** and writes nothing
when handed a row carrying `expect:`, a `domains:` key, or a member
description.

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

---

## 3. The plan's 23/25, measured

Measured with the committed selector over the 25 queries, ground truth joined
*after* selection to label correctness:

| weighting | correct | wrong | abstained |
|---|---:|---:|---:|
| **A `cue×3 + reason×1` (the arm)** | **18** | 1 | 6 |
| B `cue` only | 18 | 1 | 6 |
| C `reason` only | 7 | 3 | 15 |
| D `cue×1 + reason×1` | 16 | 2 | 7 |

**I did not get 23/25. I get 18/25.** The plan recorded 23/25 for this
weighting (§3.2) and says in its own words that figure "came from a reading, not
a harness run". The difference is **five rows the plan expected to select and
that abstain here**: 3, 12, 15, 16, 24.

The cause is visible in the cue text, not in the selector: those five queries
share **no token** with any document's `cue` column.

| row | query | cue vocabulary (whole column) |
|---:|---|---|
| 3 | "What is the EnablePelimNewLogic setting" | `faq.md`: "can I, how do I, what happens if" |
| 12 | "What triggers a partial rebuild from the last known good snapshot" | `long_pdf.pdf`: "installer, re-index, escalation contact, parameter defaults table" |
| 15 | "Periodic re-indexing recommendation" | same |
| 16 | "command line operations and YAML syntax" | same |
| 24 | "Can switching off the old routing behaviour be reversed later" | `api_reference.md`: "function name, flag name, error code, parameter default" |

Row 22 abstained on the margin rule (a tie at score 3), which the plan also
predicted. So: **6 abstentions, not 5**, and the plan's "22–23 of 25" is
`18/25` on this corpus with this tokeniser. I did not re-tune the cue column or
the weighting (both forbidden by the brief); the discrepancy is reported, not
smoothed.

---

## 4. Arm 3's runs

Variant A is the arm. B and D are published because the plan publishes all four;
C needs no retrieval (7/25 correct, 15 abstentions — its near-zero is
reproduced, so the arm is not measuring "labels alone").

Scratch data dir `/tmp/dev287-run/data`, rebuilt with `--reindex` from the
fixture corpus with `domains.override.yaml` present. **The oracle reproduces
exactly on it** (`0.920 | 0.960 | 0.970 | 1.000`), which is what says the
environment matches `#286`'s.

| variant | hit@1 | MRR@10 | NDCG@10 | R@5 | payload |
|---|---:|---:|---:|---:|---|
| unscoped (bound) | 0.560 | 0.750 | 0.814 | 1.000 | `unscoped.json` |
| **arm 3 A** | **0.800** | 0.870 | 0.893 | 0.960 | `arm3-A.json` |
| arm 3 B | 0.800 | 0.870 | 0.893 | 0.960 | `arm3-B.json` |
| arm 3 D | 0.760 | 0.830 | 0.853 | 0.920 | `arm3-D.json` |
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

**Neither proxy row contributes a rank-1 to arm 3 any more.** Row 5 is a miss;
row 22 is an abstention whose rank-1 comes from the unscoped search, not from
the selector's pick. So the measurement contains **zero proxy cells**: of the
20 rank-1 rows, **17** are rows the selector got right (1, 2, 4, 6–11, 13, 14,
17–21, 23), **3** are abstentions that landed rank 1 under the unscoped search
(rows 3, 16, 22 — §6), and none comes from a confidently wrong scope. The number is a measurement, not
a bound with an assumption inside it.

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

Four of the six land exactly where the unscoped arm puts them (3, 16 rank 1;
12, 24 rank 2) and one (15) at rank 4. **No abstention is scored as a scope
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

- **`hit@1 | member-correct = 17/18 = 0.944`** — it does **not** equal the
  oracle's `0.920`: exactly one row the selector got right (row 25) fails to
  reach rank 1, so the conditional number sits one row (`0.056`) above the
  oracle's headline rather than at it, and it is a share of 18 rows, not 25. The
  plan's falsifier needs `0.920` on **all** member-correct rows; 17 of 18 is
  not that. Variant C (labels alone) is `7/25`, nothing like `0.920`, so the arm
  is not measuring the trivially easy selector.
- **The one retrieval miss on a correct member is row 25**: scoped to `ops`,
  `retention_policy.md` lands rank 2, exactly as it does under the oracle. That
  is `#286`'s co-domained-competitor miss mode, not a scope failure.
- **Zero rows are "scope selection was wrong, but the answer survived it."**
  The only wrong pick (row 5) lost the answer outright.

---

## 8. What may and may not be claimed

- **May claim:** on this fixture, a deterministic lexical selector over the
  shipped `cue`/`reason` columns scopes 19 of 25 queries, gets the member right
  on 18, and lands `hit@1 = 0.800` against `0.560` unscoped — i.e. **+0.240
  absolute from query-side scope selection alone**, with no model in the loop,
  reproducible byte-for-byte.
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

## 9. Limits respected

- `src/` unchanged. `git diff --stat 0aca487 -- src/` → empty.
- The ten committed payloads, `oracle.json`, `golden.yaml`, `golden-domains.yaml`,
  `domains.yaml`, `domains.rationale.yaml` and the override: unchanged
  (`git diff --stat 0aca487 -- benchmarks/` → empty). Arm 3 wrote six new files.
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

```
2646 passed, 4 skipped in 164.16s
```

Branch baseline was `2595 passed, 4 skipped`; the 51 new tests are
`test_scope_baseline_pins.py` (24), `test_select_scope.py` (14) and
`test_arm3_plan.py` (13). `ruff check .` → `Found 88 errors`, equal to the
branch base.
