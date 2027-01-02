# Guaipeca 🧠

**Self-hosted RAG MCP server that runs where others can't**

> **Why "Guaipeca"?** — _Guaipeca_ is southern Brazilian slang (Tupi-Guarani origin) for a scrappy mutt — a _cusco_, no pedigree, no frills, but loyal and gets the job done. Seemed fitting for a lightweight RAG server with no API keys, no GPU, and no cloud dependencies.

Guaipeca is a self-hosted retrieval-augmented generation (RAG) server that exposes semantic search over your document corpora via the Model Context Protocol (MCP). It uses a lightweight tech stack — FAISS indexes, fastembed (ONNX Runtime) embeddings, structure-aware chunking — and is fully configurable and decoupled from any specific memory system.

**Start here:** [Quick Start](#quick-start) to run it, then the
[documentation index](docs/index.md) for every other page.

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
- **MCP-native** — exposes 14 tools: `search`, `get_chunk`, `get_document`, `list_documents`, `index`, `status`, `list_folders`, `upload`, `delete`, `get_toc`, `uploads_status`, `uploads_prune`, `uploads_adopt`, and `list_targets`, via MCP
- **Multi-transport** — stdio (for local LLM integration) + Streamable HTTP (`POST /mcp`) for remote/network access. One endpoint serves both the handshake (2025-11-25 and earlier) and stateless (2026-07-28) protocol eras.
- **Hybrid search** — optional BM25 sparse keyword search fused with FAISS dense vectors via Reciprocal Rank Fusion (RRF)
- **Any document format** — pymupdf (PDFs with font-based heading detection + line-wrap stitching) + markitdown (DOCX, PPTX, XLSX, HTML → markdown)
- **Structure-aware chunking** — splits on headings, treats tables as atomic units, zero LLM calls
- **Local embeddings** — fastembed (ONNX Runtime) on CPU, no GPU or API keys needed
- **Incremental indexing** — SHA256 file hashing, only re-indexes changed files; a changed or deleted file triggers a rebuild of the index so its old chunks never survive
- **FAISS primary-only load** — `.fai.bak` is still written (written, not read on load); a corrupt or missing live `faiss_index.fai` refuses the generation and enters the retry → whole previous snapshot → `GenerationUnstable` chain, keeping the previous snapshot; the next reindex rebuilds (guaipeca#200)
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

## Connecting an MCP client

An MCP client launches `guaipeca serve` as a subprocess and speaks JSON-RPC over stdin/stdout.
That only works if the server binds no HTTP port, so **pin the transport to `stdio`** first —
`both`, the default, would also hold port 8090 (see
[`docs/configuration.md#transports`](docs/configuration.md#transports)):

```bash
guaipeca config set server.transport stdio      # writes `server.transport = stdio`
guaipeca index
```

Then point the client at the binary. Most clients take this `mcpServers` shape (Claude Desktop,
Cursor, VS Code; each names the file slightly differently):

```json
{
  "mcpServers": {
    "guaipeca": {
      "command": "guaipeca",
      "args": ["serve"]
    }
  }
}
```

The handshake reports the version and the protocol era the server speaks (the version value is a placeholder for the release you are running):

```json
{"jsonrpc":"2.0","id":1,"result":{"capabilities":{"tools":{"listChanged":false}},"instructions":"Guaipeca serves MCP over Streamable HTTP at POST /mcp. Prefer it: one endpoint, both protocol eras (2025-11-25 handshake and 2026-07-28 stateless), no persistent connection to hold open. The legacy SSE transport (GET /sse + POST /messages) is still served for clients that cannot use /mcp, but it is deprecated upstream and will be removed in a future release.","protocolVersion":"2025-11-25","serverInfo":{"name":"guaipeca","version":"<version>"}}}
```

A `search` call, and the payload it returns (the tool's `text` content, pretty-printed). The paths and
ids below are illustrative: `chunk_id` and `section_id` are derived from your corpus, so yours will
differ (`a1b2c3d4e5f67890`-style values here are placeholders). The field names and the relationship
between the scores are what to read:

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"query":"audit trail","top_k":2,"corpora":["docs"]}}}
```

```json
{
  "results": [
    {
      "chunk_id": "docs:a1b2c3d4e5f67890",
      "summary": "Data Audit Trail",
      "location": "/home/you/projects/my-notes/hfm-notes.md#Data Audit Trail",
      "source_path": "/home/you/projects/my-notes/hfm-notes.md",
      "filename": "hfm-notes.md",
      "corpus": "docs",
      "topic": "My documents",
      "score": 0.6229508196721312,
      "raw_score": 0.5754011869430542,
      "distance": 0.4245988130569458,
      "heading_path": [
        "HFM Operations Notes",
        "Data Audit Trail"
      ],
      "section_id": "9f8e7d6c5b4a3928",
      "rrf_score": 0.6229508196721312
    },
    {
      "chunk_id": "docs:0f1e2d3c4b5a6978",
      "summary": "Consolidation Workflow",
      "location": "/home/you/projects/my-notes/hfm-notes.md#Consolidation Workflow",
      "source_path": "/home/you/projects/my-notes/hfm-notes.md",
      "filename": "hfm-notes.md",
      "corpus": "docs",
      "topic": "My documents",
      "score": 0.24522415371487297,
      "raw_score": 0.4560168385505676,
      "distance": 0.5439831614494324,
      "heading_path": [
        "HFM Operations Notes",
        "Consolidation Workflow"
      ],
      "section_id": "8a7b6c5d4e3f2a19",
      "rrf_score": 0.24522415371487297
    }
  ],
  "total": 2,
  "query": "audit trail",
  "hybrid": true,
  "return_mode": "chunks"
}
```

Every argument (`--top-k`, `--corpora`, `--return-mode`, `--section-mode`, `--section-filter`,
`--max-distance`) has a CLI counterpart — see [`docs/CLI.md`](docs/CLI.md) — and the tool reference
is [`docs/MCP-TOOLS.md`](docs/MCP-TOOLS.md).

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
  # config validate warns for an extension here that no corpus in upload.allow scans
  allowed_extensions: [.md, .txt, .pdf, .docx]
  auto_index: true  # MCP upload/delete: the reindex is refused (indexing is CLI-only)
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

The YAML above is the whole required surface: `corpora`, plus whatever `embedding` /
`chunking` / `server` / `upload` / `search` values you want to override. Safe defaults fill the
rest.

**Upload extensions.** `upload.allowed_extensions` is the set `guaipeca upload` accepts; each
corpus indexes only the `extensions` in its own entry. A file whose extension is in the upload
list but in no corpus named in `upload.allow` is saved and then stepped over by the indexer, so
`guaipeca config validate` — and every CLI command that loads the config — prints a `Warning:`
line per such extension; the warning is advisory and `config validate` still exits 0. Fix it by
adding the extension to the corpus's `extensions`, or removing it from
`upload.allowed_extensions`. The warning is silent when `upload.allow` names no corpus.

**Transport.** `server.transport` is `both` by default, which opens a stdio pipe *and* an HTTP
port on `server.host:server.port`. For a client that launches Guaipeca as a subprocess — the MCP
example in [Connecting an MCP client](#connecting-an-mcp-client) — set `server.transport: stdio`;
a daemon serving the network wants `http`. The three values, the port-collision behaviour between
them, and the legacy SSE transport are in
[`docs/configuration.md#transports`](docs/configuration.md#transports).

**Editing the file.** `guaipeca config set`, `guaipeca config validate` and `guaipeca config get`
edit, check and read the config without touching its formatting — a token never appears in their
output. Usage and refusals: [`docs/configuration.md`](docs/configuration.md).

Guaipeca embeds locally with FastEmbed (ONNX Runtime) on CPU — no torch, no GPU, no API keys.
The default is `all-MiniLM-L6-v2` (384-dim, 90MB), which is what the sample config and the
benchmarks use.

**Content preprocessing** is enabled by default (`embedding.preprocess: true`): before embedding,
each chunk is preprocessed to its heading + first 500 characters, giving the model better semantic
signal. The full text is still stored in metadata for retrieval. Disable with `preprocess: false`
if you want raw chunk text sent to the embedder.

Roughly: `all-MiniLM-L6-v2` for an edge device or a Pi, `BAAI/bge-small-en-v1.5` for a small VM,
`BAAI/bge-base-en-v1.5` for a dedicated server. The full catalogue by size class, the switching
procedure (which requires `guaipeca index --force`), and the per-use-case table are in
[`docs/embedding-models.md`](docs/embedding-models.md).

The model name above is also the config key `embedding.model`, in the
[sample config](#configuration).

## MCP Tools

Guaipeca exposes fourteen MCP tools — `search`, `get_chunk`, `get_document`,
`list_documents`, `list_targets`, `index`, `status`, `list_folders`, `upload`, `get_toc`,
`delete` and the three `uploads_*` manifest tools. Each mirrors a `guaipeca` CLI subcommand, with one deliberate
exception: **`index` refuses**. Indexing is CLI-only — run `guaipeca index <corpus>` — because a
build publishes a whole generation folder under the corpus lock; the tool reports that instead of
rebuilding. `upload`/`delete` still perform their file operation and report
`indexed: false, index_refused: …` when asked to reindex. An MCP upload/delete is a file
operation only; until `guaipeca index` runs, the corpus keeps serving its previous generation and
the new file is not searchable.

Arguments, return shapes, `search` modes, the upload/delete manifest rules and the
ToC-aware features are the reference in [`docs/MCP-TOOLS.md`](docs/MCP-TOOLS.md). The command
list, output contracts and exit codes are in [`docs/CLI.md`](docs/CLI.md); a worked `search`
call, end to end against a running server, is in [Connecting an MCP client](#connecting-an-mcp-client).

### Retrieval-quality benchmark

Retrieval quality is measured, not asserted. `tools/eval_retrieval.py` scores recall@k, MRR@10,
NDCG@10 and hit@1 on a reproducible 25-query fixture, in `dense`, `bm25` and `hybrid` modes. The
same harness measures an **answerable rate** — whether an answerer can answer from the context
the pipeline actually delivers: **0.917 dense, 0.917 bm25, 0.958 hybrid** over the 24
unambiguous queries (0.920 / 0.880 / 0.960 counting the one ambiguous gold). NDCG here is
document-level binary with one relevant target per query, which makes it a monotone transform of
first-hit rank. Methods, baselines, the macro definition and the semantic-query guard:
[`benchmarks/README.md`](benchmarks/README.md), which also lists the four arms of the scoping
experiment (unscoped, oracle, agent-selected scope, iterative navigation), their records and
what each one can and cannot show.

> **Note:** `dedup_sections` is **not** an MCP tool argument. It is an option on the internal `Searcher.search()` method (`dedup_sections=true`), available when using Guaipeca as a Python library — it collapses results sharing a `section_id`, keeping only the best-scoring chunk per section. It is not exposed over MCP, and the `search` tool does not accept it.

> **Note on table formatting:** Raw chunk output (`return_mode="chunks"`) may show markdown tables with rows run-together (no blank lines between rows). This is expected — the chunker treats tables as atomic units and preserves row adjacency. For properly formatted tables, use `get_document` or `get_chunk` to retrieve the full text with original formatting.

## Browser UI

There is a read-only browser UI: `guaipeca ui` serves corpora, documents, converted text and
search on `http://127.0.0.1:8091`, reusing the same index as the CLI and MCP tools. No upload,
delete or adopt action is reachable from it. Routes, the token and session model, the network
rule and the index-freshness behaviour are in [`docs/browser-ui.md`](docs/browser-ui.md).

## Running as a systemd Service

For always-on deployment, install Guaipeca under systemd from the tracked
`guaipeca.service.template` (the real unit is gitignored, so a fresh clone does not have it):

```bash
sed -e 's|CHANGEME|'"$USER"'|g' guaipeca.service.template > /tmp/guaipeca.service
sudo cp /tmp/guaipeca.service /etc/systemd/system/guaipeca.service
sudo systemctl daemon-reload
sudo systemctl enable --now guaipeca
```

The template's `ExecStart` assumes `~/.local/bin/guaipeca` (a `pipx` install), and the unit runs
`guaipeca serve --transport http` — stdio is not usable under systemd, which gives the unit no
stdin. The read-only UI is a second unit, `guaipeca-ui`. Verification, logs, management and the
notes on resource limits and re-indexing are in
[`docs/systemd-service.md`](docs/systemd-service.md).

## Testing

Two suites, deliberately different in kind. The regression net is `pytest tests/`, run by CI on
every PR. The black-box procedures are `./tests/user/run.sh P1` (fresh install → index → search),
`P3` (HTTP + MCP handshake + auth) and others under `docs/user-tests/`; they need Docker and are
run before a release. What each covers, which are automated, and the currently expected failures
are in [`docs/testing.md`](docs/testing.md). Contributions and bug reports:
[`CONTRIBUTING.md`](CONTRIBUTING.md) and the
[open issues](https://github.com/LuisEduardoAvila/guaipeca/issues).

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
│   │   │   ├── current.json     # pointer: names the live generation
│   │   │   ├── corpus.lock      # per-corpus build lock (one builder at a time)
│   │   │   └── gen-20261218t093012-1234-abcd/   # live generation
│   │   │       ├── faiss_index.fai
│   │   │       ├── faiss_index.fai.bak  # written in staging; not read on load
│   │   │       ├── metadata.json        # written last: marks a complete folder
│   │   │       ├── file_hashes.json
│   │   │       └── bm25_index/          # BM25 sparse keyword index
│   │   └── finance-reference/
│   │       ├── current.json
│   │       ├── corpus.lock
│   │       └── gen-20261218t093105-5678-ef01/   # live generation
│   │           └── … (same five artefacts)
│   └── converted/          # conversion cache (pymupdf + markitdown)
└── models/
    └── all-MiniLM-L6-v2/   # cached embedding model
```

A build writes a complete generation into a staging folder and makes it live
with one `os.replace` of `current.json`; the previous generation is kept for one
publish, so a reader has a whole consistent snapshot to fall back to. Readers
resolve `current.json` and never guess a path. A missing or unreadable live
`faiss_index.fai` is not substituted from `.fai.bak` or the previous generation
folder: the generation is refused, the previous in-memory snapshot is kept, and
the next `guaipeca index` rebuilds.

**Upgrading from a pre-0.7 install:** the old flat layout
(`metadata.json`, `faiss_index.fai`, … directly under `corpora/<name>/`) is
**not migrated and not read**. The first rebuild writes a `gen-<id>/` folder and
a `current.json`; the leftover flat files are left for you to delete. See
[docs/atomic-index-publish-design.md](docs/atomic-index-publish-design.md) for
the design.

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

- **The rule:** the HTTP server binds `127.0.0.1` by default. Binding it to anything else —
  `0.0.0.0`, a LAN address, a container publish — **requires `auth_token`**; the server refuses to
  start otherwise. Prefer an encrypted overlay (Tailscale, WireGuard, an SSH tunnel) over a plain
  LAN bind, and bind to the specific overlay address rather than `0.0.0.0`. `server.host` also
  takes an IPv6 literal: `::1` (IPv6 loopback) and `::` (the IPv6 wildcard) start like their
  IPv4 counterparts, with the address written bracketed (`http://[::1]:8090`, `Host:
  [::1]`) in the startup lines, the auth URLs and the Host allowlist.
- **Everything else** — token encoding rules, `server.allowed_origins` and `server.allowed_hosts`,
  what the browser UI validates instead, the endpoint list, and error sanitisation — is in
  [`docs/security.md`](docs/security.md). Which deployment shapes are supported at all is the
  [deployment security posture](docs/deployment-security-posture.md).
  The interface addresses a wildcard bind derives come from `psutil` when it is importable and
  from the hostname otherwise. `psutil` is not a core dependency, but a plain install currently
  obtains it transitively through `pymupdf`; when it is not importable the derivation falls back
  to the hostname, which Debian and Ubuntu map to `127.0.1.1` — loopback only. Then a `Host`
  outside the allowlist gets `421`, unless `server.allowed_origins` names the host a client
  sends; `server.allowed_hosts` is the escape hatch.

## License

MIT
