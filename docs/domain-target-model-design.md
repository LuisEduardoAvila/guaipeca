# Design: domain, target and scope for agent navigation

Status: **proposal — not implemented.** Issue: #251. Baseline: `main` @ `3c7c9f0`.
Parent initiative: #250. Implementation is deferred to #252–#257; the target registry and the
target-id lifecycle are this contract's requirement and need an implementation issue that is
not yet filed (§4, DQ2).

> **Everything in this note that is not backed by a `file:line` describes a proposal.**
> The tools, parameters, fields, files and identifiers introduced in §3.2 and §5–§10 do not
> exist today. No example in this note was executed, and none can be: the tools it calls are not
> implemented, and implementing them is a non-goal of #251 (§14). Where the note says what
> *does* exist, it cites the line at `3c7c9f0` that shows it.

## 1. What exists today

The storage and retrieval model has exactly four levels and one free-text subject label.
No domain, target or scope vocabulary exists in the source: the words do not occur as
concepts, and no tool accepts or returns a target or domain identifier.

| Level | What it is | Identifier today | Where |
|---|---|---|---|
| corpus | a configured document collection with its own directory, its own FAISS index and its own BM25 index; the only top-level retrieval boundary | `name`, a config string that may not contain `/`, `\`, NUL or `:` | `src/guaipeca/config.py:116-126`, `src/guaipeca/index.py:212-213`, `src/guaipeca/index.py:248`, name validation `src/guaipeca/config.py:104-111` |
| document | one indexed source file | its `source_path`, the path string the index records — absolute when `corpus.path` is absolute | returned at `src/guaipeca/index.py:2258-2265`; consumed by `get_document` (`src/guaipeca/mcp_server.py:236-239`) |
| section | the region under one `##` heading | `section_id` = `sha256(source_path + ":" + heading)[:16]`, or `unstructured:<hash>` when the document has no headings | `src/guaipeca/chunking.py:91-108` |
| chunk | one retrieval unit of text | `id` = `sha256(source_path:heading:offset)[:16]`, addressed over MCP as `<corpus>:<id>` | `src/guaipeca/chunking.py:85-88`, `src/guaipeca/index.py:754` |

Three facts about that model constrain everything below, and each is a current absence, not
a proposal:

1. **There is no level between corpus and document, and none above corpus.** The tree has no
   `collection` and no `document group` concept. `list_folders` lists **corpora that accept
   uploads** — name, path, topic, extensions (`src/guaipeca/uploads.py:258-281`,
   `src/guaipeca/mcp_server.py:299-308`); it is not a document-group surface. This design
   therefore does not introduce either level (§3, §12).
2. **The only subject-area label is `topic`**: one free-text string per corpus, default
   empty (`src/guaipeca/config.py:120`). It is surfaced in search results
   (`src/guaipeca/index.py:760`) and in `list_folders`, and it never narrows anything: no MCP
   tool takes a topic argument, and `search` has no such property
   (`src/guaipeca/mcp_server.py:124-202`). `topic` is the thing a domain would *replace*, not
   a domain that exists.
3. **The chunk record has a metadata slot with no producer.** `Chunk.metadata` is a dict
   (`src/guaipeca/chunking.py:30`), persisted in `metadata.json` (`src/guaipeca/chunking.py:66`,
   `src/guaipeca/index.py:1274-1276`) and read back on load (`src/guaipeca/index.py:1094`).
   But every chunk the production chunker builds omits the argument
   (`src/guaipeca/chunking.py:175-183` is the structured path; the other constructions are
   `:433` and `:464`), so the slot is always `{}`. There is no `tags` metadata anywhere, and
   no document-level record: document data is recomputed per read from `source_path`
   (`src/guaipeca/index.py:2237-2256`), and `file_hashes.json` maps path to sha256 only
   (`src/guaipeca/index.py:1764`).

Consequence for this note: a design may *fill* the chunk slot and may *propose* a document
record. It may not describe either as populated.

## 2. Terms

Criterion 1 asks: "- [ ] Concepts and hierarchy are unambiguous." This section and §3 are the
answer: one definition per term, one enumerated hierarchy, and explicit separation
sentences.

Every term below is defined in this table and nowhere else in this document; later sections
use these definitions and do not restate them.

