# Guaipeca 🧠

**Self-hosted RAG MCP server that runs where others can't**

> **Why "Guaipeca"?** — _Guaipeca_ is southern Brazilian slang (Tupi-Guarani origin) for a scrappy mutt — a _cusco_, no pedigree, no frills, but loyal and gets the job done. Seemed fitting for a lightweight RAG server with no API keys, no GPU, and no cloud dependencies.

Guaipeca is a self-hosted retrieval-augmented generation (RAG) server that exposes semantic search over your document corpora via the Model Context Protocol (MCP). It uses a lightweight tech stack — FAISS indexes, fastembed (ONNX Runtime) embeddings, structure-aware chunking — and is fully configurable and decoupled from any specific memory system.

## Why Guaipeca?

Most RAG solutions assume you have a GPU, a cloud budget, or at least a beefy server. Guaipeca doesn't.

- **No API keys** — runs entirely locally, no OpenAI/Anthropic/Google calls
- **No GPU** — ONNX Runtime on CPU, works on ARM64, x86_64, anything Linux
- **No cloud** — your documents never leave your machine
- **No torch** — fastembed (~46MB) instead of sentence-transformers (~959MB)
- **Under 500MB total** — embedding model + FAISS index + dependencies
- **Deploy in minutes** — `pip install`, one YAML config, `guaipeca serve`

Proven on a Raspberry Pi 5 (8GB RAM, ARM64) alongside other services. If it runs there, it runs anywhere.

## Features

- **Multi-corpus** — define multiple document folders, each with its own weight and topic label
- **MCP-native** — exposes 13 tools: `search`, `get_chunk`, `get_document`, `list_documents`, `index`, `status`, `list_folders`, `upload`, `delete`, `get_toc`, `uploads_status`, `uploads_prune`, and `uploads_adopt`, via MCP
- **Multi-transport** — stdio (for local LLM integration) + Streamable HTTP (`POST /mcp`) for remote/network access. One endpoint serves both the handshake (2025-11-25 and earlier) and stateless (2026-07-28) protocol eras.
- **Hybrid search** — optional BM25 sparse keyword search fused with FAISS dense vectors via Reciprocal Rank Fusion (RRF)
- **Any document format** — pymupdf (PDFs with font-based heading detection + line-wrap stitching) + markitdown (DOCX, PPTX, XLSX, HTML → markdown)
- **Structure-aware chunking** — splits on headings, treats tables as atomic units, zero LLM calls
- **Local embeddings** — fastembed (ONNX Runtime) on CPU, no GPU or API keys needed
- **Incremental indexing** — SHA256 file hashing, only re-indexes changed files; a changed or deleted file triggers a rebuild of the index so its old chunks never survive
- **FAISS backup + recovery** — automatic `.fai.bak` backup before writes, fallback chain on load (primary → backup → fresh)
- **Embedding cache (LRU + TTL)** — 10K-entry LRU cache with 1hr TTL, memory-pressure aware eviction via psutil
- **Content preprocessing** — heading + first 500 chars sent to embedder for better semantic signal; full text stored in metadata
- **Concurrent** — read-write lock allows multiple simultaneous searches, exclusive indexing
- **Runs anywhere** — ARM64 (Pi 5, ARM servers), x86_64 (laptops, VMs, dedicated servers), any Linux box with Python 3.12+ (3.13 recommended, and what the Docker image and Pi deployment run). Proven on Pi 5 with Python 3.13, ~90MB model + ~20MB FAISS
- **Bearer token auth** — optional for a loopback bind, **required for every non-loopback HTTP bind** (the server refuses to start otherwise); CORS is additionally restricted when a token is set

## Quick Start

**Which one?** Docker for a fresh box, a VM, or anything you want to reach from another
machine; the venv install for an existing single host — a laptop, or a Pi already running
other services.

### Quick Start (venv)

```bash
git clone https://github.com/LuisEduardoAvila/guaipeca.git
cd guaipeca
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[all]"

mkdir -p ~/.guaipeca
cp config/guaipeca.yaml ~/.guaipeca/guaipeca.yaml
```

Then edit `~/.guaipeca/guaipeca.yaml` and point the one corpus it defines at a folder that
exists on this machine:

```yaml
# change this
- name: docs
  path: /path/to/your/docs

# to this (any folder you already have notes in)
- name: notes
  path: /home/you/projects/my-notes
```

The sample ships a single corpus on purpose. Add more by copying that block — each needs its
own folder, and `guaipeca index` exits 1 naming any corpus whose folder does not exist. While
the config is still byte-identical to the bundled sample, `guaipeca index` refuses with exit 2.

```bash
guaipeca --check-model      # downloads the embedding model (~90MB, CPU only)
guaipeca index
guaipeca search "something you know is in your documents"
guaipeca serve              # MCP server on port 8090
```

**PEP 668:** a bare `pip install` fails on Debian 12+ and Ubuntu 23.04+ with
`externally-managed-environment` — that is why the venv step exists.

### Quick Start (Docker)

```bash
# 1. Prepare data directory (run from the cloned repo: docker-compose.yml lives there)
mkdir -p data/{config,corpora,index,models}
cp config/guaipeca.container.yaml data/config/guaipeca.yaml
# The container config binds 0.0.0.0 so the port can be mapped, which requires
# auth. Supply the token through the environment, not the config file:
export GUAIPECA_AUTH_TOKEN="$(openssl rand -base64 32)"
# docker compose refuses to start without it, and names the variable if missing.

# 2. Put your documents in data/corpora/<corpus-name>/
#    The container config defines one corpus named epm-docs, so:
#    data/corpora/epm-docs/yourfile.pdf
#    NOT directly in data/corpora/ - files one level up match no corpus.

# 3. Start the container (GUAIPECA_AUTH_TOKEN must be set, see step 1)
docker compose up -d

# 4. Check health
curl http://localhost:8090/health

# 5. Index corpora (first time)
docker compose exec guaipeca guaipeca --config /data/config/guaipeca.yaml index
```

