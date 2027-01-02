# Command-line interface

`guaipeca` is the whole surface: the MCP tools plus `serve`, `config` and `ui`. The tool
descriptions are in [`MCP-TOOLS.md`](MCP-TOOLS.md); this page is the command list and the output
contract.

## Commands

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
guaipeca list-targets [corpus] [--query Q] [--domain D] [--json]  # List target ids, optionally ranked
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

The CLI mirrors the MCP tools one-for-one, with one deliberate exception: `index`
refuses on the MCP side (indexing is CLI-only — run `guaipeca index <corpus>`);
`serve`, `config`, and `ui` are CLI-only. The read/upload/delete commands
(`get-chunk`, `get-document`,
`list-documents`, `list-folders`, `get-toc`, `upload`, `delete`) print the
same JSON payloads the MCP server returns by default. `guaipeca upload` and `guaipeca delete`
index the corpus by default, so their payloads carry `indexed`. It is `true` only when the
indexing run published a generation that accounted for at least one document — one indexed
(`files_indexed`), or one carried forward as unchanged (`files_skipped`) — and `false`
otherwise. A run that publishes over an empty index returns `indexed: false` beside
`index: {published: true, files_indexed: 0, files_skipped: 0, …}`; a refused run returns
`indexed: false` with `published: false` and a `refused_reason`; `--no-index` returns
`indexed: false` and no `index` object. The nested `index` object is the index result and is
unchanged. The most-scripted
commands — `search`, `status`, `index`, `list-targets`, `uploads-status`,
`uploads-prune`, and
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
