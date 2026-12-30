# flask documentation supplement corpus (fixture-devdocs)

This directory is a **100-page** subset of the flask documentation, used as a
second, larger retrieval corpus for the Guaipeca benchmark. It exists so the
benchmark can measure `hit@1` over an outcome space wider than the 8-file
`benchmarks/fixture/` set.

## Licence: CC BY-SA 4.0, **not MIT**

The pages in `corpus/` are **adapted material from the flask documentation,
licensed under CC BY-SA 4.0 — not the repository's MIT licence.** See
`LICENCE` for the full attribution (creator, source, copyright notice,
licence link, disclaimer, share-alike note) and the modification statement.
Redistributing `corpus/*.md` requires keeping them CC BY-SA 4.0 with that
attribution. The rest of the repository remains MIT; this directory is the one
CC BY-SA 4.0 island in it.

## Provenance

- **Original material:** the flask documentation (Flask / Pallets contributors),
  https://flask.palletsprojects.com/
- **Copy used:** devdocs.io's flask documentation, redistributed in the
  CodeRAG-Bench `library-documentation` dataset
  (`library_docs.json`, https://github.com/code-rag-bench/code-rag-bench).
  Retrieval date: 2026-12-30.
- **Acquisition:** reproducible and scripted, never a download into the repo.
  `tools/devdocs_supplement.py` reads the upstream payload from outside the
  repository and writes `corpus/`:

  ```bash
  python tools/devdocs_supplement.py \
      --source /tmp/library_docs.json \
      --out benchmarks/fixture-devdocs/corpus
  ```

  A rerun on the same payload reproduces the directory byte for byte. (A rerun
  into a non-empty target only overwrites the stems it writes; files from an
  earlier run that the new subset does not produce are left in place, so point
  `--out` at an empty directory.)

## Subset rule

`flask` pages with `len(doc_content) >= 400`, sorted by `doc_id` and capped at
100. Measured on the 2026-12-30 payload: **174 available · 100 selected**.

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

**Proof (run on this directory):** 100 × 100 lowercased substring check → **0
relations**; 100-vs-8 check against the existing fixture basenames → **0
relations** (both directions). `tools/devdocs_supplement.py` also asserts this
on every run (`assert_no_substring_relations`).

**Heading vs stem:** the heading is the real `doc_id`; the filename is the stem.
They are allowed to differ because `_matches` matches on basenames and never on
headings — the heading is free-form and only feeds the section id.

## Corrected figures (measured 2026-12-30; supersede the plan's estimates)

`plan-devdocs.md` carried mixed-unit and over-predicted numbers. The measured
figures for this corpus are:

| property | corrected figure | plan's stale figure |
|---|---|---|
| available flask pages (≥400 chars) | **174** | 174 |
| selected (cap 100, `doc_id` sort) | **100** | 100 |
| raw bytes | **199,849 B** | 198,711 (chars) |
| transformed bytes (with `##` heading) | **204,686 B** | 203,548 (chars) |
| median page length (chars) | **620** | 616 |
| chunks at `max_size: 2000`, `split_on_headings: true` | **177** (100 pages) | 161 |

Note: the plan's byte figures were **character** counts; 79 of 100 pages carry
non-ASCII, so measured in bytes throughout they are 199,849 → 204,686. The
plan's "161 chunks" under-predicted. The corpus produces **177 chunks across
100 pages**: 7 pages exceed `max_size: 2000` and split into sub-chunks, so 100
section headings become 177 chunks. (An earlier count of 178 was the phantom
`#` section described below, now fixed in the chunker.) (Indexing this
directory's own `README.md` would add 9 more chunks — which is exactly why the
notice files live beside `corpus/`, not inside it; see Layout.)

## One section per page

After the level-1 heading rule (`src/guaipeca/chunking.py`), a page yields
**exactly one section**, whose heading is the page's `doc_id` — so the corpus
produces **100 section ids for 100 pages**, and no chunk carries a heading
derived from a `#` comment inside the flattened body. A column-0 `#` line
(`# MyResponseClass subclass.` in two flask pages) is document title only until
a `##` has opened; after that it is content. `tests/test_devdocs_supplement.py`
enforces the per-page invariant against the committed files.

## Layout

```
benchmarks/fixture-devdocs/
  LICENCE               # CC BY-SA 4.0 attribution + modification statement
  README.md             # this file
  corpus/
    <stem>.md           # exactly 100 pages, each "## <doc_id>\n\n<body>"
```

The notice files sit **beside** `corpus/`, not inside it. The indexer walks the
configured `corpus/` path and indexes every `.md` it finds
(`src/guaipeca/index.py:_scan_files`, `os.walk` + extension filter with
`.md` in `extensions`); a `README.md` inside `corpus/` would be indexed as a
ninth-chunk pseudo-page and inflate the chunk count and the document set. Keeping
the notice adjacent to `corpus/` avoids that while still travelling with the
pages — the `LICENCE` and this `README.md` are what must accompany `corpus/*.md`
on redistribution.

A future `benchmarks/fixture-devdocs/config.yaml` and `golden.yaml` load this
corpus as a single `devdocs` corpus (`path: ./benchmarks/fixture-devdocs/corpus`).
This directory adds only the corpus and its notice; it does not touch
`benchmarks/fixture/`.