If you rename or add a corpus in `data/config/guaipeca.yaml`, create the matching
`data/corpora/<name>/` directory first.

## Configuration

Create `~/.guaipeca/guaipeca.yaml`:

```yaml
corpora:
  - name: epm-docs
    path: /path/to/your/docs
    topic: "EPM & Oracle HFM/ARCS"
    weight: 1.5
    extensions: [.md, .txt, .pdf, .docx]

  - name: finance-reference
    path: /path/to/your/finance-docs
    topic: "Finance & Accounting Standards"
    weight: 1.3
    extensions: [.md, .txt, .pdf]

embedding:
  model: all-MiniLM-L6-v2
  dimensions: 384
  preprocess: true              # heading + first 500 chars for better embeddings
  cache_ttl_seconds: 3600      # embedding cache entry TTL (1 hour)
  cache_max_entries: 10000     # max cached embeddings (LRU eviction)

chunking:
  max_size: 2000
  overlap: 200
  table_aware: true
  split_on_headings: true

server:
  transport: both  # stdio | http | both (see Transports below)
  port: 8090
  host: 127.0.0.1  # 0.0.0.0 exposes every route to the network
  # auth_token: "your-secret-token"  # Required if host is not 127.0.0.1

upload:
  allow: ["epm-docs"]  # corpora that accept file uploads
  max_file_size: 52428800  # 50MB
  allowed_extensions: [.md, .txt, .pdf, .docx]
  auto_index: true  # index after upload
  # replace:                  # per-corpus permission to overwrite a file the
  #   epm-docs: true          # server did not upload itself (default: refused)

# Search configuration (optional — all values have safe defaults)
search:
  hybrid: true               # Enable BM25 + FAISS hybrid search (default: true; see
                              # tools/eval_retrieval.py and benchmarks/README.md)
  bm25_weight: 1.0           # BM25 contribution weight in RRF fusion
  dense_weight: 1.0          # Dense (FAISS) contribution weight in RRF fusion
  rrf_k: 60                  # RRF constant (higher = smoother ranking)
  max_chars: 8000            # Threshold for auto return_mode (total result chars)
```

### Transports

`server.transport` accepts three values:

| Value | Behaviour |
|-------|-----------|
| `stdio` | MCP over stdin/stdout. For local clients that launch Guaipeca as a subprocess. |
| `http` | MCP over Streamable HTTP (`POST /mcp`) plus the non-MCP endpoints (`/health`, `/tools`, `/download/...`, `DELETE /documents`). For a daemon serving the network. |
| `both` (default) | **Two listeners at once**: stdio on a daemon thread **and** Streamable HTTP bound at `server.host:server.port`. The process never inspects how it was started. For a client that launches Guaipeca as a subprocess, use `stdio` (see the note below). |

Two listeners means the HTTP side opens a port. A subprocess-launched MCP client gets a
working stdio pipe **and** a Guaipeca process holding the HTTP port open. That is fine for
a single client, but a second client, or a Guaipeca daemon already running, collides on the
port — uvicorn retries the next free port (up to four times) and then fails to start.

