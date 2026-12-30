# Domain-scope arm — #269 report (domain leg only)

**Branch** `feat/269-domain-scope-arm`, **base** `ef92f0a131c516c5fb8df51b5be4d0d625f43c62`.
**Scope** Domain leg only. No target leg, no `src/guaipeca/` change, no bm25 scoping.
**Generated** 2026-12-30.

The arm is a **rank** experiment, not a recall experiment. The unscoped hybrid
already returns every expected file in its top 5; the domain filter reorders a
complete candidate set. The number below is a ceiling under an authored
partition, and its value is the bracket around it.

## 0. The bracket, first

All main-bracket runs: `--modes hybrid --cutoffs 5,10`, config
`/tmp/pl269impl/config.yaml` (a copy of `benchmarks/fixture/config.yaml` whose
only semantic difference is `indexing.data_dir`), one index generation
`gen-20261230t015539-281320-7c8d`, model `all-MiniLM-L6-v2` (384d), budget 8000.
The degenerate and sensitivity controls each use their own index generation,
named in §7. Every number is from the named JSON (`reports[0].metrics`).

| arm | partition | hit@1 | MRR@10 | NDCG@10 | R@5 | R@budget |
|---|---|---:|---:|---:|---:|---:|
| unscoped | none | **0.560** | 0.750 | 0.814 | **1.000** | 1.000 |
| oracle (the arm) | 3-way usage/reference/ops | **0.920** | 0.960 | 0.970 | **1.000** | 1.000 |
| wrong domain: `dom:ops@1` | forced every row | **0.280** | 0.300 | 0.305 | 0.320 | 0.320 |
| wrong domain: `dom:reference@1` | forced every row | **0.160** | 0.160 | 0.160 | 0.160 | 0.160 |
| wrong domain: `dom:usage@1` | forced every row | **0.480** | 0.500 | 0.505 | 0.520 | 0.520 |
| degenerate (one member) | all 8 documents in `dom:all@1` | **0.560** | 0.750 | 0.814 | **1.000** | 1.000 |
| sensitivity: 2-way docs/ops | broader 2-way partition | **0.760** | 0.867 | 0.901 | 1.000 | 1.000 |
| sensitivity: changelog→usage | one assignment moved | **0.920** | 0.953 | 0.965 | 1.000 | 1.000 |

**Partition identity beside the headline:** taxonomy
`sha256:b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d`
(version 1); deployment override
`sha256:d3fae42d05975266de627eac73e667b85f86d221cc4a19bebd3d728d17142350`.
The oracle number is 23/25 = 0.920, and its scoped ranks sum to 27
(23 rows at rank 1, 2 rows at rank 2). The 2-way sensitivity gives 19/25 =
0.760; the changelog move keeps 23/25 = 0.920 but lowers MRR/NDCG.

The degenerate control is exactly the unscoped run: **0 of 25** per-row
`top_files` lists differ, and every macro is equal. The filter was doing no work
when the partition could not exclude anything, which is the wiring proof.

**G3 is implemented, not prose** (§8). It refuses to print a headline when every
scored row's scope keeps exactly one in-scope document — the target leg's
tautology at document grain. The oracle partition keeps 2–3 documents in every
row (histogram in §8), so the 0.920 above passes; an 8-member partition with one
document per member is refused with exit 1 and no JSON.

## 1. T1 — taxonomy

`benchmarks/fixture/domains.yaml` (version 1; 3 non-reserved members + the
reserved `dom:unknown@1`). It is accepted by `guaipeca.domains.load_taxonomy`:

```
$ PYTHONPATH=src python -c "from guaipeca import domains; t=domains.load_taxonomy('benchmarks/fixture/domains.yaml'); print(t.version, sorted(t.ids))"
1 ['dom:ops@1', 'dom:reference@1', 'dom:unknown@1', 'dom:usage@1']
```

Verbatim:

```yaml
# Deployment taxonomy for the benchmark fixture (#269).
#
# A domain is a query-side category: the member an agent could pick from the
# query alone, before it has seen a result. Each non-reserved member carries a
# positive membership rule; none is defined as "everything else". The reserved
# dom:unknown@1 is the report for documents with no stored assignment and may
# not be named by an override.
taxonomy_version: 1
domains:
  - id: dom:usage@1
    label: Usage and administration
    description: >-
      Documents a reader consults to use or run the product: the overview, the
      FAQ, and the system administration manual. Positive rule: the document
      explains what the product is, answers a how-do-I question, or walks an
      administrator through installing, operating or maintaining it.
  - id: dom:reference@1
    label: API and release reference
    description: >-
      Documents a reader consults for exact names, signatures, error codes, or
      version history: the API reference and the changelog. Positive rule: the
      document is a lookup surface for the programmatic API or a record of what
      changed between releases.
  - id: dom:ops@1
    label: Server operations and policy
    description: >-
      Documents a reader consults to configure, diagnose, or govern a running
      deployment: the configuration guide, the troubleshooting guide, and the
      data retention policy. Positive rule: the document states a server
      parameter, a diagnostic step, or an operational policy.
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
```

`sha256: b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d`.

**Feature-flip check (executed).** A taxonomy beside `config.yaml` turns domain
assignment on for that corpus (`domains.taxonomy_path_for`). The full test suite
was run with the file committed in that position:

```
$ TMPDIR=/tmp/pl269t PYTHONPATH=$PWD/src:$PWD/tests python -m pytest -q -p no:cacheprovider tests
2549 passed, 4 skipped in 147.64s
```

(The final run after the new tests were added is in §11; it is 2582 passed,
4 skipped.) No test changed verdict, so the taxonomy stays beside
`benchmarks/fixture/config.yaml` and no scratch-config fallback is used. A
taxonomy alone assigns nothing: without an override file, a document gets no
stored `domains` list; the only record change is an `assignment_fingerprint`
for the skip branch. The end-to-end fixture test, which indexes and searches the
corpus, still matches its recorded numbers.

## 2. T2 — rationale file and the CI test

`benchmarks/fixture/domains.rationale.yaml` is the reviewable partition:
8/8 corpus documents, corpus-relative paths, the domain, the reason, the
query-side cue, the defensible alternative and why it lost.
`sha256: 436f0432003a7370c120271e3f235d2da7a094d4bcc8deea3ee954b11c621d17`.

