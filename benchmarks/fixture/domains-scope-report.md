# Domain-scope arm — #269 report (domain leg only)

**Branch** `feat/269-domain-scope-arm`, **base** `ef92f0a131c516c5fb8df51b5be4d0d625f43c62`.
**Scope** Arm 1 plus arm 2's domain leg of #269 — a **rank** experiment on a
published partition. It answers none of the issue's go/no-go, and the
table below says which of the issue's six acceptance criteria it meets.
#269 stays open: this deliverable is `Part of #269`, not a close.
**Payloads** the ten run payloads and the one extra golden set are committed
under `benchmarks/scope-runs/` (§0.1).
**Generated** 2026-12-30.

The arm is a **rank** experiment, not a recall experiment. The unscoped hybrid
already returns every expected file in its top 5; the domain filter reorders a
complete candidate set. The number below is a ceiling under an authored
partition, and its value is the bracket around it.

## Coverage against #269's acceptance criteria

Read this before the numbers. The issue asks for four arms answering whether
target/domain navigation improves **answer quality or retrieval efficiency**;
what follows measures a **rank reorder** under an oracle scope, and nothing
else. 1 met, 2 partial, 3 unmet — the go/no-go being one of the unmet ones.

| #269 acceptance criterion | verdict | basis in this report |
|---|---|---|
| All arms run against the same annotated question set | **unmet** | arm 1 and arm 2's domain leg only; arms 3 (agent-selected) and 4 (iterative) are out by the human's decision, arm 2's target leg was dropped as a lookup. Same 25 queries throughout (`rows_sha256` equal across every payload). |
| Report identifies corpus/index, model, config, prompt, budget, runner provenance | **met** (retrieval scope) | §0 and §9: generation, per-file sha map, chunks/vectors, model/dimensions, resolved `search.*`, budget and return mode. No prompt or answerer: no answerable pass ran. |
| Per-query traces and aggregate metrics emitted | **partial** | aggregates and the per-row table (§8) are here; the per-query payloads are committed under `benchmarks/scope-runs/` (§0.1) and are not inlined. |
| Quality, navigation accuracy, efficiency kept separate | **partial** | rank quality only. Navigation is **100 % by construction** — the scope is the oracle's, not a choice — and efficiency is unmeasured: no call counts, no tokens, no latency. Per-row delivered characters exist in the payloads; no dimension is built on them. |
| Failure analysis attributes a miss to discovery/scope/retrieval/delivery/answering | **unmet** | three misses in 25 rows under the oracle partition, four under the §7.5 alternative (9, 11, 21, 25), all attributed to one stage — a co-domained competitor surviving a correct scope. Discovery, delivery and answering never occur under an oracle scope, so four of the five stages are unexercised, not classified. |
| Documented go/no-go | **unmet, by this report's own words** | §10, "May not claim": unmeetable at n=25, 5 per kind, one corpus, one model, and no answerable pass. |

## 0. The bracket, first

All main-bracket runs: `--modes hybrid --cutoffs 5,10`, a scratch config whose
only semantic difference from `benchmarks/fixture/config.yaml` is
`indexing.data_dir`, one index generation
`gen-20261230t015539-281320-7c8d`, model `all-MiniLM-L6-v2` (384d), budget 8000.
The degenerate and sensitivity controls each use their own index generation,
named in §7. The §0 table, §7.5's measured scores and §2's dense cross-check
all come from payloads committed under `benchmarks/scope-runs/`; every table
row names its file, and the prose scores name theirs (`dense-scoped-ops.json`
in §2; `sensitivity-2way.json`, `sensitivity-long-pdf-ops.json` in §7.5).

