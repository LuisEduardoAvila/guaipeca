# flask + pandas documentation supplement corpus (fixture-devdocs)

This directory is a **340-page** subset of two documentation libraries — 100
flask pages and 240 pandas pages — used as a second, larger retrieval corpus for
the Guaipeca benchmark. It exists so the benchmark can measure `hit@1` over an
outcome space wider than the 8-file `benchmarks/fixture/` set.

## Licence: two families, two BSD 3-Clause notices, **neither is MIT**

- `corpus/*.md` — **100 flask pages**, adapted material under **BSD 3-Clause**
  (`Copyright 2010 Pallets`).
- `corpus/pandas/*.md` — **240 pandas pages**, adapted material under
  **BSD 3-Clause** (pandas copyright).

See `LICENCE` for the full attribution per family (creator, source, copyright
notice, licence text, disclaimer, modification statement) and the
**coexistence** paragraph. The rest of the repository remains MIT; this
directory holds documentation pages that are not.

**The corpus is not MIT, and it is not CC BY-SA either.** Both families are
BSD 3-Clause — permissive, with no share-alike clause. The previous version of
this README said the flask pages were CC BY-SA 4.0; that was wrong. Flask's own
documentation licence is BSD-3-Clause (`pallets/flask` `docs/license.rst`
states that the licence covers the documentation), so the earlier share-alike
claim had no premise. Each family's notice governs its own subtree, and both
notices must travel with their pages.

## Provenance