Inverse map:

| member | documents |
|---|---|
| `dom:usage@1` | `faq.md`, `long_pdf.pdf`, `overview.md` |
| `dom:reference@1` | `api_reference.md`, `changelog.md` |
| `dom:ops@1` | `config_guide.md`, `retention_policy.md`, `troubleshooting.md` |
| `dom:unknown@1` | none (reserved; 0 stored) |

The new test `tests/test_domains_fixture.py` asserts exactly 8 entries matching
`benchmarks/fixture/corpus`; no absolute paths; no duplicates; every id a
non-reserved member of `domains.yaml`; every member used by at least one
document; `reason`, `cue`, `rejected_because` non-empty; `alternative` present
for the 7 documents that have one and `null` only for the forced
`retention_policy.md`; and every row of the scoped golden set equals the
rationale's assignment for its expected file. Verbatim file:

```yaml
schema:
  taxonomy_version: 1
  corpus: benchmark-docs
documents:
  api_reference.md:
    domains: [dom:reference@1]
    reason: >-
      Reference for the public functions, flags and error codes: exact names,
      signatures and values, no procedure.
    cue: "function name, flag name, error code, parameter default"
    alternative: dom:ops@1
    rejected_because: >-
      The ops member is about running the deployment; this file documents the
      callable surface, so a query naming E_RESTORE_77 or EnablePelimNewLogic
      points here.
  changelog.md:
    domains: [dom:reference@1]
    reason: >-
      Release history: what changed in each version of the product and its API.
    cue: "version, release, added, fixed, changed"
    alternative: dom:usage@1
    rejected_because: >-
      A changelog is not a how-to; a query asking what changed in 1.2.0 is
      answered by release records, and grouping it with the manual would hide
      that lookup.
  config_guide.md:
    domains: [dom:ops@1]
    reason: >-
      Server parameter tables and field types: the values an operator sets and
      the limits the server enforces.
    cue: "default port, worker count, request body limit, accepted field types"
    alternative: dom:reference@1
    rejected_because: >-
      It is a table, but it configures a running server rather than describing
      the API; the operational intent is the one a query uses.
  faq.md:
    domains: [dom:usage@1]
    reason: >-
      Question-and-answer guidance for using the product: supported models,
      disabling BM25, retention of indexed documents, the migration flag.
    cue: "can I, how do I, what happens if"
    alternative: dom:ops@1
    rejected_because: >-
      The FAQ answers user questions rather than stating server policy or
      diagnostics; only one of its answers is policy-adjacent.
  long_pdf.pdf:
    domains: [dom:usage@1]
    reason: >-
      System administration manual: install, configure, operate, maintain and
      troubleshoot the platform, written as a guided manual.
    cue: "installer, re-index, escalation contact, parameter defaults table"
    alternative: dom:ops@1
    rejected_because: >-
      It overlaps operations, but its chapters are a guided manual for an
      administrator, read as a whole; the overview and FAQ are the same
      reader's entry points.
  overview.md:
    domains: [dom:usage@1]
    reason: >-
      Product overview and architecture: what the system is and the three
      stages a document passes through.
    cue: "what is, architecture, phases, pipeline, quick start"
    alternative: dom:reference@1
    rejected_because: >-
      It explains concepts rather than listing exact values; a query about the
      three-stage pipeline is answered by prose, not a table.
  retention_policy.md:
    domains: [dom:ops@1]
    reason: >-
      Data retention periods and the restoration procedure: an operational
      policy for indexed corpora and their metadata.
    cue: "how long kept, retention period, restoration, search logs"
    alternative: null
    rejected_because: >-
      Forced: the document contains only policy and recovery content; no other
      member's positive rule admits it.
  troubleshooting.md:
    domains: [dom:ops@1]
    reason: >-
      Diagnostic steps for common operating problems and the escalation path.
    cue: "slow search, high memory, missing results, escalation"
    alternative: dom:usage@1
    rejected_because: >-
      It is a diagnostic runbook for a running deployment, not a user how-to;
      the ops rule names diagnostic steps.
```

The new tests (T2 fixture checks and T4/T5/T6 harness checks):

```
$ pytest -q -p no:cacheprovider tests/test_domains_fixture.py tests/test_eval_scope.py
33 passed
```

## 3. T3 — deployment override, index and coverage

The override is deployment data and cannot live in the repository (its keys
are compared verbatim to scanned paths). It was projected from the committed
rationale by a validation-only snippet in the run folder. The projection
refuses a document-set mismatch, an absolute path, an id outside the taxonomy,
a reserved id, or a duplicate; it normalises the configured corpus path with
`Path` before joining, because `domains.py` compares the key byte-for-byte to
the scanner's path (`benchmarks/fixture/corpus/<name>`, not
`./benchmarks/fixture/corpus/<name>`). The first projection used the literal
config string and the index run warned that 8 paths matched no scanned
document; that is the T3 hard failure this step exists to catch. After the fix:

```
$ PYTHONPATH=src python /tmp/pl269impl/project_override.py /tmp/pl269impl
wrote /tmp/pl269impl/data/corpora/benchmark-docs/domains.override.yaml
documents: 8
paths: ['benchmarks/fixture/corpus/api_reference.md', ...]
```

Override `sha256: d3fae42d05975266de627eac73e667b85f86d221cc4a19bebd3d728d17142350`:

```yaml
taxonomy_version: 1
documents:
  benchmarks/fixture/corpus/api_reference.md:
    domains:
    - dom:reference@1
  benchmarks/fixture/corpus/changelog.md:
    domains:
    - dom:reference@1
  benchmarks/fixture/corpus/config_guide.md:
    domains:
    - dom:ops@1
  benchmarks/fixture/corpus/faq.md:
    domains:
    - dom:usage@1
  benchmarks/fixture/corpus/long_pdf.pdf:
    domains:
    - dom:usage@1
  benchmarks/fixture/corpus/overview.md:
    domains:
    - dom:usage@1
  benchmarks/fixture/corpus/retention_policy.md:
    domains:
    - dom:ops@1
  benchmarks/fixture/corpus/troubleshooting.md:
    domains:
    - dom:ops@1
```