| arm | partition | hit@1 | MRR@10 | NDCG@10 | R@5 | R@budget | payload |
|---|---|---:|---:|---:|---:|---:|---|
| unscoped | none | **0.560** | 0.750 | 0.814 | **1.000** | 1.000 | `unscoped.json` |
| oracle (the arm) | 3-way usage/reference/ops | **0.920** | 0.960 | 0.970 | **1.000** | 1.000 | `oracle.json` |
| wrong domain: `dom:ops@1` | forced every row | **0.280** | 0.300 | 0.305 | 0.320 | 0.320 | `wrong-ops.json` |
| wrong domain: `dom:reference@1` | forced every row | **0.160** | 0.160 | 0.160 | 0.160 | 0.160 | `wrong-reference.json` |
| wrong domain: `dom:usage@1` | forced every row | **0.480** | 0.500 | 0.505 | 0.520 | 0.520 | `wrong-usage.json` |
| degenerate (one member) | all 8 documents in `dom:all@1` | **0.560** | 0.750 | 0.814 | **1.000** | 1.000 | `degenerate.json` |
| sensitivity: 2-way docs/ops | broader 2-way partition | **0.760** | 0.867 | 0.901 | 1.000 | 1.000 | `sensitivity-2way.json` |
| sensitivity: `long_pdf.pdf`→ops | one assignment moved | **0.840** | 0.920 | 0.941 | 1.000 | 1.000 | `sensitivity-long-pdf-ops.json` |
| ~~sensitivity: changelog→usage~~ | one assignment moved — **coarseness probe, not partition evidence** (§7.5) | 0.920 | 0.953 | 0.965 | 1.000 | 1.000 | `sensitivity-changelog-usage.json` |

**Partition identity beside the headline:** taxonomy
`sha256:b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d`
(version 1); deployment override
`sha256:d3fae42d05975266de627eac73e667b85f86d221cc4a19bebd3d728d17142350`.
The oracle number is 23/25 = 0.920, and its scoped ranks sum to 27
(23 rows at rank 1, 2 rows at rank 2). The 2-way sensitivity gives 19/25 =
0.760; moving the 9-row `long_pdf.pdf` to `ops` gives 21/25 = **0.840**.
The changelog move keeps 23/25 = 0.920 but lowers MRR/NDCG, and it is published
as a coarseness probe rather than as a partition (§7.5).

The degenerate control is exactly the unscoped run: **0 of 25** per-row
`top_files` lists differ, and every macro is equal. The filter was doing no work
when the partition could not exclude anything, which is the wiring proof.

**G3 is implemented, not prose** (§8). It refuses to print a headline when every
scored row's scope keeps exactly one in-scope document — the target leg's
tautology at document grain. The oracle partition keeps 2–3 documents in every
row (histogram in §8), so the 0.920 above passes; an 8-member partition with one
document per member is refused with exit 1 and no JSON.

## 0.1 The committed payloads

The ten payloads, plus the golden set the `long_pdf.pdf` sensitivity used, are
tracked beside `benchmarks/baseline-*.json`. They are
`--json` output of `tools/eval_retrieval.py` with the host run directory
rewritten to `<run>` so the tree carries no scratch path; nothing else was
edited, and `generated_at` is the run's.