**For a subprocess-launched client, set `server.transport: stdio` explicitly.** That serves
MCP over stdin/stdout only and binds no port. This is the configuration the
[Quick Start](#quick-start) MCP example uses.

`sse` is not a valid value. The legacy SSE transport is served by `transport: http`
alongside Streamable HTTP — it is not selectable on its own, because there is
nothing to select: the SSE routes are always mounted on the same port.
`transport: http` serves `POST /mcp` for both protocol eras (the older
session-based handshake and the newer stateless requests) **and** `GET /sse` +
`POST /messages`. A config still set to `transport: sse` fails validation with
an error pointing at `http`.

`POST /mcp` is the preferred transport. The server says so in three places, so
a client finds it whichever path it takes: the MCP `initialize` `instructions`,
the `/tools` response (`transports.preferred`), and a `Deprecation: true` +
`Link: </mcp>` header on the `GET /sse` stream. SSE is kept for clients that
cannot use Streamable HTTP; it is deprecated upstream and will be removed in a
future release.

### Editing config values with `guaipeca config set`

```bash
guaipeca config set <section.key> <value> [--dry-run]
```

Replacement-only: the key must already exist in the file. There is no insert
(the one exception is the commented `# auth_token:` sample line, which
`config set server.auth_token <value>` uncomments in place), no removal, and
no `unset`. Comments, key order, quoting of other values, indentation, line
endings, and the final-newline state carry through byte-for-byte; the write is
atomic and serialized, and every refusal leaves the file byte-identical.

Values are YAML scalars, typed by the parser: `9999` is an int, `1.5` a float,
`true`/`false` booleans, and `null` (or `~`) writes null. Quote a value to
force a string — `config set server.host '"127.0.0.1"'` writes the string
even where YAML would otherwise guess. An empty value (`''`) is the empty
string; for `server.auth_token` the loader refuses an empty token, so
`config set server.auth_token ''` exits 1. Values spanning multiple lines are
refused with one line.

For `server.auth_token` the value never appears in output: a successful write
prints `server.auth_token = (set, value hidden)` (or `= null` when the write
nulls it), and `--dry-run` prints a value-free preview instead of the diff, so
neither the current nor the new token can leak. The token value is masked
wherever it appears in a diff — including as context of an unrelated edit —
so the dry-run preview is not byte-literal for that field. Every other target
prints the value it wrote. `--dry-run` otherwise prints the unified diff the
write would make and writes nothing.

Any refusal — absent key, malformed key, a value the config would not load
with, a write that fails — is one `Error:` line on stderr with exit 1 and no
traceback.

### Checking a config with `guaipeca config validate`

```bash
guaipeca config validate [--transport stdio|http|both]
```

Loads the file the way `guaipeca serve` does, including the
`GUAIPECA_AUTH_TOKEN` environment override, and reports every problem in one
run. Type errors and the HTTP startup guards (a public bind without a token,
a `server.allowed_origins` wildcard, an unmatchable `server.allowed_hosts`
entry) print as `Error:` lines and exit 1; the guards run only for a
transport that opens a socket — `transport: http` or `both`, or the value
passed to `--transport`, resolved exactly as `serve --transport` resolves
it. Warnings — a corpus path that does not exist, a
duplicate corpus name — print as `Warning:` and still exit 0; a blank
`corpora[].path` or `indexing.data_dir`, or one that spells the working
directory, is an `Error:` instead. The bundled sample config is not refused.
On success it prints `Config is valid: <path>`.

A file that cannot be decoded (malformed YAML, a missing required corpora key,
a non-mapping section) stops with one `Error: could not load config:` line:
values that could not be decoded cannot be checked. YAML parser failures are
reduced to a line and column so file text — including a token — is never
echoed. Unknown keys are loader warnings, not failures.

### Reading effective values with `guaipeca config get`

```bash
guaipeca config get <section.key>
```

Prints the effective value alone, so it is safe in a script:
`$(guaipeca config get server.port)`. Scalars print bare, `None` as `null`,
booleans as `true`/`false`, and a list or mapping as one-line JSON. The value
comes from the YAML file plus the same `GUAIPECA_AUTH_TOKEN` override `serve`
uses, so it is the configuration the process would run with.

Only `section.field` is addressable, where `section` is one of the merged
config sections (`chunking`, `embedding`, `indexing`, `search`, `server`,
`upload`). `upload.replace` prints the whole mapping; `upload.replace.docs` is
refused with a one-line `Error:` naming the valid `upload` keys, and
`corpora.<n>.<field>` is refused as an unknown section because `corpora` is a
list, not an addressable section. `server.auth_token` prints
`(set, value hidden)` or `null` and never the token. Unknown keys and
malformed keys exit 1.

`get` reads without validating, so it still works on a config `config set` is
repairing. The two commands address different things: `set` edits the file and
preserves its formatting, `get` reports the merged, effective configuration.

## Embedding Models

Guaipeca uses [FastEmbed](https://github.com/qdrant/fastembed) (ONNX Runtime) for local embeddings — no torch, no GPU, no API keys. Models are downloaded automatically on first use and cached locally.

**Content preprocessing** is enabled by default (`embedding.preprocess: true`): before embedding, each chunk is preprocessed to its heading + first 500 characters, giving the model better semantic signal. The full text is still stored in metadata for retrieval. Disable with `preprocess: false` if you want raw chunk text sent to the embedder.

### Choosing a Model

Pick based on your use case and hardware:

#### Ultra-light (384-dim, <100MB) — edge devices, SBCs, 2GB RAM
| Model | Dimensions | Size | Best for |
|-------|-----------|------|----------|
| `all-MiniLM-L6-v2` | 384 | 90MB | General use, fast (default) |
| `BAAI/bge-small-en-v1.5` | 384 | 67MB | Better quality, same speed |
| `snowflake/arctic-embed-xs` | 384 | 90MB | General use, compact |

#### Balanced (512–768 dim, 120–520MB) — desktops, small VMs, laptops
| Model | Dimensions | Size | Best for |
|-------|-----------|------|----------|
| `jinaai/jina-embeddings-v2-small-en` | 512 | 120MB | Long documents (8192 tokens) |
| `BAAI/bge-base-en-v1.5` | 768 | 210MB | Higher quality, moderate speed |
| `nomic-ai/nomic-embed-text-v1.5-Q` | 768 | 130MB | Quantized, good balance |
| `snowflake/arctic-embed-s` | 384 | 130MB | Good quality, compact |

#### Quality-optimized (768–1024 dim, 420MB+) — dedicated servers, workstations
| Model | Dimensions | Size | Best for |
|-------|-----------|------|----------|
| `BAAI/bge-large-en-v1.5` | 1024 | 1.2GB | Best quality, slowest |
| `mixedbread-ai/mxbai-embed-large-v1` | 1024 | 640MB | High quality |
| `jinaai/jina-embeddings-v2-base-en` | 768 | 520MB | Long context (8192 tokens) |

#### Multilingual
| Model | Dimensions | Size | Best for |
|-------|-----------|------|----------|
| `paraphrase-multilingual-MiniLM-L12-v2` | 384 | 220MB | ~50 languages, fast |
| `paraphrase-multilingual-mpnet-base-v2` | 768 | 1.0GB | ~50 languages, better quality |
| `intfloat/multilingual-e5-large` | 1024 | 2.2GB | ~100 languages, best quality |

#### Code
| Model | Dimensions | Size | Best for |
|-------|-----------|------|----------|
| `jinaai/jina-embeddings-v2-base-code` | 768 | 640MB | Code + docs, 30+ programming languages |

### Switching Models

1. Update `embedding.model` and `embedding.dimensions` in your config
2. Reindex with `--force` (FAISS vectors must match the new dimensions):

```bash
guaipeca index --force
```

> ⚠️ Changing dimensions (e.g. 384 → 768) requires a full reindex. The old index is incompatible with the new model's vectors.

### Recommendations

| Use case | Recommended model | Why |
|----------|-------------------|-----|
| **Edge / SBC (Pi 5, ARM64, 2GB RAM)** | `all-MiniLM-L6-v2` | Fast, 90MB, good enough quality |
| **Small VM / laptop (4GB RAM)** | `BAAI/bge-small-en-v1.5` | Better quality, still 384-dim |
| **Dedicated server / workstation** | `BAAI/bge-base-en-v1.5` | 768-dim, noticeable quality gain |
| **Long documents** | `jinaai/jina-embeddings-v2-base-en` | 8192 token context |
| **Multilingual** | `paraphrase-multilingual-MiniLM-L12-v2` | 50+ languages, 384-dim |
| **Code search** | `jinaai/jina-embeddings-v2-base-code` | Code + docs, 30+ languages |

## MCP Tools

### search
Search across indexed corpora. Returns summary + location + score.
```
search(query="HFM data audit", top_k=5, corpora=["epm-docs"], hybrid=true, return_mode="chunks")
search(query="consolidation", section_mode=true)
search(query="revenue", section_filter="Financial Statements")
```

**section_mode** groups results by document section, returning full section text instead of individual chunks.
**section_filter** restricts search to a specific section (by section ID or heading path prefix), whenever provided — with or without `section_mode`; when a filter is set, `section_mode` has no effect.

**return_mode** controls result granularity:
- `chunks` (default) — returns individual chunks with summary, location, and score
- `documents` — returns full source documents, deduplicated by path, with best chunk score as document score
- `auto` — returns chunks if total result size < `search.max_chars` (default 8000), otherwise collapses to documents

**Argument validation:** `top_k` must be an integer — a numeric string like
`"5"` is coerced — and is clamped to 1–200; `corpora` must be a list of corpus
names (a bare string is treated as a one-element list); `return_mode` must be
`chunks`, `documents` or `auto`; `section_filter` must be a non-empty string of
at most 4096 characters — a non-string, empty, or all-whitespace value is
rejected before any corpus is touched. Invalid values are rejected with an error
naming the offending argument.

**corpora semantics:** omit `corpora` to search every corpus; pass an explicit
empty list `[]` to search *nothing* — an empty success (`total: 0`), not an
error and not a fallthrough to all corpora. Duplicate names are searched once
(order-preserving dedupe); the raw list is capped at 20 entries before dedupe.
`section_filter` is a section ID or heading prefix, not prose — leading and
trailing whitespace is stripped before matching, so `" Chapter 3 "` matches
`Chapter 3`.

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

### Retrieval-quality benchmark

`tools/eval_retrieval.py` measures recall@k, MRR@10, NDCG@10 and hit@1 against a
golden query set. It supports `dense`, `bm25` and `hybrid` modes side-by-side,
and can evaluate with `--model` to build an isolated model-scoped index.

```bash
python tools/eval_retrieval.py --queries tools/golden_queries.yaml
python tools/eval_retrieval.py --queries tools/golden_queries.yaml --modes dense,bm25,hybrid
python tools/eval_retrieval.py --queries ... --model all-MiniLM-L6-v2 --reindex
```

A reproducible fixture benchmark lives in `benchmarks/fixture/` (25 scored
queries, five each of `exact_identifier`, `table`, `long_pdf`, `lexical`, and
`semantic`). It reports pooled averages over queries and macro averages over
kinds. See `benchmarks/README.md` for the full documentation, baseline
results, the macro definition, the semantic-query guard, and the NDCG
definition/caveat.

The same harness measures an **answerable rate** (`--answerable`): whether an
answerer can answer each question from the context the pipeline actually
delivers, judged against reviewed gold answers. It is a pipeline metric, not a
retriever metric. The recorded fixture rate is **0.917 dense, 0.917 bm25,
0.958 hybrid** over the 24 unambiguous queries (0.920 / 0.880 / 0.960 counting
the one ambiguous gold). The printed `Ans` column is that all-25 rate; the
headline excludes the ambiguous gold. See
[`benchmarks/README.md`](benchmarks/README.md#answerable-rate-pipeline).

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

### index
Trigger indexing for a corpus or all corpora.
```
index(corpus="all", force=false)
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

### get_toc
Get the table of contents for a corpus or a specific document. Returns a nested tree of headings with chunk counts, or a list of all documents with their top-level headings. Non-structured documents return a `structured: false` flag.
```
get_toc(corpus="epm-docs")
get_toc(corpus="epm-docs", document="/path/to/report.md")
```

### delete
Delete a file from a corpus that accepts uploads. Only corpora listed in `upload.allow` can have files deleted, and only files the server uploaded itself (tracked in the upload manifest) may be deleted. A file whose content was edited outside the API is refused as drift. The corpus is re-indexed after deletion to remove stale chunks. Delete-then-upload is the documented replacement flow but is **not atomic**: a delete followed by a failed (refused) upload leaves the document missing, so clients should validate the payload before deleting.
```
delete(corpus="epm-docs", filename="report.pdf", index=true)
```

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
Adopt pre-existing corpus files into the upload manifest so the server manages them: `uploads-status` stops reporting them as orphans, and upload-over/delete work without `upload.replace`. `source="index"` reuses the corpus's `file_hashes.json` — only files the indexer actually read are adopted, and a file that changed since indexing is reported as drifted and not adopted. `source="all"` hashes every allowed-extension file in the corpus directory and lists files the index never read (they stay unsearchable until the next `guaipeca index`). Dry run by default; pass `apply=true` to write. Existing manifest entries are never overwritten. Only flat files in the corpus root are addressable: `source="index"` reports nested and outside index keys as skipped, while `source="all"` only looks at the corpus root by design. `apply` must be a boolean; any other value is an error rather than a permission to write.
```
uploads_adopt(corpus="epm-docs", source="index", apply=false)
```

### ToC-Aware Search Features

Guaipeca supports three STAIR-inspired features that leverage document structure:

- **Section mode** (`section_mode=true`): Groups search results by their document section, concatenating all chunks in each section. Useful for retrieving complete sections rather than fragments.
- **Section filter** (`section_filter="heading text"`): Restricts search to chunks within a specific section. Useful for searching within a chapter or section.
- **ToC re-ranking** (`search.toc_rerank: true` in config): Boosts results whose heading path contains query terms. Non-structured documents are not re-ranked.

**Non-structured documents** (no heading markers) degrade gracefully: `heading_path` is empty, `section_id` uses `"unstructured:{hash}"`, `get_toc` returns `structured: false`, `section_filter` returns all chunks from that document, and `toc_rerank` skips re-ranking.

**`heading_path` semantics** (v0.3.4+): `heading_path` contains only the document title (`#`, level 1) and the enclosing section heading (`##`, level 2). Deep headings (`###`, `####`, etc.) are part of the section content but do NOT appear in `heading_path`. This ensures `section_id` is always derived from the `##` section heading, so chunks within the same section share the same `section_id`, and chunks from different sections never collide.

## CLI

```bash
guaipeca --check-model                 # Check/download embedding model
guaipeca index [corpus] [--force] [--json]      # Index corpora
guaipeca search "query" [--top-k N] [--json]    # Search
guaipeca search "query" --hybrid       # Hybrid search (BM25 + FAISS)
guaipeca search "query" --return-mode auto --max-chars 12000   # Auto mode
guaipeca search "query" --section-mode --section-filter "Chapter 3"
guaipeca status [--json]               # Show stats
guaipeca get-chunk <chunk_id>          # Retrieve full chunk text
guaipeca get-document --corpus C --path /abs/file.md   # Retrieve document text
guaipeca list-documents [corpus]       # List indexed documents
guaipeca list-folders                  # List upload-enabled corpora
guaipeca get-toc --corpus C [--document /abs/file.md]  # Table of contents
guaipeca upload --corpus C <file>      # Upload a file and index it (empty or whitespace-only files are refused, exit 1)
guaipeca delete --corpus C <filename>  # Delete a file and re-index
guaipeca uploads-status --corpus C [--json]  # Show upload manifest status
guaipeca uploads-prune --corpus C [--apply] [--json]  # Prune stale manifest entries
guaipeca uploads-adopt --corpus C (--from-index | --all) [--apply] [--json]  # Adopt pre-existing files
guaipeca config set <section.key> <value> [--dry-run]  # Replace the value of an existing config key
guaipeca config validate [--transport stdio|http|both]  # Check the config and print every failure
guaipeca config get <section.key>      # Print an effective config value
guaipeca serve [--transport both] [--port 8090]  # Start MCP server
guaipeca ui [--port 8091]              # Start the read-only browser UI
```

The CLI mirrors the MCP tools one-for-one (except `serve`, `config`, and `ui`,
which are CLI-only). The read/upload/delete commands (`get-chunk`, `get-document`,
`list-documents`, `list-folders`, `get-toc`, `upload`, `delete`) print the
same JSON payloads the MCP server returns by default. The most-scripted
commands — `search`, `status`, `index`, `uploads-status`, `uploads-prune`, and
`uploads-adopt` — print human-readable text by
default and accept `--json` to print the same JSON payload instead. On an
error payload they exit 1, write to stderr, and leave stdout empty, so the
output is safe to pipe into `jq`. For `index` that covers a corpus that could
not be indexed (a lock held by another process): the run exits 1 rather than
reporting a partial success. Two config guards run before any JSON is produced
and keep their own exit codes — an unmodified sample config exits 2, a
nonexistent corpus path exits 1 — both with plain-text stderr. `guaipeca search` accepts the same knobs as
the MCP `search` tool: `--return-mode`, `--max-chars`, `--section-mode`, and
`--section-filter` (in addition to `--top-k`, `--corpora`, and `--hybrid`). A
parity test (`tests/test_cli_mcp_parity.py`) fails if the two surfaces drift
apart.

## Browser UI

`guaipeca ui` starts a separate, read-only web app. It reuses the same `Searcher`
and `manifest_status` code as the CLI and MCP tools; no upload, delete or adopt
action is reachable from the browser.

```bash
guaipeca --config ~/.guaipeca/guaipeca.yaml ui --port 8091
```

Default config:

```yaml
ui:
  host: 127.0.0.1
  port: 8091
  auth_token: <your-secret-token>   # optional; falls back to server.auth_token
  allowed_hosts:
    - host.tailnet-name.ts.net:*
```

Routes: `GET /` (corpora and stats), `GET /corpus/<name>` (documents and upload
manifest status), `GET /corpus/<name>/doc/<doc_id>` (converted text),
`GET /search`, `GET /login`, `POST /login`, `POST /logout`. Documents are
addressed by an opaque `sha256(source_path)[:32]` id, never by a path.

**Token and sessions.** When a token is configured, the login form exchanges it
for an opaque per-process session id in an `HttpOnly`, `SameSite=Strict` cookie.
Sessions live in memory with a 12-hour TTL, are cleared on restart, and are
revoked on logout. `ui.auth_token` is masked like `server.auth_token` in
`config get`, `config set` (including `--dry-run`) and config-editor diffs. The
token never appears in a URL or an error. Tokens are printable ASCII; an empty
`auth_token` is rejected, and `None` (the key absent) is how you disable auth.

**Network rule.** The UI is loopback or tailnet only, never a plain LAN bind. A
non-loopback `ui.host` refuses to start without an effective token, and
`ui.allowed_hosts` is an exact Host allowlist separate from
`server.allowed_hosts`. Cross-origin POSTs to `/login` and `/logout` are refused;
there is no CORS. Responses carry a `default-src 'none'` CSP and `no-store`.

**Freshness.** Each request checks a read-only signature of the on-disk index
(metadata, FAISS primary and backup, file hashes, BM25). An external
`guaipeca index` run is picked up without restarting the UI, and a before/after
stability gate prevents serving a half-written snapshot. Config changes still
require a restart.

**Not in the container.** The Docker image starts only the MCP server. Run
`guaipeca ui` on the host, or install the separate unit described below.

## Running as a systemd Service

For always-on deployment on any Linux system (Pi 5, VM, laptop, server), install Guaipeca as a systemd service.

### 1. Create the service file

`guaipeca.service` is gitignored and absent from a fresh clone, so the tracked template is
the source: it carries the `CHANGEME` user placeholder and `%h`-relative paths, which is why
the real unit is not tracked.

```bash
sed -e 's|CHANGEME|'"$USER"'|g' guaipeca.service.template > /tmp/guaipeca.service
sudo cp /tmp/guaipeca.service /etc/systemd/system/guaipeca.service
sudo systemctl daemon-reload
sudo systemctl enable --now guaipeca
```

The template's `ExecStart` assumes `~/.local/bin/guaipeca`, where a `pipx install` or
`pip install --user` puts the executable — not the repo's `.venv/bin/` from Quick Start.
Install with pipx (recommended for a daemon), or edit that line to the venv path.

### 2. Enable and start

```bash
sudo systemctl daemon-reload
sudo systemctl enable guaipeca   # start on boot
sudo systemctl start guaipeca    # start now
```

This is a no-op if you already ran `enable --now` in step 1; it is the equivalent when you
edited the unit or copied it in by hand.

### 3. Verify

```bash
systemctl status guaipeca
curl http://127.0.0.1:8090/health
# → {"status": "ok", "server": "guaipeca", "version": "0.5.0"}
```

### 4. Check logs

```bash
journalctl -u guaipeca -f          # follow logs
journalctl -u guaipeca --since "1 hour ago"
```

### Management

```bash
sudo systemctl stop guaipeca       # stop
sudo systemctl restart guaipeca    # restart
sudo systemctl disable guaipeca    # stop starting on boot
```

### Browser UI service

The read-only UI is a second unit with its own port and its own service file:

```bash
sed -e 's|CHANGEME|'"$USER"'|g' guaipeca-ui.service.template > /tmp/guaipeca-ui.service
sudo cp /tmp/guaipeca-ui.service /etc/systemd/system/guaipeca-ui.service
sudo systemctl daemon-reload
sudo systemctl enable --now guaipeca-ui
```

It listens on `http://127.0.0.1:8091` by default (`ui.host` / `ui.port`) and
refuses a non-loopback bind unless an effective `ui.auth_token` exists. A
loopback UI with no token is announced and open to local users; set
`GUAIPECA_UI_AUTH_TOKEN` or `ui.auth_token` to require the login form. If the
token is unset, it falls back to `server.auth_token` / `GUAIPECA_AUTH_TOKEN`, so
one shared token protects both units.

### Notes

- The service runs `guaipeca serve` with `--transport http` — stdio is not usable under
  systemd, where the unit has no stdin
- Port 8090 is bound to `127.0.0.1` by default (config `server.host`). Setting `0.0.0.0`
  exposes every route to the network and **requires `server.auth_token`** — the server
  refuses to start otherwise. To serve other machines, prefer binding to a
  Tailscale/WireGuard address rather than `0.0.0.0`; see
  [docs/network-access-design.md](docs/network-access-design.md). Run
  `guaipeca config validate` before restarting to see every config problem at once.
- Resource limits (`MemoryMax`, `CPUQuota`) prevent Guaipeca from starving other services on shared or low-resource hosts
- The embedding model loads at startup (~1s with fastembed/ONNX). First search/index may take slightly longer if the model needs to download
- Config changes require a restart: `sudo systemctl restart guaipeca`
- Re-index after adding files: `guaipeca --config ~/.guaipeca/guaipeca.yaml index`

## Testing

Two suites, deliberately different in kind.

**Unit and integration tests — `tests/`, run by CI.**

```bash
pytest tests/ -v
```

These import the modules directly and assert their contracts. They are the
regression net for behaviour *inside* the process. `Tests` (`.github/workflows/test.yml`)
is the required check on every PR.

**User-test procedures — `docs/user-tests/`, executed from `tests/user/`.**

Black-box procedures written from the point of view of someone installing and
running Guaipeca, plus the scripts that run them against a real container build.
They exist because the unit suite cannot see installs, sockets, auth or the
container image.

| Where | What |
|---|---|
| [`docs/user-tests/`](docs/user-tests/README.md) | P1–P9 procedures: setup, exact commands, expected observables, FAIL vs false-alarm, and which are automated |
| [`tests/user/`](tests/user/) | `run.sh` runner + executable scripts for P1, P2, P3, P8, P9 |
| [`Dockerfile.usertest`](Dockerfile.usertest) | Disposable image the procedures run in (model pre-cached, no network) |
| [`docs/user-tests/FINDINGS.md`](docs/user-tests/FINDINGS.md) | Defects these procedures found |

**Automated:** P1, P2, P3, P8, P9. **Specification only (not yet a script):** P4
(Docker healthcheck) and P5 (upgrade over an old index) — and P6/P7's checks are
exercised by the P3/P9 scripts rather than separately. The Status column in the
[procedure index](docs/user-tests/README.md) is authoritative.

```bash
./tests/user/run.sh P1        # fresh install -> index -> search
./tests/user/run.sh P3        # serve over HTTP, real MCP handshake + auth
./tests/user/run.sh P8        # upload -> search -> delete over MCP HTTP
./tests/user/run.sh P9        # `guaipeca ui` refuses a public bind with no token
```

Each run builds (if needed), starts a **fresh container** with a disposable data
dir and `--network none`, writes a log to `tests/user/logs/`, and exits non-zero
on any failed assertion. A procedure that serves HTTP still runs under
`--network none`: the server and its client share the container's own loopback.
Docker is required; on a host where the socket needs the `docker` group,
`run.sh` re-execs itself under `newgrp docker`.

P1 currently reports `2 failed` on the sample-config assertion. That is the
procedure catching #183, not a harness bug; see
[`docs/user-tests/README.md`](docs/user-tests/README.md#current-expected-failures).

These scripts are not part of the CI `Tests` job: CI runs on a bare runner with
no Docker daemon and no KVM, so a container build there would either be skipped
or untrustworthy. Run them before a release, or after a change to the CLI, the
HTTP server, the UI auth guards or the packaging.

> **Agents:** if you are asked to analyse test coverage or add a user-level
test, start at [`docs/user-tests/README.md`](docs/user-tests/README.md). Do not
> re-derive the procedures; extend them. A defect found here is filed as an
> issue and fixed through the normal close-issue workflow — never by patching
> `src/` inline during analysis.

## Architecture

```
guaipeca.yaml (config)
       │
  Config Loader
       │
  ┌────────────┬────────────┐
  │            │            │
Indexer     Searcher     MCP Server
  │            │            │
  │            │            ├── stdio transport
  │            │            └── HTTP: Streamable (/mcp, port 8090)
  │            │
  │            └── FAISS per-corpus + weighted merge
  │            
  └── pymupdf (PDF) ─┐
  └── markitdown (other) ─┤
          ↓                 │
       chunk → embed → FAISS
       (read-write lock: concurrent readers, exclusive writer)
```

## Data Layout

```
~/.guaipeca/
├── guaipeca.yaml          # Config
├── data/
│   ├── corpora/
│   │   ├── epm-docs/
│   │   │   ├── faiss_index.fai
│   │   │   ├── faiss_index.fai.bak  # backup (auto-generated)
│   │   │   ├── metadata.json
│   │   │   ├── file_hashes.json
│   │   │   └── bm25_index/       # BM25 sparse keyword index
│   │   └── finance-reference/
│   │       ├── faiss_index.fai
│   │       ├── faiss_index.fai.bak  # backup (auto-generated)
│   │       ├── metadata.json
│   │       ├── file_hashes.json
│   │       └── bm25_index/       # BM25 sparse keyword index
│   └── converted/          # conversion cache (pymupdf + markitdown)
└── models/
    └── all-MiniLM-L6-v2/   # cached embedding model
```

## Dependencies

| Package | Purpose | Size |
|---------|---------|------|
| fastembed | Local embeddings (ONNX Runtime) | ~46MB (onnxruntime) + ~90MB (model) |
| faiss-cpu | Vector index | ~20MB |
| pymupdf | PDF heading detection | ~25MB |
| markitdown | Document conversion (DOCX, PPTX, XLSX, HTML) | ~30MB |
| bm25s | BM25 sparse keyword search | <1MB |
| pyyaml | Config parsing | <1MB |
| numpy | Array operations | ~15MB |
| starlette | Read-only browser UI ASGI app | <1MB |
| uvicorn | Browser UI HTTP server | ~1MB |
| jinja2 | Autoescaped UI templates | ~1MB |

## ARM64 / Low-Resource System Dependencies

markitdown relies on libraries that require system-level packages on ARM64 and some minimal Linux installations.
Install these before `pip install`:

```bash
# Debian/Ubuntu/Raspberry Pi OS
sudo apt install libxml2-dev libxslt-dev libffi-dev libjpeg-dev

# If using PDF conversion:
sudo apt install poppler-utils

# If using DOCX conversion:
sudo apt install antiword
```

If you encounter build errors with `lxml` or `charset-normalizer` on ARM64,
ensure you have `build-essential` and `python3-dev` installed:

```bash
sudo apt install build-essential python3-dev
```

## Container Deployment (Docker)

Guaipeca ships with a Docker container for easy deployment on any platform (ARM64 or x86_64). Run it on a VM, a cloud instance, or alongside other containers — the image is multi-arch and ~643MB before model download. The commands are in [Quick Start (Docker)](#quick-start-docker); this section covers the deployment details around them.

The image starts only the MCP server. The read-only browser UI is not started by the
container entrypoint: run `guaipeca ui` on the host, or install the separate
`guaipeca-ui` unit.

### Building from Source

```bash
docker build -t guaipeca .
docker run -d --name guaipeca \
  -e GUAIPECA_AUTH_TOKEN="$GUAIPECA_AUTH_TOKEN" \
  -p 127.0.0.1:8090:8090 \
  -v ./data:/data \
  --restart unless-stopped \
  guaipeca
```

`127.0.0.1:` publishes on host loopback only — reach it from other machines with an
SSH tunnel or Tailscale rather than by dropping the prefix. The token is required
(the container binds `0.0.0.0` internally). See
[docs/network-access-design.md](docs/network-access-design.md).

> **Note:** Pre-built images will be available on ghcr.io after the first
> push to `main` triggers the CI/CD pipeline. Until then, build from source
> using the command above.

### Container Data Layout

```
data/              → /data (mounted volume)
├── config/        → /data/config     (guaipeca.yaml)
├── corpora/       → /data/corpora    (source documents)
├── index/         → /data/index      (FAISS + BM25 + metadata)
└── models/        → /data/models     (embedding model cache)
```

The embedding model (~90MB) downloads to the volume on first run. Subsequent starts load from cache — no network needed.

Documents live in `data/corpora/<corpus-name>/`, one directory per corpus name defined in
`data/config/guaipeca.yaml` — never directly in `data/corpora/`, which belongs to no corpus.

### Automated Rebuilds

Push to `main` triggers a GitHub Actions workflow that:
- Builds multi-arch images (arm64 + amd64)
- Tags with `latest` and commit SHA
- Pushes to `ghcr.io/luis-eduardo-avila/guaipeca`

## Security

- **Default binding:** The HTTP server binds to `127.0.0.1` (localhost) by default.
  Change `host: 0.0.0.0` in config only if you need network access.
- **Reaching it from another machine:** use an encrypted overlay network (Tailscale
  or any WireGuard/SSH tunnel) rather than binding to a plaintext LAN address.
  Bind to the *specific* overlay address, not `0.0.0.0` — `0.0.0.0` also listens on
  every other interface, including your LAN and any docker bridges:
  ```yaml
  server:
    host: 100.x.y.z          # this host's tailnet address, not 0.0.0.0
    port: 8090
    allowed_origins:
      - http://host.tailnet-name.ts.net:8090   # for browser-based MCP clients
  ```
  An overlay bind still **requires `auth_token`**: the network authenticates
  *devices*, not *users of the service*, and a compromised device on your tailnet is
  still an authenticated device. WireGuard already encrypts the transport, so app-level
  TLS is not required for confidentiality there — though it remains worth doing if you
  want the client to verify a named server, defend against an on-path peer inside the
  tailnet, or use secure-context browser APIs. See
  [docs/network-access-design.md](docs/network-access-design.md) for the trust-class
  table and the tailnet ACL recipe.
- **Authentication:** Set `auth_token` in the server config to require
  `Authorization: Bearer <token>` headers on HTTP requests. When auth is enabled,
  CORS is restricted (no wildcard origin).
  Use printable ASCII. Non-ASCII tokens are client-dependent: the server
  compares the Bearer value's wire bytes against the UTF-8 encoding of the
  secret, so a client that sends UTF-8 header bytes works, while one that
  encodes the header as Latin-1 gets a permanent silent 401 — and there is no
  way to tell which your clients do. Control characters are also rejected:
  they cannot legally appear in an HTTP header value. Both are caught when the
  config is loaded, not at request time. An empty `auth_token` is rejected too
  — remove the key entirely to run without authentication.
- **Origin validation (DNS-rebinding protection):** browser requests carry an
  `Origin` header, and incoming requests with an unrecognised origin are
  rejected with `403 Forbidden` before the auth check. By default only loopback
  origins are accepted (`http://localhost:<port>`, `http://127.0.0.1:<port>`,
  `http://[::1]:<port>`, any port). Requests with **no** `Origin` header (curl,
  CLI tools, non-browser MCP clients) are always allowed. If you serve a
  browser-based MCP client from any other host — including over a LAN address —
  you must add it explicitly, or its requests will be rejected:
  ```yaml
  server:
    allowed_origins:
      - https://guaipeca.example.com   # exact match, scheme included
      - http://192.168.x.y:3000
  ```
  Setting `allowed_origins` replaces the loopback default (it does not add to
  it), so list every origin you need. The matched entry is echoed back in
  `Access-Control-Allow-Origin` (normalised, no trailing slash). Entries are
  exact matches: a `*` is rejected at startup with a message naming the
  entry, and an `Origin` header containing control characters or longer than
  2048 bytes is rejected with `400` before anything is echoed. CORS
  preflights (`OPTIONS`) advertise only the methods the requested route
  actually serves (e.g. `GET` on `/health`), and a preflight for a path the
  app does not serve gets the same `404` the real request would.
- **Browser UI is same-origin, not CORS:** `guaipeca ui` runs on its own port
  (default 8091) and does not use `server.allowed_origins`. It validates its own
  `ui.allowed_hosts` (same exact-Host syntax as the server) and requires
  same-origin `Origin` on `POST /login` and `/logout`; a cross-origin form post
  gets `403`. Its token comes from `ui.auth_token` / `GUAIPECA_UI_AUTH_TOKEN` and
  falls back to `server.auth_token`. See [Browser UI](#browser-ui).
- **Host validation (DNS-rebinding protection):** every HTTP route —
  `POST /mcp`, the SSE routes, and the custom ones (`/health`, `/tools`,
  `/download`, `DELETE /documents`) — answers `421 Invalid Host header` when
  the `Host` header is not in the allowlist, checked before auth and before
  origin validation. By default the allowlist is loopback plus a concrete
  bind host; a wildcard bind (`0.0.0.0` / `::`) has no Host form of its
  own, so it adds the host's own interface addresses instead, and startup
  logs them with a warning, because an address clients use that the
  process cannot see — a reverse-proxy hostname, a container's published
  address — is invisible from inside. List it explicitly if clients reach
  you that way:
  ```yaml
  server:
    allowed_hosts:
      - guaipeca.example.com     # exact Host header value, no scheme
      - guaipeca.example.com:*   # host:port with any port; the portless form needs its own entry
      - 192.168.x.y:8090
  ```
  Loopback is always allowed and a concrete bind address is added
  automatically; a wildcard bind has no Host form. A non-empty list is
  added on top of those and, on a wildcard bind, replaces the derived
  interface addresses (an empty list is treated as unset). Entries are
  exact and case-sensitive — the SDK compares the raw header bytes, so
  only a trailing `:*` is a wildcard; any other `*`, or an entry carrying
  a scheme, is rejected at startup with a message naming the entry. The
  derived set is a startup snapshot: a new DHCP/VPN address needs a restart
  or an explicit entry.
- **HTTP endpoints:**
  - `POST /mcp` — Streamable HTTP transport (MCP protocol version `2025-11-25`); JSON-RPC request in, JSON-RPC response inline. `initialize` issues an `Mcp-Session-Id` header used on subsequent requests. Modern clients should prefer this endpoint. A client may send `MCP-Protocol-Version` on subsequent requests; an absent header is treated as the `2025-03-26` baseline, an unknown value gets `400`.
  - `DELETE /mcp` — terminate a Streamable HTTP session (send the `Mcp-Session-Id` header)
  - `GET /mcp` — returns `405 Method Not Allowed` (Guaipeca has no server-initiated messages; use `POST /mcp`)
  - `GET /sse`, `POST /messages` — legacy SSE transport, still served but **deprecated**. Use `POST /mcp` instead; the stream carries `Deprecation: true` and a `Link` header pointing at `/mcp`.
  - `GET /health` — health check
  - `GET /tools` — list available tools
  - `GET /download/{corpus}/{filename}` — download original file (requires auth, path traversal protected)
  - `DELETE /documents?corpus=<name>&filename=<name>` — delete a file from an upload-enabled corpus (requires auth); only files the server uploaded itself (tracked in the corpus `uploaded.json` manifest) can be deleted, same rules as the `delete` tool
- **Error messages:** Client error responses are sanitized to avoid leaking
  internal file paths or library details. A tool call that raises internally
  (searcher or adapter error) is logged with the full traceback server-side
  and returned to the client as a sanitised error result — no absolute paths,
  no exception class names — rather than the raw exception.

## License

MIT