Index run:

```
$ PYTHONPATH=src python -m guaipeca --config /tmp/pl269impl/config.yaml index --force
Indexed benchmark-docs: {'corpus': 'benchmark-docs', 'files_indexed': 8,
 'chunks_created': 27, 'files_skipped': 0, 'errors': [],
 'generation': 'gen-20261230t015539-281320-7c8d', 'published': True, ...}
```

Coverage probe over that generation:

```
generation: gen-20261230t015539-281320-7c8d
documents: 8
documents with authored domains: 8
documents carrying the reserved default: 0
chunks: 27
chunks with inherited domains: 27
  api_reference.md: ['dom:reference@1']
  changelog.md: ['dom:reference@1']
  config_guide.md: ['dom:ops@1']
  faq.md: ['dom:usage@1']
  long_pdf.pdf: ['dom:usage@1']
  overview.md: ['dom:usage@1']
  retention_policy.md: ['dom:ops@1']
  troubleshooting.md: ['dom:ops@1']
```

`report_unmatched` was silent on the run. A no-change re-index (8 files
skipped) printed zero `WARNING: domains.override.yaml` lines:

```
$ grep -c "WARNING: domains.override.yaml" /tmp/pl269impl/index-nochange.out
0
```

The override lives under `/tmp/pl269impl/data/...`; `git status --porcelain` in
the repository shows only the task's committed files, never the override.
The run config is a copy of `benchmarks/fixture/config.yaml` with
`indexing.data_dir=/tmp/pl269impl/data` and YAML re-serialisation;
`sha256: 651134a4c2fe00a4482fe9eb980f3076ba82af523b4756d3f2ff900d00503637`.
The committed config is
`sha256: f6562b8ebbf189c582d2fab6b7b3f8e9657ff6bf2fafe4c89ed819f5289d96f7`;
the semantic difference is only the data directory.

## 4. T4 — the `domains:` row field and the strict allow-list

`load_golden_set` now returns `domains: list[str] | None` and refuses:

- `domains: []` — an empty scope selects nothing, so it would be an all-zero
  row, never a legitimate oracle scope;
- `domains: "dom:ops@1"` — a bare string would be iterated as characters;
- a non-list, a non-string entry, or a duplicate id;
- any row key the harness does not consume, including `domain:` and
  `targets:`.

The plan's eight-key allow-list (`query, corpus, corpora, expect, expected,
notes, kind, domains`) would have refused the tracked `diluted.yaml` and
`expansion.yaml`, whose rows already carry `caveat/control/dilution` and
`alternate/anchor/evidence`. The allow-list therefore keeps those pre-existing
non-scope keys; it still refuses `domain:`/`targets:`. This is the only place
the plan's stated list and its own acceptance row-count check disagreed.

Row counts before and after (all seven tracked fixture YAMLs plus the new
scoped fixture):

| file | rows | `domains` present |
|---|---:|---|
| `golden.yaml` | 25 | no (`None`) |
| `golden-domains.yaml` | 25 | yes |
| `diluted.yaml` | 10 | no |
| `diluted-controls.yaml` | 10 | no |
| `expansion.yaml` | 10 | no |
| `expansion-alternates.yaml` | 10 | no |
| `config.yaml` | 0 | — |
| `answers.yaml` | 0 | — |

Five refusal cases and one carry test are in `tests/test_eval_scope.py`
(`domains: []`, bare string, `domain:`, `targets:`, `target:`, and the carried
list); they pass in the 26-test run above. Executed messages:

```
empty list   -> error: query #0 'domains' is an empty list; an empty scope
                selects nothing. Omit the key for an unscoped row
bare string  -> error: query #0 'domains' must be a list of domain ids, not a
                string ('dom:ops@1'); use domains: [dom:...]
domain:      -> error: query #0 has unknown key(s) domain; allowed row keys
                are ... corpora, corpus, ... domains, ... kind, notes, query
targets:     -> error: query #0 has unknown key(s) targets; allowed row keys
                are the same list
```

The base revision silently drops the same keys. Loaded at `ef92f0a` with a row
carrying `domains:`, `domain:` and `targets:`, the normalised dict has keys
`['corpus', 'evidence_grain', 'expect', 'kind', 'notes', 'query']` and
`domains kept: None` — a scoped run would have been the unscoped run with no
warning. That is why the allow-list is load-bearing, and why the four refusals
are tested rather than described.

`golden.yaml` deliberately has no row scope: it is the unscoped arm and every
existing test that loads it stays unscoped (`domains=None`). The oracle rows
live in `benchmarks/fixture/golden-domains.yaml`, the same 25 queries with one
`domains:` line added per row; its 25 rows are asserted equal to the rationale
assignment. This keeps the unscoped pin and the oracle fixture separate without
a mode flag that could silently drop the scope.

## 5. T5 — the `--domains` flag and the bm25 refusal

Resolution is per row, in the scoring loop:

```python
row_domains = q.get("domains")
if flag_domains is not None:
    scope, scope_source = flag_domains, "flag"
elif row_domains:
    scope, scope_source = row_domains, "row"
else:
    scope, scope_source = None, "none"
```

The keyword is passed only when a scope is resolved, at the one
`searcher.search(...)` call dense and hybrid share. `search_bm25` is never
given it. A row records `scope: {source, domains}` only when scoped, and
`reports[].scoped_rows` counts the narrowed rows. A dense-only run with
`--domains dom:ops@1` also scoped 25/25 rows (`source: flag`) and returned
0.320 hit@1, confirming the shared call site is scoped in both modes.

Check over the JSONs:

| run | `scoped_rows` | `scope.source` |
|---|---:|---|
| unscoped | absent | absent |
| oracle (`golden-domains.yaml`) | 25 | `row` (25/25) |
| wrong `ops` | 25 | `flag` (25/25) |
| wrong `reference` | 25 | `flag` (25/25) |
| wrong `usage` | 25 | `flag` (25/25) |
| degenerate | 25 | `flag` (25/25) |

**bm25 refusal.** A scope requested by the flag or by any row's `domains:`
together with `bm25` in the mode list exits 1 before the index-build loop and
writes no `--json`:

```
$ rm -f /tmp/pl269impl/refused.json
$ python tools/eval_retrieval.py --config /tmp/pl269impl/config.yaml \
    --queries benchmarks/fixture/golden.yaml --modes bm25 \
    --domains dom:ops@1 --json /tmp/pl269impl/refused.json