| artifact | what it carries |
|---|---|
| `benchmarks/scope-runs/unscoped.json` | flag-off arm (`golden.yaml`), the pin |
| `benchmarks/scope-runs/oracle.json` | the 3-way arm, full `per_query`, `provenance` |
| `benchmarks/scope-runs/wrong-ops.json` | forced `dom:ops@1` |
| `benchmarks/scope-runs/wrong-reference.json` | forced `dom:reference@1` |
| `benchmarks/scope-runs/wrong-usage.json` | forced `dom:usage@1` |
| `benchmarks/scope-runs/degenerate.json` | one-member `dom:all@1` |
| `benchmarks/scope-runs/sensitivity-2way.json` | 2-way docs/ops |
| `benchmarks/scope-runs/sensitivity-long-pdf-ops.json` | `long_pdf.pdf` → `dom:ops@1` |
| `benchmarks/scope-runs/sensitivity-changelog-usage.json` | changelog → `usage`, coarseness probe |
| `benchmarks/scope-runs/dense-scoped-ops.json` | dense-only `--domains dom:ops@1` cross-check (§2's 0.320); older provenance block — `hybrid` is the configured default, no `modes` |
| `benchmarks/scope-runs/golden-long-pdf-ops.yaml` | the 25 rows with the 9 `long_pdf.pdf` scopes at `dom:ops@1` |

Every row of the bracket table above is taken from that payload's
`reports[0].metrics`; §2's dense 0.320 is `dense-scoped-ops.json`'s. §7 and §8
transcribe from the payloads and name the file. An earlier draft of this
report carried the JSON only in a scratch directory, so its §7.5 numbers named
no payload; they now do.

**One corpus across three generations is proven, not merely disclosed.** The
non-headline `…b615` (degenerate), `…cdb8` (changelog move), `…a1b0` (2-way) and
`…00dd` (`long_pdf.pdf`→ops) generations carry the identical per-file sha set
(`a70867142fb6…`, 8 paths), 27/27 chunks/vectors, the same model/dimensions and
the same resolved `search` values as the headline `…7c8d` generation; only the
stored domain metadata — and therefore the generation id — differs, which is the
issue's "record unavoidable differences" case answered with a non-difference.

## 1. T1 — taxonomy

`benchmarks/fixture/domains.yaml` (version 1; 3 non-reserved members + the
reserved `dom:unknown@1`). It is accepted by `guaipeca.domains.load_taxonomy`:

```
$ PYTHONPATH=src python -c "from guaipeca import domains; t=domains.load_taxonomy('benchmarks/fixture/domains.yaml'); print(t.version, sorted(t.ids))"
1 ['dom:ops@1', 'dom:reference@1', 'dom:unknown@1', 'dom:usage@1']
```

The file, in full, with its digest:

| artifact | path | sha256 |
|---|---|---|
| taxonomy | `benchmarks/fixture/domains.yaml` | `b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d` |

Its three member descriptions name documents (the FAQ, the API reference and
changelog, the configuration and troubleshooting guides, the retention
policy), so it is a human-readable taxonomy and **not a query-side selector**:
an agent choosing a domain from its query alone has to select on the
`cue` column of `domains.rationale.yaml` (§2), which is the query-side artifact
this change produced. That is the handoff arm 3 would be built on.

`sha256: b523367400406bbdec5cfb215ed9f981b81e011339816d52b0174aa80c2bec9d`.

**Feature-flip check (executed).** A taxonomy beside `config.yaml` turns domain
assignment on for that corpus (`domains.taxonomy_path_for`). The full test suite
was run with the file committed in that position:

```
$ TMPDIR=/tmp/pl269t PYTHONPATH=$PWD/src:$PWD/tests python -m pytest -q -p no:cacheprovider tests
2549 passed, 4 skipped in 147.64s
```

(The final run after the new tests were added is in §11; it is 2595 passed,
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
rationale's assignment for its expected file. The file is not reproduced here;
it is tracked and its identity is:

| artifact | path | sha256 |
|---|---|---|
| rationale (the partition) | `benchmarks/fixture/domains.rationale.yaml` | `436f0432003a7370c120271e3f235d2da7a094d4bcc8deea3ee954b11c621d17` |

Per document it records the member, the membership reason, the query-side
`cue`, the defensible alternative and `rejected_because`; the inverse map above
is the same 8 assignments. Each row of `golden-domains.yaml`
(`b3c8069c6c504c754f945120a397c63db12865405d475850197c97a45e56cea9`) equals the
rationale's assignment for its expected file, and the test cited above is what
keeps a stale copy from surviving: the block that used to sit here asserted a
digest that nothing verified, so an edit to the rationale would have left a
wrong copy under a wrong digest. Read the file, not a quotation of it.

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

The override itself is committed — it is the only reproducible form of the
partition that produced the headline, and it was previously untracked, which
made the block that used to sit here the sole copy:

| artifact | path | sha256 |
|---|---|---|
| deployment override (3-way arm) | `benchmarks/scope-runs/domains.override.yaml` | `d3fae42d05975266de627eac73e667b85f86d221cc4a19bebd3d728d17142350` |

It is 8 paths, one `domains:` entry each, keyed by `Path(corpus.path) / <relative
path>` **as walked, from the repository root** — `benchmarks/fixture/corpus/api_reference.md`,
not `corpus/api_reference.md` and not an absolute path — the committed copy is
byte-identical to the one the headline run loaded, and a scoped payload records
it by path and digest so a re-projection that reorders or reformats the keys is
visible in `provenance` rather than silent. The comparison is verbatim
(`domains.py` `DomainAssigner.authored_ids` and `report_unmatched`), so the wrong
root is a 0/8 match that a scoped run reports as `0 documents; mean 0.00` and,
before guaipeca#292, exited 0 on. An override that does not match this rule is
now refused at index time — see `check_override_keys` in
`src/guaipeca/domains.py`.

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
0.320 hit@1 (`dense-scoped-ops.json`), confirming the shared call site is
scoped in both modes.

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
lookup. `hit@1 = 0.920` sits at the top of the measured partition-dependence
band 0.760–0.920 (§7.5), inside the premises' required [0.76, 0.92];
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

**What these controls can and cannot establish.** Forcing every row into one
member can only hit the rows whose expected file lives in that member — 4/25
for `reference`, 13/25 for `usage`, 8/25 for `ops` — and the observed 0.160 /
0.480 / 0.280 are 4/4, 12/13 and 7/8 of those ceilings. The three values
therefore encode **member composition** and are not comparable to each other
or to the 0.560 unscoped number across different denominators; a wrongness
gradient cannot be read off them. What they do establish is the useful part:
the R@5 collapse (1.000 → 0.160–0.520) when the scope excludes the expected
document, and the per-member miss pattern. They do not measure "how much a
wrong scope hurts" in any graded sense, and no re-run would: a per-row forced
scope is the honest control, and its ceiling is a property of the fixture, not
of the control.

### 7.5 Sensitivity runs (the 9-row assignment measured)

**The 2-way docs/ops coarsening** (broader partition): `dom:docs@1` =
`api_reference.md`, `changelog.md`, `faq.md`, `long_pdf.pdf`, `overview.md`;
`dom:ops@1` = `config_guide.md`, `retention_policy.md`,
`troubleshooting.md`. Separate index generation
`gen-20261230t015914-289998-a1b0`; scoped golden
`/tmp/pl269impl-2way/golden-2way.yaml` (a run scratch file, not committed because
it is not the partition this report measures; the member lists above fully
determine it). Payload `benchmarks/scope-runs/sensitivity-2way.json`.

```
hybrid   1.000  1.000  0.867  0.901  0.760  1.000  25
```

**`long_pdf.pdf` moved from `usage` to `ops`** — the documented alternative for
the file that is the expected document for **9 of 25 rows** (rows 5, 11, 12,
13, 14, 15, 16, 18, 20), and the one assignment whose move carries that many
rows. Same 3-way taxonomy otherwise, so the resulting members are
`dom:usage@1` = {`faq.md`, `overview.md`} (2), `dom:reference@1` =
{`api_reference.md`, `changelog.md`} (2), `dom:ops@1` = {`config_guide.md`,
`retention_policy.md`, `troubleshooting.md`, `long_pdf.pdf`} (4). Separate index
generation `gen-20261230t024356-388807-00dd`. Golden set
`benchmarks/scope-runs/golden-long-pdf-ops.yaml` (the same 25 rows, the 9
`long_pdf.pdf` scopes at `dom:ops@1`; `rows_sha256` equal to every other arm's,
so the questions are unchanged). Payload
`benchmarks/scope-runs/sensitivity-long-pdf-ops.json`.

```
$ PYTHONPATH=src python tools/eval_retrieval.py --config /tmp/pl269impl-f2/config.yaml \
    --queries /tmp/pl269impl-f2/golden-f2.yaml --modes hybrid \
    --cutoffs 5,10 --json /tmp/pl269impl-f2/sensitivity-long-pdf-ops.json
G3 partition gate: in-scope documents per scored row: 2 documents: 8 rows; 4 documents: 17 rows; mean 3.36
hybrid   1.000  1.000  0.920  0.941  0.840  1.000  25
```

**Measured 21/25 = 0.840**, MRR 0.920, NDCG 0.941, R@5 1.000; mean in-scope
3.36 and **no singleton rows**, so G3 passes on the histogram alone without
printing its low-mean warning.

**Against the prediction.** The adjudication, before this run, predicted
**0.84–0.88 (21–22/25)**, mean in-scope **3.36**, no singletons. Measured:
**0.840 (21/25)**, mean **3.36**, no singletons. The measurement is inside the
predicted band and the partition shape matched exactly. The prediction is
published here unchanged — it is not adjusted toward the result, and the fact
that 0.840 sits at the low edge of it rather than at 0.88 is recorded as the
one point where the re-derivation was optimistic. The mechanism was predicted
from rows 11 and 20 (`troubleshooting.md`, `dom:ops@1`, their only removed
competitor); the measurement puts one of them right and one of them wrong, and
adds two rows the prediction did not name:

| row | expected | oracle rank | this run's rank | what happened | predicted? |
|---:|---|---:|---:|---|---|
| 9 | `config_guide.md` | 1 | **2** | `long_pdf.pdf` was the row's remaining in-scope competitor; it now shares `ops` with the expected file, and a second `long_pdf.pdf` chunk outranks `config_guide.md` | no |
| 11 | `long_pdf.pdf` | 1 | **2** | co-domained with `troubleshooting.md`; the filter no longer removes the competitor that already led the unscoped list | yes |
| 15 | `long_pdf.pdf` | 2 | **1** | `faq.md` leaves the member, so the competitor that outranked it is gone — the one row that moves the other way, as predicted | yes |
| 20 | `long_pdf.pdf` | 1 | **1** | still rank 1: the co-domained `troubleshooting.md` does not outrank it inside the narrowed set | no (predicted rank 2) |
| 21 | `overview.md` | 1 | **2** | `faq.md` survives co-domained in `usage` and edges `overview.md` | no |
| 25 | `retention_policy.md` | 2 | **2** | unchanged: `config_guide.md` still ranks 1 inside `ops` | — |

Net: −1 (row 9), −1 (row 11), +1 (row 15), −1 (row 21) → 0.920 − 3/25 = **0.840**.
The published band is therefore **0.760–0.920 across three measured partitions
(2-way, oracle 3-way, `long_pdf.pdf`→ops)**; the headline sits inside it, and
the alternative that carries 9/25 rows is no longer the unmeasured one.

**The changelog move is published as a coarseness probe, not partition
evidence.** `changelog.md` → `usage` (generation `…cdb8`, payload
`benchmarks/scope-runs/sensitivity-changelog-usage.json`) keeps hit@1 at 0.920
and lowers MRR to 0.953 and NDCG to 0.965; per row, only row 15 moves, rank
2 → 3. It is not counted in the band, for two reasons that are properties of
the partition rather than of the number:

- It makes `dom:reference@1` a **singleton** (`api_reference.md` only), so rows
  1, 2, 4 and 24 keep exactly one document — 4 of 25 rows (16 %) are the
  document lookup G3 exists to catch, and their `hit@1` is 4/4 by construction.
  The gate histogram is `1 document: 4 rows; 3 documents: 8 rows; 4 documents:
  13 rows, mean 3.20` — no refusal on the all-rows-one rule, four singleton rows
  published rather than hidden.
- It **contradicts the shipped taxonomy**: `domains.yaml:21` says the reference
  member holds "the API reference and the changelog", and the usage description
  does not mention a changelog. A partition that contradicts the taxonomy it
  ships with cannot be one of the taxonomy's points on a band.

It is kept, not dropped, because it is the second documented alternative and
because "0.920 unchanged" is a real reading — as a coarseness probe whose
`hit@1` is not counted as partition evidence.

**The taxonomy sentence this report owes.** The eight assignments were fixed
before any run and none was revised after seeing a result; seven carry a
documented alternative, and the one whose move can change the headline across
nine rows is now measured. The weakest rule of the eight is
`long_pdf.pdf → usage`: it is the expected file for 9 of 25 rows, both members'
positive rules admit the document (usage's "walks an administrator through
installing, operating or maintaining it" and ops's "configure, diagnose, or
govern a running deployment" both fit a manual that does all four), and the
tie-break on record is a reader-journey argument rather than a membership rule.
Its documented alternative, `dom:ops@1`, scores **21/25 = 0.840** against
23/25 = 0.920 here, so the headline is one side of a measured judgement, not
the better of two untested ones. The partition is authored, defensible and
published, but not thereby correct: nothing in this run distinguishes a
partition that is right from one that happens to help.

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
headlined. The 2-way sensitivity keeps 3 or 5 files per row, and the
`long_pdf.pdf`→ops sensitivity 2 or 4 with a mean of 3.36 (§7.5), so both pass
the all-rows-one rule too.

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
in 24 rows and two in one — that passes, with mean 1.04, and two lines are
printed: the histogram and, because 1.04 is below `PARTITION_MEAN_FLOOR = 1.5`,
a second `warning: G3 flags this partition` line saying the number is
published, not refused. It cannot see a row left unscoped: it refuses only when
every scored row is scoped, and the harness prints a warning that **counts**
those rows ("the unscoped 1 of 25 scored rows") without naming them — it never
names a row. It counts documents, not chunks or their relevance, and it cannot
tell whether a two-document scope is a genuine filter or a coin flip between
the expected file and its only competitor. The `mean < 1.5` condition is a
warning, not a refusal, as specified. This partiality is stated in the code's
docstring and in the refusal message itself: a gate known to be partial is
honest; a gate believed complete is not.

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
| (sensitivities `…cdb8`, `…a1b0`, `…00dd`, degenerate `…b615`) | per-file sha set `a70867142fb6…`, 27/27, same model and `search` values | | | | |

The only difference between the unscoped and oracle rows is the scope column
(and therefore the file digest of the fixture that carries it), which is the
declared `varies: {scope}`. The wrong controls vary only `{scope}` from the
unscoped run; their golden file is the same. The degenerate run varies
`{taxonomy, override, generation}` — a different index by construction — and
is compared only on the per-row results, where it is equal. The three
sensitivity runs likewise vary `{taxonomy, override, generation}` and are
reported as sensitivity, not as members of the main bracket. The last row is
the answer to the issue's "do not compare across generations as if they were
controlled": the four non-headline generations carry the identical per-file
sha set (`a70867142fb6…`, 8 paths), 27/27 chunks/vectors, the same model and
dimensions and the same resolved `search` values as `…7c8d` (the `…00dd`
payload additionally records `modes`). Only the stored domain
metadata differs, which is the recorded unavoidable difference; the corpus is
the same corpus, so the band compares partitions, not snapshots.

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
  sensitivity **0.760**, `long_pdf.pdf`→ops sensitivity **0.840**. Each is
  labelled with its mode (`hybrid`), its partition and its committed payload
  under `benchmarks/scope-runs/`.
- A partition-dependence band **0.760–0.920** across three measured partitions
  (the 3-way, the 2-way, and `long_pdf.pdf`→ops), with the partitions published
  and the three non-headline generations shown to share the headline corpus.
- That the alternative carrying the most rows was tested: `long_pdf.pdf`, the
  expected document for 9 of 25 rows, moved to its documented `ops` member
  scores 21/25, inside the band. See the taxonomy sentence below.
- The mechanical facts in §8: 23/25 rank-1; 2 rank-2; 17/25 rows keep at least
  two in-scope files in the unscoped top-5; mean 1.80.
- The degenerate-partition equality: a one-member partition reproduces the
  unscoped run exactly. That is a property of the instrument, not a result.

**May not claim:**

- Any answer-quality improvement. R@5 is already 1.000; recall cannot improve
  where the candidate set is complete. The answerable pass was not run; no
  answer or judge was consulted.
- Any adjudication inside the plateau: the 0.920-vs-0.760-vs-0.840 spread, the
  0.88 partition quoted in the premises, and the row-9 / row-11 / row-15 /
  row-21 / row-25 misses are single-query moves at n=5/kind (1/5 = 0.20 per
  kind, 0.04 macro). They are published, not ranked.
- The issue's go/no-go. It is unmeetable on n=25, n=5/kind, one corpus, one
  model; that is a fixture-size limit, carried here rather than dropped.
- That the taxonomy is *right*. It is defensible, not correct; 7 of 8
  assignments have a defensible alternative and the one that carries nine rows
  is now measured, which moves it from unmeasured to measured, not from wrong
  to right. **The eight assignments were fixed before any run and none was
  revised after a result. The weakest rule is `long_pdf.pdf → usage`: it is the
  expected file for 9 of 25 rows, both members' positive rules admit the
  document, and the tie-break on record is a reader-journey argument rather
  than a membership rule. Its alternative scores 0.840 against 0.920, so the
  headline is one side of a measured judgement — and the partition is authored,
  defensible and published, but not thereby correct; nothing in this run
  distinguishes a partition that is right from one that happens to help.**
- That the three wrong-domain controls form a wrongness gradient (§7.4): each
  sits near its member-composition ceiling, so only the R@5 collapse and the
  per-member miss are readable.
- Anything about the changelog move as partition evidence (§7.5): it makes
  `dom:reference@1` a singleton for four rows and contradicts `domains.yaml:21`.
  Its `hit@1` is a coarseness reading, not a point on the band.
- Anything about `top_k > 5` or generalisation beyond 8 documents and one
  model. The per-row delivered counts are in the JSON; no `top_k` claim is
  built on them.

## 11. Verification and limits

- **`src/` diff empty.** `git diff --stat ef92f0a -- src/` is empty; only
  `tools/eval_retrieval.py`, `benchmarks/README.md`, the three new fixture
  files (`domains.yaml`, `domains.rationale.yaml`, `golden-domains.yaml`), the
  two new test files, the twelve artifacts under `benchmarks/scope-runs/` and
  this report changed.
- **Unscoped pin:** `0.560 / 0.750 / 0.814 / R@5 1.000`, reproduced; the base
  harness payload is byte-identical after `generated_at` removal.
- **Oracle:** `hit@1 = 0.920`, at the top of the measured 0.760–0.920 band
  (§7.5); `R@5 = 1.000`; not a 1.000 lookup. G3's histogram on the oracle run is
  printed above: 2 documents in 4 rows, 3 documents in 21 rows, mean 2.84, no
  refusal.
- **`long_pdf.pdf`→ops sensitivity:** 21/25 = 0.840, MRR 0.920, NDCG 0.941,
  R@5 1.000; G3 histogram `2 documents: 8 rows; 4 documents: 17 rows, mean
  3.36`, no singleton and no low-mean warning. Inside the prediction
  (0.84–0.88) and the partition shape matched (mean 3.36, no singletons); the
  per-row differences from the oracle are rows 9 (−1), 11 (−1), 15 (+1), 21
  (−1). §7.5.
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
  4 skipped (pre-new-test run); final run at HEAD: **2595 passed, 4 skipped
  in 149.41s**. No stop condition triggered.
- **Limits:** one corpus (8 documents, 27 chunks), one model
  (`all-MiniLM-L6-v2`, 384d), 25 queries (5 per kind), one machine, scratch
  `data_dir`; the oracle is an authored partition, not an agent's choice; no
  target leg, no bm25 scope, no answerable pass.
- The run config's `data_dir` is `/tmp/pl269impl/data` (and
  `/tmp/pl269impl-f2/data` for the `long_pdf.pdf`→ops run); the committed
  config's is `~/.guaipeca/benchmark-data`. The committed taxonomy is
  byte-identical to the one copied beside the run config (`sha256 b523…`). The
  scratch configs are not committed: each is the committed config with
  `indexing.data_dir` repointed, so a re-run at any path reproduces them. The
  override, the ten payloads and the one extra golden set **are** committed
  under `benchmarks/scope-runs/` (§0.1); each payload's run directory is
  rewritten to `<run>` and nothing else was edited.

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

The committed fixture files, the payloads under `benchmarks/scope-runs/` and
this report are the reviewable artifacts; the scratch configs are run data and
are not committed. The §0 table, §7.5's measured scores and §2's dense
cross-check recompute from committed payloads: `benchmarks/scope-runs/<arm>.json`,
`reports[0].metrics` for the macro row and `reports[0].per_query[*].rank` for the
per-row table; the dense 0.320 is `dense-scoped-ops.json`'s `metrics.hit@1`.

**The `long_pdf.pdf`→ops run (the one added in the fix round):**

```bash
# 1. Scratch config: the committed config with indexing.data_dir repointed;
#    benchmarks/fixture/domains.yaml copied beside it (byte-identical).
# 2. Override: benchmarks/scope-runs/domains.override.yaml (committed) with
#    only long_pdf.pdf moved to dom:ops@1, written to
#    <data_dir>/corpora/benchmark-docs/domains.override.yaml.
# 3. Index:
python -m guaipeca --config <f2>/config.yaml index --force
# 4. Run against the committed golden set for that partition:
python tools/eval_retrieval.py --config <f2>/config.yaml \
  --queries benchmarks/scope-runs/golden-long-pdf-ops.yaml --modes hybrid \
  --cutoffs 5,10 --json <run>/sensitivity-long-pdf-ops.json
# => hybrid 1.000 1.000 0.920 0.941 0.840 1.000 25
#    G3: 2 documents: 8 rows; 4 documents: 17 rows; mean 3.36
```
