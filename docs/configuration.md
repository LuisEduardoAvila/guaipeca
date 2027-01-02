# Configuration reference

The config file is `~/.guaipeca/guaipeca.yaml` (or the path passed to `--config`). The
YAML sample and the three required keys are in the [README's Configuration
section](../README.md#configuration); this page covers the parts that need more than a sample:
transport selection, and the three `guaipeca config` subcommands.

## Transports

`server.transport` accepts three values:

| Value | Behaviour |
|-------|-----------|
| `stdio` | MCP over stdin/stdout. For local clients that launch Guaipeca as a subprocess. |
| `http` | MCP over Streamable HTTP (`POST /mcp`) plus the non-MCP endpoints (`/health`, `/tools`, `/download/...`, `DELETE /documents`). For a daemon serving the network. |
| `both` (default) | **Two listeners at once**: stdio on a daemon thread **and** Streamable HTTP bound at `server.host:server.port`. The process never inspects how it was started. For a client that launches Guaipeca as a subprocess, use `stdio` (see the note below). |

Two listeners means the HTTP side opens a port. A subprocess-launched MCP client gets a
working stdio pipe **and** a Guaipeca process holding the HTTP port open. That is fine for
a single client, but a second client, or a Guaipeca daemon already running, collides on the
port — uvicorn tries the requested port and the next four (five attempts in all) and then
fails to start.

**For a subprocess-launched client, set `server.transport: stdio` explicitly.** That serves
MCP over stdin/stdout only and binds no port. This is the configuration the
[Connecting an MCP client](../README.md#connecting-an-mcp-client) example uses.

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

## Editing config values with `guaipeca config set`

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

## Checking a config with `guaipeca config validate`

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
it. Warnings — a corpus path that does not exist, a duplicate corpus name, an
`upload.allowed_extensions` entry that none of the corpora named in `upload.allow` scans — print
as `Warning:` and still exit 0; a blank
`corpora[].path` or `indexing.data_dir`, or one that spells the working
directory, is an `Error:` instead. The bundled sample config is not refused.
On success it prints `Config is valid: <path>`.

An upload extension no upload-enabled corpus scans prints one `Warning:` per extension, naming
the corpora in `upload.allow`:

```text
Warning: upload.allowed_extensions includes '.markdown', which no upload-enabled corpus scans (docs)
```

The upload accepts the file and the indexer steps over it, so the document is saved but
searchable nowhere. The advisory is silent when `upload.allow` names no corpus (including the
shipped sample's `allow: []`), and when `upload.allow` is not a list its type error is reported
instead. Add the extension to the corpus's `extensions`, or remove it from
`upload.allowed_extensions`.

A file that cannot be decoded (malformed YAML, a missing required corpora key,
a non-mapping section) stops with one `Error: could not load config:` line:
values that could not be decoded cannot be checked. YAML parser failures are
reduced to a line and column so file text — including a token — is never
echoed. Unknown keys are loader warnings, not failures.

## Reading effective values with `guaipeca config get`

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