error: --domains cannot scope the bm25 mode: Searcher.search_bm25 takes no
scope parameters, and filtering its results after the cutoff is not the
scoped-search operation (narrowing happens before ranking). Drop bm25:
--modes hybrid   or   --modes dense,hybrid
$ echo $?
1
$ ls /tmp/pl269impl/refused.json
ls: cannot access '/tmp/pl269impl/refused.json': No such file or directory
```

The same refusal fires with the default `--modes dense,bm25,hybrid`, and with
`--queries benchmarks/fixture/golden-domains.yaml --modes bm25` (row scope);
both wrote no JSON. The second boundary is
`_evaluate_mode_inner`'s `mode == "bm25" and (flag_domains is not None or any
row scope)` check, covered by two tests that assert no bm25 call ran.

**Correction: the refusal is before the build, not before all index work.** It
is placed after `GuaipecaConfig.from_yaml`, `Converter(...)` (which creates
`converted/` and `corpora/<name>/`), the embedder warm-up, `Searcher(...)` and
`_preflight_dimensions(searcher)`, which calls `corpus_idx._load()` for every
corpus — i.e. the existing FAISS/BM25 index is opened so its dimensions can be
checked before the refusal. A refused run therefore pays config load, converter
construction, model warm-up and the existing-index open, but it never runs the
corpus build and never writes a JSON. Measured here: `real 0m0.606s` against a
populated index; an indexing run takes ~0.8 s for this 8-file corpus, more on a
real one. The earlier comment that it `touches no index` was wrong about the
open, right about the build.

**Flag-off byte identity.** The base revision's harness was run against the
same index and `golden.yaml`:

```
$ python tools/eval_retrieval.py --config /tmp/pl269impl/config.yaml \
    --queries benchmarks/fixture/golden.yaml --modes hybrid \
    --json /tmp/pl269impl/base-unscoped.json
```

After removing `generated_at`, the base payload and the new flag-off payload
are equal: `identical: True`, both `schema_version` `"1.3"`, no `provenance`,
no `scope`, no `scoped_rows`.

## 6. T6 — provenance block and schema 1.5

A scoped `--json` payload claims `schema_version` `"1.5"` and carries
`provenance`. A flag-off payload stays `"1.3"` (or `"1.4"` with recorded rows)
and has no `provenance` key; the byte-identity check above proves it.

The block for the oracle arm (paths omitted for the scratch run; the committed
taxonomy is byte-identical):

```json
"provenance": {
  "corpora": {
    "benchmark-docs": {
      "generation": "gen-20261230t015539-281320-7c8d",
      "chunks": 27,
      "vectors": 27,
      "search": {"hybrid": true, "modes": ["hybrid"],
                 "bm25_weight": 1.0, "dense_weight": 1.0,
                 "rrf_k": 60, "toc_rerank": false, "max_chars": 8000},
      "files_sha256": {
        "api_reference.md": "176044b5c247fb422ea65fcbc74bb3911cffdd52bb6dc0eeee234dd1734a388b",
        "changelog.md": "e648a7f43c9c2257bb3ef793961f7676b27c74976166a6db681e92ecc8ae5a7d",
        "config_guide.md": "68daf35c9e9e3089242521f3c1ae7f16358c68d005ff0c41c6a15783eb0f4fe5",
        "faq.md": "0042a4c82407e3e66ecd0d16ee8e428cc590cce3886a44f28ce006bda8a275bf",
        "long_pdf.pdf": "8cfa5c028fccaf400e5f48584d846e00b836e0289446f3cd9bcb36eca2f6d9ee",
        "overview.md": "6e6e74be11b6149b9817bd494d33760c6612eb4d296963025628193dc9a26908",
        "retention_policy.md": "1a708292cf6361544c59a9d83c24d1f397f5203b454c451d7e119774b9645388",
        "troubleshooting.md": "d983fcd73e14f1a8309d993215a7036e75e2b216d1ba2977ab29c3a91b793c90"
      },
      "override": {"path": ".../domains.override.yaml",
                   "sha256": "d3fae42d05975266de627eac73e667b85f86d221cc4a19bebd3d728d17142350"}
    }
  },
  "scope": {
    "taxonomy": {"path": ".../domains.yaml",
                 "sha256": "b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d",
                 "version": 1,
                 "ids": ["dom:ops@1", "dom:reference@1", "dom:unknown@1", "dom:usage@1"]},
    "documents": {"benchmark-docs": {
      "api_reference.md": {"domains": [{"id": "dom:reference@1",
                                        "taxonomy_version": 1,
                                        "provenance": "authored"}]},
      "...": "one entry per record; 8/8 authored, 0 default"
    }}
  },
  "golden_set": {"path": ".../golden-domains.yaml",
                 "sha256": "b3c8069c6c504c754f945120a397c63db12865405d475850197c97a45e56cea9",
                 "rows_sha256": "17da8c337e775831c561e932f37092fbdda8fad891b6857b58e79086f567f89d"}
}
```

`search.hybrid` is the **effective per-call argument** of the reports the
payload ran, not `searcher.config.search.hybrid` (the configured default);
`search.modes` names every effective mode that ran. A dense scoped run therefore
records `"hybrid": false, "modes": ["dense"]` even though the config's default
is `true`, and a payload that ran both dense and hybrid records `"hybrid": null`
because no single boolean is true for it. The other `search.*` fields are the
resolved config values in force (`toc_rerank` is false in every run reported
here). The per-file map comes from the pinned generation's records
(`pinned_scope_snapshot()`), so a rebuild between index and query cannot make
the two disagree silently. `rows_sha256` is the digest of the normalised rows
without `domains`; `golden.yaml` and `golden-domains.yaml` have the same
`rows_sha256` (`17da...`) while their file digests differ, which is exactly the
claim that the arms differ in the scope column and nothing else.

Negative gate test: mutating a copy of the taxonomy after the run makes the
scope-integrity gate non-empty: it names the sha change and the version
mismatch, and (because the mutation also moves the ids) the stored ids that
are no longer active. The positive gate on the oracle payload returns `[]`.

## 7. T7 — the runs

Every run used `/tmp/pl269impl/config.yaml`, `benchmarks/fixture/golden.yaml`
(unscoped/wrong controls/degenerate) or `benchmarks/fixture/golden-domains.yaml`
(oracle), `--cutoffs 5,10`, and the named `--json`. The index generation was
`gen-20261230t015539-281320-7c8d` for all main arms.

### 7.1 Unscoped (must reproduce the pin)

```
$ python tools/eval_retrieval.py --config /tmp/pl269impl/config.yaml \
    --queries benchmarks/fixture/golden.yaml --modes hybrid \
    --cutoffs 5,10 --json /tmp/pl269impl/unscoped.json
