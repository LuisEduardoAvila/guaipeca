# Guaipeca Architecture

This document describes the internal architecture of Guaipeca, covering the data pipeline, concurrency model, crash safety, and MCP transport.

## Pipeline Overview

```
guaipeca.yaml (config)
       │
  Config Loader (config.py)
       │
  ┌────────────────────────────────────────┐
  │                                        │
  ▼                                        ▼
Indexer (index.py)                   Searcher (search.py)
  │                                        │
  ├─ Converter (converter.py)              ├─ Embed query
  │   ├─ PDF → pymupdf (heading detect)    │
  │   └─ Other → markitdown                │
  ├─ Chunker (chunking.py)                 ├─ FAISS search per corpus
  │   ├─ Split on ## headings              │   (read lock, over-fetch ×3)
  │   ├─ Table-aware (atomic)             │
  │   ├─ Code-block-aware (never split)   ├─ BM25 search per corpus (hybrid mode)
  │   └─ Overlap (200 chars default)       │   (read lock, over-fetch ×3)
  ├─ Embedder (embedding.py)              │
  │   ├─ Content preprocessing (heading+500)  │
  │   ├─ LRU+TTL cache (10K entries, 1hr)    │
  │   └─ fastembed (L2 norm)              ├─ RRF Fusion (k=60) when hybrid
  ├─ FAISS IndexFlatIP (per corpus)       │
  │   └─ .fai.bak written in staging (not read on load) │
  ├─ BM25 Index (bm25s, per corpus)       ├─ Weighted merge by corpus weight
  ├─ Atomic writes (temp + rename)       │
  └─ File locking (fcntl.flock)           └─ Top-k results
       │
  ▼
MCP Server (mcp_server.py)
  ├─ 14 tools: search, get_chunk, get_document, list_documents, index, status, list_folders, upload, delete, get_toc, uploads_status, uploads_prune, uploads_adopt, list_targets
  ├─ stdio transport (mcp SDK stdio_server)
  ├─ Streamable HTTP transport (mcp SDK, served by uvicorn)
  ├─ Bearer token auth (optional on loopback, required otherwise)
  └─ Error sanitization (path scrubbing, truncation)

Browser UI (ui/) — separate process, read-only
  ├─ Searcher (search.py) + manifest_status (uploads.py)
  ├─ Pages: corpora, corpus documents, document text, search
  └─ Session-cookie auth; Host/Origin/same-origin guards
```

## PDF Conversion Pipeline

Guaipeca uses a two-tier conversion strategy:

### PDFs → pymupdf with heading detection

Location: `converter.py`, `_convert_pdf_with_headings()` method (lines 73–170).

**Two-pass approach:**

1. **Font-size histogram** — Iterates all pages, collecting font sizes via `page.get_text("dict")`. Builds a histogram of font sizes weighted by character count. The most common size is identified as body text.

2. **Heading detection & markdown emission** — Sizes significantly larger than body text (threshold: 2pt above body) are mapped to heading levels (H1–H6, largest → H1). Re-iterates pages, emitting `#` markers for heading-sized text and plain text for body content.

**Fallback:** If pymupdf is unavailable, extracts no text, or no heading sizes are detected (uniform-font document), falls back to markitdown.

**Caching:** Converted output is cached by SHA256 file hash in `data/converted/`.

### Other formats → markitdown

DOCX, PPTX, XLSX, HTML, CSV, XML, and other supported formats are converted by markitdown. `.md` and `.txt` files pass through directly (no conversion).

`.zip` files go through `_convert_zip_safe()`: the archive is checked against member and size caps, then handed to markitdown with `ArchiveLimits` so the cap applies to bytes actually read. A PDF inside a zip is converted by markitdown, **not** by the pymupdf heading pipeline, so its font-based headings are not extracted. If heading structure matters, unzip and index the PDF directly.

## Chunking

Location: `chunking.py`

### Structure-aware splitting

- **Split on `##` (level 2) headings** — Level 1 (`#`) is the document title, and it counts as a title **only until the first `##` section opens**. Once a `##` has opened, every later column-0 `#` line is kept as chunk content, not treated as a new title or section (flattened source carries `# comment` lines at column 0, and those must not open phantom sections). Level 3+ (`###`, `####`) stay with their parent `##` section.
- **Table-aware** — Pipe-delimited markdown tables are extracted and replaced with placeholders before chunking, then restored. Tables are never split across chunks.
- **Code-block-aware** — Fenced code blocks (``` or ~~~) are never split mid-block. A code block exceeding `max_size` is kept as one chunk (even if oversized). Closing fence must have ≥ opening fence length (CommonMark spec compliance).
- **Paragraph fallback** — When a section exceeds `max_size`, it is split by paragraph boundaries (respecting code blocks).

### Overlap

The last N characters (default 200) from the end of one chunk are carried into the start of the next chunk within a section. This prevents concepts from being split across chunk boundaries. Overlap is extracted only from original (non-overlap) content to prevent compounding across multiple splits (P2-4 fix).

### Stable chunk IDs

Chunk IDs are SHA256-based: `SHA256(source_path:heading:offset)[:16]`. This makes them stable across index rebuilds — the same file/heading/offset always produces the same ID. A lookup map (`_stable_id_to_pos`) maps stable IDs to FAISS positional indices for retrieval.

Location: `chunking.py` `_make_chunk_id()` (lines 82–85), `index.py` `_rebuild_stable_id_map()` (lines 206–208).

## Embedding

Location: `embedding.py`

- **Model:** fastembed (ONNX Runtime, default: `all-MiniLM-L6-v2`, 384 dimensions)
- **Normalization:** L2-normalized embeddings for cosine similarity via FAISS inner product (`IndexFlatIP`). fastembed does not normalize by default, so embeddings are L2-normalized after generation.
- **Batch encoding:** `embed()` processes batches for indexing efficiency
- **Query encoding:** `embed_query()` embeds a single query string
- **Model warmup:** The model is loaded at server startup with a warmup `embed(["warmup"])` call (`mcp_server.py` `_warmup_model()`), ensuring the first search/index request isn't slow
- **Cache directory:** `cache_dir` is expanded via `os.path.expanduser()` in both `EmbeddingConfig.__post_init__` and `EmbeddingService.__init__`
- **Content preprocessing:** See [Embedding Pipeline](#embedding-pipeline) section below
- **Embedding cache:** See [Embedding Pipeline](#embedding-pipeline) section below

## Data Integrity

Location: `index.py` `_save()` (the artefact writer), `_build_and_publish()` (the
publisher), `_load_faiss_with_recovery()`.

There is no in-place write any more. `_save()` writes every artefact into the
build's staging folder and `_build_and_publish()` makes the folder live with a
single `os.replace` of `corpora/<name>/current.json`. The authoritative
description of the write order, the crash safety and the load chain is the
`## Indexing` section below (`### Crash-safe write ordering` and
`### Load-time validation: primary only, then refusal`); this section only states the
invariants.

