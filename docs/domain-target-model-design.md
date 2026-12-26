# Design: domain, target and scope for agent navigation

Status: **proposal — not implemented.** Issue: #251. Baseline: `main` @ `3c7c9f0`.
Parent initiative: #250. Implementation is deferred to #257 and #252–#256.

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
| document | one indexed source file | its absolute `source_path` | returned at `src/guaipeca/index.py:2258-2265`; consumed by `get_document` (`src/guaipeca/mcp_server.py:236-239`) |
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
| **document** | One indexed source file inside one corpus. Its address today is its absolute path; that path is the only document identity the index stores. |
| **section** | The region of a document under one `##` heading, as delimited by the chunker. Headings deeper than `##` belong to the section's content, not to its identity. |
| **chunk** | One retrieval unit produced by the chunker from a section. Chunks are what `search` returns and what `get_chunk` retrieves. |
| **domain** | A label, drawn from a taxonomy, naming the subject area a target is about. A domain narrows the candidate targets of a call; it never addresses one. |
| **domain id** | The canonical string form of a domain: `dom:<namespace>(.<segment>)*@<taxonomy version>`, for example `dom:finance.consolidation@1`. Membership in a taxonomy is what makes a string a domain id. |
| **taxonomy** | A curated, closed, versioned list of domain ids with an optional parent relation between them. It is authored and reviewed outside the index; the index only records which of its members apply. |
| **taxonomy version** | The positive integer naming one published revision of a taxonomy. It is part of every domain id, so two revisions never collide. |
| **target** | A retrieval boundary an agent can name in a call. There are exactly three target kinds: corpus, document and section. |
| **target kind** | One of `corpus`, `document`, `section` — the level of the hierarchy a target sits at. |
| **target id** | The stable address of a target: `gpc://<corpus>/<kind>/<handle>`. It is minted once and stored; it is not derived from a path or a heading. |
| **target descriptor** | The human-readable locator `<corpus>:<source_path>[#<section id>]` assembled from fields the index stores today. It resolves against the current index; it is not an id and it does not survive a move or a heading rename. |
| **target state** | The answer to "is this target usable now": `live`, `stale`, `missing` or `ambiguous`. |
| **scope** | The set of constraints that bounds one retrieval call: the targets selected, the domains allowed, and the result granularity. A scope is an input to a call; it is never stored. |
| **assignment** | One record saying that a domain id applies to one target, together with the provenance and, for inferred assignments, a confidence. A target may have zero or more assignments. |
| **provenance** | Who or what produced an assignment: `authored` (a human wrote it), `inherited` (a chunk taking its document's assignment), `inferred` (a classifier proposed it), or `default` (no assignment exists; the target is reported as unclassified). |
| **confidence** | A number in `[0, 1]` attached to an `inferred` assignment, expressing the classifier's own estimate. It is meaningless for `authored` and `inherited` assignments, which are stated, not estimated. |
| **override** | An `authored` assignment that replaces the whole domain list of one target, and outranks every inferred assignment for that target. |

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
| section | 0..n per document (0 for an unstructured document) | `get_toc` | `gpc://<name>/section/sec-<16 hex>` |
| chunk | 1..n per section | `search`, `get_chunk` | `<corpus>:<chunk id>` (unchanged) |

### 3.1 The separation the issue asks for

These are stated as sentences so that each can be read and checked on its own. They use the
definitions of §2 and add no new ones.

- A domain is not a target id. A domain groups targets by subject; a target id names one
  target. Passing a domain where an id is expected is an error, not a broad selection.
- A domain is not a scope. A domain is a stored property of a target; a scope is the
  per-call selection an agent passes in. A scope may *contain* domain filters.
- A target is not a corpus. A corpus is one of the three target kinds, and the broadest.
- A target is not a target descriptor. The descriptor is derived from stored fields and can
  be recomputed; the id is minted and stored, and survives changes the descriptor does not.
- A target id is not a chunk id. Chunk ids are content-derived hashes scoped to one index
  generation (`src/guaipeca/chunking.py:85-88`); target ids are assigned once and carried
  forward.
- A scope is not a target. A target is durable state; a scope is an argument to one call.
- The existing `topic` field is not a domain. It is free text, one per corpus, and it does
  not come from a taxonomy (§1).

### 3.2 Target ids, and why today's hashes cannot serve

Target ids have the form:

```
gpc://<corpus>/<kind>/<handle>
  corpus  := a corpus name (config forbids '/', '\', NUL and ':', config.py:104-111)
  kind    := corpus | document | section
  handle  := the corpus name            (kind = corpus)
           | doc-<16 lowercase hex>     (kind = document)
           | sec-<16 lowercase hex>     (kind = section)
```

- A document handle is **minted**, not derived: 64 random bits assigned the first time the
  file is indexed, stored in a target registry beside the index. A move is recognised by an
  unchanged sha256 appearing at a new path in the same corpus — the hash the indexer already
  keeps per file (`src/guaipeca/index.py:1705`, `:1764`) — and the registry then records an
  alias from the old id rather than minting a new one.
- A section handle is `sha256(<document handle> + ":" + <## heading>)[:16]`. Because the
  document handle replaces the path, a section target survives a **file move**. It does not
  survive a **heading rename**: the renamed section gets a new handle, and the registry
  records an alias only when the section's text is byte-identical, which is a match it can
  prove rather than guess.

This is the direct answer to the obstacle in today's model: `section_id` and chunk `id` are
`sha256` over `source_path`, a heading and an offset (`src/guaipeca/chunking.py:85-88`,
`:91-108`), so moving a file to another directory changes every id it contains, and renaming
a heading changes that section's ids. They are stable only *within* one index generation.

**No target registry exists today.** Until #257 adds it, no target id can be minted, and the
only identifiers a client can carry between calls are `chunk_id`, `section_id` and
`source_path` — all generation-scoped in the sense above. The proposal is stated here so
that #259, which exists to carry identifiers between calls, is built on an id with a defined
lifetime rather than on a hash that a directory rename invalidates.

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

Absent today, and therefore added by #257: domain assignments of any kind; a taxonomy and
its version; provenance and confidence; documented overrides; a document-level record (only
chunk records are persisted, `src/guaipeca/index.py:1275`); a target registry and target ids;
`tags`; and any `collection` or `document group` level. The chunk metadata dict is the one
place that already has a write path and a read path, and it is empty because nothing writes
it (`src/guaipeca/index.py:1094` is the only `metadata=` site, and it is the loader).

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
  `domains` array on every result `search` returns (§5). No surface exists today: the only
  related field is the per-corpus `topic` string, and no tool filters by it.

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
and is specified in §3.2: minted, stored, alias-aware, and stable across a file move, with an
explicit limit for a heading rename. `chunk_id` keeps its current grammar
(`<corpus>:<hash>`, `src/guaipeca/search.py:777-794`) and remains valid only for the
generation that produced it, which is why it is not the identifier to carry across turns.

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
5. `section_mode` groups whatever survived; it is ignored when `section_filter` is set,
   which is today's documented rule.

Within one call, a section target inside a document target is redundant, not additive:
deduplicate after resolving, most specific wins.

A scope that matches nothing is a **success with `total: 0`**, exactly as an empty `corpora`
list is today (`src/guaipeca/search.py:175-178`). A scope that names something that does not
exist is an **error**. Stale and missing are distinguished because the remedy differs:

- `stale` — the id was issued by an earlier generation, or the source changed after indexing.
  The call fails with `target_stale` and names `successor_id` when the registry has one. It
  is never substituted silently: returning a different document under the caller's id is the
  failure mode the issue's "stable identifier" requirement exists to prevent. Today the
  read-time stale filter drops chunks whose source no longer exists
  (`src/guaipeca/index.py:2003-2005`); that is a filter, not a target state.
- `missing` — no record. `target_not_found`, and the remedy is `list_targets`.
- `ambiguous` — a descriptor matched more than one target. `target_ambiguous` with at most
  10 candidates, and the remedy is to re-issue the call with an id.

### DQ7 — How can the contract remain backward-compatible with current search and ToC tools?

By adding no required parameter and changing no existing one. The rule the design applies is
in §11: an existing parameter is never removed or re-typed, every new parameter is optional
with a documented default, existing error strings keep their type, and new behaviour lives in
new tools. The 13-tool table in §11 is the checkable form of that rule. `search` and `get_toc`
keep their inputs; `search` gains two optional narrowing parameters and returns two extra
fields per result.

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
| `domains` | array of domain ids | omit = no domain filter | keep targets with a matching assignment |
| `include_stale` | boolean | `false` | include targets whose state is `stale` |
| `limit` | integer 1–200 | `50` | page size |
| `cursor` | string | omit = first page | opaque page cursor from `next_cursor` |

Output:

```json
{"targets": [{"target_id": "gpc://epm-docs/document/doc-3f9a1c07b2d4e685",
              "kind": "document",
              "descriptor": "epm-docs:/data/epm/report-2026.md",
              "state": "live",
              "chunk_count": 9,
              "last_indexed": 1797632100,
              "domains": [{"id": "dom:finance.consolidation@1",
                           "provenance": "authored", "confidence": null}]}],
 "total": 1, "next_cursor": null}
```

`kind: "corpus"` lists the corpora with no domain filtering applied, since assignments are
per document and section; a domain filter on that kind is `invalid_argument`.

### 5.3 `resolve_target`

Exactly one of `target_id` or `descriptor` must be supplied.

Output:

```json
{"target_id": "gpc://epm-docs/section/sec-5b81e2c40f7a9d13",
 "kind": "section",
 "descriptor": "epm-docs:/data/epm/report-2026.md#47b2a02e55a8df4b",
 "state": "live",
 "resolved_via": "alias",
 "generation": "gen-20261226t141500-12345-a1b2",
 "successor_id": null,
 "domains": [{"id": "dom:finance.consolidation@1",
              "provenance": "inherited", "confidence": null}]}
```

`resolved_via` is `id`, `alias` or `descriptor` — the caller can tell whether the id it sent
is still the canonical one. `state: "stale"` sets `successor_id` when one is recorded.

### 5.4 `get_target`

| Input | Type | Default | Meaning |
|---|---|---|---|
| `target_id` | string | required | a document or section target |
| `max_chars` | integer 1–100000 | `20000` | truncation limit |
| `format` | enum `markdown`\|`text` | `markdown` | rendering of the stored converted text |

Output: `{"target_id": …, "kind": "document"|"section", "text": …, "char_count": …,
"truncated": false, "chunk_ids": [...], "domains": [...], "state": "live"}`.

A corpus target is `target_kind_unsupported`: the caller wants `search` or `get_document`.

### 5.5 `search`: two optional parameters, two extra result fields

| New input | Type | Default | Meaning |
|---|---|---|---|
| `targets` | array of target ids, max 20 | omit = no target narrowing | restrict candidates to these targets |
| `domains` | array of domain ids, max 16 | omit = no domain narrowing | keep targets with a matching assignment |

New fields on each chunk result: `target_id` (the document target the chunk belongs to) and,
only when the match came from an inferred assignment, `domain_match: "inferred"`. Existing
fields — `chunk_id`, `summary`, `location`, `source_path`, `filename`, `corpus`, `topic`,
`score`, `raw_score`, `distance`, `heading_path`, `section_id`
(`src/guaipeca/index.py:753-766`) — are unchanged in name, type and meaning.

An inferred assignment never makes a result authoritative: a hit kept only by an inferred
assignment is labelled, and the assignment carries its confidence into the response.

### 5.6 Error semantics

Existing tools keep their current envelope — a top-level `error` **string**, as
`search` returns today for an unknown corpus (`src/guaipeca/search.py:181-183`). To stay
compatible, the new failures on existing tools add sibling fields rather than re-typing
`error`:

```json
{"results": [], "total": 0, "query": "…",
 "error": "target is stale: gpc://epm-docs/document/doc-3f9a1c07b2d4e685",
 "error_code": "target_stale",
 "error_details": {"target_id": "…", "successor_id": "gpc://…/document/doc-91b0…"}}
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
| `target_not_found` | `resolve_target`, `get_target`, `search` | no target has that id or descriptor | `list_targets` |
| `target_stale` | `resolve_target` (as state), `get_target`, `search` | the id belongs to an earlier generation or its source changed | re-issue with `successor_id`, or `list_targets` |
| `target_ambiguous` | `resolve_target`, `search` | a descriptor matched more than one target | re-issue with an id |
| `target_kind_unsupported` | `get_target` | a corpus target was passed | `search` or `get_document` |
| `domain_unknown` | `list_targets`, `search` | a domain id is not in the active taxonomy | `list_domains` |
| `taxonomy_version_unsupported` | `list_domains`, `list_targets` | that taxonomy version is not installed | omit the version |
| `scope_conflict` | `search` | `corpora` does not cover the selected targets | drop one of the two |
| `invalid_argument` | all | a value is out of range, or a required one is missing | fix the argument |

An empty result is not an error (§4, DQ6). An unknown corpus keeps today's exact behaviour
(`error: "corpus not found: <name>"`, no `error_code`), because that path predates this
design.

## 6. Where each concern lives

The issue asks for an explicit separation. The separation is a property of the surface, not
of the documentation: each concern has its own tools, its own inputs and its own failure
codes.

| Concern | What it answers | State | Tools | Mutability |
|---|---|---|---|---|
| domain metadata | "what is this collection about?" | stored, per target, versioned | `list_domains`, and the `domains` field on every other surface | written at index time only (§7) |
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
chunk and which has no producer. **#257 adds the producer**; this note defines the payload.

### 7.1 Taxonomy and identifier format

```yaml
# proposed deployment file, not present today
taxonomy_version: 1
domains:
  - id: dom:finance@1
    label: Finance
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

### 7.2 Multi-domain semantics

An assignment list is ordered, at most 8 entries, duplicate-free, first entry primary.
A target with no stored list is reported with `provenance: "default"` and the single id
`dom:unknown@<version>`; that is a report about the target, not a stored classification.
A stored list may also be empty, meaning the author asserts that no domain applies. The two
cases are distinguishable only by `provenance`, which is why provenance is mandatory rather
than optional.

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

An override replaces the target's whole list with `provenance: "authored"`; `clear_inferred`
also suppresses inferred candidates the classifier would otherwise add. An `authored`
assignment outranks an `inferred` one for the same target, and the indexer records both only
when `clear_inferred` is false, so a reviewer can see the disagreement instead of losing it.

Deliberately absent: an MCP tool that writes overrides (§12).

### 7.5 Taxonomy versioning

Every assignment records the `taxonomy_version` it was made under, and every domain id
carries that version. A query that pins a version sees only assignments from that version;
a query that names an id that does not exist in the active version fails with
`domain_unknown` rather than matching nothing. Re-indexing after a taxonomy bump rewrites
assignments and therefore invalidates the ids of the affected domains — which is visible,
because the id string changed.

`CORPUS_LAYOUT_VERSION` (`src/guaipeca/layout.py:57`) is not this version. It versions the
index pointer format and is refused on mismatch (`src/guaipeca/layout.py:132-138`); it says
nothing about a taxonomy, and the two must not share a number or a knob.

### 7.6 Document-versus-chunk scope

Assignment is **document-level**, because the classification input is the document and the
per-chunk cost is paid once per file rather than once per fragment. Chunks inherit their
document's list with `provenance: "inherited"`; a chunk-level assignment is allowed only for a
document whose sections span different subjects, and it replaces the inherited list for that
chunk.

The storage asymmetry is the part #257 must build: only chunk records are persisted today
(`src/guaipeca/index.py:1275`), and there is no document record — document data is recomputed
per read (`src/guaipeca/index.py:2237-2256`). A document-level assignment therefore needs a
document record or a registry entry to hang on; writing it into every chunk's dict works but
duplicates it N times and gives no place to store "this document is classified but has no
chunks yet". The registry proposed in §3.2 is that place.

Assignments are reused at query time. `search` reads them; it never reclassifies, and no
classifier exists to call (`src/guaipeca/search.py:244-245` embeds the query and searches).

## 8. Decision: user-authored, inferred, or both

**Decision: both, with a strict authority order — `authored` > `inherited` > `inferred` >
`default` — and every value labelled with its provenance.**

Reasoning:

1. Authored-only requires a human to classify every document before it is searchable, which
   makes a new corpus unusable until someone does the work, and gives the agent nothing to
   narrow on in the meantime.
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
6. **Retrieve a whole section.** `resolve_target(descriptor="epm-docs:/data/epm/report-2026.md#47b2a02e55a8df4b")`
   → `{"target_id": "gpc://epm-docs/section/sec-5b81e2c40f7a9d13", "resolved_via":
   "descriptor"}`, then `get_target(target_id="gpc://epm-docs/section/sec-5b81e2c40f7a9d13")`
   → `{"kind": "section", "text": "## Budget\n…", "char_count": 1840, "truncated": false}`.
7. **Answer.** The client has text plus the ids it used to get it.
8. **Next turn, reuse.** The client calls `resolve_target(target_id=<the id from step 3>)`.
   On a live target: `state: "live"`, same descriptor, and the loop from step 5 repeats with
   no re-discovery.
9. **Next turn, after a re-index that changed the file.** `resolve_target` →
   `{"state": "stale", "successor_id": "gpc://epm-docs/document/doc-91b0…"}`. The client
   knows the document it held was superseded, and which id replaced it; it re-issues step 5
   with the successor. Nothing was substituted behind its back.
10. **File moved.** `resolve_target` → `{"state": "live", "resolved_via": "alias",
    "descriptor": "epm-docs:/data/epm/archive/report-2026.md"}`. The id the client stored
    still works, and the descriptor shows the move.

Every step is a deterministic lookup or a lexical/dense search over stored data. No step
requires a model call, which is what criterion 3's second half asserts.

## 11. Backward compatibility

Criterion 3 asks: "- [ ] Contract is backward-compatible and does not require an LLM call."
Both halves are checkable against this section: the table for the first, the evidence
paragraph at its end for the second.

The rule: **no existing parameter is removed or re-typed; every new parameter is optional
with a documented default; no existing tool changes its name; new behaviour that needs a new
shape gets a new tool.** Applied to the thirteen tools of `docs/MCP-TOOLS.md:3` — the file
lists exactly thirteen, and the names below are its headings.

| # | Tool | Class | Why |
|---|---|---|---|
| 1 | `search` | additive | two optional parameters (`targets`, `domains`) and two extra result fields; `query` remains the only required input |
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

Nothing is `breaking`. The one behaviour a client could notice is that `search` accepts two
arguments it did not accept before — which is additive by definition, because a call that
omits them behaves exactly as it does today and the parameters default to "off".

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
4. **A target id equal to `section_id` or `chunk_id`.** Rejected: both are `sha256` over
   `source_path`, heading and offset (`src/guaipeca/chunking.py:85-108`), so they change when
   the file moves and, for sections, when the heading is renamed. They are correct within one
   generation and wrong across one.
5. **Adding a `collection` or `document group` level.** Rejected for this design: neither
   exists in the tree, #251 does not require one, and inventing a level would break the
   compatibility story for `list_documents` and `get_toc` while serving no consumer in
   #252–#257. If a grouping level is ever wanted, it is a storage-format change with its own
   issue.
6. **Classifying the query with a model to pick domains.** Rejected: criterion 3 forbids
   requiring an LLM call, and query decomposition is an explicit non-goal. Domain narrowing is
   a filter over stored assignments.
7. **A new `search_v2` tool instead of optional parameters.** Rejected: it would duplicate the
   thirteen-tool surface and force every client to choose, while an optional parameter keeps
   existing calls byte-identical.
8. **An MCP tool that writes domain overrides.** Rejected: overrides are the authoritative
   layer, so making them agent-writable would let an agent promote its own inference to fact
   through a write call — precisely the "silently authoritative" failure the issue names.
   Overrides stay human-authored files (§7.4).

## 13. Open questions

Each names the input that settles it, and who can supply it.

1. **Does the target registry rewrite ids on a move, or only record aliases?** Rewriting keeps
   stored ids short but makes an old client's id silently point at a new object; aliasing
   keeps the old id valid and makes the hop visible. Settled by the #257 design of the
   registry, which must answer it before the first id is minted.
2. **Is the taxonomy deployment-wide, per corpus, or per repository?** The examples assume
   deployment-wide with per-corpus overrides. Settled by the taxonomy owner when #257 lands
   the file; per corpus is a viable variant if two corpora must never share vocabulary.
3. **What is the maximum useful number of domains per document?** The note proposes 8 and a
   primary-first order. Settled by measurement on the target corpora in #252, since the
   ceiling only matters for filtering and display.
4. **Should `list_targets` default to documents only, or include sections?** Sections
   multiply result size by the number of headings. Settled by measuring `next_cursor` page
   behaviour on a real corpus in #252.
5. **When an override and an inference disagree, should the indexer keep both (current
   proposal) or drop the inference?** Keeping both costs storage and exposes disagreement to
   reviewers; dropping it keeps the record clean but loses the signal. Settled by whether a
   review surface for domains is planned in #254.
6. **Is `dom:unknown@<version>` enough to represent "unclassified", or is a separate state
   needed?** The proposal distinguishes them by `provenance` alone. Settled by whether any
   client needs to filter for "no assignment" versus "assigned unknown"; if so, a
   `has_assignment` boolean is cheaper than a new id.

## 14. Non-goals

This note does not implement domain classification, query decomposition, or any change to
search behaviour — the issue's non-goals, restated here as scope. It does not change `src/`
or `tests/`, add a tool, or create a file other than itself. It does not propose a
`collection` or `document group` level, does not use `topic` as a domain, and does not claim
that any field or tool above exists today.