- **Original material:** the flask documentation (Flask / Pallets contributors,
  https://flask.palletsprojects.com/) and the pandas documentation (pandas
  development team, https://pandas.pydata.org/docs/).
- **Copy used:** devdocs.io's flask and pandas documentation, redistributed in the
  CodeRAG-Bench `library-documentation` dataset
  (`library_docs.json`, https://github.com/code-rag-bench/code-rag-bench,
  sha256 `340a9d88eef54ce96050633194e90994162ccf0204783586cef8cfe09761f1e9`).
  Retrieval date: 2026-12-30.
- **Acquisition:** reproducible and scripted, never a download into the repo.
  `tools/devdocs_supplement.py` reads the upstream payload from outside the
  repository and writes the committed layout: the 100 flask pages flat into
  `--out`, the 240 pandas pages into `--out/pandas/`:

  ```bash
  python tools/devdocs_supplement.py \
      --source /tmp/library_docs.json \
      --out benchmarks/fixture-devdocs/corpus
  ```

  A rerun on the same payload into an empty directory reproduces the committed
  tree byte for byte. (A rerun into a non-empty target only overwrites the
  stems it writes; files from an earlier run that the new subset does not
  produce are left in place, so point `--out` at an empty directory.) The
  script checks the payload sha256, pins the per-family counts (`BUNDLES` /
  `EXPECTED`) and exits 1 if the written subset does not match them.

## Subset rule

Per family, pages with `len(doc_content) >= 400`, sorted by `doc_id` and capped.
Measured on the 2026-12-30 payload:

| family | available (≥400 chars) | cap | selected | why the cap |
|---|---:|---:|---:|---|
| `flask` | 174 | 100 | **100** | load-bearing: at 174 the stems collide (`flask-Request-class` ⊂ `flask-request-class`) |
| `pandas` | 1,056 | 240 | **240** | the cap that clears the distinctness gate with room; the 240th `doc_id` is `pandas.reference.api.pandas.dataframe.asfreq` |

**The cap is a `doc_id` prefix, not a sample.** The 240 `pandas` pages are the
lowest 240 ids, which biases the set toward `pandas.api.extensions`,
`pandas.api.index` and `pandas.api.interchange` before it reaches
`pandas.api.dataframe`. Stated here because a reader who wants an even spread
needs a different rule (stratified selection), which is a tool change, not a
corpus change.

## The `## doc_id` transform

Each page is the upstream `doc_content` with exactly one line prepended:

```
## <doc_id>
<blank line>
<doc_content, byte-identical to the payload>
```

The body is byte-identical **to the payload** — devdocs.io's normalised
`doc_content`, not the rendered flask documentation (see `LICENCE`,
"Modifications made").

The heading is level-2 because the section chunker only splits on `##`
(`src/guaipeca/chunking.py:230-232`); a level-1 heading would leave the page
unstructured. The heading carries the **real `doc_id`** (e.g.
`flask.Blueprint.route`); the filename carries a collision-free stem (below).

## Filename scheme — flat stem, no dot nesting, provably substring-free

`tools/eval_retrieval.py:_matches` (`:337-342`) is a **plain substring test on
the basename**. So no filename stem may be a substring of another, in either
direction — otherwise a golden row expecting page A also matches page B.

The scheme terminates every stem with a role marker that no other stem can
carry as an interior substring:

| page kind | stem | example |
|---|---|---|
| class page | `<lib>-<owner, '.'→'-'>-class` | `flask-Blueprint-class`, `flask-cli-FlaskGroup-class` |
| member page | `<lib>-<owner, '.'→'-'>-<member>()` | `flask-Blueprint-route()`, `flask-cli-FlaskGroup-main()` |

A page is a **class page** iff its dotted parent is not itself an anchor in the
payload; otherwise it is a **member page**. This keeps names readable: reading
`ls` shows `flask-Blueprint-class` next to `flask-Blueprint-route()`.

**Why it is substring-free:** a class stem ends in `-class`, every member stem
ends in `()`, and neither marker occurs inside the other. Two member stems that
would collide differ only by a prefix member name (`after_request` vs
`after_request_funcs`); the trailing `)` of the shorter one breaks the prefix.

**Precondition — the rule is collision-free for *these* ids, not by
construction.** Two things break it, both reproduced against the real
`slug()` and both impossible for Python doc ids:

- A member named literally `class` (`flask.Owner.class`) yields the stem
  `flask-Owner-class()`, and the class page `flask.Owner` yields
  `flask-Owner-class` — a proper prefix of it. `class` is a Python keyword, so no
  doc id can carry it.
- Dots and hyphens both flatten to `-`, so `flask.a.b` and `flask.a-b` are one
  stem `flask-a-b-class`. Python anchor names contain no hyphens.

Both are fail-safe in code: `acquire` builds the whole stem map and calls
`assert_no_substring_relations` before it creates or writes `--out`, and an
duplicate stem aborts with `SystemExit` at the `if stem in pages` check. So a
collision stops the run with nothing written, rather than producing an
ambiguous corpus.

**Proof (run on this directory):** 340 × 340 lowercased substring check → **0
relations**; 340-vs-7 check against the existing fixture basenames → **0
relations** (both directions). `tools/devdocs_supplement.py` also asserts this
on every run (`assert_no_substring_relations`), per family and before it writes
anything. The flask and pandas stems cannot collide with each other either: both
families prefix with their library name, and `flask-…` is not a substring of
`pandas-…`.

The `pandas` ids nest deeply (`pandas.reference.api.pandas.api.extensions.…`),
so their stems are long but still flat and still terminate with the role marker
(`…-class` / `…()`).

**Heading vs stem:** the heading is the real `doc_id`; the filename is the stem.
They are allowed to differ because `_matches` matches on basenames and never on
headings — the heading is free-form and only feeds the section id.

## Corrected figures (flask measured 2026-12-30; pandas and the totals added in #290)

`plan-devdocs.md` carried mixed-unit and over-predicted numbers. The measured
figures for this corpus are below. **All of them were re-counted against the
committed tree at `f7f3e2e`; the probe's retrieval figures are not here — they
live in [`probe-report.md`](probe-report.md).**

The `flask` family (100 pages, unchanged by #290):

| property | corrected figure | plan's stale figure |
|---|---|---|
| available flask pages (≥400 chars) | **174** | 174 |
| selected (cap 100, `doc_id` sort) | **100** | 100 |
| raw bytes | **199,849 B** | 198,711 (chars) |
| transformed bytes (with `##` heading) | **204,686 B** | 203,548 (chars) |
| median page length (chars, body only) | **620** | 616 |
| chunks at `max_size: 2000`, `split_on_headings: true` | **177** (100 pages) | 161 |

Note: the plan's byte figures were **character** counts; 79 of 100 pages carry
non-ASCII, so measured in bytes throughout they are 199,849 → 204,686. The
plan's "161 chunks" under-predicted. The family produces **177 chunks across
100 pages**: 7 pages exceed `max_size: 2000` and split into sub-chunks, so 100
section headings become 177 chunks. (An earlier count of 178 was the phantom
`#` section described below, now fixed in the chunker.) (Indexing this
directory's own `README.md` would add **21 chunks at the committed
`max_size: 2000`** (`config.yaml:26`) — measured at `ad9b82d`, where this file
is 476 lines. It was **16** at `5315eca`, where this note was written and the
file was 351 lines, so the `14` it used to quote was never the committed
setting's count at either commit: `14` is what this file yields at
`max_size: 8000` at `ad9b82d` (`12` at `5315eca`), a setting this fixture never
runs. The count follows sections and `max_size` boundaries, not line count — a few added
lines add no chunk, so notice files live beside `corpus/`, not inside it; see Layout.)

The `pandas` family and the two families together, measured the same way
(`pandas@240`, issue #290):

| property | pandas (240 pages) | both families |
|---|---:|---:|
| raw bytes | **370,276 B** | 570,125 B |
| transformed bytes (with `##` heading) | **385,431 B** | 590,117 B |
| median page length (chars, body only) | **1,081** | — |
| pages carrying non-ASCII | **83** | 162 |
| chunks at the committed chunking settings | **305** | **482** |
| pages that split into > 1 chunk | **53** | **60** |

**Totals: 340 pages, 482 chunks, 340 section ids, 60 pages split.** The
split counts add exactly (7 + 53 = 60). `transformed bytes` is the on-disk
size of every page under `corpus/` (590,117 B); `raw bytes` subtracts the
`## <doc_id>` heading line and its blank line from each page (570,125 B), so a
reader can reproduce it by stripping the first two lines of every file.
`median page length` is the page body in characters, excluding that heading —
counting the whole file instead gives 676 (flask) and 1,152 (pandas).

**Distinctness (issue #290).** Measured with the whitespace-normalised
body-inside-any-other-page test (Test B, the strict form):

| set | pages | distinct bodies | rate |
|---|---:|---:|---:|
| flask alone (the shipped corpus) | 100 | **14** | 0.140 |
| pandas alone | 240 | **240** | **1.000** |
| both families | 340 | **254** | 0.747 |

`pandas` contributes 240 distinct bodies and shadows none; the shadowed 86 are
the flask pages that sit inside a `*-class` page. **The corpus's shadow rate
does not improve by adding a clean family** — the distinct **count** does, 14 →
254 (18×). Report the count, not the rate.

## The mixed-family rows — and why `3 of 9` is not a failure rate

`golden.yaml` carries **35 rows**: the ten flask probe rows above, and 25
mixed-family rows added in #290 that put a flask page and a pandas page in the
same top-k. Nine of the 25 are **mixed-b**: one query whose plausible answer
sits on a same-named page in each family (both are named in the row's `arms:`, the
wrong one in `must_not:`). The other 16 rows are counted elsewhere — nine
`mixed-a` (a flask target with a pandas distractor) and seven `mixed-c`
(neutral queries naming neither family). `must_not` is not a `mixed-b` marker
alone: ten rows carry one, including the relabelled `how do I delete an item`.

Measured on the committed payloads, both arms, default top-10:

| split | rows | what it means |
|---|---:|---|
| `against` | **3** | the wrong arm ranks **above** the expected page |
| `favoured` | **6** | the expected page ranks **above** the wrong arm, which is still in the top-10 |

`must_not` is an assertion as well as an admission: a wrong arm at **rank 1** is
a row-level failure, listed in `must_not_violations`. Per mode the
**new-rule arm** reports:

| mode | violations | rows (wrong arm at rank 1) |
|---|---:|---|
| dense | 3 | `prefix` (expect @2), `register` (expect @3), `remove`/"delete" (expect @3) |
| hybrid | 3 | the same three rows (expect @4, @3, @5) |
| bm25 | 0 | — |

The **same three rows in both arms** (`probe-run-old-rule.json` reports the
identical six dense/hybrid violations), so the violations are a property of the
mixed-family corpus, not of either chunking rule.

**The caveat, stated where the number is. The ten `mixed-b` candidates were
selected on observed retrieval ranks** — the row exists only because the wrong
arm ranked top-5 in at least one mode — **so `3 of 9` describes a challenge set
and must not be read as a failure rate.** (Nine is the count of rows that carry
a `split`; the tenth, `how do I delete an item`, was relabelled `mixed-a` in
`940101c` because its query says "delete" while the expected page says
"remove", so it is a favoured control at best.) The three `against` rows are
**not** the violation rows: `how do I set one value` is `against` with the wrong
arm at rank 2, never rank 1, and therefore violates nothing; and `how do I
delete an item`, though the query says "delete", is one of the three row-level
failures while carrying no `split`. A rate would also be counted over rows the
corpus was never sampled to represent.

## What the probe reads on this corpus — and what did not stay the same

The 10-row `golden.yaml` probe was re-proved on the grown corpus in both arms
(new rule vs the rule at `f2335c3`), and **`probe-report.md` §9–§10 is the only
place those retrieval figures live**. It is deliberately not restated here, so
there is one table to keep true. Three things in it are easy to misread:

- **The hybrid `hit@1` reproduction is genuine, not a stability claim.** The
  first version of the report measured it on the 100-page flask-only corpus,
  and the grown corpus measures it again with **an identical hybrid rank
  vector — no hybrid row moves** — while the composition changed in the other
  modes. The full mapping from each 100-page figure is
  [`probe-report.md`](probe-report.md) §9.
- **The probe set is not intact.** Two rows were demoted to `witness` in
  `golden.yaml` — **row 2** (hybrid improved while dense inverted as pandas
  pages outranked the flask page) and **row 9** (the fix consolidates three
  phantom class-page fragments into one longer chunk that outranks the expected
  page, so its hybrid probe never fires under the old rule and the move is in
  the wrong direction for a probe). **Two strong rows survive:** row 1 at rank
  level and row 6 at chunk level.
- **The pandas pages are competitors, not probes.** None of the ten probe rows
  has a pandas page as its `expect:`, so the probe measures how flask answers
  survive 240 new distractors; it does not test pandas chunking. The mixed
  rows are where pandas pages appear as expectations — 19 of the 35 rows name
  one — and they are not part of this probe.

## One section per page

After the level-1 heading rule (`src/guaipeca/chunking.py`), a page yields
**exactly one section**, whose heading is the page's `doc_id` — so the corpus
produces **340 section ids for 340 pages**, and no chunk carries a heading
derived from a `#` comment inside the flattened body. A column-0 `#` line
(`# MyResponseClass subclass.` in two flask pages) is document title only until
a `##` has opened; after that it is content. `tests/test_devdocs_supplement.py`
enforces the per-page invariant against the committed files.

**Section grain is `{1: N}` and is not a property this source can give.**
Every DevDocs library measured (flask, werkzeug, numpy, pandas, django) yields
one section per page, because the transform writes exactly one `##` per page and
DevDocs' `doc_content` carries no `##` of its own. This corpus therefore does
**not** deliver section grain; what it adds is **chunk grain** — 482 chunks over
340 pages, 60 of which split — which is selection *within* a page. See issue
#290 for the decision to drop section grain rather than claim it.

The `pandas` bodies carry **no** column-0 `#` line at all (0 of 240), and neither
do the other 99 flask pages: the only two pages in the corpus with a column-0
`#` line are the two flask `Response` pages named above (`flask-Response-class.md`,
`flask-Response-force_type().md`), each carrying `# MyResponseClass subclass.`
and `# convert any WSGI application into a response object`. They are the
defect the probe's row 1 and row 6 exist to catch.

## Layout

```
benchmarks/fixture-devdocs/
  LICENCE               # §1 flask BSD 3-Clause, §2 pandas BSD 3-Clause, + coexistence
  README.md             # this file
  config.yaml           # one corpus: `devdocs` (corpus/, both families)
  golden.yaml           # 35 rows: the 10 flask probe rows + 25 mixed-family rows
  domains.rationale.yaml # the page-by-page partition, keyed by `doc_id`, + the taxonomy pin
  corpus/
    <stem>.md           # exactly 100 flask pages, each "## <doc_id>\n\n<body>"
    pandas/
      <stem>.md         # exactly 240 pandas pages, same transform
```

There is deliberately **no `domains.yaml`** here: a taxonomy beside `config.yaml`
is a feature flip that reclassifies the corpus and makes the committed unscoped
`probe-run.json` unreproducible. The taxonomy is generated into a scratch path
by `tools/generate_domains_taxonomy.py` and its bytes are pinned by
`taxonomy_sha256` in `domains.rationale.yaml`. See *The four scope arms* below.

The notice files sit **beside** `corpus/`, not inside it, and not inside
`corpus/pandas/` either. The indexer walks the
configured `corpus/` path and indexes every `.md` it finds
(`src/guaipeca/index.py:_scan_files`, `os.walk` + extension filter with
`.md` in `extensions`); a `README.md` inside `corpus/` would be indexed as a
pseudo-page and inflate the chunk count and the document set. Keeping
the notice adjacent to `corpus/` avoids that while still travelling with the
pages — the `LICENCE` and this `README.md` are what must accompany the pages on
redistribution.

**Why `corpus/pandas/` and not a flat `corpus/`.** `_scan_files` recurses, so a
flat directory would index the same 340 files. The nested directory exists for
the **notice**: each family has its own copyright holder and attribution, and
`LICENCE` §2 is the pandas notice beside the pandas pages. It also keeps the
two families' pages visibly separated even though both are under the same
licence family.

**What the nesting costs.** A section id is derived from the page's
`source_path` (`chunking._make_section_id`), so pandas section ids carry the
`corpus/pandas/…` prefix. That prefix is harmless: `tools/eval_retrieval.py:_matches`
tests both the full `source_path` and its basename, so every golden row is
unaffected by either family's path — including the 25 mixed-family rows, whose
`expect` and `must_not` entries are bare basenames.

`config.yaml` and `golden.yaml` load this directory as **one corpus**, `devdocs`,
over `corpus/`; `_scan_files` recurses, so that single entry indexes all 340
files and 482 chunks. An earlier version of the config also carried a
`devdocs-pandas` entry over `corpus/pandas/`; it indexed the same 240 pandas
files a second time (305 duplicate chunks, 787 chunk entries across the two
entries), and no golden row used it. It was removed. This directory does not
touch `benchmarks/fixture/`.

## `probe-run.json` is an unscoped record — and what keeps it honest

`probe-run.json` was written by a run over `config.yaml` with **no
`domains.yaml` beside it**: schema 1.6, 35 scored queries, 10 payload keys, and
no `provenance`/`domain_taxonomy_version` anywhere. A taxonomy placed beside that
config is a feature flip — the next index run classifies the corpus and the
payload grows a `scope` block — so the file is **never regenerated or
overwritten**. `tests/test_devdocs_supplement.py` holds the record's
precondition — `test_config_carries_no_taxonomy`, **added by this branch** in
its first commit `da22eaa` (it does not exist at `5315eca`, and it is
byte-identical from `da22eaa` to the head), which asserts the live provider is
`None` — and its shape (`test_committed_payload_reproduces_the_unscoped_shape`,
`test_unscoped_payload_shape_is_exactly_these_keys`).

The fourth test, `test_committed_payload_pins_an_unclassified_generation`, names
the index generation the committed numbers came from. That generation is 8.7 MB
and cannot be committed, so the test **skips** on a machine that does not have
it and fails on a machine where a taxonomy has reclassified it. To pin one:

```bash
PYTHONPATH=src .venv/bin/python -m guaipeca --config benchmarks/fixture-devdocs/config.yaml index --force
export PROBE_RUN_GENERATION="$(python3 -c "import json;print(json.load(open('$HOME/.guaipeca/devdocs-data/corpora/devdocs/current.json'))['generation'])")"
```

Set `PROBE_RUN_DATA_DIR` to read the generation from a data dir other than the
config's own. Build it **before** any `domains.yaml` exists beside this config:
a rebuild in place over a classified corpus replaces the unclassified generation
this pin names.

## The four scope arms, measured

A taxonomy for this corpus exists (guaipeca#292) and it is **generated, never
committed**. This section is the record of what the four arms measure.

| arm | what it is | dense `hit@1` | hybrid `hit@1` |
|---|---|---:|---:|
| **none** | the committed payload: an unscoped run over 340 pages, no `domains.yaml` anywhere | **0.571** | **0.629** |
| **taxonomy present, unused** | the taxonomy loaded, nothing classified (no override) — the flip without the scope | **0.571** | **0.629** |
| **correct scope** | every row scoped to the member its `expect` page is assigned to | **0.686** | **0.686** |
| **wrong scope** | every row scoped to the member its `expect` page is **not** in | **0.000** | **0.000** |

Read the four rows knowing four things, stated here because each is easy to
get wrong:

- **A wrong scope costs the answer entirely — and the candidate set is not
empty.** It is not a lower rank and not a graded penalty: the expected page is
excluded from the candidate set *before ranking*, so the arm scores `0.000`.
But that set is the wrong family — 100 or 240 pages — and every row still
returns five results. `0.000` is a **miss** on every row: the expected page is
not among the five, while the five are the wrong family's pages. It is kept as
a **third arm** rather than folded into any statement about `none` — the arm's
content is forward-looking: this is what targeting a scope wrongly costs.
- **Correct scope is the ceiling, not a capability — and it is not free
information.** `0.686` is what a perfect scope decision pays, but the perfect
decision is not available from the query for every row: **7 of the 35 rows
carry no word that occurs in only one family's pages under exact whole-word
matching** (rows 18, 27, 28, 29, 32, 33, 35); an 8th, **row 34**, joins only
under plural folding (`collection` singular is flask-only, `collections` plural
occurs in both). The count is **7 under exact whole-word matching; 8 if plurals
are folded (row 34)**. Rows 27 (`how do I register my own class`) and 35 (`how
do I set one value`) hold under either reading: `register`, `class`, `set`,
`value` and `one` all occur in both families, so neither query contains a
single discriminating word and the correct member is **not** nameable from it.
The ceiling therefore mixes a scope decision the query can make with one it
cannot; it is not only that a query named its own library. It was raised by
excluding the wrong family from the candidate set before ranking. Read it as
the most this corpus can pay under a perfect scope decision, and read the
unscoped arm as what is paid today.
- **The eleven misses inside the correct scope are competition inside the
correct family — and they are the improvement target.** Even with the scope
perfect, eleven rows miss `hit@1` in each mode: dense rows 4, 7, 13, 14, 15,
16, 18, 19, 22, 24 and 27; hybrid rows 9, 13, 15, 16, 18, 19, 21, 22, 24, 26
and 30. The competitors are not all siblings of the same class: row 4 (dense)
loses to `flask-Flask-make_response()`, row 13 to a sibling `extensiondtype`
page, and row 22 to `pandas.cut` in both modes — and rows 15 (both modes) and
19 (hybrid) never reach the top-10 at all. Scope removes the *wrong* family,
not the right family's internal competitors: the remaining `0.314` below
`1.000` is retrieval quality inside the correct family. **That `0.314` is the
improvement target, not a caveat.**
- **`must_not` measures nothing under a correct scope.** The wrong-family page is
excluded before ranking, so `must_not_rank` is `None` on every correctly scoped
row and the assertion cannot fire. `must_not` violations occur **only** under a
wrong scope, where the wrong arm is the only thing left to retrieve: **6
violations dense, 5 hybrid**, all under the wrong-scope arm.

**Two arms coincide, and it is not an equivalence claim.** `none` and
`taxonomy present, unused` report the same `hit@1` because a taxonomy with no
override classifies nothing — the assigner stores no domain record (the reader
reports it as `default`, not as a `dom:unknown` assignment) and the candidate
set is unchanged. That is the flip's *cost of non-use*, established by
measurement, not a statement that scoping is free.

**How the taxonomy is obtained now that it is not committed.** It is generated
per run into a scratch path:

```bash
PYTHONPATH=src .venv/bin/python tools/generate_domains_taxonomy.py --check                  # vs the pin
PYTHONPATH=src .venv/bin/python tools/generate_domains_taxonomy.py --out <scratch-dir>      # writes domains.yaml
PYTHONPATH=src .venv/bin/python tools/project_domains.py --check \
    --config <scratch-dir>/config.yaml --write <scratch-dir>/domains.override.yaml
```

**Installing the override: two roots, and never beside `config.yaml`.** The index
reads a corpus's override at `<data_dir>/corpora/<corpus>/domains.override.yaml`
(here `~/.guaipeca/devdocs-data/corpora/devdocs/domains.override.yaml`), while
the taxonomy resolves beside the *active config file*. The location is fixed by
the loader, not by taste: `guaipeca.domains.load_assigner` reads
`<index_dir>/domains.override.yaml` (`src/guaipeca/domains.py:881`), called with
the corpus's `index_dir` from `src/guaipeca/search.py:2130-2133`, so a portable
file beside `config.yaml` would never be opened. The two roots are also why the
file cannot be committed: its keys are the corpus paths as walked by the machine
that produced them, which is why `project_domains.py --write` refuses any path
inside a git work tree. Install
the projected file, rebuild so the generation's records carry the assignment,
and only then measure (from the repository root; the corpus path is relative):

```bash
mkdir -p ~/.guaipeca/devdocs-data/corpora/devdocs
cp <scratch-dir>/domains.override.yaml \
   ~/.guaipeca/devdocs-data/corpora/devdocs/domains.override.yaml
PYTHONPATH=src .venv/bin/python tools/eval_retrieval.py \
    --config <scratch-dir>/config.yaml --queries benchmarks/fixture-devdocs/golden.yaml \
    --modes hybrid --domains dom:web-request@1 --reindex --json <run-dir>/scoped.json
```

`--reindex` is required after **any** change to the override: a scoped run scores
from the generation's stored assignment, so an edited or removed file makes G4
refuse (exit 1, no table, no JSON) and name `--reindex` as the remedy. Chain the
steps with `&&` (or test `$?`): a refusal prints to stderr and exits 1, so a
recipe chained with `;` will install the next artefact anyway.

What pins the taxonomy's content is the `taxonomy_sha256` value in
`domains.rationale.yaml`: that file **is** committed (it is keyed by `doc_id`,
which is portable), it carries the digest of the generator's exact output, and
`--check` fails when the two diverge. The 340-page **partition has its own
pin**, `partition_sha256` in the same file: it is the digest of the sorted
`doc_id: member` assignment, and `tools/project_domains.py --check` fails when
the rationale no longer matches it — the taxonomy digest cannot see a
membership edit because a flip leaves the generator untouched. So a taxonomy
edit is a two-file change in one commit (generator + `taxonomy_sha256`) and a
membership edit is a two-file change in one commit (rationale +
`partition_sha256`); neither can drift without a red.
`tools/generate_domains_taxonomy.py --out` and `tools/project_domains.py
--write` refuse any path inside a git work tree, so neither generated file can
be committed by accident. The per-page justification stays in
`domains.rationale.yaml`; only the 43-line taxonomy moved out.