### FAISS backup + corruption recovery

When a generation is written, the previous live generation's `faiss_index.fai`
is copied to this generation's `faiss_index.fai.bak` inside the staging folder,
after the new primary is on disk. The backup is **written but not read on
load** (guaipeca#200): it is a copy of the previous build, and FAISS carries no
generation identity, so it cannot be proven to match the live metadata.

**Load-time chain** (`_load_faiss_with_recovery(gen_dir)`):
1. the named generation's `faiss_index.fai` — if valid, use it
2. otherwise: log a warning and return a fresh empty `IndexFlatIP`; it is never
   substituted from `.fai.bak` or another generation folder. Paired with the
   generation's chunks, the empty index trips I1 (`0 vectors != N chunks`),
   which is a load refusal, not a fallback
3. the refusal enters the existing chain: retry (`_STABLE_ATTEMPTS` attempts,
   each checking the six signatures held still) → re-read the whole previous
   generation into memory if one was committed → `GenerationUnstable`
4. `refresh_if_changed()` catches `GenerationUnstable` and keeps the previous
   in-memory snapshot; the next reindex rebuilds from source

A corpus with a missing or unreadable pointer starts from an empty index rather
than adopting an orphan `gen-*` folder (guaipeca#193, F1). No step rewrites the
pointer — readers read, only the builder publishes. Every refusal logs a
warning so corruption is visible.

### Crash safety

Because publication is a single rename of `current.json` and the staging folder
is unreachable until then, a crash at any point leaves either the old
generation or the new one live, never a mixture. Metadata is written **last**
inside the generation, so a folder whose metadata exists is complete; the old
"metadata before FAISS, and the old indices still align" ordering is gone, and
was never sufficient — it is one of the mixed states this design removes.

## Embedding Pipeline

Location: `embedding.py`

### Content preprocessing

Before embedding, chunk text is preprocessed to improve semantic signal: the heading is prepended to the first 500 characters of the chunk body. This gives the embedding model a concise, heading-anchored representation rather than a potentially long, diluted chunk.

- **Preprocessing function:** `EmbeddingService.preprocess_text(text, heading, max_chars=500)` — static method
- **Applied during:** indexing (`index.py` preprocesses each chunk with `preprocess_text` before calling `embed()`) and stale-vector rebuilds (`_rebuild_index()`, which does the same)
- **Not applied to:** query embeddings (`embed_query()`) — queries are already short user input
- **Full text preserved:** The complete chunk text is stored in `metadata.json` for retrieval via `get_chunk()` — only the embedding input is preprocessed
- **Config:** `embedding.preprocess: true` (default). Set to `false` to send raw chunk text to the embedder.

### Embedding cache (LRU + TTL)

An in-process LRU cache prevents redundant embedding computations on repeated content (e.g. re-indexing unchanged files after a force reindex of a subset).

**Cache implementation:** `_EmbeddingCache` class (OrderedDict-based).

| Property | Value |
|----------|-------|
| Max entries | 10,000 (configurable: `embedding.cache_max_entries`) |
| TTL | 3,600 seconds / 1 hour (configurable: `embedding.cache_ttl_seconds`) |
| Cache key | `SHA256(model_name:text)` — includes model name so switching models doesn't return stale vectors |
| Eviction | LRU (oldest accessed entry evicted when full) + TTL (expired entries evicted on access) |
| Memory pressure | When system RAM usage exceeds 85% (via `psutil`), cache aggressively evicts down to 70% of max size |
| psutil fallback | If `psutil` is not installed, falls back to `/proc/meminfo` on Linux; if neither available, memory-pressure eviction is skipped |

**API:**
- `embedder.clear_cache()` — clears all entries (called on `force=True` reindex in `_do_index()`)
- `embedder.cache_stats` — returns dict with `hits`, `misses`, `evictions`, `size`, `ttl_seconds`

**Stats are cumulative** across the process lifetime (not reset on `clear()`).

## Indexing

Location: `index.py`, `layout.py`

The on-disk layout — one pointer (`current.json`) and one index generation folder
(`gen-<id>/`) per corpus, the exact old → new path map, the primary-only loader and its refusal
chain, and the platform scope are designed in
[`atomic-index-publish-design.md`](atomic-index-publish-design.md).

### Incremental indexing

- **SHA256 file hashing** — Each file's content is hashed. If the hash matches the stored value in `file_hashes.json`, the file is skipped.
- **Force re-index** — When `force=True`, the index is reset (FAISS, chunks, hashes, stable ID map) before re-processing all files. This ensures idempotent re-indexing without duplicate vectors.
- **Corpus scanning** — `_scan_files()` walks the corpus directory with `os.walk`, skipping `indexing.exclude_dirs`, files whose extension is not in the corpus's `extensions`, files larger than `indexing.max_file_size`, and symlinked files. Symlinked files are skipped (with a debug log and a per-run tally) because a link can point outside the corpus; `os.walk` already does not follow directory symlinks.

### Atomic writes

All persistent state is written atomically using the temp-file-then-rename pattern:

- **Metadata JSON** (`metadata.json`) — `_atomic_write_json()`: writes to temp file, `fsync` the temp file, `os.replace`, then `fsync` the containing directory.
- **FAISS index** (`faiss_index.fai`) — `_atomic_write_faiss()`: `faiss.write_index` to temp file, reopen and `fsync` the temp file, `os.replace`, then `fsync` the containing directory.
- **File hashes** (`file_hashes.json`) — same atomic JSON pattern.

This ensures a crash during write doesn't corrupt files — the old version remains intact until the replace succeeds. The directory fsync (`_fsync_dir()`) makes the rename itself durable: fsyncing only the temp file leaves the directory entry vulnerable to a power loss that can leave the old name in place. It is best-effort — `OSError`/`AttributeError` (platforms or filesystems with no directory fsync, e.g. Windows) are swallowed so a durability hint never fails a write that already succeeded.

### FAISS backup before writes

`.bak` lives **inside the generation folder**, beside the primary it mirrors: when a new
generation is assembled, the previous live generation's `faiss_index.fai` is copied to the new
folder's `faiss_index.fai.bak` — only after the new primary was written, and only when the previous
folder has a primary. The first generation of a corpus therefore has no `.bak`. `.bak` is
**written but never read on load** (guaipeca#200); retiring the write altogether is a follow-up
(see the design page).

### Load-time validation: primary only, then refusal

On load (`_load_faiss_with_recovery(gen_dir)`) only the generation's own primary `.fai` is
accepted. A missing or unreadable primary logs a warning and returns a fresh empty index; paired
with the generation's chunks that trips I1 (count mismatch) and refuses the generation. The
refusal enters the existing chain: retry the load (`_STABLE_ATTEMPTS` attempts, each checking the
six signatures held still) → re-read the whole previous generation into memory if one was
committed → `GenerationUnstable`. `refresh_if_changed()` catches `GenerationUnstable` and keeps the
previous in-memory snapshot; a reader never rewrites the pointer. The next reindex rebuilds: its
load tolerance catches `GenerationUnstable` and re-embeds the corpus source. Neither `.fai.bak`
nor a previous generation folder is read on load — both are other builds. All refusals log
warnings.

### Cache clearing on force reindex

When `force=True` is passed to `index()`, the embedding cache is cleared via `embedder.clear_cache()` to ensure all embeddings are recomputed fresh (no stale cached vectors from a previous model or configuration).

### Crash-safe write ordering

A build no longer writes in place. `_do_index()` assembles a complete generation in a staging
folder (`.tmp-gen-<id>/`) that no pointer names, then `_build_and_publish()` publishes it with one
`os.replace` of `corpora/<name>/current.json`. Inside the staging folder the order is:

1. **FAISS first**, then the previous generation's primary copied to this generation's
   `.fai.bak` (written, not read on load — see `### Load-time validation: primary only, then
   refusal`).
2. **File hashes.**
3. **BM25** — built into the staging folder, so its remove-then-rename window is inside a folder
   no reader can reach.
4. **Metadata last** — metadata is the table of contents every consumer starts from, so its
   presence marks a complete folder.

The old in-place order (metadata before FAISS, then hashes, then a BM25 directory swap) is what
left the two reachable mixed states this removes: metadata ahead of FAISS, and new artefacts over
the previous BM25 generation. Neither is reachable now, because publication is a single rename of
the pointer and the staging folder is unreachable until then. Details and the path map:
[`atomic-index-publish-design.md`](atomic-index-publish-design.md).

### File locking

Location: `index.py` `_acquire_lock()` / `_release_lock()`.

Uses `fcntl.flock(LOCK_EX | LOCK_NB)` on a per-corpus lock file (`corpus.lock`). This prevents
concurrent indexing of the same corpus by different processes. The lock is non-blocking — if
another process holds it, indexing returns an error immediately rather than waiting.

`corpus.lock` stays at the corpus root and does not move into a generation: the lock must outlive
the generation it protects, or two builders would lock two different folders and interleave. It is
taken **before** the generation name is chosen, so a name can never collide and an abandoned
folder is always known to belong to a dead builder. The kernel releases `flock` when the holder
dies — including `SIGKILL` (measured; see the design page) — so a crashed build cannot wedge the
corpus.

### Stale chunk cleanup

When a file is deleted from a corpus, or its content changes, its old chunks become "stale" (orphaned in the FAISS index). A changed file is never in the "deleted" set — its hash entry is overwritten before that set is computed — so changed files are tracked separately during indexing and cleaned up the same way.

- **Index-time rebuild** — During an incremental index run, every chunk belonging to a deleted or changed file is dropped from the chunk list, and the FAISS index is rebuilt from the surviving chunks (re-embedded via `_rebuild_index()`). This happens unconditionally whenever any file was deleted or changed, so no stale vector survives in the index.
- **Search-time filtering** — Search results check `os.path.exists(chunk.source_path)` and skip chunks whose source file no longer exists (lines 415–431).

### Delete and reindex

The `delete` MCP tool and `DELETE /documents` HTTP endpoint remove files from upload-enabled corpora (those listed in `upload.allow`). Both **refuse the reindex** (guaipeca#193, Q1/R2): indexing is CLI-only, so the result reports `indexed: false` with an `index_refused` message and the caller runs `guaipeca index <corpus>` afterwards. The `index` argument is kept for compatibility but has no effect.

Once the CLI reindex runs, it detects the removed file via `_scan_files()` → `deleted = set(self._file_hashes.keys()) - current_files`, removes its hash, and relies on the stale chunk cleanup above (index-time rebuild + search-time filtering). Until then, search-time filtering means the removed file's chunks are never returned even though they are still in the served generation. A `force=True` reindex is not needed for correctness.

For the CLI `upload` and `delete` commands — the only upload/delete surfaces that reindex — the
result's `indexed` field is true only when the indexing run published a generation that accounted
for at least one document: `published` is true and `files_indexed` or `files_skipped` is
non-zero. A run that publishes over an empty index (`published: true`, `files_indexed: 0`,
`files_skipped: 0`) reports `indexed: false`. The index layer's publication gates are unchanged;
this is only the report the upload layer gives.

## Service Construction

Location: `services.py`

Every `EmbeddingService`, `Converter` and `Searcher` under `src/guaipeca/` is
built by `services.py`. The CLI, the MCP server and the browser UI call it
instead of assembling the constructor arguments themselves, because each of
those argument lists is a copy of the config and every parameter has a default:
a copy that dropped one still constructs a working service, silently, with the
default.

### The field list

`EMBEDDING_PARAMETERS` is the authoritative map from an `EmbeddingConfig` field
to the `EmbeddingService` keyword argument that receives it:

```python
EMBEDDING_PARAMETERS = {
    "model": "model_name",
    "cache_dir": "cache_dir",
    "dimensions": "dimensions",
    "preprocess": "preprocess",
    "cache_ttl_seconds": "cache_ttl_seconds",
    "cache_max_entries": "cache_max_entries",
}
```

`build_embedder` forwards exactly these fields and nothing else, so a new
`EmbeddingConfig` field reaches the constructor only by being added here. Adding
one is therefore a three-part edit: the field's default in `config.py`, its key
in `EMBEDDING_PARAMETERS`, and — only where the names differ — the matching
`EmbeddingService` parameter. `model` → `model_name` is the one rename in the
current map, which is why the parity assertion compares the map's keys against
`EmbeddingConfig.__dataclass_fields__` rather than comparing names for equality:

```text
assert set(services.EMBEDDING_PARAMETERS) == set(EmbeddingConfig.__dataclass_fields__)
```

That assertion lives in `tests/test_service_factory.py` and fails on a seventh
field until the map carries it. It is the parity check, not the guard below: a
correct implementation cannot satisfy it by name equality, so do not "fix" it
into a literal comparison.

### Builders

| Builder | Returns | Notes |
|---|---|---|
| `build_embedder(config)` | `EmbeddingService` | Forwards `config.embedding` through `EMBEDDING_PARAMETERS`. Model load stays lazy. |
| `build_converter(config)` | `Converter` | Cache directory is `<indexing.data_dir>/converted`, created on construction. |
| `build_default_converter()` | `Converter` | Cacheless (`cache_dir is None`). For callers with no config. |
| `build_searcher(config, embedder, converter=None)` | `Searcher` | Forwards `converter` as given, **including `None`**. |

The three classes are imported inside each builder rather than at module scope.
That is what keeps a test which replaces `guaipeca.embedding.EmbeddingService` or
`guaipeca.search.Searcher` on its defining module reaching the construction; a
module-scope import in `services.py` would freeze the original class there. The
flip side is that patching `guaipeca.services.EmbeddingService` does nothing,
because the module has no such attribute.

Callers import the module and use its attributes (`services.build_embedder`), so
a test can replace one builder and every entry point sees the replacement:

```python
from . import services

embedder = services.build_embedder(config)
```

### The two config-less fallbacks

`Searcher.__init__` and `CorpusIndex.__init__` both accept `converter=None`, and
both build a cacheless default through `build_default_converter()`. They stay
cacheless on purpose: neither path has a config to read `indexing.data_dir`
from, and the `Searcher` built for `guaipeca status` is created just to read its
`status` mapping, so giving it a writing converter cache would create directories
as a side effect of a read-only command. The two truthiness forms are kept as
they were — `search.py` tests `if converter is None:`, `index.py` tests
`converter or …` — and they disagree only on a falsy, non-`None` converter.

`build_searcher` forwards `None` rather than substituting, so a caller that omits
the converter gets `Searcher`'s own default rather than an object the factory
chose. `guaipeca status` relies on this.

### The UI's searcher is lazy

`UiState(config)` builds the embedder and the converter eagerly and leaves
`self._searcher` as `None`; `get_searcher()` builds it on first call and caches
it. The UI process serves page loads that never search, and a `Searcher`
constructs a `CorpusIndex` per configured corpus, so eager construction would pay
that cost on every request that only lists corpora.

```python
state = UiState(config)          # embedder + converter built here
state.get_searcher()             # searcher built and cached here
```

Injected services bypass the builders entirely: `UiState(config, embedder=…,
converter=…)` calls no builder, and its searcher is still built lazily from the
injected objects.

### What the guard does not catch

`tests/test_service_construction_guard.py` fails if any file under
`src/guaipeca/**/*.py` other than `services.py` contains the substrings
`EmbeddingService(`, `Converter(` or `Searcher(`. The exemption is the factory by
resolved path, so a new `services_helpers.py` is not silently exempt.

It is a substring scan, and it does not prove that no service is constructed
outside the factory. Three evasions were measured against the scanner and are
**not** caught:

```python
from .converter import Converter as _C   # aliased import
getattr(module, "Converter")(...)        # attribute lookup
cls = Converter; cls(...)                # local alias
```

A construction split across lines **is** caught, because the `Name(` token sits
on the opening line. `tests/` is not scanned at all: it holds the test doubles
these very tests need, so scanning it would forbid the test strategy and prove
nothing.

Two further limits are structural rather than accidental. The scan's scope stops
at the package, so `tools/eval_retrieval.py` still builds the same three services
from the same six fields and is outside the guard — the drift the factory removes
for `src/guaipeca/` still applies to that harness. And the guard cannot see a
construction that reaches a service class through a path it does not spell out,
which includes anything imported dynamically.

Read the guard as "the sixth hand-written `EmbeddingService(...)` block will go
red", which is the failure that actually occurred, not as an invariant that
construction cannot happen elsewhere. guaipeca#212 is why the invariant exists at
all: five copies of the argument list agreed by inspection for as long as nobody
checked, and one comment was the whole maintenance plan.

## Concurrency Model

Location: `index.py` `_ReadWriteLock` class (lines 30–77).

Guaipeca uses a custom read-write lock per `CorpusIndex`:

- **Multiple concurrent readers** — Search operations acquire read locks, allowing multiple simultaneous searches on the same corpus.
- **Exclusive writer** — Indexing operations acquire write locks, blocking all searches on that corpus during the write phase.
- **Writer priority** — Waiting writers are prioritized over new readers (tracked via `_waiting_writers` counter), preventing writer starvation.

The lock is implemented using `threading.Condition` with reader/writer counters. Read locks are released quickly (after copying index state), and FAISS search runs outside the lock to minimize contention.

## MCP Server

Location: `mcp_server.py`

### Tools

Thirteen tools are exposed:

| Tool | Purpose |
|------|---------|
| `search` | Semantic search across corpora (returns summary + location + score) |
| `get_chunk` | Retrieve full chunk text by chunk_id |
| `get_document` | Retrieve a document's full converted text by corpus and source_path |
| `list_documents` | List indexed documents in a corpus (or all corpora) |
| `index` | Refuses: indexing is CLI-only — run `guaipeca index <corpus>` (guaipeca#193) |
| `status` | Get corpus statistics (chunk counts, indexed files) |
| `list_folders` | List corpora that accept file uploads |
| `upload` | Upload a base64-encoded file to a corpus (the reindex is refused: `indexed: false`, `index_refused`; run the CLI) |
| `get_toc` | Get the table of contents for a corpus or a specific document |
| `delete` | Delete a file from an upload-enabled corpus (the reindex is refused: `indexed: false`, `index_refused`; run the CLI) |
| `uploads_status` | Show the upload manifest's tracked, drifted, orphan and missing files |
| `uploads_prune` | Remove stale manifest entries (dry run by default) |
| `uploads_adopt` | Adopt pre-existing corpus files into the manifest (dry run by default) |

### Transports

- **stdio** — Newline-delimited JSON-RPC over stdin/stdout, via the `mcp` SDK's `stdio_server`. Used for local LLM integration.
- **Legacy SSE — still served, deprecated.** `GET /sse` opens the event stream and `POST /messages?session_id=...` carries requests, via the SDK's `MCPServer.sse_app()` built around the same low-level `Server` as `/mcp` (one tool registry, two transports). The stream response carries `Deprecation: true` and `Link: </mcp>; rel="alternate"`, and `initialize` instructions plus `/tools` both name Streamable HTTP as preferred. Kept for clients that cannot use `/mcp`; upstream has deprecated the transport, so it will be removed in a future release.
- **Streamable HTTP** — MCP Streamable HTTP transport (protocol `2025-11-25`), responses returned inline:
  - `POST /mcp` — JSON-RPC request in, JSON-RPC response out inline (`200`, `Content-Type: application/json`). `initialize` issues an `Mcp-Session-Id` response header; subsequent requests must send it. Notifications get `202` with an empty body; batch (JSON array) requests return a JSON array of responses. Requires protocol version `2025-03-26` or later. A `MCP-Protocol-Version` header is optional on post-initialize requests (absent is treated as the `2025-03-26` baseline); a present but unknown value returns `400`.
  - `DELETE /mcp` — Terminates a session (`Mcp-Session-Id` header required), returning `200`
  - `GET /mcp` — Returns `405 Method Not Allowed`: Guaipeca is request/response with no server-initiated messages, so the SSE-upgrade path is intentionally not implemented
- **Shared endpoints** — `GET /health` (health check), `GET /tools` (convenience endpoint listing available tools), `DELETE /documents?corpus=<name>&filename=<name>` (delete a file from an upload-enabled corpus)
- **Session store** — owned by the SDK's `StreamableHTTPSessionManager`; Guaipeca no longer keeps its own session dict or locks.
- **Implementation** — the official `mcp` SDK (`Server.streamable_http_app`) under uvicorn. Tools are registered once and shared by both transports; blocking retrieval work runs on a worker thread (`anyio.to_thread`) so the event loop stays free. Origin/DNS-rebinding validation and the request-body cap are SDK `TransportSecuritySettings` / `max_request_body_size`; one settings object built per `build_app` feeds the Streamable HTTP app, the SSE app and the outer middleware, so every route sees the same allowlists. CORS response headers are added by a small ASGI middleware because the SDK validates Origin but does not emit `Access-Control-Allow-Origin`. Host validation on every route is a second small ASGI middleware that applies the SDK's own matcher before auth and before origin. Shutdown is uvicorn's graceful path — no `os._exit`.
- **both** — stdio runs in a daemon thread with its own event loop, HTTP (uvicorn) in the main thread

### Authentication

- Bearer token auth (`server.auth_token` config field) — optional on a loopback bind, **required for any non-loopback bind**; the server refuses to start if it is missing
- Both authenticated surfaces — the MCP HTTP transport and the browser UI — compare the shared token through one function, `guaipeca/token_compare.py:compare_token`, which is the only `hmac.compare_digest` call in `src/`. The caller passes the representation it holds (`HEADER_ENCODING` for an HTTP header value, which Starlette decodes as latin-1; `FORM_ENCODING` for a decoded form field), and the function fails closed rather than raising on a value it cannot encode.
- When auth is enabled, CORS is restricted (`null` origin instead of `*`)
- Origin validation (`_origin_allowed()`): requests with an unrecognised `Origin` get `403` before auth runs. Default policy accepts loopback origins only — `localhost`, `127.0.0.1`, `[::1]`, `ip6-localhost`, `ip6-loopback`, over `http` or `https`, any port; `server.allowed_origins` (list of exact strings) replaces that default. A missing `Origin` is always allowed (non-browser clients). Validated origins are echoed in `Access-Control-Allow-Origin`.
- The loopback set, the `http`/`https` scheme set and origin normalisation live once, in `guaipeca/origin_policy.py` (`LOOPBACK_AUTHORITIES`, `LOOPBACK_HOSTNAMES`, `ORIGIN_SCHEMES`, `normalise_origin`, `parse_origin`, `classify_bind`). `_origin_allowed`, `_allowed_origin_patterns`, `_matched_origin` and `_allowed_host_patterns` all derive from that module, so the runtime predicate and the SDK's literal patterns share one loopback list and one alias edit moves all of them. The call sites keep their own response shapes — `403` versus `421`, the ACAO echo, the UI's `Origin: null` and netloc rules. The two layers are not identical for every input: `_origin_allowed` accepts any `127.0.0.0/8` address and case-folds hostnames, while the SDK's literal patterns name only `127.0.0.1` and lowercase spellings, so `http://127.0.0.2:3000` is still served on `/tools` and `/health` and refused on `/mcp` with `403 Invalid Origin header`.
- Host validation (`_HostMiddleware`): every route — `POST /mcp`, the SSE routes, `/health`, `/tools`, `/download`, `DELETE /documents` — answers `421` to a `Host` header outside the allowlist, before auth runs. Default policy is loopback plus a concrete bind host; a wildcard bind has no Host form, so it uses the host's own interface addresses (a startup snapshot), or an explicit `server.allowed_hosts` list, which replaces the derived set. The concrete bind address is added in the spelling a `Host` header carries — bracketed for an IPv6 literal, so a `2001:db8::1` bind allows `[2001:db8::1]` and `[2001:db8::1]:*` and refuses the bare form with `421`. `server.allowed_hosts` entries are exact, case-sensitive Host values (no scheme); only a trailing `:*` wildcard is allowed and it requires a port, so a portless `Host` needs its own entry; any other `*` is refused at startup.
- The same startup check refuses these further entry shapes a `Host` header cannot carry: a path, a known scheme word followed by a non-numeric tail (such as `https:example.com`), an empty port (`host:`), a port combined with the `:*` wildcard (`host:8090:*`), and a malformed bracketed IPv6 entry. A known scheme word followed by digits is a legal `host:port` and is accepted (`https:8090`); an unknown `word:word` such as `smtp:example.com` is accepted verbatim. IPv6 entries are written in brackets — `[addr]`, `[addr]:*` or `[addr]:port` — and a bare literal is refused with the bracketed form in the message rather than rewritten silently.
- Error messages are sanitized: absolute file paths replaced with `[path]`, messages truncated to 300 characters

### Network exposure

`_check_bind_exposure()` refuses to start when `server.host` is not loopback and no
`auth_token` is configured. That is the entire rule: it distinguishes loopback from
everything else and nothing further. A `192.168.x` address, a Tailscale `100.64.0.0/10`
address, `0.0.0.0` and a public IP are all treated identically — with a token they all
bind, without one they all refuse.

It is deliberately not made address-class-aware, for a reason narrower than "the process
cannot classify addresses" (it easily can): classifying an address says nothing about
**who can route to it**, and a permanent exemption for a "trusted" range is a promise the
process cannot keep once deployment topology changes. See
[`network-access-design.md`](network-access-design.md) — the trust-class table there is
policy and advice, not enforcement. Host validation (#59) does not touch this rule:
`_check_bind_exposure()` still refuses exactly the non-loopback-without-token binds and
nothing else; the new Host allowlist is a per-request check, not a bind policy.

Summary: reach the service over an encrypted overlay (Tailscale/WireGuard) rather than
a plaintext LAN bind, publish narrowly rather than broadly, and keep the token required
even on the tailnet, because an overlay authenticates devices, not service users.

## Browser Surface

Location: `src/guaipeca/ui/`. Started by `guaipeca ui` as a separate process from the
MCP server; there is no MCP tool for it and no Docker entrypoint for it. It is
**read-only**: no upload, delete or adopt import is reachable from a browser request.

### Route table

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/` | Corpora, index stats, upload flags, last-indexed time |
| `GET` | `/corpus/<name>` | Indexed documents and (for upload corpora) manifest status |
| `GET` | `/corpus/<name>/doc/<doc_id>` | Converted document text |
| `GET` | `/search` | Query form and hybrid search results |
| `GET` | `/login` | Token form (only when a token is configured) |
| `POST` | `/login` | Exchange the shared token for a session cookie |
| `POST` | `/logout` | Revoke the session and clear the cookie |

`HEAD` is served wherever `GET` is. Nothing else is routed.

### Data sources

The UI reuses the same read paths as the CLI and MCP tools: `Searcher` (`search.py`)
for status, listing, search and document text, and `manifest_status` (`uploads.py`)
for upload-manifest drift/orphans. It does not import the upload, delete or adopt
write paths.

A document is addressed by `doc_id = sha256(source_path)[:32]`, never by a path in
the URL. The id is resolved against `list_documents(corpus)` and the text is read
through `get_document`, so containment is actual index membership. Unknown,
invalid or colliding ids are a `404`.

### Authentication

- `ui.auth_token` (or `GUAIPECA_UI_AUTH_TOKEN`) is the UI token. When it is unset,
  the UI falls back to `server.auth_token` / `GUAIPECA_AUTH_TOKEN`, so one shared
  token can protect both surfaces.
- The token is typed into a form and exchanged for an opaque per-process session id
  in an `HttpOnly`, `SameSite=Strict`, `Path=/` cookie. The cookie never carries the
  token. Sessions live in an in-memory store with a 12-hour TTL and are cleared on
  restart; logout revokes the session.
- There are no users, roles or per-document permissions.
- `ui.auth_token` is masked exactly like `server.auth_token` in `config get`,
  `config set` output (including `--dry-run`) and config-editor diffs. The token is
  never put in a URL and never echoed in an error.

### Freshness

The UI does not hold a Searcher forever. Each request compares the Searcher's
per-corpus `index_signature()` (metadata, FAISS primary and backup, file hashes,
BM25 signature) and rebuilds a fresh Searcher when any file changed. A before/after
signature gate only swaps in a snapshot that stayed stable while it loaded, so a
half-written index is not served; if it never stabilises, the previous consistent
snapshot is kept. Config changes still require a process restart. Read-only caching
may write under `data_dir`, exactly as any read path in the core already does.

### Network and browser security

- Loopback or tailnet only, never a plain LAN bind. The same
  `_check_bind_exposure` rule applies, with `section="ui"`: a non-loopback bind with
  no effective UI token refuses to start.
- Default bind is `127.0.0.1:8091`. `ui.allowed_hosts` is a separate, exact Host
  allowlist (same syntax as `server.allowed_hosts`).
- There is no CORS. `POST /login` and `POST /logout` require a same-origin `Origin`
  (or a safe `Sec-Fetch-Site`); a missing `Origin` is allowed for curl.
- Responses carry a `default-src 'none'` CSP, `nosniff`, `no-store`,
  `Referrer-Policy: no-referrer` and frame denial. POST bodies are capped at 64 KiB.
- The cookie has no `Secure` flag because the UI is plain HTTP on loopback or a
  tailnet. Behind a TLS-terminating proxy that is a hardening follow-up, not a
  claim made here.

### Deployment

`guaipeca-ui.service.template` installs the UI as its own systemd unit on port 8091.
The Docker entrypoint starts only the MCP server; run `guaipeca ui` on the host or
as its own unit.

### Error sanitization

Location: `mcp_server.py` `_client_error_message()` (line 530), with
`_sanitise_index_errors()` (line 550) and `_sanitise_write_result()` (line 600).

Replaces absolute file paths with `[path]` placeholder and truncates overly long messages to 300 characters. Prevents information leakage through error responses.

## Search

Location: `search.py`

- **Multi-corpus weighted merge** — Searches all configured corpora (or a specified subset), applies corpus weights to scores, merges and sorts results.
- **Over-fetch** — Fetches `top_k * 2` results per corpus to compensate for stale entries that will be filtered out, improving merge quality.
- **Stale filtering** — Results from deleted files are filtered out at query time via `os.path.exists()` check. Stale candidates are skipped without consuming a `top_k` slot, so truncation never drops a valid hit to make room for a deleted one — this holds for the dense `search()`, `search_section()` and BM25 paths alike.
- **Query length limit** — 10,000 characters max (`MAX_QUERY_LENGTH = 10_000`) to prevent DoS via memory exhaustion.

### Hybrid BM25 + FAISS Search

When `search.hybrid` is enabled (or `hybrid=True` is passed to the search tool), the Searcher runs both FAISS dense search and BM25 sparse keyword search per corpus, then fuses results using Reciprocal Rank Fusion (RRF).

**RRF Formula:** `score = weight / (k + rank)`

- `k` (default 60) — smoothing constant from the RRF paper. Higher values reduce the influence of top ranks.
- `dense_weight` / `bm25_weight` — tune the contribution of each method.
- Results appearing in both dense and sparse get higher RRF scores (sum of both contributions).
- No score normalization needed — RRF uses rank positions, not raw scores.

**BM25 Index:**
- Built during `index()` using `bm25s` library (pure Python, ARM64 compatible)
- Full rebuild on every index() call (cheap — no model inference, just token counting)
- Saved to `bm25_index/` directory alongside FAISS index
- Uses same read-write lock as FAISS (concurrent reads, exclusive writes)
- Reset on `force=True` (same as FAISS index)

## Configuration

Location: `config.py`

All config is loaded from a single YAML file. Sections:

| Section | Purpose |
|---------|---------|
| `corpora` | List of document folders with name, path, topic, weight, extensions |
| `embedding` | Model name, dimensions, cache directory, preprocessing, cache TTL/max entries |
| `chunking` | Max chunk size, overlap, table-aware, split-on-headings |
| `indexing` | Data directory, incremental flag, max file size, excluded dirs |
| `server` | Transport, port, host, auth token |
| `ui` | Browser UI host, port, token, Host allowlist |
| `upload` | Allowed corpora, max file size, allowed extensions, auto-index |
| `search` | Hybrid mode, BM25/dense weights, RRF constant |

Type validation lives in `GuaipecaConfig.type_errors()`, which returns every
violation in order; `_validate_types()` raises `ValueError(type_errors()[0])`, so
`from_yaml()` still fails with one message. Every message text is unchanged from
the old single-raise path. The first *surfaced* message differs from it only
when a file fails both an upload check (`allow`, `max_file_size`, `replace`) and
an earlier-section check: those upload checks moved into `type_errors()` so
`validate` can aggregate and `get` can still read the file, so the earlier
section now sorts first. `from_yaml(validate_types=False)`
is used by the config CLI, which reports the whole list. Corpus weights must be
numbers `>= 0` (rejected, not defaulted); `server.host` must be a string.
A corpus `name` must be non-empty, must not contain `/`, `\`, NUL or `:`, and
must not be `.` or `..`: the name is the `data_dir/corpora/<name>` path component
and the `<name>:<chunk_id>` stable-ID prefix, so a separator escapes the data
directory and a colon corrupts ID parsing. Leading dots, spaces, `-` and `_` are
allowed (there is no alphanumeric allowlist). `CorpusIndex.__init__` repeats the
check with a `ValueError` naming the corpus, so a hand-built config cannot
escape either.
`GuaipecaConfig.validate()` is separate: it returns warnings (duplicate names,
missing paths, an `upload.allowed_extensions` entry no corpus in `upload.allow` scans, a
`server.max_body_size` above 100 MB), printed as `Warning:` and
never a failure.

**Config CLI.** `config_cli.py` implements `config validate` and `config get`.
`validate` calls `_check_bind_exposure_and_announce(..., announce=False)` — the
announce=True wrapper `_check_bind_exposure` is what `cmd_serve` uses — plus
`_allowed_origin_patterns` / `_validate_allowed_hosts`, so the refusal text is
shared; it resolves the effective transport from
`--transport` the same way `serve` does, so the guard set matches the process
being checked. The UI opens a socket regardless of `server.transport`, so
`validate` runs the UI bind guard (`section="ui"`, `GUAIPECA_UI_AUTH_TOKEN`)
and the `ui.allowed_hosts` check unconditionally. `ui.auth_token` is masked
wherever `server.auth_token` is: `config get`, `config set` output (including
`--dry-run`) and config-editor display masks. `cli.py` holds the parser entries
and thin `cmd_config_*` wrappers. `config set` stays in `config_editor.py` and
addresses the file, while `get` addresses the merged YAML plus environment
config.

## Container Architecture

Guaipeca can run in a Docker container for VM deployment (ARM64 or x86_64). The Pi 5 stays bare-metal; containers are for VMs.

### Container Layout

```
┌─────────────────────────────────────────────┐
│              Docker Container               │
│                                             │
│  /app/guaipeca/          # application code │
│  /data/                  # mounted volume   │
│    ├── config/           # guaipeca.yaml    │
│    ├── corpora/          # source documents │
│    ├── index/            # FAISS + BM25     │
│    └── models/           # embedding cache  │
│                                             │
│  Port 8090 → MCP HTTP/SSE                  │
│  User: guaipeca (non-root)                  │
│  Entrypoint: guaipeca serve --config ...    │
└─────────────────────────────────────────────┘
         │
         ▼
   Volume: guaipeca-data → /data
```

### Multi-stage Docker Build

**Builder stage:** Python 3.13-slim + build deps → installs all pip dependencies into a venv.

**Runtime stage:** Python 3.13-slim + runtime system libs → copies venv from builder, creates non-root user, exposes port 8090, sets health check.

This keeps the image small (~643MB before model download) and separates build-only dependencies from runtime. Uses fastembed (ONNX Runtime ~46MB) instead of sentence-transformers/torch (~959MB), reducing image size by ~63%.

### Volume Mapping

All persistent state lives in a single volume mounted at `/data`:

| Host Path | Container Path | Contents |
|-----------|---------------|----------|
| `data/config/` | `/data/config/` | `guaipeca.yaml` |
| `data/corpora/` | `/data/corpora/` | Source documents per corpus |
| `data/index/` | `/data/index/` | FAISS indexes, BM25 indexes, metadata |
| `data/models/` | `/data/models/` | Embedding model cache |

### Model Caching

The embedding model is NOT baked into the image. On first run, `_warmup_model()` in `mcp_server.py` downloads the model to `/data/models/`. Subsequent starts load from the volume — no network needed.

### CI/CD Pipeline

GitHub Actions builds multi-arch images (arm64 + amd64) on push to main:

- `build-container.yml` — Buildx multi-arch, push to ghcr.io, tag with `latest` + commit SHA
- `test.yml` — Run pytest + ruff on bare-metal runner

Docker layer caching via `cache-from/cache-to` speeds up rebuilds.

### No Code Changes Required

The existing codebase supports container deployment without modifications:
- `os.path.expanduser()` is a no-op on absolute paths (`/data/...`)
- `--config` CLI flag accepts any path
- `host: 0.0.0.0` in config binds to all interfaces
- `--transport http` selects HTTP-only mode
- `GET /health` endpoint already exists for health checks

See the Container Architecture section above for an overview of the containerization design, and [container-deployment.md](container-deployment.md) for deployment instructions.

## ToC-Aware Features

Guaipeca implements five STAIR-inspired features that leverage document structure (table of contents) for improved retrieval:

### Feature A: Heading Path Metadata

Each chunk stores a `heading_path: list[str]` tracking the hierarchy of headings from the document title down to the chunk's section. This is computed during chunking in `_split_on_headings()` by maintaining a heading stack as lines are processed.

- Level 1 (`#`) headings are document titles, included in the path — but **only before the first `##` section**. After a `##` has opened, a `#` line is content, not a title, and is not added to the path
- Level 2 (`##`) headings are section boundaries, included in the path
- Level 3+ (`###`, `####`) stay with their parent section but are included in the path
- Non-structured documents (no headings): `heading_path = []`

Each chunk also stores a `section_id: str` computed as `SHA256(source_path + ":" + top_heading)[:16]`, enabling section-level grouping. For non-structured docs: `section_id = "unstructured:{hash}"`.

Location: `chunking.py` `_split_on_headings()`, `_make_section_id()`.

### Feature B: ToC Keyword Re-Ranking

When `search.toc_rerank: true` is enabled in config, search results are re-ranked by keyword overlap between query terms and heading_path terms.

- Score boost = (overlapping_terms / total_query_terms) * toc_rerank_weight
- Applied after RRF fusion (if hybrid) or after dense search, before final sort
- Results with empty heading_path (non-structured docs) are not re-ranked
- Config: `toc_rerank: false` (default), `toc_rerank_weight: 0.3`

Location: `search.py` `_rerank_by_toc()`.

### Feature C: Section Aggregation

When `section_mode=true` is passed to search, results are grouped by `section_id` and each group is concatenated into a full section text result.

- Fetches all chunks in each matched section via `section_map`
- Concatenates chunks sorted by `char_offset`
- Returns section text, heading, heading_path, and chunk_count
- Non-structured docs: all chunks in the "unstructured" section are returned as one block

Location: `search.py` `_aggregate_sections()`, `index.py` `get_section_chunks()`.

### Feature D: ToC Navigation

The `get_toc` MCP tool (ninth tool) returns the table of contents for a corpus or specific document.

- If `document` specified: returns nested tree `{title, heading, level, children, chunk_count, structured}`
- If no document: returns list of `{filename, title, top_level_headings, chunk_count, structured}`
- Non-structured docs: returns `{structured: false, children: []}`
- ToC trees are built from the chunk metadata on load and after indexing; they are not persisted separately

Location: `index.py` `_build_toc_tree_for_doc()`, `get_toc_tree()`, `search.py` `get_toc()`, `mcp_server.py` get_toc tool.

### Feature E: Section Filter

When `section_filter` is passed to search, results are restricted to chunks within a specific section.

- `section_filter` must be a non-empty string of at most 4096 characters (`MAX_SECTION_FILTER_LENGTH`); non-string, empty and all-whitespace values are rejected before any corpus access
- Length is checked before `strip()`, so an over-cap value is never scanned; the accepted value is then stripped once, so leading/trailing whitespace does not prevent a match
- Direct section_id lookup via `section_to_positions` map
- Heading path prefix matching: `section_filter="Chapter 3"` matches any section where a heading equals "Chapter 3" or the joined heading_path starts with "Chapter 3"
- Uses brute-force cosine similarity on the filtered subset (FAISS reconstruct + dot product)
- If section not found: returns empty results with error message
- Non-structured docs: filtering by "unstructured:{hash}" returns all chunks from that document

Location: `index.py` `search_section()`, `search.py` `_search_with_section_filter()`.

### Data Storage

ToC metadata is derived from the chunk metadata and rebuilt on every load
(`_rebuild_toc_metadata()`); it is not persisted in its own file:
- `section_map`: `dict[str, list[str]]` mapping section_id to chunk_ids
- `toc_trees`: `dict[str, dict]` mapping source_path to ToC tree
- `section_to_positions`: `dict[str, list[int]]` mapping section_id to FAISS positions

A `toc_metadata.json` left behind by an older install is ignored and left
untouched — nothing reads or writes it.

### Migration / Backward Compatibility

Old indexes without ToC fields are handled gracefully:
- `heading_path` missing in metadata.json: defaults to `[]`
- `section_id` missing: defaults to `""`, recomputed by `_rebuild_toc_metadata()`
- ToC metadata is always rebuilt from chunk data on load
- A stale `toc_metadata.json` from an older install is ignored
- Chunk dataclass new fields have safe defaults: `heading_path=[]`, `section_id=""`

## Re-ranking: why it is not adopted

A cross-encoder re-ranker (`Xenova/ms-marco-MiniLM-L-6-v2`, top-50 → top-k) was prototyped, wired into `Searcher.search()`, and measured on the project's golden set, `tools/golden_queries.yaml` (25 scored queries of 27 entries). It degraded every metric against the shipped hybrid baseline: at top-k=5, hybrid scores 0.920 / 0.800 / 0.848 (recall@5 / hit@1 / MRR@5; ranks cap at top-k=5, so MRR@5 equals the harness's MRR@10) vs 0.800 / 0.720 / 0.738 with re-ranking. The full table and the per-query breakdown live in [OpenNotes/cross-encoder-rerank-experiment.md](../OpenNotes/cross-encoder-rerank-experiment.md), the source of record; the prototype was reverted.

The failure has two causes. The input is out-of-distribution: MS MARCO rerankers are trained on short web passages, not on "heading + document fragment". And the signal is redundant: structure-aware chunking already encodes the heading into the chunk text, so the re-ranker re-derived a signal the chunking already provides — and did it worse.

What exists instead is `search.toc_rerank` (default `false`): a lightweight keyword boost by heading-path overlap, described under Feature B above. It is not a cross-encoder, and it has not been measured against the same benchmark.

Policy: a re-ranking request is declined unless it brings a new hypothesis rather than a re-run of the same configuration, backed by evidence that beats hybrid. The harness has no pluggable ranker — `--modes` accepts only `dense`, `bm25`, and `hybrid` (plus the `--toc-rerank` variants) — but it scores whatever the real `Searcher.search()` returns, so no harness fork is needed: wire the ranker into the search path behind a config flag that defaults off — like `search.toc_rerank` — and run `tools/eval_retrieval.py` with the flag off and on against the same index and golden set. "Beats hybrid" means: recall@5 at the shipped cutoff (`top_k = 5`) improves by at least two queries over the flag-off baseline, and neither hit@1 nor MRR@5 regresses. A one-query swing is this golden set's noise floor, not a win.