hybrid   1.000  1.000  0.750  0.814  0.560  1.000  25
```

**0.560 / 0.750 / 0.814, R@5 1.000 — the committed pin, reproduced.** If it
had differed, the run would have stopped here. The base revision's harness on
the same index produced a byte-identical payload after `generated_at` removal.

### 7.2 Degenerate partition (C2)

One-member taxonomy `dom:all@1` (plus the reserved unknown), all 8 documents
assigned to it, separate data dir, generation
`gen-20261230t015600-282062-b615`. Run with `--domains dom:all@1`:

```
$ python tools/eval_retrieval.py --config /tmp/pl269impl-degenerate/config.yaml \
    --queries benchmarks/fixture/golden.yaml --modes hybrid \
    --domains dom:all@1 --json /tmp/pl269impl/degenerate.json
hybrid   1.000  1.000  0.750  0.814  0.560  1.000  25
```

Per-row comparison: **0 of 25** `top_files` lists differ from the unscoped run;
all ranks equal; all macros equal. A partition of one cannot filter anything,
so this is the instrument check, not a result.

Taxonomy text (published; the override is the eight-path projection to
`dom:all@1`):

```yaml
taxonomy_version: 1
domains:
  - id: dom:all@1
    label: Everything
    description: One member holding every document. A partition of one cannot
      filter anything; it exists only as control C2.
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
```

### 7.3 Oracle arm (the 3-way partition)

```
$ python tools/eval_retrieval.py --config /tmp/pl269impl/config.yaml \
    --queries benchmarks/fixture/golden-domains.yaml --modes hybrid \
    --cutoffs 5,10 --json /tmp/pl269impl/oracle.json