| Term | Definition |
|---|---|
| **corpus** | The top-level retrieval boundary of §1: one configured document collection with its own directory and its own dense and sparse indexes. A corpus is the largest unit a call can select, and indexes are never shared across corpora. |
| **document** | One indexed source file inside one corpus. Its address today is its `source_path` — the path string the index records, which is absolute when the configured `corpus.path` is absolute and relative otherwise; that path is the only document identity the index stores. |
| **section** | The region of a document under one `##` heading, as delimited by the chunker. Headings deeper than `##` belong to the section's content, not to its identity. A document with no `##` heading has no section (§3). |
| **chunk** | One retrieval unit produced by the chunker, from a section or from a document that has no section. Chunks are what `search` returns and what `get_chunk` retrieves. |
| **generation** | One index build of one corpus: the `gen-<id>` directory the indexer writes and the index pointer names (`src/guaipeca/layout.py:1-27`, `:59-63`). An id derived from a path or a heading is guaranteed only within the generation that computed it; a minted target id outlives every generation. |
| **domain** | A label, drawn from a taxonomy, naming the subject area a target is about. A domain narrows the candidate targets of a call; it never addresses one. |
| **domain id** | The canonical string form of a domain: `dom:<namespace>(.<segment>)*@<taxonomy version>`, for example `dom:finance.consolidation@1`. Membership in a taxonomy is what makes a string a domain id. |
| **taxonomy** | A curated, closed, versioned list of domain ids with an optional parent relation between them. It is authored and reviewed outside the index; the index only records which of its members apply. |
| **taxonomy version** | The positive integer naming one published revision of a taxonomy. It is part of every domain id, so two revisions never collide. |
| **target** | A retrieval boundary an agent can name in a call. There are exactly three target kinds: corpus, document and section. |
| **target kind** | One of `corpus`, `document`, `section` — the level of the hierarchy a target sits at. |
| **target id** | The stable address of a target: `gpc://<corpus>/<kind>/<handle>`. A **corpus** target id is the corpus name; a **document** target id is minted once and stored, not derived from a path or a heading; a **section** target id is derived from that document handle and the `##` heading (§3.2), so it survives a file move, is replaced on a heading rename, and exists only when the heading is unique in its document. |
| **target descriptor** | The human-readable locator `<corpus>:<source_path>[#<section id>]` assembled from fields the index stores today. It resolves against the current index; it is not an id and it does not survive a move or a heading rename. |
| **target state** | The answer to "is this target usable now": `live`, `stale`, `missing` or `ambiguous`. |
| **scope** | The set of constraints that bounds one retrieval call: the targets selected, the domains allowed, and the result granularity. A scope is an input to a call; it is never stored. |
| **assignment** | One record saying that a domain id applies to one target, together with the provenance and, for inferred assignments, a confidence. A target may have zero or more assignments. |
| **provenance** | Who or what produced an assignment: `authored` (a human wrote it), `inherited` (a chunk taking its document's assignment), `inferred` (a classifier proposed it), or `default` (no assignment exists; the target is reported as unclassified). |
| **confidence** | A number in `[0, 1]` attached to an `inferred` assignment, expressing the classifier's own estimate. It is meaningless for `authored` and `inherited` assignments, which are stated, not estimated. |
| **override** | An `authored` record, written in a per-corpus override file, that replaces a target's authored domain list wholesale and outranks every inferred assignment for that target (§7.4). |

## 3. Hierarchy

The design keeps the hierarchy the storage model already has. It adds no level, because
neither `collection` nor `document group` exists in the tree (§1) and #251 does not ask for
one; adding a level is a storage change with no consumer in #252–#257. Each selectable level
below corresponds to exactly one target kind; a chunk is not a target kind, it is the unit
retrieval returns.

```
corpus        (name)                         1 corpus  ->  0..n documents
  document    (target id / source_path)      1 document -> 0..n sections
    section   (target id / section_id)       1 section -> 1..n chunks
      chunk   (chunk_id)
```

| Level | Cardinality | Listed by, today | Addressed by, proposed |
|---|---|---|---|
| corpus | 0..n corpora per deployment; one index each | `status`, `list_folders` | `gpc://<name>/corpus/<name>` |
| document | 0..n per corpus | `list_documents`, `get_toc` | `gpc://<name>/document/doc-<16 hex>` |
| section | 0..n per document — none when the document has no `##` heading | `get_toc` | `gpc://<name>/section/sec-<16 hex>`, only when the heading is unique (§3.2) |
| chunk | 0..n per document — a document with content yields at least one chunk, a zero-byte file none | `search`, `get_chunk` | `<corpus>:<chunk id>` (unchanged) |

Two cardinalities need stating because the chunker does not share the table's shape. Every
document that has content yields at least one chunk, including a document with no `##`
heading: the chunker gives that document a single **pseudo-section**, whose `section_id` is
`unstructured:<hash>` when there is no heading at all, or a hash derived from the `#` title
when the document has a title only (`src/guaipeca/chunking.py:102-108`). A pseudo-section is
not a section in the sense of §2 and is **not** a section target: like a duplicate-heading
section (§3.2), it is reached through the document target. Sections per document are
therefore `0..n`, and chunks per document are `0..n`: a zero-byte source file is scanned,
indexed and hash-recorded with no text to chunk, so it appears in `list_documents` with
`chunk_count: 0` and yields no section and no chunk (`src/guaipeca/index.py:1402-1445`,
`:1701-1768`, `:2239-2266`).

### 3.1 The separation the issue asks for

These are stated as sentences so that each can be read and checked on its own. They use the
definitions of §2 and add no new ones.

- A domain is not a target id. A domain groups targets by subject; a target id names one
  target. Passing a domain where an id is expected is an error, not a broad selection.
- A domain is not a scope. A domain is a stored property of a target; a scope is the
  per-call selection an agent passes in. A scope may *contain* domain filters.
- A document target is not a corpus. A corpus is one of the three target kinds, and the
  broadest: a document or section target always sits inside exactly one corpus, and a corpus
  target selects the whole of it.
- A target is not a target descriptor. The descriptor is derived from stored fields and can
  be recomputed; a document target id is minted and stored and survives changes the descriptor
  does not, and a section target id is derived from that same document handle, so it survives
  a move too, within the heading-rename limit of §3.2.
- A target id is not a chunk id. Chunk ids are location-derived hashes —
  `sha256(source_path:heading:offset)`, with no text in the input
  (`src/guaipeca/chunking.py:85-88`) — so they change on a move and do not follow an edit;
  document target ids are assigned once and carried forward.
- A scope is not a target. A target is durable state; a scope is an argument to one call.
- The existing `topic` field is not a domain. It is free text, one per corpus, and it does
  not come from a taxonomy (§1).

### 3.2 Target ids, and why today's hashes cannot serve

Target ids have the form:

```
gpc://<corpus>/<kind>/<handle>
  corpus  := a corpus name (config forbids '/', '\', NUL and ':', config.py:104-111),
             percent-encoded where it holds any other byte — '#' -> %23, '?' -> %3F,
             '%' -> %25, ' ' -> %20
  kind    := corpus | document | section
  handle  := the corpus name            (kind = corpus)
           | doc-<16 lowercase hex>     (kind = document)
           | sec-<16 lowercase hex>     (kind = section)
```

The corpus segment needs that encoding because the validator rejects only `:`, `/`, `\` and
NUL (`src/guaipeca/config.py:104-112`) and admits `#`, `?`, `%` and space: unencoded,
`gpc://a#b/document/doc-…` parses as netloc `a` with fragment `b/document/doc-…`, `?` turns
the rest into a query string, and a space is not a legal URI character.

- A document handle is **minted**, not derived: 64 random bits assigned the first time a path
  is indexed, stored in a target registry beside the index.
- The registry carries a handle forward wherever it can prove the document is the same, and
  mints otherwise:
  - **Move** — the old path is absent from the scan of the same corpus and its sha256 (the hash
    the indexer already keeps per file, `src/guaipeca/index.py:1705`, `:1764`) appears at
    exactly one new path. The id keeps working: the registry records an alias to the same
    handle and mints nothing.
  - **Content change at the same path** — the handle is unchanged, because the path is the
    document's identity in the registry and a content edit is not a new document. The id stays
    valid and the target becomes `stale` until the next index run catches up (§4, DQ6).
  - **Cross-corpus move** — an id is corpus-scoped, so it cannot follow a file between
    corpora: the destination corpus mints a new handle and the source corpus reports the old
    id as `missing`. `list_targets` in the destination corpus is the remedy.
  - **Copy** — the old path is still present, or the same hash appears at two new paths at
    once. Neither is a move: every path is its own document, so a copy mints its own handle and
    the original keeps its own. A move whose new path also changed bytes is this case too — the
    hash no longer matches — and so are two paths that already carried identical bytes before
    the registry existed. The registry never guesses that two different hashes are the same
    document.
  - **Deletion** — the old path is absent from the scan and no path in the corpus carries its
    sha256. This is the event that mints nothing and retires nothing: the record is kept and
    the handle stays reserved, because a document that later reappears at the same path, or
    with the same bytes at another path, is the same document and must not acquire a second
    id. The target reports `missing` — record present, source absent (§4, DQ6) —
    `resolve_target` reports that state, `get_target` fails with `target_not_found`, and the
    same id is `live` again once an index run finds the path or the hash again. `delete` is an
    existing tool (§11), so this is a routine case, not an error path.
- A section handle is `sha256(<document handle> + ":" + <## heading>)[:16]`. Because the
  document handle replaces the path, a section target survives a **file move**. It does not
  survive a **heading rename**: the renamed section gets a new handle, and the registry
  records an alias only when it can prove the two sections are the same content — comparing
  the section's body text with the `##` heading line excluded. That basis has to be named,
  because the chunker's section text *starts* with the heading line
  (`src/guaipeca/chunking.py:178`, `:241`): full text is never byte-identical after a rename,
  and identical full text already implies an identical heading and therefore an identical
  handle.

  **A section target is addressable only when its `##` heading is unique within its
  document**: a document with two `## Budget` headings yields no `sec-…` target for either of
  them, and those sections are reachable through the document target and its table of contents.

A descriptor is parsed from its delimiters, not from a character allowlist: the corpus is the
text before the first `:` (a corpus name may not contain `:`, `config.py:104-111`), and a
section fragment is present only when the suffix after the **last** `#` is a section id —
`[0-9a-f]{16}` or `unstructured:[0-9a-f]{16}`. Otherwise the whole remainder is the path, so a
`#` that is not followed by a section-id suffix to the end of the string is not a delimiter.
The rule leaves one residual ambiguity it cannot remove: a `source_path` that itself ends in
`#` plus exactly 16 hex characters is indistinguishable from a path plus a fragment, and
parses as the latter. Nothing validates the characters of a path
(`src/guaipeca/config.py:104-112` validates corpus names only), so such a path is admissible;
a client that holds one addresses the document by target id rather than by descriptor. A
descriptor whose fragment names a section that has no section target (a duplicate `##`
heading) is `target_not_found`, and the remedy in that case is the document target it belongs
to, not `list_targets` (§5.6).

This is the direct answer to the obstacle in today's model: `section_id` and chunk `id` hash
`source_path` — `section_id` with the `##` heading and no offset, chunk `id` with the heading
and the chunk offset (`src/guaipeca/chunking.py:85-88`, `:91-108`). Neither hash includes the
text, so neither is content-derived: an unchanged path, heading and offset reproduces the same
id across reindexes even when the text changed, and a content edit alone keeps the id. What
they do change on is location: moving a file to another directory changes every id it
contains, and renaming a heading changes that section's ids. They cannot express "the same
section after a rename", which is the property #253 needs.

**No target registry exists today.** Until one is built, no target id can be minted, and the
only identifiers a client can carry between calls are `chunk_id`, `section_id` and
`source_path`. The first two are location-derived hashes and the third is a path locator: none
of the three survives a move and none of them follows an edit. The proposal is stated here so
that #253, which exists to carry identifiers between calls, is built on an id with a defined
lifetime rather than on a hash that a directory rename invalidates.

The registry and the id lifecycle above are **this contract's requirement, and no issue
carries them yet**. #257 owns domain taxonomy, extraction, assignment at index time and the
persistence of the assignment payload; it specifies no registry, no alias lifecycle and no
document record. Building the registry therefore needs an implementation issue that is not yet
filed, or #257 must be explicitly widened to include it — a decision for the maintainer, which
this note does not make for them (DQ2 lists all three unowned pieces).

`resolve_target` treats an alias hop as an explicit event: it reports `resolved_via: "alias"`
and the id it returned, and it never performs a hop without saying so (§5).

## 4. Design questions, answered

### DQ1 — What is the canonical target hierarchy supported by the current storage/index model?

Corpus → document → section → chunk, as enumerated in §3. Corpus is the only top-level
boundary and each corpus owns an independent index pair (`src/guaipeca/index.py:212-213`);
cross-corpus search is a loop over corpora merged afterwards (`src/guaipeca/search.py:247-256`),
not a shared index. There is no level above corpus and none between corpus and document.
The design maps the three selectable levels onto the three target kinds and leaves the chunk
as the retrieval unit it already is.

### DQ2 — Which metadata is explicit today, and which would need to be added?

Explicit today:

| Fact | Where it lives |
|---|---|
| corpus name, path, extensions, weight, relevance floor | `src/guaipeca/config.py:116-126` |
| corpus subject label, as free text | `src/guaipeca/config.py:120` (`topic`) |
| source path, per chunk | `src/guaipeca/chunking.py:28`, `:62` |
| heading and section heading path, per chunk | `src/guaipeca/chunking.py:26`, `:31` |
| chunk and section identity, derived | `src/guaipeca/chunking.py:85-108` |
| file content hash, per path | `src/guaipeca/index.py:1764` |
| chunk metadata dict, persisted and empty | `src/guaipeca/chunking.py:30`, `:66` |

Absent today, and owned by #257: domain assignments of any kind; a taxonomy and its version;
provenance and confidence; documented overrides; and the persistence of the assignment
payload at index time.

Absent today, and **not owned by any current issue** — the storage that payload needs, which
is a prerequisite for the contract in §5 and §7:

- a **document-level record** — only chunk records are persisted today
  (`src/guaipeca/index.py:1275`), and document data is recomputed per read
  (`src/guaipeca/index.py:2237-2256`);
- a **chunk-metadata producer** — the dict at `src/guaipeca/chunking.py:30` is persisted and
  read back, but `src/guaipeca/index.py:1094` is the only `metadata=` site and it is the
  loader, so nothing writes it;
- a **target registry with the target-id lifecycle** of §3.2 — mint, alias, stale and delete.

#257 scopes extraction and persistence, not these three. Naming an issue that carries them
would be a claim this note cannot support, so it records the gap instead: they need an
implementation issue to be filed, and that issue must cover exactly those three
responsibilities. Also absent, and left unproposed: `tags`, and any `collection` or
`document group` level (§12 item 5).

### DQ3 — How are domains declared, associated with targets, updated, and surfaced?

- **Declared** in a taxonomy file that is versioned as a whole (§7.1). One taxonomy per
  deployment, referenced by version.
- **Associated** at index time, per document, by an override record or by a classifier whose
  result is stored as an inferred assignment (§7). Chunks inherit their document's
  assignments; a chunk-level assignment is only for a document that genuinely mixes subjects.
- **Updated** by re-running the indexer after the taxonomy or an override changes; the
  assignment carries the taxonomy version it was made under, so a stale assignment is
  visible rather than silently reinterpreted.
- **Surfaced** by `list_domains`, `list_targets` and `resolve_target`, and as a
  `domains` array on every result `search` returns, in every return mode (§5.5). No surface
  exists today: the only related field is the per-corpus `topic` string, and no tool filters
  by it.

### DQ4 — Can a target have multiple domains, and how are unknown or ambiguous domains represented?

Yes for documents and sections. An assignment list is ordered, is at most 8 entries long,
contains no duplicate domain ids, and its first entry is the primary domain. Multi-domain is
the normal case: one contract can be both procurement and finance.

Unknown has one representation, a taxonomy member reserved for it: `dom:unknown@<version>`.
It is assigned explicitly, never inferred as a catch-all without also setting a low
confidence, and it is reported like any other assignment so a client can see that the target
is unclassified rather than unfiltered.

Ambiguity is represented as *several inferred candidates*, each with its own confidence, and
is never resolved by picking one silently. A client that requires a single answer filters by
confidence or asks for an override.

### DQ5 — What stable identifiers should MCP clients pass between calls?

`target id` for selection, and `chunk_id` for a specific fragment. `target id` is the new one
and is specified in §3.2: a document id is minted and stored, a section id is derived from
that document handle, both survive a file move, and the section id carries the heading-rename
limit §3.2 states. `chunk_id` keeps its current grammar
(`<corpus>:<hash>`, `src/guaipeca/search.py:777-794`), but it is derived from the path, the
heading and the offset and does not track the text (§3.2): after an edit at the same location
the same id names different content, and a move changes it — which is why it is not the
identifier to carry across turns.

A client that only has a path uses `target descriptor`, and accepts that it is not stable.

### DQ6 — How do target and section scopes compose, and what happens when a target is stale or missing?

Composition is an intersection over the dimensions supplied, with explicit ids outranking
filters:

1. If `targets` is supplied, it selects the candidates.
2. If `corpora` is also supplied it must contain every selected target's corpus; otherwise
   the call fails with `scope_conflict` rather than silently widening or narrowing.
3. `domains` keeps only candidates with a matching assignment.
4. `section_filter` keeps only chunks in matching sections — the current semantics, unchanged
   (`src/guaipeca/mcp_server.py:176-190`).
5. `section_mode` groups whatever survived; a `section_filter` does not suppress it. When a
   filter is supplied on its own (no `targets`, no `domains`) the call takes the legacy filter
   route and returns chunk rows instead (`src/guaipeca/search.py:1773-1785`, #271).

Within one call, a section target inside a document target is redundant, not additive:
deduplicate after resolving, most specific wins.

A scope that matches nothing is a **success with `total: 0`**, exactly as an empty `corpora`
list is today (`src/guaipeca/search.py:175-178`). A scope that names something that does not
exist is an **error**. Stale and missing are distinguished because the remedy differs:

- `stale` — the source changed after the index was built, so the stored text and assignments
  predate the file. The call fails with `target_stale`, and the remedy is a re-index, after
  which the same id is `live` again: ids are never replaced, so there is no successor id to
  follow. Nothing is substituted silently — returning a different document under the caller's
  id is the failure mode the issue's "stable identifier" requirement exists to prevent, and
  returning pre-edit content as though it were current is the second. Today the read-time
  stale filter drops chunks whose source no longer exists
  (`src/guaipeca/index.py:2003-2005`); that is a filter, not a target state.
- `missing` — the id has no live backing in the current index: either no record exists for
  it, or a record exists and its source is absent from the corpus scan (a deletion, or a
  cross-corpus move that left the id in the source corpus — §3.2). `resolve_target` reports the
  state as `missing`; `get_target` and `search` fail with `target_not_found`, and the remedy is
  `list_targets` in the corpus that should hold the document. The wider definition is
  deliberate: a caller cannot tell the two cases apart by the id alone, and the action is the
  same either way. A deleted document's record survives, so its id is `live` again if the path
  or the same bytes reappear (§3.2).
- `ambiguous` — a descriptor matched more than one target. `target_ambiguous` with at most
  10 candidates, and the remedy is to re-issue the call with an id.

### DQ7 — How can the contract remain backward-compatible with current search and ToC tools?

By adding no required parameter and changing no existing one. The rule the design applies is
in §11: an existing parameter is never removed or re-typed, every new parameter is optional
with a documented default, existing error strings keep their type, and new behaviour lives in
new tools. The 13-tool table in §11 is the checkable form of that rule. `search` and `get_toc`
keep their inputs; `search` gains two optional narrowing parameters and returns new fields on
every result mode (§5.5); no existing field changes name, type or meaning.

## 5. The contract

Four new tools, all read-only, all deterministic lookups over stored metadata. None of them
runs a classifier or a language model at call time: the assignments they report were written
at index time (§7), and the only model in the retrieval path is the local embedder
(`src/guaipeca/embedding.py:1-4`, used at `src/guaipeca/search.py:244-245`).

### 5.1 `list_domains`

| Input | Type | Default | Meaning |
|---|---|---|---|
| `corpus` | string | omit = all corpora | restrict to one corpus |
| `taxonomy_version` | integer | omit = the version the index was built with | report this version instead |

Output:

```json
{"taxonomy_version": 1,
 "domains": [{"id": "dom:finance.consolidation@1", "label": "Financial consolidation",
              "parent": "dom:finance@1",
              "targets": {"documents": 12, "sections": 41},
              "provenance_counts": {"authored": 9, "inferred": 3}}],
 "total": 1}
```

If no taxonomy is installed the call succeeds with `"taxonomy_version": null`,
`"domains": []` and a `note` field; asking for a version that is not installed is
`taxonomy_version_unsupported`.

### 5.2 `list_targets`

| Input | Type | Default | Meaning |
|---|---|---|---|
| `corpus` | string | omit = all corpora | restrict to one corpus |
| `kind` | enum `corpus`\|`document`\|`section` | `document` | the level to list |
| `domains` | array of domain ids | omit = no domain filter | keep targets whose **stored** array holds a matching id; a `default` report selects nothing |
| `include_stale` | boolean | `false` | also list targets whose state is `stale` **or** `missing` |
| `limit` | integer 1–200 | `50` | page size |
| `cursor` | string | omit = first page | opaque page cursor from `next_cursor` |
| `query` | string | omit = unranked | rank candidates by cosine over their domain labels; BM25 breaks a tie |
| `min_score` | number | omit = no floor | caller-supplied score floor; requires `query` |

Output:

```json
{"targets": [{"target_id": "gpc://epm-docs/document/doc-3f9a1c07b2d4e685",
              "kind": "document",
              "descriptor": "epm-docs:/data/epm/report-2026.md",
              "state": "live",
              "chunk_count": 9,
              "last_indexed": 1797632100,
              "domains": [{"id": "dom:finance.consolidation@1",
                           "provenance": "authored", "confidence": null}],
              "score": 0.754,
              "reasons": [{"domain_id": "dom:finance.consolidation@1",
                           "label": "Financial consolidation", "score": 0.754}]}],
 "total": 1, "next_cursor": null, "taxonomy_version": 1,
 "match": {"query": "What are the consolidation requirements?",
           "ambiguous": false, "no_match": false, "candidates": []}}
```

`kind: "corpus"` lists the corpora with no domain filtering applied, since assignments are
per document and section; a domain filter or a `query` on that kind is `invalid_argument`.
`include_stale` has no effect for that kind: staleness is a state of a document or section
target, and a corpus has none (§2).

`score` and `reasons` are present **only** when `query` was supplied; `match` is always present,
with `"query": null` when the call had none. `match.ambiguous` is a tie on the primary score at
the top of the result set (BM25 then the id order the page), and `match.no_match` is a filtered
result set of size zero — a success, not an error. There is no internal floor: a candidate with
no label scores `0.0`, is returned, and `min_score` is the caller's own filter. A section row
carries `chunk_count: null`, because a section's chunk count is not materialised without
reading chunks, and `last_indexed` is its document record's value.

The row's `domains` array is the stored record's array (§7.2) — or the reserved `default` report
when none is stored; no `label` key is injected into it. A stored domain id the taxonomy does not
hold is reported with its id and no label, and contributes nothing to the score — one stale
assignment must not deny the page. `domain_unknown` stays reserved for a **requested** id (§5.6).

The per-field map from these inputs and outputs to the line that authorises each
(including the amendment rows for `query`, `min_score`, `score`, `reasons` and `match`) is
carried in #252's pull-request body.

### 5.3 `resolve_target`

Exactly one of `target_id` or `descriptor` must be supplied.

Output:

```json
{"target_id": "gpc://epm-docs/section/sec-c58bf15c7ef178d6",
 "kind": "section",
 "descriptor": "epm-docs:/data/epm/report-2026.md#100d832c51267fe9",
 "state": "live",
 "resolved_via": "alias",
 "generation": "gen-20261226t141500-12345-a1b2",
 "domains": [{"id": "dom:finance.consolidation@1",
              "provenance": "inherited", "confidence": null}]}
```

`resolved_via` is `id`, `alias` or `descriptor` — the caller can tell whether the id it sent
is still the canonical one. `generation` names the index build (§2) whose records the answer
came from, so a caller can tell two answers about the same live id apart. `state: "stale"`
means the source changed after the index was built (§3.2); there is no `successor_id`,
because ids are never replaced, and the same id is `live` again after the next index run.

### 5.4 `get_target`

| Input | Type | Default | Meaning |
|---|---|---|---|
| `target_id` | string | required | a document or section target |
| `max_chars` | integer 1–100000 | `20000` | truncation limit |
| `format` | enum `markdown`\|`text` | `markdown` | rendering of the stored converted text: for a section target, its chunk text; for a document target, the converted text held in the document record §7.6 adds |

Output: `{"target_id": …, "kind": "document"|"section", "text": …, "char_count": …,
"truncated": false, "chunk_ids": [...], "domains": [...], "state": "live"}`.

A corpus target is `target_kind_unsupported`: the caller wants `search` or `get_document`.

`text` never comes from re-reading the source file. Section text is the chunk text the index
already stores; document text is the converted text held in the document record §7.6 adds —
new storage no current issue owns (DQ2), which has to be written at index time. Today no
document text is stored at all:
`get_document` re-converts from the source and fails when the file is gone
(`src/guaipeca/index.py:2286-2294`), which is why the document record is named as a
dependency rather than assumed.

### 5.5 `search`: two optional parameters, and one result shape for every mode

| New input | Type | Default | Meaning |
|---|---|---|---|
| `targets` | array of target ids, max 20 | omit = no target narrowing | restrict candidates to these targets |
| `domains` | array of domain ids, max 16 | omit = no domain narrowing | keep targets with a matching assignment |

Both parameters narrow the candidate set before ranking. Neither changes how a surviving
candidate is scored, and neither is required.

**One result shape governs every return mode.** `search` has three result shapes today —
`return_mode: "chunks"`, `return_mode: "documents"`, and `section_mode` — and `auto` resolves
to the first or the second (`src/guaipeca/mcp_server.py:155-190`). The new fields are added to
all three:

| Result shape | New fields |
|---|---|
| chunk (`chunks`, and `auto` resolving to chunks) | `target_id` — the document target the chunk belongs to; `domains` — the chunk's assignments, inherited from its document unless the chunk has its own (§7.6); `domain_match: "inferred"` — present **only** when the hit was kept by an inferred assignment, absent otherwise |
| document (`documents`, and `auto` resolving to documents) | `target_id` — the document target; `domains` — the document's assignments |
| section (`section_mode`) | `target_id` — the section target; `domains` — the section's assignments |

`target_id` and `domains` are unconditional: every result carries both, whether or not
`targets` or `domains` was supplied. Only `domain_match` is conditional. A section result
whose group has no section target carries the **document** target in `target_id`, for either
reason it can have none: its `##` heading repeats within the document (§3.2), or it is the
pseudo-section of a document with no `##` heading (§3), which is not a section target at all.
`section_id` still identifies the grouping, as it does today.

`domains` entries have the shape defined once in §7.3; the examples in §5.1–§5.3 elide
`method`, `taxonomy_version` and `assigned_at_unix` for brevity.

Existing fields — `chunk_id`, `summary`, `location`, `source_path`, `filename`, `corpus`,
`topic`, `score`, `raw_score`, `distance`, `heading_path`, `section_id`
(`src/guaipeca/index.py:753-766`) — keep their names, types and meanings in every result
shape. That is what "additive" means here: a call that omits both new parameters returns the
same results, in the same order, with the same scores, and each result additionally carries
`target_id` and `domains`. Such a call is compatible, and it is **not byte-identical**
(§11, §12 item 7).

An inferred assignment never makes a result authoritative: a hit kept only by an inferred
assignment is labelled through `domain_match` and through the entry's own `provenance` and
`confidence`, which §7.3 makes mandatory on the entry.

### 5.6 Error semantics

Existing tools keep their current envelope — a top-level `error` **string**, as
`search` returns today for an unknown corpus (`src/guaipeca/search.py:181-183`). To stay
compatible, the new failures on existing tools add sibling fields rather than re-typing
`error`:

```json
{"results": [], "total": 0, "query": "…",
 "error": "target is stale: gpc://epm-docs/document/doc-3f9a1c07b2d4e685",
 "error_code": "target_stale",
 "error_details": {"target_id": "…", "state": "stale"}}
```

New tools return a structured error object:

```json
{"error": {"code": "target_ambiguous",
           "message": "descriptor matches 2 targets",
           "candidates": [{"target_id": "…", "descriptor": "…"}],
           "retryable": false}}
```

| Code | Raised by | Meaning | Remedy |
|---|---|---|---|
| `target_not_found` | `resolve_target`, `get_target`, `search` | no target has that id or descriptor; includes a descriptor whose fragment names a section with no section target (§3.2) | `list_targets`; for that section case, the document target it belongs to |
| `target_stale` | `resolve_target` (as state), `get_target`, `search` | the source changed after the index was built | re-index, then retry; or `list_targets` |
| `target_ambiguous` | `resolve_target`, `search` | a descriptor matched more than one target | re-issue with an id |
| `target_kind_unsupported` | `get_target` | a corpus target was passed | `search` or `get_document` |
| `domain_unknown` | `list_targets`, `search` | a domain id **in the request** is not in the active taxonomy | `list_domains` |
| `taxonomy_version_unsupported` | `list_domains` | that taxonomy version is not installed | omit the version |
| `scope_conflict` | `search` | `corpora` does not cover the selected targets | drop one of the two |
| `invalid_argument` | all | a value is out of range, or a required one is missing | fix the argument |

An empty result is not an error (§4, DQ6). An unknown corpus keeps today's exact behaviour
(`error: "corpus not found: <name>"`, no `error_code`), because that path predates this
design.

The distinction the last row makes is deliberate: `domain_unknown` describes the caller's
filter, never a document's stored assignment. A stored id that the active taxonomy no longer
holds — a version bumped, or a member removed — is reported on the row with its id and no
label, and the call succeeds. Refusing it would let one stale assignment deny a whole page,
and a listing is exactly the surface a caller uses to discover that the id is stale.

## 6. Where each concern lives

The issue asks for an explicit separation. The separation is a property of the surface, not
of the documentation: each concern has its own tools, its own inputs and its own failure
codes.

| Concern | What it answers | State | Tools | Mutability |
|---|---|---|---|---|
| domain metadata | "what is this collection about?" | stored, per target, versioned | `list_domains`; the `domains` array on `search` results, `list_targets`, `resolve_target` and `get_target` | written at index time only (§7) |
| target discovery | "which boundaries can I select?" | stored ids plus live index state | `list_targets`, `resolve_target` | read-only over the registry |
| retrieval execution | "give me text for this query or this target" | stateless per call | `search`, `get_chunk`, `get_document`, `get_target` | read-only |

Target discovery exists today only in a path-shaped form — `list_documents` returns
`source_path`, `filename`, chunk count, size and `last_indexed`
(`src/guaipeca/index.py:2258-2265`), `list_folders` returns corpora, `status` returns corpus
counts (`src/guaipeca/search.py:1154-1172`) — and none of them accepts or returns a target id.
The proposal adds the id-shaped form rather than replacing the path-shaped one, which is what
keeps §11's table mostly `unchanged`.

## 7. Index-time domain metadata

Assignment happens during the per-file indexing pass, which already has the right shape: per
file, hash, convert, chunk, embed, record hash
(`src/guaipeca/index.py:1701-1768`). An assignment step runs between convert and chunk and
writes the result onto the document's record and, by inheritance, onto its chunks.

The persistence target is the existing metadata dict (`src/guaipeca/chunking.py:30`, persisted
at `:66`, written at `src/guaipeca/index.py:1274-1276`), whose current value is `{}` for every
chunk and which has no producer. **#257 owns persisting the payload; the place it is written
is the storage prerequisite DQ2 records**, and this note defines the payload.

### 7.1 Taxonomy and identifier format

```yaml
# proposed deployment file, not present today
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
    description: Money, accounts and the system of record.
  - id: dom:finance.consolidation@1
    label: Financial consolidation
    parent: dom:finance@1
  - id: dom:unknown@1
    label: Unclassified
    reserved: true
```

Grammar: `dom:<namespace>(.<segment>)*@<taxonomy_version>`, lowercase ASCII, segments
`[a-z0-9][a-z0-9-]*`. The namespace is a dotted path so a taxonomy can grow a hierarchy
without a new syntax; the version suffix is inside the id, so `dom:finance@1` and
`dom:finance@2` are different strings and can never be confused in a stored record or a
filter. A taxonomy is closed: an id that is not in the file is not a domain, and the reserved
`unknown` member exists exactly once per version.

An entry may also carry an optional free-text `description`; the loader admits it and does not
require it. It is not part of the id and never appears in a report.

### 7.2 Multi-domain semantics

An assignment list is ordered, at most 8 entries, duplicate-free, first entry primary.
A target's report carries the version its record was written under: a target with no stored
list whose record carries a version is reported with `provenance: "default"` and the single
id `dom:unknown@<that version>` — a report about the target, not a stored classification —
while a target with no stored list whose record carries no version is reported with no
`domains` key at all. A record carries no version when the index run that wrote it had no
taxonomy active, or when it was written before this field existed; the second case keeps that
answer until a run whose assignment inputs still match stamps the version onto it, so whether
the key is present never depends on whether the deployment file parses at read time.
A stored list may also be empty, meaning the author asserts that no domain applies; it is
reported as an empty `domains` array. The two cases differ in the array itself — one entry
versus none — and in provenance: a `default` entry versus no entry at all. Provenance is
mandatory on every stored entry so that an `authored`, `inherited` or `inferred` claim can
never be read as the `default` report.

### 7.3 Confidence and provenance

```json
{"domains": [
  {"id": "dom:finance.consolidation@1", "provenance": "authored",
   "confidence": null, "taxonomy_version": 1, "assigned_at_unix": 1797632100},
  {"id": "dom:ops.procurement@1", "provenance": "inferred",
   "confidence": 0.72, "method": "text-classifier-v0", "taxonomy_version": 1,
   "assigned_at_unix": 1797632100}]}
```

Rules: `confidence` is `null` unless `provenance` is `inferred`; `method` is required for
`inferred` and forbidden otherwise; `assigned_at_unix` is the index run that wrote it. An
inferred assignment is never presented without its provenance, so it cannot silently become
authoritative — the response always says who claimed it.

### 7.4 Explicit overrides

Authored values come from a per-corpus override file, which is the only way to make a
domain authoritative:

```yaml
# proposed: corpora/<name>/domains.override.yaml — does not exist today
taxonomy_version: 1
documents:
  "/data/epm/report-2026.md":
    domains: ["dom:finance.consolidation@1"]
  "/data/epm/vendor-notes.md":
    domains: ["dom:finance.ap@1", "dom:ops.procurement@1"]
    clear_inferred: true
```

The indexer keeps two records per target: the **authored** list from the override file, and
the **inferred** candidates from the classifier. An override replaces the authored list
wholesale — it never adds to it — and `clear_inferred: true` discards the inferred record for
that document instead of keeping it.

The reported list is the authored entries first, in file order, then the inferred entries in
descending confidence. An inferred entry whose domain id already appears in the authored list
is dropped, because an authored claim outranks an inference for the same domain. The result
obeys §7.2: ordered, duplicate-free, at most 8 entries, first entry primary — and when an
override exists, the primary is always authored. The 8-entry ceiling applies to the reported
list, and inferred entries past it are dropped rather than pushing authored ones out. A
reviewer still sees the disagreement, because retained inferred entries keep
`provenance: "inferred"` and their confidence instead of being overwritten.

Deliberately absent: an MCP tool that writes overrides (§12).

### 7.5 Taxonomy versioning

Every assignment records the `taxonomy_version` it was made under, and every domain id
carries that version. One version is active at a time — the one the index was built with —
and a caller pins a version by naming a domain id that carries it. There is no separate
version parameter on `search` or `list_targets`: a call that cannot receive a version cannot
honour one, and an error about a version it never got would be unreachable. Naming an id from
another version is `domain_unknown` (it is not a member of the active taxonomy) rather than a
silent empty match. The one input that does take a version is `list_domains`, which reports
an installed version's contents and raises `taxonomy_version_unsupported` for a version that
is not installed. Re-indexing after a taxonomy bump rewrites assignments and therefore
changes the ids of the affected domains — which is visible, because the id string changed.

`CORPUS_LAYOUT_VERSION` (`src/guaipeca/layout.py:57`) is not this version. It versions the
index pointer format and is refused on mismatch (`src/guaipeca/layout.py:132-138`); it says
nothing about a taxonomy, and the two must not share a number or a knob.

### 7.6 Document-versus-chunk scope

Assignment is **document-level**, because the classification input is the document and the
per-chunk cost is paid once per file rather than once per fragment. Chunks inherit their
document's list with `provenance: "inherited"`; a chunk-level assignment is allowed only for a
document whose sections span different subjects, and it replaces the inherited list for that
chunk.

The storage asymmetry is the gap DQ2 records and no issue owns: only chunk records are
persisted today (`src/guaipeca/index.py:1275`), and there is no document record — document
data is recomputed per read (`src/guaipeca/index.py:2237-2256`). A document-level assignment
therefore needs a document record or a registry entry to hang on; writing it into every
chunk's dict works but duplicates it N times and gives no place to store "this document is
classified but has no chunks yet". The registry proposed in §3.2 is that place. #257 persists
the assignment payload; it does not specify the record that receives it, so that record is part
of the unowned prerequisite DQ2 lists.

A document record also gives `get_target` a place to read document text from (§5.4): the
converted text is written there at index time, because today it exists only as a per-read
conversion (`src/guaipeca/index.py:2237-2256`) and that conversion fails once the source file
is gone (`src/guaipeca/index.py:2286-2294`).

Assignments are reused at query time. `search` reads them; it never reclassifies, and no
classifier exists to call (`src/guaipeca/search.py:244-245` embeds the query and searches).

## 8. Decision: user-authored, inferred, or both

**Decision: both, with a strict authority order — `authored` > `inherited` > `inferred` >
`default` — and every value labelled with its provenance.**

Reasoning:

1. Authored-only requires a human to classify every document before any domain can narrow or
   report anything: query search, `list_targets` and `get_target` still work, but every domain
   filter returns nothing and every target reports as unclassified until someone does the
   work.
2. Inferred-only contradicts the issue's own constraint that inferred values must not
   silently become authoritative, and it has no enforcement point: there is no classifier to
   audit and no way for a reviewer to correct a wrong label.
3. Both, ordered, keeps the useful part of each: a cold corpus is still navigable (with
   labelled low-confidence suggestions), and a reviewed corpus is correct by construction
   because an override always wins.
4. The order is enforceable at one place — the indexer that writes the assignment — so the
   rule does not depend on every future reader remembering it.

**Rejected alternative: inferred-only, with inference treated as fact.** Rejected because it
turns a guess into an address: a client filtering by domain would receive targets nobody
approved, and the error would be invisible in the result set. It also removes the only
correction surface (the override), so a systematic misclassification could not be fixed
without a code change. Recorded in §12 as well, because criterion 4 asks for the alternative
and its reason.

## 9. Examples

Both examples are **illustrative**. The file they show does not exist, and nothing here was
executed.

### 9.1 Single-domain corpus

One corpus, every document in the same subject. The override file is short enough that a
human writes it by hand and no classifier runs:

```yaml
taxonomy_version: 1
documents:
  "/data/epm/2026-consolidated.md": {domains: ["dom:finance.consolidation@1"]}
  "/data/epm/2026-notes.md":        {domains: ["dom:finance.consolidation@1"]}
```

Effect: `list_targets(corpus="epm", domains=["dom:finance.consolidation@1"])` returns both
documents with `provenance: "authored"`. Because every document in the corpus carries that
one domain, a search narrowed by it is equivalent to a search over the corpus, and the client
can see that from the counts `list_domains` reports.

### 9.2 Multi-domain corpus

One corpus whose documents span subjects, where two documents are overridden and two are
not:

```yaml
taxonomy_version: 1
documents:
  "/data/ops/vendor-terms.md":
    domains: ["dom:finance.ap@1", "dom:ops.procurement@1"]
  "/data/ops/warehouse-sla.md":
    domains: ["dom:ops.logistics@1"]
```

Two further documents are not in the file. The first carries no override but the indexer
records an inferred candidate `dom:ops.procurement@1` at `confidence: 0.61`; the second
carries nothing at all and is reported as `provenance: "default"` with `dom:unknown@1`.

A client filtering by `dom:ops.procurement@1` now gets two of the four: `vendor-terms.md`,
which is `authored`, and the un-overridden document, which is `inferred` and labelled with
its confidence. `warehouse-sla.md` (logistics) and the unclassified document do not match.
Two results with the same domain id and different provenance is the case that makes the
label load-bearing: a client that only trusts human decisions can drop the inferred one
without guessing which is which.

## 10. End-to-end agent workflow

Criterion 2 asks: "- [ ] Example agent workflow is documented end-to-end."

**Illustrative sequence — these tools do not exist and this was not run.** Every step names
the tool, its inputs and the shape it returns, starting from a client that knows nothing
about the deployment.

1. **Discover corpora.** `status()` → `{"corpora": [{"corpus": "epm-docs", "total_chunks": 4821,
   "files_tracked": 96, …}]}` (`src/guaipeca/index.py:2334-2340`). This tool exists today and
   is unchanged.
2. **Discover subjects.** `list_domains(corpus="epm-docs")` → `{"taxonomy_version": 1,
   "domains": [{"id": "dom:finance.consolidation@1", "targets": {"documents": 12, …}}]}`.
   The client now knows which domain ids are legal, without guessing.
3. **Select candidates.** `list_targets(corpus="epm-docs", kind="document",
   domains=["dom:finance.consolidation@1"], limit=50)` → `{"targets": [{"target_id":
   "gpc://epm-docs/document/doc-3f9a1c07b2d4e685", "descriptor":
   "epm-docs:/data/epm/report-2026.md", "state": "live", …}], "next_cursor": null}`.
4. **Confirm one target.** `resolve_target(target_id="gpc://epm-docs/document/doc-3f9a1c07b2d4e685")`
   → `{"state": "live", "resolved_via": "id", "generation": "gen-…", "domains": […]}`, so the
   client knows the id it holds is the canonical one and which generation it belongs to.
5. **Retrieve by query, inside the target.** `search(query="consolidation adjustments",
   targets=["gpc://epm-docs/document/doc-3f9a1c07b2d4e685"], top_k=5)` → `{"results":
   [{"chunk_id": "epm-docs:…", "target_id": "gpc://epm-docs/document/doc-…", "score": 0.83,
   …}], "total": 5}`.
6. **Retrieve a whole section.** `resolve_target(descriptor="epm-docs:/data/epm/report-2026.md#100d832c51267fe9")`
   → `{"target_id": "gpc://epm-docs/section/sec-c58bf15c7ef178d6", "resolved_via":
   "descriptor"}`, then `get_target(target_id="gpc://epm-docs/section/sec-c58bf15c7ef178d6")`
   → `{"kind": "section", "text": "## Budget\n…", "char_count": 1840, "truncated": false}`.
7. **Answer.** The client has text plus the ids it used to get it.
8. **Next turn, reuse.** The client calls `resolve_target(target_id=<the id from step 3>)`.
   On a live target: `state: "live"`, same descriptor, and the loop from step 5 repeats with
   no re-discovery.
9. **Next turn, after the source file changed.** `resolve_target(target_id=<the id from
   step 3>)` → `{"state": "stale", "target_id":
   "gpc://epm-docs/document/doc-3f9a1c07b2d4e685"}`. The id the client holds is unchanged — a
   content change never mints a new document handle (§3.2) — but the stored text and
   assignments predate the edit. The remedy is a re-index, after which the same id is `live`
   with the new content; nothing is substituted behind the client's back.
10. **File moved.** `resolve_target` → `{"state": "live", "resolved_via": "alias",
    "descriptor": "epm-docs:/data/epm/archive/report-2026.md"}`. The id the client stored
    still works, and the descriptor shows the move.

Every step is a deterministic lookup or a lexical/dense search over stored data. No step
requires an LLM call; the dense path does call the local embedder that turns the query into a
vector (`src/guaipeca/search.py:244-245`), which is the only model in the retrieval path
(§11) and is not an LLM. That is what criterion 3's second half asserts.

## 11. Backward compatibility

Criterion 3 asks: "- [ ] Contract is backward-compatible and does not require an LLM call."
Both halves are checkable against this section: the table for the first, the evidence
paragraph at its end for the second.

The rule: **no existing parameter is removed or re-typed; every new parameter is optional
with a documented default; no existing tool changes its name; new behaviour that needs a new
shape gets a new tool.** Applied to the fourteen tools of `docs/MCP-TOOLS.md:3` — the file
lists exactly fourteen, and the names below are its headings.

| # | Tool | Class | Why |
|---|---|---|---|
| 1 | `search` | additive | two optional parameters (`targets`, `domains`), and new result fields on every return mode (§5.5); `query` remains the only required input, and no existing field changes name, type or meaning |
| 2 | `get_chunk` | unchanged | `chunk_id` grammar and response are untouched |
| 3 | `get_document` | unchanged | still `corpus` + `source_path`; it remains a valid path-based route |
| 4 | `list_documents` | unchanged | still returns path-keyed rows; target ids come from `list_targets` |
| 5 | `index` | unchanged | still refuses and still points at `guaipeca index` |
| 6 | `status` | unchanged | corpus counts only; no target or domain vocabulary added |
| 7 | `list_folders` | unchanged | still lists upload-capable corpora with `topic`; it is not repurposed as a group surface |
| 8 | `upload` | unchanged | file operation only |
| 9 | `get_toc` | unchanged | still `corpus` + optional `document` path |
| 10 | `delete` | unchanged | file operation only |
| 11 | `uploads_status` | unchanged | manifest state |
| 12 | `uploads_prune` | unchanged | manifest cleanup |
| 13 | `uploads_adopt` | unchanged | manifest adoption |
| 14 | `list_targets` | new | the §5.2 listing surface; the one addition #252's D1 authorised |

Nothing is `breaking`. Two things change for a client that calls `search` exactly as it does
today, and both are additive. It accepts two arguments it did not accept before, which
default to "off", so a call that omits them retrieves exactly the chunks, order and scores it
retrieves today. And every result gains the fields §5.5 defines — `target_id` and `domains`,
plus `domain_match` only on an inferred match — so no existing field changes, while the
response is not byte-identical to today's.

**No LLM call.** The retrieval path embeds the query with the local embedder
(`src/guaipeca/search.py:244-245`) and then searches each corpus
(`src/guaipeca/search.py:247-256`). The embedder is fastembed on ONNX Runtime, documented in
the module's own first lines as "local, no torch dependency"
(`src/guaipeca/embedding.py:1-4`). The proposed tools are lookups over stored metadata; the
only new work at call time is filtering and formatting. Classification, if any, happens at
index time and its result is stored (§7), which is also what makes the assignments reusable
without reclassification per search.

## 12. Rejected alternatives

Criterion 4 asks: "- [ ] Open questions and rejected alternatives are recorded." This section
records the alternatives; §13 records the questions.

1. **Inferred-only classification treated as fact.** Rejected: it makes a guess
   authoritative, defeats the issue's explicit constraint, and leaves no correction surface.
   The decision and its full reasoning are in §8.
2. **Reusing `topic` as the domain.** Rejected: one free-text string per corpus
   (`src/guaipeca/config.py:120`), no per-document granularity, no vocabulary, no version, and
   no tool that filters by it. Adopting it would rename a field and call the requirement met.
3. **A target id equal to `source_path`.** Rejected: the issue asks for something that is not
   an opaque internal path, and a path changes on a move, so the id would fail the first
   rename. `source_path` stays as a descriptor component, not as identity.
4. **A target id equal to `section_id` or `chunk_id`.** Rejected: both hash `source_path` —
   `section_id` with the `##` heading and no offset, `chunk_id` with the heading and the chunk
   offset (`src/guaipeca/chunking.py:85-88`, `:91-108`) — so both change when the file moves
   and `section_id` changes when the heading is renamed. They are location-derived, not
   durable identity.
5. **Adding a `collection` or `document group` level.** Rejected for this design: neither
   exists in the tree, #251 does not require one, and inventing a level would break the
   compatibility story for `list_documents` and `get_toc` while serving no consumer in
   #252–#257. If a grouping level is ever wanted, it is a storage-format change with its own
   issue.
6. **Classifying the query with a model to pick domains.** Rejected: criterion 3 forbids
   requiring an LLM call, and query decomposition is an explicit non-goal. Domain narrowing is
   a filter over stored assignments.
7. **A new `search_v2` tool instead of optional parameters.** Rejected: it would duplicate the
   fourteen-tool surface and force every client to choose, while an optional parameter keeps
   every existing call working — same inputs, same retrieval — and adds fields to its results
   instead (§5.5), which `search_v2` would have to do anyway.
8. **An MCP tool that writes domain overrides.** Rejected: overrides are the authoritative
   layer, so making them agent-writable would let an agent promote its own inference to fact
   through a write call — precisely the "silently authoritative" failure the issue names.
   Overrides stay human-authored files (§7.4).

## 13. Open questions

Four choices the design makes are **settled**, recorded here so that this section and the
sections that define them cannot drift apart:

| Settled decision | Value | Defined in |
|---|---|---|
| what a move does to an id | records an alias to the same handle; ids are never rewritten | §3.2 |
| taxonomy scope | one taxonomy per deployment, with per-corpus override files | DQ3, §7.1 |
| `list_targets` default kind | `document` | §5.2 |
| override versus inference | the authored list wins; the inferred record is kept unless `clear_inferred` is set | §7.4 |

What remains open, each with the input that settles it and who can supply it:

1. **Is 8 the right ceiling for domains per document?** The ceiling is a rule, not a
   proposal: at most 8 entries, ordered, first entry primary (§7.2, §7.4, DQ4), and it binds
   until this question is settled. What is open is the constant, not the ordering rule.
   Settled by measurement on the target corpora in #252, since the ceiling only matters for
   filtering and display; a different measurement revises the number in §7.2, nothing else.
2. **Is `dom:unknown@<version>` enough to represent "unclassified", or is a separate state
   needed?** The proposal reports a target with no stored list as the single `default` entry
   `dom:unknown@<version>`, and an authored empty list as an empty `domains` array (§7.2).
   Settled by whether any client needs to filter for "no assignment" versus "assigned
   unknown"; a `has_assignment` boolean would be cheaper than a new id if it does.

## 14. Non-goals

This note does not implement domain classification, query decomposition, or any change to
search behaviour — the issue's non-goals, restated here as scope. It does not change `src/`
or `tests/`, add a tool, or create a file other than itself. It does not propose a
`collection` or `document group` level, does not use `topic` as a domain, and does not claim
that any field or tool above exists today.
