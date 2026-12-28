# MCP tool reference

Guaipeca exposes fourteen MCP tools. Each mirrors a `guaipeca` CLI subcommand, with one
deliberate exception: `index` refuses (indexing is CLI-only — run `guaipeca index <corpus>`);
the command-line surface is in [`CLI.md`](CLI.md). The retrieval-quality harness that scores
`search` lives in [`../benchmarks/README.md`](../benchmarks/README.md); the README carries its
[summary](../README.md#retrieval-quality-benchmark).

## Identifiers, descriptors, and paths

Six different strings can name the same document or section. None is interchangeable with
another; each is accepted only where its bullet says so.

- **target id** — `gpc://<corpus>/<kind>/<handle>`. A `document` or `section` handle is `doc-`
  or `sec-` followed by 16 hex digits; a `corpus` row is `gpc://<corpus>/corpus/<corpus name>`.
  The corpus segment is percent-encoded. Returned by `list_targets` and on every `search` row;
  accepted only by `search(targets=[...])`.
- **descriptor** — `<corpus>:<source_path>` for a document, `<corpus>:<source_path>#<16-hex fragment>`
  for a section, parsed from its delimiters (the first `:` and the last `#`). It is *not* an id:
  no MCP tool accepts a descriptor; `list_targets` returns one on each row for identification,
  and the tools take `source_path` instead.
- **`source_path`** — the recorded path, returned by `list_documents`, by every `search` row, and
  by the document rows of `list_targets`. Accepted by `get_document` and by `get_toc(document=...)`.
- **chunk `section_id`** — 16 hex digits for a `##` section, `unstructured:<16 hex>` for a
  headingless document; `sha256(source_path + ':' + heading)[:16]` in both cases (the second
  hashes `source_path` only). Accepted by `search(section_filter=...)`.
- **section target handle** — `sec-` plus 16 hex digits, `sha256(document handle + ':' + heading)[:16]`.
  It is the `target_id` of a section row, and `section_filter` does not accept it.
- **`chunk_id`** — `<corpus>:<16 hex digits>`, accepted only by `get_chunk`.

The two section identifiers name the same section with different values, because they hash
different identity terms (the path versus the minted document handle). What a `section_mode`
search returns depends on how the call is narrowed:

- **Unscoped, or narrowed with `targets`/`domains`** — section rows, each carrying its
  `section_id` and a `target_id`: the section's `sec-…` handle where the heading has one, the
  document's otherwise.
- **Narrowed with `targets`/`domains` and a `section_filter`** — still section rows carrying both
  ids: the filter is applied as an intersection inside the normal retrieval and the section
  aggregation runs on what survives. A filter composes with a narrowing; it does not suppress
  `section_mode`.
- **`section_filter` alone** — the legacy filter route, which returns chunk rows whose `target_id`
  is the document's, not the section's.

Because document rows carry `source_path`, no client needs to split a descriptor to navigate.

## Tools

### search
Search across indexed corpora. Returns summary + location + score.
```
search(query="HFM data audit", top_k=5, corpora=["epm-docs"], hybrid=true, return_mode="chunks")
search(query="consolidation", section_mode=true)
search(query="revenue", section_filter="Financial Statements")
```

**section_mode** groups results by document section, returning full section text instead of individual chunks.
**section_filter** restricts search to a specific section (by a chunk `section_id` — the 16-hex value on a search result row, not a section target's `sec-…` handle — or heading path prefix), whenever it is provided. On its own the filter takes the legacy filter route and returns chunk rows whose `target_id` is the document's, each with a `chunk_id` and no section `heading`. Combined with a narrowing (`targets` or `domains`) the filter is applied as an intersection inside the normal retrieval, so `section_mode` still applies: the call returns section rows carrying both `section_id` and a `target_id` — the section's `sec-…` handle where the heading has one — and no `chunk_id`.

**return_mode** controls result granularity:
- `chunks` (default) — returns individual chunks with summary, location, and score
- `documents` — returns full source documents, deduplicated by path, with best chunk score as document score. The path is the indexed `source_path`, not a parse of `location`, so a document whose path contains `#` is returned.
- `auto` — returns chunks if total result size < `search.max_chars` (default 8000), otherwise collapses to documents

**Argument validation:** `top_k` must be an integer — a numeric string like
`"5"` is coerced — and is clamped to 1–200; `corpora` must be a list of corpus
names (a bare string is treated as a one-element list); `return_mode` must be
`chunks`, `documents` or `auto`; `section_filter` must be a non-empty string of
at most 4096 characters — a non-string, empty, or all-whitespace value is
rejected before any corpus is touched. Invalid values are rejected with an error
naming the offending argument. `targets` and `domains` are lists of strings (a
bare string is one element), capped at 20 and 16 entries before dedupe.

**corpora semantics:** omit `corpora` to search every corpus; pass an explicit
empty list `[]` to search *nothing* — an empty success (`total: 0`), not an
error and not a fallthrough to all corpora. Duplicate names are searched once
(order-preserving dedupe); the raw list is capped at 20 entries before dedupe.
`section_filter` is a section ID or heading prefix, not prose — leading and
trailing whitespace is stripped before matching, so `" Chapter 3 "` matches
`Chapter 3`.

**targets and domains — narrowing before ranking.** `targets` takes target
**ids** (`gpc://<corpus>/<kind>/<handle>`, at most 20) and `domains` takes domain
ids (at most 16); neither takes descriptors. A descriptor, a `source_path`, and the two 16-hex
section ids are defined under [Identifiers, descriptors, and paths](#identifiers-descriptors-and-paths). Both narrow the candidate set
*before* ranking, so a target the unscoped top-k window would never reach is
still found. Narrowing does not change a surviving candidate's **dense
similarity** score, but in **hybrid** mode the fused `score` is min-max
normalised within each narrowed set and includes a rank term, so narrowing
can change a surviving row's fused score and its order. Discover the ids
with `list_targets` first:

```
list_targets(corpus="epm-docs", kind="document")
search(query="consolidation close", corpora=["epm-docs"],
       targets=["gpc://epm-docs/document/doc-3f9a1c07b2d4e685"])
```

- Omit a parameter to keep today's behaviour; pass an explicit `[]` to select
  **nothing** (an empty success, `total: 0`). An empty list selects nothing on
  `search`; on `list_targets` it means no filter — the two tools differ on that
  one input, deliberately, because they are different tools.
- `targets` and `domains` compose by intersection, and either composes with
  `section_filter` (the section becomes an intersection of chunk positions).
- A corpus-kind id (`gpc://epm-docs/corpus/epm-docs`) selects that whole corpus.
- Every result row, in every return mode, carries `target_id` and `domains` —
  whether or not either parameter was supplied. `target_id` is `null` (key
  present) for a chunk whose document the index cannot resolve. A row kept
  **only** by an inferred domain assignment additionally carries
  `domain_match: "inferred"`; the key is absent otherwise.
- Argument shape: a bare string is treated as a one-element list, a non-string
  element is rejected with the argument and its index named, and the **raw**
  list is capped at 20/16 before dedupe.

**Errors from a scoped search.** Where the refusal is raised decides its shape.

*Rejected before the search runs* — a non-string element, a list over 20
(`targets`) or 16 (`domains`) entries, or a value that is neither a string nor
a list — is refused by the tool handler itself. The result is a text-only
error: `isError` set, the message naming the argument (and the element's
index), and **no** `error_code` or `error_details`. `corpora`'s own list cap
has always answered this way, and these follow it; the search never starts, so
no scoped-search envelope is built.

*Refused by the search itself* — a malformed id, a target that does not exist
or has gone stale, an unknown domain, and a scope conflict — keeps the
envelope: the body is a JSON document carrying `error_code` and
`error_details`, and the result is an error. Legacy failures (an unknown
corpus, an invalid `return_mode`) keep today's text-only error.

| Code | When | Remedy |
|---|---|---|
| `invalid_argument` | an id that does not parse as a `gpc://` target id | fix the id the message names |
| `target_not_found` | a well-formed id that no target has | `list_targets`; for a section that has no target, use its document target |
| `target_stale` | a named document's source changed after the index was built | re-index, then retry; or `list_targets` |
| `domain_unknown` | a requested domain id is not in the active taxonomy (or none is active) | `list_targets` (its rows show ids and it accepts a `domains` filter), or the deployment's taxonomy file |
| `scope_conflict` | `corpora` does not cover a target's corpus | drop one of the two |

`search` does not produce `target_ambiguous`: `targets` takes ids, and an id
denotes at most one target.

**max_distance** sets a relevance floor for dense hits, so an off-topic query can return an
empty result set instead of the least-bad chunk:

```python
search(query="HFM data audit", top_k=5, corpora=["epm-docs"], max_distance=0.55)
```

Distance is `1 - cosine similarity`, so **lower is stricter**: `0.55` keeps hits whose cosine is
at least `0.45`. It is configurable per corpus and globally (`search.max_distance`), and as
`--max-distance` on the CLI. Omitting it preserves the previous behaviour exactly.

Behaviour worth knowing:

- **BM25-only hits are never filtered.** They have no dense score to judge, and hybrid exists to
  catch exact-token matches the embedder misses — an error code or product name is often a
  low-similarity, high-value hit. They report `"distance": null`.
- **All hits filtered is a success, not an error**: `{"results": [], "total": 0,
  "max_distance_applied": true, "filtered_by_distance": N}`. A partial filter reports the same
  counter, so a shrunk result set can be told apart from a query that simply matched less.
- **No default is shipped.** The usable value depends on corpus, embedding model, and query mix.
  Measure it with `tools/eval_retrieval.py --calibrate`, which reports the on-topic and off-topic
  distance distributions per corpus; pick the separation point. Corpora small enough to have no
  distribution (single-digit chunk counts) cannot be calibrated and should be left unset.
- `status` reports the active floor per corpus, so an empty result can be attributed to filtering
  rather than a broken index.
> **Note:** `dedup_sections` is **not** an MCP tool argument. It is an option on the internal `Searcher.search()` method (`dedup_sections=true`), available when using Guaipeca as a Python library — it collapses results sharing a `section_id`, keeping only the best-scoring chunk per section. It is not exposed over MCP, and the `search` tool does not accept it.

> **Note on table formatting:** Raw chunk output (`return_mode="chunks"`) may show markdown tables with rows run-together (no blank lines between rows). This is expected — the chunker treats tables as atomic units and preserves row adjacency. For properly formatted tables, use `get_document` or `get_chunk` to retrieve the full text with original formatting.

### get_chunk
Retrieve full chunk text by chunk_id from search results.
```
get_chunk(chunk_id="epm-docs:a1b2c3d4e5f67890")
```

### get_document
Retrieve the full converted text (markdown) of a document by corpus and source_path. Returns text content plus metadata (filename, file size, chunk count).
```
get_document(corpus="epm-docs", source_path="/path/to/docs/report.pdf")
```

### list_documents
List all indexed documents in a corpus (or all corpora if no corpus specified). Returns source_path, filename, chunk count, file size, and last_indexed timestamp.
```
list_documents(corpus="epm-docs")
list_documents()  # all corpora
```

### list_targets
List target ids and their metadata, optionally ranked by a question. Read-only, over the stored
registry and document records: no conversion, no LLM call. A row carries `target_id`, `kind`,
`descriptor`, `state`, `chunk_count`, `last_indexed` and the stored `domains` array; a **document**
row also carries `source_path` (the same string `list_documents` reports, and the same one a `search`
row carries); with
`query`, it also carries `score` and `reasons`. `total` counts before the page, `next_cursor`
continues it, `taxonomy_version` is the active taxonomy's version (or `null`), and `match`
reports `ambiguous`/`no_match` explicitly rather than picking a target.

| Input | Type | Default | Meaning |
|---|---|---|---|
| `corpus` | string | omit = all corpora | restrict to one corpus |
| `kind` | `corpus`/`document`/`section` | `document` | the level to list |
| `domains` | array of domain ids, max 16 | omit = no filter | keep targets with a matching stored assignment |
| `include_stale` | boolean | `false` | also list targets whose state is `stale` or `missing` |
| `limit` | integer 1–200 | `50` | page size |
| `cursor` | string | omit = first page | opaque position from `next_cursor` |
| `query` | string | omit = unranked | rank by fastembed cosine on the domain labels; BM25 breaks a tie |
| `min_score` | number | omit = no floor | caller-supplied score floor; requires `query` |

```
list_targets(corpus="epm-docs", query="retention requirements", limit=10)
list_targets(kind="section", domains=["dom:finance.consolidation@1"])
list_targets(kind="corpus")   # assignments are per document/section: no domains or query here
```

A stored domain id that the active taxonomy no longer holds is reported with its id and no
label; a **requested** id that is not in the taxonomy is `domain_unknown`, and a malformed one is
`invalid_argument`. A filter that matches nothing is a success with `total: 0` and
`match.no_match: true`. There is no internal score floor: a candidate with no label scores `0.0`
and is returned unless `min_score` removes it.

### index
**Refuses. Indexing is CLI-only.** The tool no longer builds an index (guaipeca#193): a build
assembles a complete generation folder and publishes it with one atomic pointer replace, under the
corpus lock, and that is `guaipeca index`'s job. Every call returns an error naming the command to
run instead:
```
index(corpus="all", force=false)   # -> error: Indexing is CLI-only; run 'guaipeca index <corpus>'.
```

### status
Get corpus statistics: chunk counts, indexed files.
```
status()
```

### list_folders
List corpora that accept file uploads via the upload tool. Returns corpus name, path, topic, and allowed extensions.
```
list_folders()
```

### upload
Upload a file to a corpus for conversion and indexing. File content must be base64-encoded. Only corpora listed in `upload.allow` can receive files. The server records every upload in a per-corpus manifest (`uploaded.json`); overwriting an existing filename is refused unless the server uploaded that file itself or the corpus sets `upload.replace` to `true`. Malformed base64 (anything outside the base64 alphabet is rejected, not silently dropped), empty content, and whitespace-only content are all refused, and a refused upload writes nothing — no file, no temp file, no manifest entry.
```
upload(corpus="epm-docs", filename="report.pdf", content="<base64>", index=true)
```

The file operation always runs; `index=true` no longer reindexes. The result carries
`"indexed": false` and `"index_refused": "Indexing is CLI-only; run 'guaipeca index <corpus>'."`,
and no generation is published. With `index=false` the result is unchanged (no refusal key).
An MCP upload/delete is a file operation only; until `guaipeca index` runs, the corpus keeps
serving its previous generation and the new file is not searchable.

### get_toc
Get the table of contents for a corpus or a specific document. Returns a nested tree of headings with chunk counts, or a list of all documents with their top-level headings. Non-structured documents return a `structured: false` flag. A `document` that names no indexed document is an error (`Document not found: <value> in corpus <corpus>`); `structured: false` means an indexed document with no heading markers.
```
get_toc(corpus="epm-docs")
get_toc(corpus="epm-docs", document="/path/to/report.md")
```

### delete
Delete a file from a corpus that accepts uploads. Only corpora listed in `upload.allow` can have files deleted, and only files the server uploaded itself (tracked in the upload manifest) may be deleted. A file whose content was edited outside the API is refused as drift. `index=true` no longer reindexes: the result carries `"indexed": false` and `"index_refused"` naming `guaipeca index`, so the stale chunks stay until the next CLI run. Delete-then-upload is the documented replacement flow but is **not atomic**: a delete followed by a failed (refused) upload leaves the document missing, so clients should validate the payload before deleting.
```
delete(corpus="epm-docs", filename="report.pdf", index=true)
```

The deletion always runs; `index=true` no longer reindexes (same `indexed: false` /
`index_refused` envelope as `upload`). With `index=false` the result is unchanged.
An MCP upload/delete is a file operation only; until `guaipeca index` runs, the corpus keeps
serving its previous generation and the new file is not searchable.

### uploads_status
Show the upload-manifest state of a corpus: tracked files, drifted files (edited outside the API), orphan files on disk that were never uploaded through the server, and manifest entries with no file left. Read-only.
```
uploads_status(corpus="epm-docs")
```

### uploads_prune
Remove stale upload-manifest entries (entries whose file no longer exists on disk). Never deletes files. Dry run by default; pass `apply=true` to rewrite the manifest.
```
uploads_prune(corpus="epm-docs", apply=false)
```

### uploads_adopt
Adopt pre-existing corpus files into the upload manifest so the server manages them: `uploads-status` stops reporting them as orphans, and upload-over/delete work without `upload.replace`. `source="index"` reuses the corpus's `file_hashes.json` — only files the indexer actually read are adopted, and a file that changed since indexing is reported as drifted and not adopted. `source="all"` hashes every allowed-extension file in the corpus directory and lists files the index never read (they stay unsearchable until the next `guaipeca index`); a file the indexer read but whose bytes changed since indexing is reported as drifted and not adopted. Dry run by default; pass `apply=true` to write. Existing manifest entries are never overwritten. Only flat files in the corpus root are addressable: `source="index"` reports nested and outside index keys as skipped, while `source="all"` only looks at the corpus root by design. `apply` must be a boolean; any other value is an error rather than a permission to write.
```
uploads_adopt(corpus="epm-docs", source="index", apply=false)
```

### ToC-Aware Search Features

Guaipeca supports three STAIR-inspired features that leverage document structure:

- **Section mode** (`section_mode=true`): Groups search results by their document section, concatenating all chunks in each section. Useful for retrieving complete sections rather than fragments.
- **Section filter** (`section_filter="heading text"`): Restricts search to chunks within a specific section. Useful for searching within a chapter or section.
- **ToC re-ranking** (`search.toc_rerank: true` in config): Boosts results whose heading path contains query terms. Non-structured documents are not re-ranked.

**Non-structured documents** (no heading markers) degrade gracefully: `heading_path` is empty, `section_id` uses `"unstructured:{hash}"`, `get_toc` returns `structured: false`, `section_filter` returns all chunks from that document, and `toc_rerank` skips re-ranking.

**`heading_path` semantics** (v0.3.4+): `heading_path` contains only the document title (`#`, level 1) and the enclosing section heading (`##`, level 2). Deep headings (`###`, `####`, etc.) are part of the section content but do NOT appear in `heading_path`. This ensures `section_id` is always derived from the `##` section heading, so chunks within the same section share the same `section_id`; two `##` sections with the same heading text in one document are **not** distinguished — `section_id` hashes the heading text, not its position, so both occurrences share one id, `section_mode` returns their text as one section, and neither occurrence gets a section target.


## Agent navigation workflow

The five steps below go from a question to a section's text using only values a previous
response returned. Do not construct an id, a `section_id` or a `chunk_id` yourself; read it
off the row.

**1 — Discover.** `search(query="<question>", corpora=["<corpus>"], top_k=5)` returns chunk
rows ordered by `score`. Each row carries `source_path`, the **document** target in `target_id`,
its own `section_id` and its `chunk_id`.

**2 — Confirm the document.** `list_targets(corpus="<corpus>", kind="document")` returns one
row per live document with `target_id`, `descriptor`, `state` and `chunk_count`; a document row
also carries `source_path`. Match the step-1 `source_path` to find the target and check the
`chunk_count` you expect. `list_documents(corpus="<corpus>")` reports the same `chunk_count` for
the same `source_path`, but it lists stale and missing files too, where `list_targets` hides
them unless `include_stale=true`.

**3 — Select a section.** `search(query="<question>", corpora=["<corpus>"],
targets=["<target_id>"], section_mode=true, top_k=10)` returns one row per section with at
least one chunk in the top-k hits: `heading`, `section_id`, the row's `target_id` and full
section text. A section with its own target carries `gpc://<corpus>/section/sec-…`; a section
with no section target (the headingless pseudo-section, or a repeated `##` heading) carries the
document target instead — a document that repeats a `##` heading merges both occurrences into one
section row, because sections are keyed by heading text, not position. When the intent is to
enumerate every section, set `top_k` at least to
the `chunk_count` step 2 reported — up to the tool's cap of 200; a section with no chunk in the
top-k window is omitted silently. A document with more than 200 chunks therefore takes more than
one call: walk its sections one at a time, by section target with `section_mode=true` or by
`section_filter`.

**4 — Retrieve.** A `section_mode` row has no `chunk_id`. Take its `section_id` to
`search(query="<terms>", corpora=["<corpus>"], section_filter="<section_id>")`, which returns
chunk rows inside that section, then pass one row's `chunk_id` to `get_chunk(chunk_id="<chunk_id>")`
for the chunk's full text.

**5 — Broaden or refine.** Drop `targets` to search the whole corpus again, add `domains` to
narrow by taxonomy, or raise `top_k`.

### Which shape carries which id

| Shape | `target_id` | `section_id` | `chunk_id` |
|---|---|---|---|
| `search` chunk row | document target | yes | yes |
| `search` with `section_mode=true` | section target, else document target | yes | **no** |
| `search` with `return_mode="documents"` | document target | no | no |
| `list_targets` document row | that document's id | no | no |
| `list_targets` section row | that section's id | no | no |
| `get_toc` node | **no id at all** — headings only | no | no |
| `get_chunk` | no `target_id` | yes | yes |

### Inspecting a document's structure

`get_toc(corpus="<corpus>", document="<source_path>")` returns the heading tree, or
`structured: false` with a real `chunk_count` for an indexed document with no heading markers.
`document` must be the recorded `source_path` string exactly; a resolved, `./`-prefixed or
trailing-slash form of the same path is refused. An omitted or empty `document` means the corpus
listing. A non-empty `document` that names no indexed document is an error (`Document not found:
<value> in corpus <corpus>`); a tracked file that converted to no chunks is not, and answers
`chunk_count: 0`.

### Reading a section in one call, and its limits

`search(section_mode=true)` returns a section's whole text — every chunk of that section, not
only the matching ones — for every section the search reaches. A section can also be fetched by
its own id in one call: name its `sec-…` target in `targets` with `section_mode=true`, and the
section is in scope however little the query matches it, so `top_k=1` returns it whole — unless a
relevance floor is configured and removes every hit. `top_k` still bounds the chunks retrieved
before aggregation, so any section with no chunk in that window is omitted silently, even when it
was named as a target. The `section_filter` + `get_chunk` route is the fallback for a section with
no section target to name (the headingless pseudo-section, a repeated `##` heading) or when only
its 16-hex `section_id` is known. It returns every chunk of the section, whether or not the
chunk matches the query, and it has two limits: `top_k` is capped at 200, and the rows are
score-ordered, so a long section's tail is lost when `top_k` is below its chunk count.

### When the target was wrong

A wrong-but-live target is **not an error**. Naming a document that exists returns that
document's best-matching chunks — a normal success body with the wrong `source_path` on every
row, and no field that marks the mistake. `total: 0` is ambiguous: it can mean (a) a corpus whose
indexed files were deleted after indexing (the search drops chunks whose file is gone, while
`list_targets` still reports the document `live`), (b) a live document with no chunks, (c) a
`section_filter` or relevance floor that removed every hit, or (d) a wrong target whose
intersection is empty. To recover, first re-issue the search without `targets`; then compare each
row's `source_path` with the document you meant.