G3 partition gate: in-scope documents per scored row: 2 documents: 4 rows; 3 documents: 21 rows; mean 2.84
hybrid   1.000  1.000  0.960  0.970  0.920  1.000  25
```

G3 prints its histogram before the table and does not refuse: no row keeps
only one document, so this is a filter over a 2–3-document candidate set, not a
lookup. `hit@1 = 0.920` is inside the required [0.76, 0.92] band (at its top edge);
`R@5 = 1.000` stays flat; `scope.source = row` on 25/25 rows. The arm is
**not** a 1.000 lookup: 2 of 25 rows keep the expected file at rank 2, and the
partition keeps 2–3 corpus files per row. The per-row table is §8.

### 7.4 Wrong-domain controls (C1; one per non-reserved member)

```
$ ... --queries golden.yaml --modes hybrid --domains dom:ops@1       --json wrong-ops.json
hybrid   0.320  0.320  0.300  0.305  0.280  0.320  25
$ ... --queries golden.yaml --modes hybrid --domains dom:reference@1 --json wrong-reference.json
hybrid   0.160  0.160  0.160  0.160  0.160  0.160  25
$ ... --queries golden.yaml --modes hybrid --domains dom:usage@1     --json wrong-usage.json
hybrid   0.520  0.520  0.500  0.505  0.480  0.520  25
```

Every control is `≤ 0.560` on hit@1 and far below 1.000 on R@5. The family is
published in full, not the best one. The worst case is the `reference` control
at **0.160**; the `ops` control (0.280) is the closest to the triage's forced
`dom:ops@1` figure of 0.32.

### 7.5 Sensitivity runs (recommended; both published)

**2-way docs/ops** (broader partition): `dom:docs@1` = `api_reference.md`,
`changelog.md`, `faq.md`, `long_pdf.pdf`, `overview.md`; `dom:ops@1` =
`config_guide.md`, `retention_policy.md`, `troubleshooting.md`. Separate
index generation `gen-20261230t015914-289998-a1b0`; scoped golden in the run
folder.

```
hybrid   1.000  1.000  0.867  0.901  0.760  1.000  25
```

**Changelog moved from `reference` to `usage`** (the documented alternative
for `changelog.md`): same 3-way taxonomy otherwise, separate index generation
`gen-20261230t015907-289655-cdb8`.

```
hybrid   1.000  1.000  0.953  0.965  0.920  1.000  25
```

The 2-way run lands at the bottom of the premise band (0.76); the changelog
move keeps hit@1 at 0.92 but costs 0.007 MRR and 0.005 NDCG. The headline is
therefore a measured 0.76–0.92 band, not a single tuned point.

## 8. T8 — the per-row table and the gates

Rows are 1-based in `golden.yaml` order. `in-scope (corpus)` is the number of
documents in the assigned member; `in-scope (unscoped top-5)` is how many of
those appear in that row's unscoped top-5. `removed competitor(s)` lists the
files ahead of the expected file in the unscoped order that the filter
removes; the last column names the scoped rank-1 file when the row is not
fixed.

| row | expected file | assigned domain | unscoped rank | scoped rank | in-scope (corpus) | in-scope (unscoped top-5) | removed competitor(s) | scoped rank-1 / note |
|---:|---|---|---:|---:|---:|---:|---|---|
| 1 | api_reference.md | dom:reference@1 | 2 | 1 | 2 | 2 | faq.md (dom:usage@1) | — |
| 2 | api_reference.md | dom:reference@1 | 2 | 1 | 2 | 1 | retention_policy.md (dom:ops@1) | — |
| 3 | faq.md | dom:usage@1 | 1 | 1 | 3 | 2 | — | — |
| 4 | api_reference.md | dom:reference@1 | 1 | 1 | 2 | 1 | — | — |
| 5 | long_pdf.pdf | dom:usage@1 | 3 | 1 | 3 | 2 | api_reference.md (dom:reference@1) | — |
| 6 | config_guide.md | dom:ops@1 | 1 | 1 | 3 | 1 | — | — |
| 7 | config_guide.md | dom:ops@1 | 1 | 1 | 3 | 1 | — | — |
| 8 | config_guide.md | dom:ops@1 | 1 | 1 | 3 | 1 | — | — |
| 9 | config_guide.md | dom:ops@1 | 3 | 1 | 3 | 1 | faq.md (dom:usage@1); long_pdf.pdf (dom:usage@1) | — |
| 10 | config_guide.md | dom:ops@1 | 2 | 1 | 3 | 2 | changelog.md (dom:reference@1) | — |
| 11 | long_pdf.pdf | dom:usage@1 | 2 | 1 | 3 | 2 | troubleshooting.md (dom:ops@1) | — |
| 12 | long_pdf.pdf | dom:usage@1 | 2 | 1 | 3 | 3 | api_reference.md (dom:reference@1) | — |
| 13 | long_pdf.pdf | dom:usage@1 | 1 | 1 | 3 | 2 | — | — |
| 14 | long_pdf.pdf | dom:usage@1 | 1 | 1 | 3 | 2 | — | — |
| 15 | long_pdf.pdf | dom:usage@1 | 4 | 2 | 3 | 2 | changelog.md (dom:reference@1) | faq.md (dom:usage@1) ranks 1 — co-domained |
| 16 | long_pdf.pdf | dom:usage@1 | 1 | 1 | 3 | 3 | — | — |
| 17 | config_guide.md | dom:ops@1 | 1 | 1 | 3 | 2 | — | — |
| 18 | long_pdf.pdf | dom:usage@1 | 1 | 1 | 3 | 2 | — | — |
| 19 | overview.md | dom:usage@1 | 1 | 1 | 3 | 2 | — | — |
| 20 | long_pdf.pdf | dom:usage@1 | 2 | 1 | 3 | 3 | troubleshooting.md (dom:ops@1) | — |
| 21 | overview.md | dom:usage@1 | 1 | 1 | 3 | 2 | — | — |
| 22 | faq.md | dom:usage@1 | 1 | 1 | 3 | 2 | — | — |
| 23 | troubleshooting.md | dom:ops@1 | 1 | 1 | 3 | 1 | — | — |
| 24 | api_reference.md | dom:reference@1 | 2 | 1 | 2 | 1 | faq.md (dom:usage@1) | — |
| 25 | retention_policy.md | dom:ops@1 | 3 | 2 | 3 | 2 | faq.md (dom:usage@1); overview.md (dom:usage@1) | config_guide.md (dom:ops@1) ranks 1 — co-domained |

**Arithmetic.** 23 rows at rank 1, 2 at rank 2 → hit@1 = 23/25 = 0.920. The
**count** is recomputable from the table: 23 rank-1 rows over 25. A
counterfactual assignment is **not** recomputable by striking a row. The scoped
search re-ranks inside the narrowed candidate set, so a row's scoped rank is not
the unscoped order with competitors deleted. Row 5 is the proof: unscoped rank
3; the filter removes `api_reference.md`; `long_pdf.pdf` then ranks 1 ahead of
`faq.md`, which "strike the `reference` competitor" alone would put at rank 2.
Changing an assignment needs a scoped re-run — the changelog→usage move (§7.5)
was one, and its 0.920 / MRR 0.953 is measured, not derived.

**Rows the filter cannot fix.** The measured misses are **row 15** (the
`long_pdf.pdf` query whose rank-1 competitor `faq.md` is in the same `usage`
member and survives) and **row 25** (the `retention_policy.md` query: the
filter removes `faq.md` and `overview.md`, but `config_guide.md`, also `ops`,
then ranks 1 in the narrowed set). The plan predicted rows 5 and 15 from the
unscoped ordering; the actual scoped search re-ranks inside the narrowed
candidate set, and **row 5 is fixed** (unscoped rank 3 → scoped rank 1). That
prediction came from reordering the unscoped list rather than running the
scoped search. **Triage's measured per-file table already had them right**: its
rank list is `[1×14, 2 (row 15), 1×8, 2 (row 25)]` (`triage.md:210`), its
`long_pdf` row is 8/9 correct with the one `faq` miss, and its retention row is
recorded as 0/1 "still → config_guide.md". The derivation documents still carry
5 and 15 — `premises.md` §2.3 and `plan.md` §5.3 item 6, with the P11 reference
— and they are the coordinator's artifacts, not part of this branch. This
report records the correction to **15 and 25** rather than silently rewriting
that history. The measured misses are 15 and 25; the report does not repeat the
prediction.

**G3 partition gate (implemented).** G3 lives in
`tools/eval_retrieval.py:partition_gate` and is called by `main` before
`print_report` — before the headline table is printed and before `--json` is
written. That is the report generator in this deliverable: the markdown tables
are transcribed from harness output, and a test over a published table would
catch a bad table only after a run had already headlined a number. For each
scored row the gate counts the documents in the generation the searcher has
pinned whose stored member ids intersect the row's effective scope (the flag
wins over the row field, exactly as in scoring). If every scored row keeps
exactly one document, the run exits 1, prints the histogram and the reason, and
prints no table and no JSON.

Histogram over 25 rows:

| in-scope corpus files | in-scope files in the unscoped top-5 |
|---:|---:|
| 2 files: 4 rows; 3 files: 21 rows | 1 file: 8 rows; 2 files: 14 rows; 3 files: 3 rows |

Mean corpus files kept = (4×2 + 21×3)/25 = **2.84**; mean in-scope files
present in the unscoped top-5 = (8×1 + 14×2 + 3×3)/25 = **1.80**, with
**17/25** rows keeping at least 2. The latter reproduces premises P3 exactly.
No row keeps exactly one file, so the gate does **not** refuse and `0.920` is
headlined. The 2-way sensitivity keeps 3 or 5 files per row, so it also passes.

**The refusal, on the verifier's partition.** An 8-member taxonomy with one
document per member, each golden row scoped to its expected file's member —
every row keeps exactly one document:

```
$ python tools/eval_retrieval.py --config /tmp/impl269/single/config.yaml \
    --queries /tmp/impl269/single/golden-single.yaml --modes hybrid \
    --cutoffs 5,10 --json /tmp/impl269/lookup.json
Loaded 25 queries (25 scored) from /tmp/impl269/single/golden-single.yaml
Config: /tmp/impl269/single/config.yaml
G3 partition gate: in-scope documents per scored row: 1 document: 25 rows; mean 1.00
error: G3 refuses this run: all 25 scored rows keep exactly one in-scope document. That is the target leg's tautology at document grain: the scoped search narrows to the expected file itself, so the number measures a lookup, not a filter. G3 sees only this all-rows-one case; a partition that keeps two documents in even one row, or leaves a row unscoped, passes it and must be judged from the published histogram.
$ echo $?
1
$ ls /tmp/impl269/lookup.json
ls: cannot access '/tmp/impl269/lookup.json': No such file or directory
```

Without the gate — `partition_gate` bypassed in a validation-only wrapper, not
on the branch — the same partition printed
`hybrid 1.000 1.000 1.000 1.000 1.000 1.000 25`. That is the lookup the refusal
is aimed at.

**What G3 checks and what it cannot see.** It checks one thing: the uniform
all-rows-one-document case. It cannot see a partition that keeps one document
in 24 rows and two in one — that passes, with mean 1.04, and the histogram is
the only warning. It cannot see a row left unscoped: it refuses only when every
scored row is scoped, and the harness prints a "not applicable" warning naming
the unscoped rows. It counts documents, not chunks or their relevance, and it
cannot tell whether a two-document scope is a genuine filter or a coin flip
between the expected file and its only competitor. The `mean < 1.5` condition
is a warning, not a refusal, as specified. This partiality is stated in the
code's docstring and in the refusal message itself: a gate known to be partial
is honest; a gate believed complete is not.

## 9. Provenance comparison (G1) and the scope-integrity gate (G2)

The unscoped flag-off payload carries no provenance block by design; its
identity was read by the same `_scope_provenance` helper on the same index and
`golden.yaml` (a read-only probe, not a scoring run). The scoped arms carry
their blocks in their JSONs.

| field | unscoped (probe) | oracle | wrong `ops` | wrong `reference` | wrong `usage` |
|---|---|---|---|---|---|
| generation | `gen-…7c8d` | `gen-…7c8d` | `gen-…7c8d` | `gen-…7c8d` | `gen-…7c8d` |
| chunks / vectors | 27 / 27 | 27 / 27 | 27 / 27 | 27 / 27 | 27 / 27 |
| per-file sha map | 8 paths, digest `a70867142fb6…` | same | same | same | same |
| model / dimensions | all-MiniLM-L6-v2 / 384 | same | same | same | same |
| resolved `search.*` | hybrid, 1.0/1.0, rrf 60, toc false, 8000 | same | same | same | same |
| budget / return mode | 8000 chars / chunks | same | same | same | same |
| golden `rows_sha256` | `17da8c337e77…` | `17da8c337e77…` | `17da8c337e77…` | `17da8c337e77…` | `17da8c337e77…` |
| golden file sha | `55bdb8156ea8…` | `b3c8069c6c50…` | `55bdb8156ea8…` | `55bdb8156ea8…` | `55bdb8156ea8…` |

The only difference between the unscoped and oracle rows is the scope column
(and therefore the file digest of the fixture that carries it), which is the
declared `varies: {scope}`. The wrong controls vary only `{scope}` from the
unscoped run; their golden file is the same. The degenerate run varies
`{taxonomy, override, generation}` — a different index by construction — and
is compared only on the per-row results, where it is equal. The two sensitivity
runs likewise vary `{taxonomy, override, generation}` and are reported as
sensitivity, not as members of the main bracket.

**G2 scope-integrity gate (printed verbatim; run on the oracle payload):**

```python
def gate_scope_integrity(payload):
    problems = []
    p = payload["provenance"]
    tax = p["scope"]["taxonomy"]
    path = Path(tax["path"])
    if not path.is_file():
        return ["taxonomy file is missing"]
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != tax["sha256"]:
        problems.append("taxonomy sha256 changed since the run")
    if yaml.safe_load(raw).get("taxonomy_version") != tax.get("version"):
        problems.append("active taxonomy_version differs from the run")
    ids = {e["id"] for e in yaml.safe_load(raw).get("domains", [])}
    for docs in p["scope"]["documents"].values():
        for name, entry in docs.items():
            for stored in entry["domains"]:
                if stored["taxonomy_version"] != tax.get("version"):
                    problems.append(f"{name}: stored taxonomy_version differs")
                if stored["id"] not in ids:
                    problems.append(f"{name}: stored id {stored['id']} is not active")
    for name, corpus in p["corpora"].items():
        if not corpus.get("generation"):
            problems.append(f"{name}: no generation id")
        if not corpus.get("files_sha256"):
            problems.append(f"{name}: no per-file sha256 map")
        override = corpus.get("override") or {}
        op = Path(override.get("path", ""))
        if not op.is_file() or hashlib.sha256(op.read_bytes()).hexdigest() != override.get("sha256"):
            problems.append(f"{name}: override sha256 mismatch")
    return problems
```

On the oracle payload it returns `[]`; on the negative test with a taxonomy
rewritten to version 2 it returns a non-empty refusal that names the sha
change and the version mismatch, plus the stored ids that are no longer
active. The test also asserts `scoped_rows == 25` via the payload and every
document's stored `taxonomy_version` equals the active version (8/8 authored,
0 default).

## 10. What may and may not be claimed

**May claim:**

- The gain is a **rank** gain, not a recall gain: unscoped R@5 = 1.000, oracle
  R@5 = 1.000; the filter reorders a candidate set that already contained every
  expected file.
- The measured bracket: unscoped **0.560**, oracle **0.920**, wrong-scope
  family **0.160–0.480**, degenerate **0.560** (equal to unscoped), 2-way
  sensitivity **0.760**. Each is labelled with its mode (`hybrid`) and
  partition.
- A partition-dependence band **0.76–0.92** across three defensible partitions
  (the 3-way, the 2-way, and the changelog move), with the partitions
  published.
- The mechanical facts in §8: 23/25 rank-1; 2 rank-2; 17/25 rows keep at least
  two in-scope files in the unscoped top-5; mean 1.80.
- The degenerate-partition equality: a one-member partition reproduces the
  unscoped run exactly. That is a property of the instrument, not a result.

**May not claim:**

- Any answer-quality improvement. R@5 is already 1.000; recall cannot improve
  where the candidate set is complete. The answerable pass was not run; no
  answer or judge was consulted.
- Any adjudication inside the plateau: the 0.920-vs-0.760 spread, the 0.88
  partition quoted in the premises, and the row-15 / row-25 misses are
  single-query moves at n=5/kind (1/5 = 0.20 per kind, 0.04 macro). They are
  published, not ranked.
- The issue's go/no-go. It is unmeetable on n=25, n=5/kind, one corpus, one
  model; that is a fixture-size limit, carried here rather than dropped.
- That the taxonomy is *right*. It is defensible, not correct; 7 of 8
  assignments have a defensible alternative, recorded in the rationale.
- Anything about `top_k > 5` or generalisation beyond 8 documents and one
  model. The per-row delivered counts are in the JSON; no `top_k` claim is
  built on them.

## 11. Verification and limits

- **`src/` diff empty.** `git diff --stat ef92f0a -- src/` is empty; only
  `tools/eval_retrieval.py`, `benchmarks/README.md`, the three new fixture
  files (`domains.yaml`, `domains.rationale.yaml`, `golden-domains.yaml`), the
  two new test files and this report changed.
- **Unscoped pin:** `0.560 / 0.750 / 0.814 / R@5 1.000`, reproduced; the base
  harness payload is byte-identical after `generated_at` removal.
- **Oracle:** `hit@1 = 0.920` in [0.76, 0.92]; `R@5 = 1.000`; not a 1.000
  lookup. G3's histogram on the oracle run is printed above: 2 documents in 4
  rows, 3 documents in 21 rows, mean 2.84, no refusal.
- **Degenerate:** 0/25 rows differ from unscoped; all macros equal.
- **G3 fires:** the 8-member one-document-per-member partition is refused with
  exit 1, the histogram `1 document: 25 rows; mean 1.00`, a message naming the
  lookup, no headline table and no `--json`; without the gate the same run
  reports `1.000`. Covered by five gate tests and one `main` wiring test.
- **bm25 refusal:** exit 1, stated message, no `--json` file; also fires with
  the default mode list and with row-scope input. The refusal is after config
  load, converter construction, embedder warm-up and the existing-index open
  (`_preflight_dimensions`), before the corpus build; measured `0m0.606s`.
- **Full suite with the committed taxonomy beside the config:** 2549 passed,
  4 skipped (pre-new-test run); final run including the 33 new tests: **2582
  passed, 4 skipped in 154.23s**. No stop condition triggered.
- **Limits:** one corpus (8 documents, 27 chunks), one model
  (`all-MiniLM-L6-v2`, 384d), 25 queries (5 per kind), one machine, scratch
  `data_dir`; the oracle is an authored partition, not an agent's choice; no
  target leg, no bm25 scope, no answerable pass.
- The run config's `data_dir` is `/tmp/pl269impl/data`; the committed config's
  is `~/.guaipeca/benchmark-data`. The committed taxonomy is byte-identical to
  the one copied beside the run config (`sha256 b523…`). The override and the
  run JSONs are deployment/run artifacts, not repository files.

## 12. Reproduction

From the repository root, with `PYTHONPATH=src`, the venv at
`repos/guaipeca/.venv/bin/python`, `TMPDIR` outside any git repo:

```bash
# 1. Scratch config: copy benchmarks/fixture/config.yaml and set
#    indexing.data_dir to a scratch path. Copy benchmarks/fixture/domains.yaml
#    beside it.
# 2. Project the override from domains.rationale.yaml to
#    <data_dir>/corpora/benchmark-docs/domains.override.yaml; keys must be the
#    scanner's path strings (Path(corpus.path)/<name>), not the literal "./..."
#    config string. The projection refuses a path/id/set mismatch.
# 3. Index:
python -m guaipeca --config <scratch>/config.yaml index --force
# 4. Unscoped:
python tools/eval_retrieval.py --config <scratch>/config.yaml \
  --queries benchmarks/fixture/golden.yaml --modes hybrid \
  --cutoffs 5,10 --json <run>/unscoped.json
# 5. Oracle:
python tools/eval_retrieval.py --config <scratch>/config.yaml \
  --queries benchmarks/fixture/golden-domains.yaml --modes hybrid \
  --cutoffs 5,10 --json <run>/oracle.json
# 6. Wrong-domain controls (one per member):
python tools/eval_retrieval.py --config <scratch>/config.yaml \
  --queries benchmarks/fixture/golden.yaml --modes hybrid \
  --domains dom:ops@1 --json <run>/wrong-ops.json   # repeat for reference, usage
# 7. Degenerate: a one-member taxonomy/override in its own data dir:
python -m guaipeca --config <degenerate>/config.yaml index --force
python tools/eval_retrieval.py --config <degenerate>/config.yaml \
  --queries benchmarks/fixture/golden.yaml --modes hybrid \
  --domains dom:all@1 --json <run>/degenerate.json
# 8. bm25 refusal (must exit 1 and write no JSON):
python tools/eval_retrieval.py --config <scratch>/config.yaml \
  --queries benchmarks/fixture/golden.yaml --modes bm25 \
  --domains dom:ops@1 --json <run>/refused.json
# 9. G3 runs automatically on every scoped invocation (steps 5-7): it prints
#    the in-scope-document histogram and refuses when every scored row keeps
#    exactly one document. To reproduce the refusal, build an 8-member taxonomy
#    with one document per member and scope each golden row to its expected
#    file's member; the run exits 1 and writes no JSON.
```

The committed fixture files and this report are the reviewable artifacts; the
override, the run JSONs and the scratch configs are run data and are not
committed.
