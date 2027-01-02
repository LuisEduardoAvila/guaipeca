# Changelog

Notable changes to Guaipeca. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/); versions are semver.

## [Unreleased]

### Added

- **Domain-scoped retrieval eval (`--domains`, part of #269).**
  `tools/eval_retrieval.py` can narrow a search to one or more domain ids, by
  the `--domains` flag (applied to every row) or by a new per-query `domains:`
  list in the golden set; the flag wins over the row field, and each row records
  which won under `per_query[].scope.source`. A scoped run prints a G3 partition
  histogram before the headline and **exits 1 with no table and no `--json`
  file** when every scored row keeps exactly one in-scope document; a mean below
  1.5 prints a warning and does not refuse. A scope is refused, before the index
  build, with `bm25` (which takes no scope parameters) and with `--answerable`.
  A scoped payload claims `schema_version` `"1.5"` and adds a `provenance` block;
  a flag-off run is unchanged at `"1.3"` (or `"1.4"` with `--record-results`).
  See the domain-scoped runs section of `benchmarks/README.md`.
- **Agent-selected scope and iterative navigation in the retrieval eval (arm 3
  and arm 4, part of #269; neither closes #287).** `tools/eval_retrieval.py`
  takes `--scope-plan`, which scopes each row by a recorded plan instead of a
  given member and records `per_query[].scope.source` as `"plan"` (the existing
  values `"flag"` and `"row"` still mean what they did), with
  `--scrub-paths` writing a payload that names no machine-local path. New
  `tools/select_scope.py` picks a member from the query text alone, or
  abstains, and refuses an input row that carries `expect` or a scope field, so
  it cannot be run as an oracle. New `tools/run_navigation.py` runs a
  model-free discover → select → scoped-retrieve → refine loop
  (`--discovery-stop` cuts it to the discovery search) and writes one JSONL
  trace record per step plus a summary record. New `tools/check_baseline.py` is
  G0: it re-hashes the committed payloads and fixture inputs and compares each
  payload's metrics to the published table, exiting **2** rather than 1 when a
  baseline moved, and writing nothing. All four arms and both #287 reports are
  listed in the domain-scoped runs section of `benchmarks/README.md`.
- **The `fixture-devdocs` corpus grows to 340 pages across two families under
  BSD 3-Clause (issue #290).** `benchmarks/fixture-devdocs/` now holds **240
  pandas pages beside the 100 flask pages** (340 pages, **482 chunks**, 340
  section ids, 60 pages split), indexed as one `devdocs` corpus entry over
  `corpus/`, which recurses into `corpus/pandas/`. This is `Added`
  rather than `Changed` for the same reason #286/#287 logged their new arms
  under `Added`: what appears is a new, separately licensed collection and a
  config/golden set that did not exist, while the 100 flask pages stay
  byte-identical. Nothing a user of `src/` runs behaves differently; the
  corpus is benchmark data and the harness is unchanged.

  **Both families are BSD 3-Clause; the earlier CC BY-SA 4.0 attribution for
  flask was wrong.** `corpus/*.md` (flask) and `corpus/pandas/*.md` (pandas)
  are each adapted material under the BSD 3-Clause License, with their own
  copyright notice in `LICENCE` §1/§2. Flask's own documentation licence is
  BSD-3-Clause (`pallets/flask` `docs/license.rst` states that it covers the
  documentation), not CC BY-SA 4.0; the earlier claim came from the dataset
  card, not the upstream docs. There is no share-alike clause, and the
  coexistence paragraph now says so; both notices must travel with their pages
  on redistribution.

  **The probe was re-proved, and its hybrid `hit@1` of `0.900` is a genuine
  reproduction — the composition changed even though the hybrid number did
  not.** The grown corpus measures hybrid `hit@1 0.900` again with an identical
  hybrid rank vector: no hybrid row moves, and row 9 is rank 2 at both sizes.
  The movement is in the other modes: dense `hit@1` fell 0.800 → 0.700 (row 2
  inverts 1 → 3) and bm25 rose 0.700 → 0.800 (row 8 improves 2 → 1). Do not
  read the equal hybrid aggregate as "nothing changed". **Two rows were
  demoted to `witness`** (row 2 — dense inverted 1 → 3 — and row 9 — the
  expected page ranks 1 under OLD and 2 under NEW because the fix consolidates
  three phantom class-page fragments into one longer chunk that outranks it),
  leaving **two strong rows** (row 1 at rank level, row 6 at chunk level). See
  `benchmarks/fixture-devdocs/probe-report.md` §9–§10 and
  `benchmarks/fixture-devdocs/README.md`.

- **`config validate` warns when uploads accept an extension no upload-enabled
  corpus scans.** `GuaipecaConfig.validate()` adds one `Warning:` line per
  `upload.allowed_extensions` entry absent from the `extensions` of every corpus
  named in `upload.allow` — `upload.allowed_extensions includes '.markdown',
  which no upload-enabled corpus scans (docs)` — because such a file is accepted
  by the upload and then skipped by the indexer, leaving it on disk and
  searchable nowhere. Advisory only: `Warning:` lines, exit 0, printed by
  `guaipeca config validate` and by the CLI commands that load the config.
  Silent when `upload.allow` names no corpus (the shipped
  sample keeps `allow: []`), when `upload.allow` is not a list (a type error),
  or when every allowed extension is scanned by one of those corpora.

### Changed

- **`_prove_result` is one helper per docstring gate, sequenced by
  `_prove_result` (#216).** `src/guaipeca/config_editor.py` now defines
  `_prove_structural`, `_prove_shape`, `_prove_value`, `_prove_strict_load` and
  `_prove_serve_guards` in the documented gate order, and `_prove_result` — same
  seven parameters, same five-gate docstring — is those five calls and nothing
  else. The gate bodies moved verbatim: message text, line anchors, gate order,
  the shape gate's field list, `apply_env_token=False` and the serve guards'
  fixed strings are unchanged, and no test changed. Under
  `ruff check src --select C901 --config 'lint.mccabe.max-complexity=15'` the
  function no longer appears (35 before, 1 now); `config_editor.py:273`
  (`_covered_lines`, 17) and `:418` (`set_value_in_text`, 16) still appear and
  are out of scope.

- **`upload` and `delete` report `indexed: true` only when the run accounted for
  a document.** `save_upload` and `delete_upload` set `indexed` to whether the
  reindex had published a generation, so a run that published over an empty
  index returned `indexed: true` beside `published: true, files_indexed: 0`.
  `indexed` is now true only when `published` is true and `files_indexed` or
  `files_skipped` is non-zero — a generation that indexed a document or carried
  one forward as unchanged. A published empty generation reports
  `indexed: false`; a refused run reports `indexed: false` with
  `published: false` and `refused_reason`; `--no-index` still reports
  `indexed: false` and no `index` object. The nested `index` object and the
  index publication gates are unchanged.

### Fixed

- **A column-0 `#` line after a `##` section is no longer treated as a new
  document title.** `_split_on_headings` treated every level-1 `#` line as a
  document title, so a `#` comment left at column 0 in flattened source (or a
  second `#` heading in a hand-written document) opened a phantom section:
  chunks after it took the comment text as their `heading`/`section_id`, and the
  real section lost its tail. A level-1 line is now the document title **only
  until the first `##` section opens**; after that it is kept as chunk content,
  with the section's `heading_path` unchanged. The 8-file `benchmarks/fixture/`
  corpus is byte-identical (all 25 chunks, every field), so no eval baseline
  moves; 13 other in-repo markdown files change chunk shape (11 change chunk
  count, and `README.md` and `docs/systemd-service.md` keep their count but
  change which chunks they are; every affected `#` line is a comment inside a
  code fence), and the `fixture-devdocs` pages yield exactly
  one section per page. See the Chunking section of `docs/ARCHITECTURE.md` and
  `benchmarks/fixture-devdocs/README.md`.

- **A document whose path contains `#` is returned by `documents` mode and by a
  collapsing `auto`.** Document mode derived the document's identity by cutting
  `location` at its first `#`, which is the heading separator — so a path like
  `notes/my#doc.md`, whose `location` is `notes/my#doc.md#Section`, was cut to
  `notes/my`, a path that does not exist, and the document's chunks were dropped
  from the result. The row is now grouped on the `source_path` the index
  recorded, so such a document gets its own row with its own `matched_chunks` and
  score, in `documents` mode and in an `auto` result that collapses. Paths without
  `#` return the same rows, scores and `matched_chunks` as before, and a chunk
  whose file no longer exists is still dropped. No output field, `return_mode`
  value or `location` format changed.

- **`delete_upload` reports a manifest write failure instead of only logging
  it.** When the manifest rewrite after deleting a file raises `OSError`, the
  file is already gone but the entry survives, and the caller used to be told
  `"deleted": True` with no warning. The result now also carries
  `"manifest_updated": False`, so the caller can act (`uploads_prune`, or
  re-upload and delete again); the delete itself is not made transactional and
  the ordering of unlink and manifest write is unchanged. A second delete of the
  same name cannot clear the stale entry — it returns `File not found` before the
  manifest is read.
- **Startup survives a broken `psutil` import, and the wildcard-bind warning
  names the escape hatch that works.** A `psutil` import that failed with
  anything other than `ImportError` propagated out of `build_app` and aborted
  startup; it is now logged and the hostname fallback runs. On a wildcard bind
  whose derived allowlist is loopback only, the warning says so, scopes the
  `421` to a `Host` outside the allowlist rather than to the peer, and names
  `server.allowed_hosts` in the `addr:*` (IPv4) and `[addr]:*` (IPv6)
  spellings that match `Host: addr:port` (the bare `addr` form matches only a
  portless `Host`).
- **`uploads_status`, `uploads_prune` and `uploads_adopt` mask paths in their list
  fields.** Absolute paths, relative backslash traversal such as `..\..\x.md`,
  and Win32 `\\?\` namespace-prefixed paths are replaced with `[path]` and no
  longer reach an MCP client verbatim. Other path-shaped entries are unchanged
  and still reach the client as-is: POSIX relative traversal (`../../x.md`),
  backslash-separated relative paths without `..` (`exports\report.md`),
  drive-relative paths (`C:x.md`) and single-backslash-rooted values without
  `..` (`\Users\alice\secret\leadspace.md`). An absolute path with leading
  whitespace is only masked by the shared path regex and keeps any tail after
  a quote (`  /home/example/secret/a"b.md` → `   [path]"b.md`). The CLI and
  library callers still see the raw values.

- **An IPv6 bind starts, and every place that names the address brackets it.**
  `serve(host="::")` and `serve(host="::1")` raised
  `socket.gaierror [Errno -9] Address family for hostname not supported` before
  `build_app` ran, because the port probe built an `AF_INET` socket and bound a
  `(host, port)` pair whatever the address was. The probe now takes the family,
  socket type, protocol and sockaddr from `getaddrinfo`, so an IPv6 literal is
  probed as IPv6 and a host name is resolved. The auth issuer/resource URLs,
  the Host allowlist and both startup lines carry a bracketed authority
  (`http://[::1]:8090`, `Host: [2001:db8::1]:*`) instead of `http://::1:8090`
  and a bare `2001:db8::1` no client sends, and a `::1` bind no longer appends
  `::1` / `::1:*` beside the bracketed loopback patterns. The port the auth
  URLs advertise is the bound port, not `server.port`. A real `::1` listener
  answering `GET /health` is tested with and without a token. The `[0.7.0]`
  entry "Wildcard bind no longer loopback-only" was published before a `::`
  bind could start at all; its `::` clause holds from this release.

- **MCP typed arguments are checked at the adapter boundary.** `apply`
  (`uploads_prune` and `uploads_adopt`), `hybrid` and `max_distance` (`search`)
  are typed in the schema but the MCP SDK does not validate against
  `inputSchema`, so a client sending `"false"` instead of `false` or `"0.5"`
  instead of `0.5` got a silent wrong boolean or a leaked `TypeError`. Each is
  now validated by one shared helper: a non-boolean apply or hybrid, or a
  non-numeric max_distance, returns `isError` with a message naming the
  argument and the type received. `uploads_adopt`'s inline guard moves onto
  the same helper; its message and result shape are unchanged. `top_k` and the
  `uploads.py` core guard are untouched.

- **An `Origin` naming `ip6-localhost` or `ip6-loopback` is now served on every
  route.** `_origin_allowed` accepted both aliases, but the SDK pattern list the
  `POST /mcp` gate uses named only `localhost`, `127.0.0.1` and `[::1]`, so a
  legitimate client on one of those spellings got `200` from `/tools` and
  `/health` (with `Access-Control-Allow-Origin` echoed) and `403 Invalid Origin
  header` from `/mcp`. The loopback set, the scheme set and origin
  normalisation are now defined once in `guaipeca/origin_policy.py` and every
  call site derives from it, so one edit can no longer move one layer's verdict
  and leave another's. The Host allowlist gains `ip6-localhost` and
  `ip6-loopback` in port and portless form from the same source, so a
  `Host: ip6-localhost:8090` request is no longer `421`. Cross-origin requests
  are refused exactly as before — both layers already accepted loopback-only
  origins, so the base state produced false refusals, never false accepts. This
  is a correctness fix and a defence against the two copies drifting apart; it
  closes no cross-origin or DNS-rebinding exposure.
- **One constant-time token comparison behind both authenticated surfaces.**
  The shared token was compared three times, under three contracts (#210).
  `guaipeca/token_compare.py:compare_token` is now the only
  `hmac.compare_digest` call in `src/`; the MCP header path and the UI form path
  pass the representation they hold (`HEADER_ENCODING` / `FORM_ENCODING`) and
  fail closed on a value they cannot encode. A wrong-value and a wrong-length
  token are still refused on both surfaces (`401`), and the length-timing
  residual of `compare_digest` is unchanged and still documented at its
  measurement site.

- **`upload` and `delete` now report `indexed` from what the index run
  published rather than from whether it ran (issue #264).** A refused run no
  longer returns `"indexed": true` beside `"index": {"published": false,
  "refused_reason": …}` on the CLI's JSON output; `--no-index` still reports
  `false` with no `index` key, and the MCP and HTTP refusal envelopes are
  unchanged. Known limitation: a corpus literally named `all` still reports
  `indexed: false` after a successful publish, because `index_corpus`'s
  aggregate branch returns `{"corpora": [...]}` with no top-level `published`;
  the repair belongs in that aggregate contract, not in the callers.

## [0.7.0] — 2026-12-19

### Migration note

If your container is published on a non-loopback address (e.g. a tailnet
address port-mapped on the host) or sits behind a reverse proxy, clients
arriving through that address now get `421` until it is listed in
`server.allowed_hosts` in the config file — the container's own interface
enumeration cannot see the published address from inside.

Two chunking migrations:

- **`chunking.overlap` may not exceed `chunking.max_size // 2`.** A config with
  a near-maximum overlap (e.g. `max_size: 1000, overlap: 999`) is refused at
  load; lower the overlap before upgrading. The shipped samples use
  200/2000 and are unaffected.
- **Existing indexes keep their old chunks.** The overlap fix changes chunk
  boundaries, but an incremental `index` skips unchanged files, so run
  `guaipeca index --force` once after upgrading to re-chunk the corpus.

ToC metadata migration:

- **`toc_metadata.json` is now ignored.** Existing installs keep the file; it
  is never read or written again, and it can be deleted safely. The ToC is
  rebuilt from `metadata.json` on every load, so no re-index is needed — a
  corpus indexed before this change serves the same ToC without touching its
  files.

### Release decisions

`0.7.0` is a minor release: it ships new behaviour together with documented
config-level migrations — `chunking.overlap` greater than `max_size // 2` is
refused at load, and `server.allowed_hosts` returns `421` for non-loopback
clients until listed — while the shipped samples (200/2000) are unaffected.

- `#148` — **out**: open pre-existing bug, not part of this release's
  Unreleased work; tracked separately and not closed here.
- `#141` — **out**: open pre-existing bug, not part of this release's
  Unreleased work; tracked separately and not closed here.
- `#137` — **out**: open pre-existing bug, not part of this release's
  Unreleased work; tracked separately and not closed here.
- `#136` — **out**: open pre-existing bug, not part of this release's
  Unreleased work; tracked separately and not closed here.
- `#134` — **out**: open pre-existing bug, not part of this release's
  Unreleased work; tracked separately and not closed here.
- `#133` — **out**: open pre-existing bug, not part of this release's
  Unreleased work; tracked separately and not closed here.

### Added

- **Read-only browser UI (`guaipeca ui`, issue #87).** A separate Starlette
  process serves corpora, document text and hybrid search from the existing
  `Searcher` and `manifest_status` code. `ui.host` defaults to `127.0.0.1`,
  `ui.port` to 8091, with `ui.auth_token` / `GUAIPECA_UI_AUTH_TOKEN` falling back
  to the server token. Login exchanges the token for an opaque per-process
  session id in an `HttpOnly`, `SameSite=Strict` cookie (12 h TTL, cleared on
  restart, revoked on logout); the token is never in a URL. Documents are
  addressed by `sha256(source_path)[:32]`, never a path. A read-only
  `index_signature()` notices an external reindex and a before/after stability
  gate avoids serving a half-written snapshot. Host/same-origin/CSP/no-store
  guards apply; `guaipeca-ui.service.template` ships the separate unit. There is
  no upload/delete/adopt route, no MCP tool and no Docker entrypoint for it.
- **LIMIT external comparator (issue #153)** — `benchmarks/limit/run_limit.py`
  records pinned embedding models through MTEB's LIMIT retrieval tasks and
  compares them with a paired percentile bootstrap (seed 153, 10,000
  resamples, 2-point headline rule). Recording fails closed before it writes a
  result file on an unfamiliar mteb version, an unpinned model or dataset
  revision, a corpus hash mismatch, a query count that is not 1,000, or
  per-query evidence whose mean does not round-trip to the recorded aggregate;
  that last check proves internal consistency, not that the numbers came from
  MTEB. MTEB's raw prediction matrix is never committed. Records
  LIMIT-small for `all-MiniLM-L6-v2`, `bge-small-en-v1.5` and
  `bge-base-en-v1.5`, plus LIMIT-full for MiniLM; the bge full runs are a
  documented offline follow-up, not a placeholder number. These are external
  LIMIT numbers, never comparable with `benchmarks/baseline-*.json`.
  `benchmarks/limit/requirements.txt` is benchmark-only: there is no runtime
  dependency, no CI job downloads LIMIT, and no CI path imports `mteb`.
- **Answerable-rate harness (`--answerable`, part of #123)** —
  `tools/eval_retrieval.py` can now run a second pass over the delivered
  context: the rank-order prefix that fits the character budget is sent to an
  answerer command, its answer is judged against reviewed gold answers in
  `benchmarks/fixture/answers.yaml`, and an `Ans` column reports
  `answerable_rate` pooled, macro and by kind. The retrieval JSON stays
  `schema_version: "1.3"`; the answerable artifact has its own
  `answerable/1` schema and `--answerable-json` path. Commands are
  content-addressed under `--judge-cache` and re-validated on reuse;
  `--judge-cache-readonly` replays without running a command. A malformed
  verdict is a hard error, never `answerable=false`. The recorded run uses one
  pinned identity at temperature 0 (both stages) and is checked in as
  `benchmarks/answerable/report.json` plus its cache; on the fixture its 24-query
  headline scores dense 0.917, bm25 0.917, hybrid 0.958 (all 25: 0.920, 0.880,
  0.960 — the one ambiguous gold is recorded separately and kept out of the
  headline), and the replay tests recompute those numbers from the files
  without a model or a network call. The answerable pass has its own
  `--answerable-top-k` (default 50) so the character budget, not the retrieval
  cutoff, bounds the delivered context, and each record is bound to the mode
  that produced it in the cache key. There is no model dependency or network
  use in tests.
- **Budget-aware retrieval eval (`recall@budget`)** — `tools/eval_retrieval.py`
  now charges results in rank order by full chunk text and reports whether the
  first expected result is fully delivered inside a character budget
  (issue #122). The budget defaults to `search.max_chars`; `--budget-chars`
  overrides it. Adds a `B@<value>` column to the pooled, macro and by-kind
  tables, `!` markers in `--verbose` for found-but-past-budget ranks, and a
  `budget` provenance block in JSON schema 1.3. Chunks only: documents mode is
  not modelled.
- **`guaipeca config set <section.key> <value> [--dry-run]`** — replaces the
  value of an existing config key in place (issue #129). Replacement-only: no
  inserts (except uncommenting the `# auth_token:` sample line), no removal.
  Values are YAML scalars — quote to force a string, `null` writes null — and
  comments, quoting, key order, and line endings carry through byte-for-byte.
  `server.auth_token` is never echoed: writes print `(set, value hidden)` and
  `--dry-run` prints a value-free preview. The token value is masked wherever
  it appears in a diff, so the dry-run preview is not byte-literal for that
  field. `--dry-run` shows the unified diff
  and writes nothing; every refusal is one `Error:` line, exit 1, file
  byte-identical.
- **`guaipeca config validate` and `guaipeca config get <section.key>`**
  (issue #71). `validate` loads the file as `serve` does (including
  `GUAIPECA_AUTH_TOKEN`), aggregates every type violation through the new
  `GuaipecaConfig.type_errors()` — `_validate_types()` raises the first message
  from that list (message texts unchanged; a file failing both an upload check
  and an earlier-section check surfaces the earlier section first, because the
  upload checks moved into the aggregate) — and runs the same HTTP startup
  guards (bind exposure, allowed origins, allowed hosts) for the effective
  transport (`transport: http`/`both`, or `validate --transport`, resolved as
  `serve` resolves it). Failures are `Error:` lines with exit 1;
  `GuaipecaConfig.validate()` warnings are `Warning:` lines with exit 0. A file
  that cannot be decoded stops with one redacted `Error: could not load config:`
  line. `get` prints the effective value alone (scalars bare, `null`,
  `true`/`false`, one-line JSON for lists/mappings), resolves only
  `section.field`, and prints `server.auth_token` as `(set, value hidden)` or
  `null`, never the token. `server.host` is now type-checked: a non-string used
  to raise `AttributeError` from the bind guard, and `null` was misreported as
  an unauthenticated public bind. YAML parser errors are reduced to line/column
  so file text is never echoed.
- **Retrieval-quality benchmark (`tools/eval_retrieval.py`).** Adds `recall@k`,
  `MRR@K`, `NDCG@K` (document-level binary, IDCG=1), `hit@1`, and per-kind
  breakdowns. Supports `dense`, `bm25`, and `hybrid` modes side-by-side.
  `--model` builds an isolated model-scoped index under
  `<data_dir>/eval/<model-slug>/`. The fixture corpus lives in
  `benchmarks/fixture/` with 25 scored queries covering exact identifiers,
  tables, long-PDF retrieval, lexical matches, and semantic paraphrases.
  Baseline JSONs are included for `all-MiniLM-L6-v2` and
  `BAAI/bge-small-en-v1.5`.
- **Macro-average benchmark reporting.** `tools/eval_retrieval.py` writes
  `reports[].macro` (with `n_kinds`) and prints a separate labelled macro
  table; the JSON schema is now 1.2. Macro averages each kind once so a kind
  with more queries cannot dominate; the pooled row remains a mean over
  queries. This changes reporting, not who wins: on the pre-change 20-query
  baselines it keeps BM25 ahead and widens the lead (MiniLM macro MRR@10
  0.615 dense / 0.900 bm25 / 0.770 hybrid, against pooled 0.631 / 0.875 /
  0.750). The query mix is the claim under review.
- **`Searcher.search_bm25`** for BM25-only search across corpora, merging
  per-corpus results by score (corpus weight already applied in
  `CorpusIndex.search_bm25`).
- **`kind`** field in golden queries (`tools/golden_queries.yaml`), with
  explicit `kind:` entries and regex fallback from `notes`.
- **`server.allowed_hosts`** — explicit allowlist of exact `Host` header
  values for the DNS-rebinding check on every route. Loopback is always
  allowed and a concrete bind address is added automatically; on a wildcard
  bind the list replaces the derived interface addresses. Use it for a
  hostname, a reverse proxy, or a container's published address — any
  address the process cannot see from inside. Matching is exact and
  case-sensitive; only a trailing `:*` wildcard is allowed, and it requires
  a port, so a portless `Host` needs its own entry. Any other `*`, or an
  entry carrying a scheme, is refused at startup.
- **`uploads-adopt` adopts pre-existing files into the upload manifest.**
  `guaipeca uploads-adopt --corpus C (--from-index | --all) [--apply]` (MCP
  `uploads_adopt(corpus, source, apply=false)`) seeds the manifest with files
  that predate it, so `uploads-status` stops reporting them as orphans and
  upload-over/delete work without `upload.replace`. `--from-index` reuses
  `file_hashes.json` and reports (does not adopt) a file that changed since
  indexing; `--all` hashes every allowed-extension file in the corpus
  directory and lists files the index never read. Dry run by default, and
  existing entries are never overwritten. Only flat files in the corpus root
  are adopted; nested, outside and non-absolute index keys are reported by a
  display path, not by the raw index key.
- **Sanitisation gate for the staged diff (`tools/check_sanitised.py`).**
  `python3 tools/check_sanitised.py` scans the lines a commit would add
  (`git diff --cached`) for real IP addresses, personal `/home/<name>` and
  `/Users/<name>` paths, and `*.ts.net` names. Each match is checked against
  the allowlist individually — no whole-line fail-open — so a real value on
  the same line as a placeholder is still reported; it prints one
  `path:line: match` per finding and exits 0 clean, 1 on findings. The
  wildcard, broadcast and default-route forms (`0.0.0.0`, `255.255.255.255`,
  `0.0.0.0/0`), the class ranges, loopback and the documented placeholders are
  allowed, and a line may carry a trailing `# sanitize-ignore` comment
  (`// sanitize-ignore` and `<!-- sanitize-ignore ... -->` work too), which
  suppresses only a non-private, version-like dotted quad — never a
  private-range IPv4 (10/8, 172.16/12, 192.168/16, 100.64/10), a
  `/home/<name>` or `/Users/<name>` path, or a `*.ts.net` name. Changed
  filenames are scanned as well
  and reported at line 0, so a private value in a new or renamed filename is
  caught. Stage the change first: `git commit -a` or `git commit <path>` can
  publish content the gate never saw. It exits 0 clean, 1 on findings and 2
  when git cannot read the index. Bare hostnames and IPv6 literals are not
  detected and need manual review, and binary content and non-ASCII
  `/home/<name>` names are not covered by the gate. Advisory: no pre-commit
  hook runs it and CI does not run it.

### Changed

- **A `corpus.path` or `indexing.data_dir` that is the process working
  directory is now a config error (issue #144).** `Path("")` is
  `Path(".")`, so such a config made `upload`, `delete`, `uploads-status`,
  `uploads-prune` and `uploads-adopt --all --apply` read and write the
  directory Guaipeca was started in - `upload` wrote the file and
  `uploaded.json` there, and `uploads-adopt --apply` granted upload/delete
  authority over it. Config load refuses every spelling that normalises to the
  empty relative path - `''`, whitespace only, `.`, `./`, `./.` and `sub/..`
  (and `' . '`) - for both fields; `config validate` reports one `Error:` line
  per field and no longer adds a misleading `Corpus path does not exist`
  warning; `config set` refuses to write a refused value. A blank path and a
  `.`-equivalent path get different messages. This refuses the config for every
  command that reads or writes a corpus or the index, not only the upload
  family. The repair path depends on the field: `config get` and `config
  validate` still load the file (the former exits 0, the latter exits 1 and
  names the field), and `config set indexing.data_dir <dir>` repairs a blank
  data directory. A blank or working-directory `corpora[].path` has no
  `config set` repair - `corpora` is not an addressable section, and any
  `config set` on a file with that value is refused because the whole file is
  re-loaded with the current checks - so edit that path in the file directly.
  Named relative paths such as `corpus` and
  `./tests/fixtures`, `~` paths, `..`, and absolute paths remain accepted -
  including an absolute path that happens to equal the working directory,
  which is the explicit way to mean the launch directory. `..` and symlinks
  pointing at the CWD are deliberately out of scope for #144. A deployment
  that relied on a blank or `.` path meaning the CWD must write the absolute
  path instead.
- **Config validation now covers the browser UI.** `config validate` always
  runs the UI bind and `ui.allowed_hosts` guards (the UI binds regardless of
  `server.transport`), and `config set` proves them before writing.
  `ui.auth_token` is masked wherever `server.auth_token` is — `config get`,
  `config set` output including `--dry-run`, and config-editor diffs.
  `GUAIPECA_UI_AUTH_TOKEN` and the `server.auth_token` fallback are documented.
- **`toc_metadata.json` is no longer written or read.** The file held
  `section_map`, `toc_trees` and `section_to_positions`, all of which are
  derivable from `metadata.json` and were already rebuilt before every save and
  on load when missing or empty. Load now always calls `_rebuild_toc_metadata()`
  and `_save()` writes metadata, FAISS, hashes and BM25 only. The behaviour
  change is intended: a cold load builds the ToC from chunks instead of reading
  it from disk.
- **Every search result now has the same keys, including BM25 hits.** The three
  search paths built their own result dicts (`search_bm25` 10 keys, the two
  dense paths 13), so a caller could not read `heading_path`/`section_id`/
  `distance` from a sparse hit. `CorpusIndex._result_dict()` builds the dict
  once; BM25 results gain `distance` (`None` — a sparse-only hit has no dense
  score), `heading_path` and `section_id` (issue #68).
- **Heading validation is linear on large documents.** Signal 1 (collapse
  ratio) used to rescan the rest of the heading list for every H2, which is
  quadratic on a manual with a thousand headings. It is now one right-to-left
  pass with the same count, ratio and failure reasons (issue #68).
- **Fixture benchmark revised to 25 queries, five per kind.** Five semantic
  queries (overview, FAQ, troubleshooting, API reference, retention policy)
  join the set, and two former semantic queries are relabelled lexical without
  changing their text or expectations. A model-free guard rejects a semantic
  query that shares any 2-gram with a corpus file; the shape test now requires
  five semantic queries, 25 total, every query scored, a 20% semantic share,
  and a 60% literal-share cap. Both baselines were re-recorded at schema 1.2,
  so the previous 20-query numbers are not comparable. Index the fixture PDF
  with markitdown's PDF extra; otherwise the file is skipped and the
  `long_pdf` kind scores zero.
- **`guaipeca serve` names `guaipeca config validate` when startup is
  refused.** A config that fails to load (including a type error, which used to
  print a traceback) is now one `Error:` line plus a hint naming
  `guaipeca config validate`; the same hint follows a startup-guard refusal.
  Guard message text is unchanged.
- **MRR is now bounded by the maximum cutoff (`MRR@K`).** Previously the harness
  reported an unbounded MRR that could include ranks beyond the reported `k`.
  The new `MRR@K` metric only counts first-hit ranks `≤ K`, matching the
  standard definition.
- **`--top-k` is a deprecated alias for `--cutoffs`.** The argument now accepts
  comma-separated cutoffs (default `5,10`) and writes fixed metric columns
  (`R@5`, `R@10`, `MRR@10`, `NDCG@10`, `hit@1`, `n`) in both the printed report
  and JSON output.
- **Zip decompression is capped on bytes actually read.** `_convert_zip_safe()`
  still rejects an oversized declared total up front, but conversion now passes
  `ArchiveLimits` to markitdown, so a lying central directory or a nested
  archive cannot expand past the cap. The nested read budget is the 200 MB
  absolute cap, not the outer archive's 10x ratio (an inner archive's compressed
  size is tiny relative to its expansion), and markitdown's ratio/depth guards
  stay at their defaults. Members markitdown cannot convert (for example a
  legacy `.doc`) are skipped as before; reporting them is a separate issue.
- **`markitdown>=0.1.10` is required** (core dependency and every optional
  extra that names it) for the archive-limit API.
- **Zipped-PDF heading limitation documented.** A PDF inside a `.zip` is
  converted by markitdown, not the pymupdf heading pipeline, so its font-based
  headings are not extracted; unzip and index the PDF directly if heading
  structure matters.
- **`upload` and `delete` responses are sanitised too.** The nested index
  result and the echoed destination path no longer reach a remote client with
  absolute paths; the CLI still shows them.

### Fixed

- **A corrupt or missing FAISS primary is refused, not substituted from the backup
  or a previous generation (issue #200).** The loader accepts only the live
  generation's own `faiss_index.fai`; `.fai.bak` (a copy of the previous
  generation's primary) and the previous generation folder are other builds,
  and FAISS carries no generation identity, so a count match could pair live
  text with another build's vectors. On an unreadable primary the generation is
  now refused and enters the existing chain: retry → whole previous snapshot →
  `GenerationUnstable`; `refresh_if_changed()` keeps the previous in-memory
  snapshot, and the next `guaipeca index` rebuilds from source and publishes a
  valid generation. `.fai.bak` is still written (not read on load); retiring
  the write is a follow-up.
- **`server.allowed_hosts` refuses the unmatchable entry shapes it can
  diagnose, and `build_app` names a non-string bind host (issue #135).** The startup
  check caught a `://` scheme and a stray `*` only, so a path (`host/path`), a
  known scheme word with a non-numeric tail (`https:example.com`), an empty
  port (`host:`),
  a port combined with the `:*` wildcard (`host:8090:*`), malformed brackets
  and an unbracketed IPv6 literal all passed startup and then `421`'d every
  request. Each is now refused with a message naming the key, the entry and
  the repair; a bare IPv6 literal is refused with the bracketed form
  (`[2001:db8::1]`) rather than rewritten, so the enforced entry stays the
  text in the config file, and `host:8090:*` is refused because the wildcard
  already stands for any port. A known scheme word followed by digits stays a
  legal `host:port` and is accepted (`https:8090`), as is an unknown
  `word:word` such as `smtp:example.com`. `_is_wildcard_bind(None)` returns `False`
  instead of raising `AttributeError`, and `build_app` refuses a non-string
  resolved bind host with `ValueError` naming `server.host` — the loader
  already rejected it, so this covers direct construction and
  `from_yaml(validate_types=False)`, which previously built silently with the
  wrong allowlist (a null host was also misreported as an unauthenticated
  public bind). The browser UI's `ui.allowed_hosts` gets the same refusals
  under its own key.
- **Malformed config no longer prints a traceback (issue #186).** A config
  file that fails to parse used to crash thirteen subcommands (`index`,
  `search`, `status`, `upload`, `delete`, `uploads-status`, `uploads-prune`,
  `uploads-adopt`, `get-chunk`, `get-document`, `list-documents`,
  `list-folders`, `get-toc`) and the `--check-model` flag with a Python
  traceback. They now print the same two lines `serve` and `ui` already
  printed — `Error: could not load config: <detail>` and the
  `guaipeca config validate` hint — from one guard in `_load_config`. A type
  violation keeps its own `Error: <message>` form. The parser message quotes
  the offending source line, which may contain a token, so only the line and
  column are reported. The exit code is still 1; nothing about what a
  successful command does has changed. `serve`, `ui`, `config validate` and
  `config get` already reported these errors; they change only in that a
  document nested deeply enough to exhaust the parser's recursion limit now
  reports `invalid YAML: document is too deeply nested` instead of raising
  `RecursionError`.
- **The unmodified-sample guard now fires on a `pip` install and in the
  container, not only in a source checkout (issue #183).** A first-time user who
  follows the README's copy-the-sample step and leaves the placeholder corpus
  path in place got the ordinary corpus-path error with exit 1 — the exact
  failure exit 2 exists to tell apart from a real index error — and nothing said
  "you are on the sample". The installed package ships no copy of the sample to
  compare against, so the comparison found nothing and the guard switched itself
  off silently. It now also recognises the sample by its `/path/to/your/…`
  placeholder corpus paths when that reference is absent, so an installed
  package behaves like a checkout. The refusal reads as an onboarding checklist:
  it names the config file, quotes the placeholder it actually found (not a
  hardcoded one), and points at `guaipeca config validate` to see every other
  problem in one pass. `guaipeca config validate` now agrees with `index` and
  warns that the file is the unmodified sample and that `index` will refuse it,
  instead of printing `Config is valid` while the next command exits 2; it still
  exits 0, since a warning does not fail a validation run.

  **An explicit `--config` pointing at the unmodified sample is now refused
  too, which reverses the earlier behaviour.** The old rule was that naming a
  path is deliberate, so the file was exempted from the guard. That premise did
  not hold: the container's own entrypoint names `/data/config/guaipeca.yaml`,
  so the path was named by the image, not by a person, and the guard could not
  tell the two apart. A file is now judged by its content, whoever named it; the
  only difference is the advice — a sample found by falling back is told to be
  copied to `~/.guaipeca/guaipeca.yaml`, one named explicitly is told to be
  edited in place. `serve` is unaffected: the sample produces a warning there,
  as before. A config whose corpus paths were edited is not refused.
- **`uploads-adopt` no longer echoes server paths for index keys it skips
  (issue #142).** A key that is not absolute, or that cannot be addressed to a
  corpus-root file, is now reported in `skipped_non_absolute` /
  `skipped_missing` as a corpus-relative path or bare filename instead of the
  full path from `file_hashes.json`. A manifest write that fails during
  `--apply` now returns `Failed to adopt into upload manifest; see server log
  for details` instead of the exception text; the errno detail is still logged
  server-side. Keys written on a different OS are not reduced — a
  backslash-separated key is reported verbatim. Exit codes, bucket names and
  the JSON shape are unchanged.
- **The manifest lock no longer follows a planted symlink (issue #143).**
  `_manifest_lock` opened `corpus/.guaipeca-manifest.lock` through
  `file_lock(..., raise_on_open_error=False)` without `no_follow`, so a symlink
  planted at that path was followed and the lock open created an empty file
  outside the corpus. It now passes `no_follow=True` (`uploads.py:82`), so a
  symlink planted at that path is not followed and the target outside the
  corpus is never created. This covers all four manifest writers, each at its
  `_manifest_lock` call site — `save_upload` (`uploads.py:458`),
  `delete_upload` (`uploads.py:613`), `prune_orphans` (`uploads.py:741`, which
  the issue did not list) and `adopt_uploads` (`uploads.py:1047`). All four are
  tested with an escaping symlink whose target is asserted absent, though not
  in one uniform test: three of the writers share a parametrised test
  (`tests/test_uploads_adopt.py:829`) and `adopt_uploads` has its own
  (`tests/test_uploads_adopt.py:611`). Regular lock files
  still serialise writers unchanged; `file_lock`'s default and `file_lock.py`
  are not touched. Deferred: `file_lock` has no `fstat`/`S_ISREG` check, so a
  FIFO or device node at the lock path is not refused as a non-regular file;
  a FIFO survives the `os.open` and then fails the `fdopen` step with "not
  seekable", so it degrades to the same warned in-process fallback rather than
  being rejected up front. That hardening changes behaviour for the config
  editor's lock too and is tracked as a follow-up.

  **What changes for an existing setup, stated plainly.** `O_NOFOLLOW` refuses
  *every* symlink at the lock path, not only an escaping one, so this bullet
  has two sides:
  - A lock symlink that resolves **inside** the corpus (a lock kept in a
    `locks/` subdir, a relative link committed to a corpus repo) is still
    **followed**, and still serialises writers across processes. That layout
    locked correctly before this change and is preserved: the lock is retried
    on the link target only when the target's `realpath` stays inside the
    corpus. A test runs several processes against such a lock and fails if two
    are ever inside it at once. That containment check is **best-effort and
    not race-free**: it resolves the target's `realpath` and then opens it in
    a separate step, so a local writer able to swap the link in between (one
    with write access to the corpus directory) could still be followed
    outside. Hardening that window (an fd-relative open) is a follow-up;
    corpora are not expected to be shared with untrusted local writers.
  - A lock symlink that resolves **outside** the corpus is **refused** — that
    is the fix. The write then proceeds under the in-process lock with a
    warning. **That fallback serialises threads within one process only; it is
    not a cross-process lock.** If the warning appears, replace the lock path
    with a regular file.
  - POSIX only: Windows has no `O_NOFOLLOW`, so `no_follow` is inert there and
    a symlinked lock behaves as before (creating symlinks on Windows needs
    `SeCreateSymbolicLinkPrivilege`, which narrows the exposure).
- **A stale BM25 generation is no longer served against new chunks.** BM25
  rows are positions in the chunk list they were built from, but `_save_bm25`
  only wrote when a retriever existed (never deleted) and `_load_bm25` loaded
  any `bm25_index/` it found with no validation, so a failed or empty rebuild —
  or a crash between `metadata.json` and the BM25 swap — left the previous
  generation to be paired with the new chunk texts. A chunk-count check cannot
  catch it: `chunk.id` hashes source + heading + offset and omits the text, so
  a one-chunk-to-one-chunk edit keeps the id and the count. A failed or empty
  rebuild now removes the persisted generation; a successful save writes into a
  sibling temp directory carrying a `bm25_signature.json` sidecar (SHA256 over
  the ordered chunk texts) and swaps it in, so an index is never published
  without its signature; and a load recomputes the signature from the current
  chunks and fails closed — retriever discarded, `has_bm25_index` False,
  `search_bm25` refusing — on a mismatch, a missing sidecar (a pre-fix index),
  or any load error, until the next reindex (issue #139).
 `save_upload` writes through a
  `mkstemp` temp file (mode 0600) and `os.replace` preserves that mode, so every
  uploaded document landed 0600 regardless of `umask` — unreadable by other
  users or a served corpus process running as a different account. The temp
  file is now `fchmod`ed to `0o666 & ~umask` before the rename. Reading the
  umask means temporarily setting it to 0, which is process-global and therefore
  unsafe with the worker threads uploads run on: two concurrent uploads could
  each see the other's 0 and restore it, leaving the process with no umask at
  all. The read/restore pair now runs under a lock. The upload manifest is
  internal state and stays 0600 (issue #68).
- **Atomic writes now fsync the directory (and the FAISS temp file).** Both
  atomic writers ended at `os.replace` with no directory fsync, and
  `_atomic_write_faiss` never fsynced its temp file at all, so a power loss
  could leave a rename pointing at unwritten blocks or lose the new directory
  entry. `_fsync_dir()` opens the parent read-only and fsyncs it after both
  replaces, the FAISS temp path is reopened and fsynced before the replace, and
  an unsupported directory fsync (`OSError`/`AttributeError`) is swallowed so
  the write still succeeds (issue #68).
- **Invalid corpus names are rejected before they reach the filesystem.** A
  corpus name becomes the `data_dir/corpora/<name>` path component and the
  `<name>:<chunk_id>` stable-ID prefix, but nothing checked it: `../../x`
  escaped the data directory and `:` corrupted ID parsing. `type_errors()` now
  rejects an empty name, `/`, `\`, NUL, `:` and the names `.`/`..` (so
  `config validate` reports them), and `CorpusIndex.__init__` repeats the check
  with a `ValueError` naming the corpus so a hand-built config cannot escape.
  Leading dots and other punctuation remain valid — there is no allowlist
  (issue #68).
- **Symlinked files are no longer indexed.** `_scan_files()` skipped excluded
  directories but returned every matching file, including symlinks, so a link
  placed in a corpus could make content from outside the corpus searchable.
  File symlinks are now skipped with a debug log and counted in a per-run tally;
  directory symlinks were already not followed by `os.walk` (issue #68).
- **`search_section` no longer returns fewer than `top_k` because of stale
  files.** It sliced the ranked positions to `top_k` before dropping chunks
  whose source file had been deleted, so each stale candidate silently shrank
  the result set; six candidates of which three were stale returned two hits for
  `top_k=5`. It now walks the whole ranked list and stops once `top_k` valid
  hits are collected, the same shape `search()` uses (issue #68).
- **ToC root no longer double-counts chunks.** The root node was seeded with
  `len(doc_chunks)` and then incremented again for every chunk whose heading
  path resolved back to it, so a document of three top-level chunks reported
  six. The root now starts at zero and every node is incremented on the way
  down, so a node's `chunk_count` is its whole subtree and the root equals the
  sum of its children (issue #68).
- **Answerable replay now verifies the delivery record, not only the
  verdicts.** The judge cache entry stores the walk's `delivery` block (the
  delivered `{ordinal, text}` context, chunk ids, characters and stop), and
  `replay_answerable_report` recomputes `context_sha256`, `delivered_chars` and
  the stop/missing invariants from it, rebuilds both stage requests and requires
  their hashes and cache keys to match. A shortened chunk list, a fabricated
  stop or a zeroed hash no longer replays. Replay is a consistency check over
  an unsigned cache, not an attestation of model authorship, and the answerable
  README now says so. After review the one affected dense `context_sufficient`
  verdict was re-asked and recorded from the model (the sentence it asks about
  is in the first over-budget chunk; the answerable rate is unchanged), so the
  report carries no hand-edited verdict and no amendments block.
- **The checked-in answerable report is only replaced on an explicit
  re-record.** `--force` is required for `--answerable-json` to write the
  tracked default `benchmarks/answerable/report.json`, and `--force` never
  applies to `--json`: a retrieval payload cannot replace the report at all.
  `--judge-cache-readonly` writes no report; `--json`/`--answerable-json` are
  rejected when they alias an input, the judge cache or each other; and report
  writes go through temp + `fsync` + `os.replace` so a crash cannot truncate
  the artifact.
- **`Searcher.search_bm25` silently omitted a requested corpus with no BM25
  index** and returned the other corpora's hits with no error. It now fails
  closed: an error names every requested corpus that has no BM25 index, and no
  partial results are returned, so "corpus b never ran" is no longer
  indistinguishable from "corpus b had no matches". `corpora=None` (every
  configured corpus) follows the same rule. The eval-harness preflight uses the
  same `CorpusIndex.has_bm25_index` predicate, so a retriever loaded from disk
  counts as indexed even though the in-memory corpus texts it was built from
  are not restored on load.
- **Duplicate names in `corpora` were searched once per occurrence**
  (20 duplicates = 20× the dense+BM25 cost); they are now deduped before
  lookup. An explicit `corpora=[]` fell through to *all* corpora (falsy
  check); it now returns an empty success before any lookup. `section_filter`
  was lower-cased per chunk inside the matcher (O(chunks)); it is now computed
  once per request. `search_bm25` follows the same `corpora` rules (dedupe,
  `[]` = empty success) as `search`.
- **`section_filter` is capped at 4096 characters**
  (`MAX_SECTION_FILTER_LENGTH` in `search.py`); longer values are rejected
  before any corpus access — it is a section ID or heading prefix, not prose.
  The `search` tool schema now documents this and sets `maxLength`.
- **`section_filter` was not type-checked, so a non-string crashed or silently
  widened the search.** An `int`/`bool` raised `TypeError: object of type 'int'
  has no len()` out of `Searcher.search` (surfacing over MCP as that raw
  interpreter message), and a falsy non-string (`[]`, `{}`, `()`) or `""` fell
  through the truthiness check to an unfiltered dense search. Both are now
  rejected before any corpus access with `section_filter must be a string, got
  <type>` or `section_filter must not be empty`. `None` still means "no
  filter".
- **Host validation on every route.** `POST /mcp`, the SSE routes and the
  custom routes (`/health`, `/tools`, `/download`, `DELETE /documents`) all
  answer `421` to a `Host` header outside the allowlist, through one
  middleware applying the SDK's own matcher, checked before auth and before
  origin. Previously only the routes the SDK builds itself checked the Host
  header, so the custom routes answered any host on a wildcard bind.
- **Wildcard bind no longer loopback-only.** A `0.0.0.0` / `::` bind now
  derives the host's own interface addresses into the Host allowlist (logged
  at startup with a warning naming them) instead of accepting only loopback
  Host headers on the SDK routes; `::1` is no longer misread as a wildcard
  bind.
- **`serve` exits with a clean `Error:` line, not a traceback, when
  `server.allowed_hosts` contains a `*` that is not a trailing `:*`, or an
  entry carrying a scheme** — the same pre-construction pass that already
  validated `server.allowed_origins`.
- **Chunk overlap is carried from the immediately previous chunk only, at the
  head.** Overlap no longer compounds across successive splits, and the carried
  prefix can no longer land anywhere but the start of the next chunk.
- **`index` tool per-file errors no longer expose absolute paths or raw
  exception text.**
- **Config validation catches more bad values:** wrong element types in
  `upload.allow`, a boolean `embedding.dimensions`, and a near-maximum
  `chunking.overlap`.
- **A cross-block bare section label and its title now emit one heading.**
  `pending_label` is document-scoped, so `"5"` followed by `"Managing Security"`
  in the next block becomes `## 5 Managing Security` instead of two headings.
  The title may be the same size or up to 6 pt smaller (the Oracle FCCS
  30 pt/24 pt chapter layout); a larger or much smaller heading, a second bare
  label, or a heading on the next page is not merged.

## [0.6.1] — 2026-11-23

### Changed

- **Malformed or empty uploads are now refused instead of silently saved.**
  The MCP `upload` tool decodes its base64 payload strictly: content with
  characters outside the base64 alphabet is rejected as invalid base64
  instead of being silently truncated, and empty or whitespace-only content
  is refused by the shared upload core (so `guaipeca upload` refuses empty
  and whitespace-only files the same way). A refused upload writes nothing —
  no file, no temp file, no manifest entry — so the delete-then-upload
  workflow can no longer replace a real document with an empty one.
- **Overwriting and deleting files the server did not upload is now refused.**
  The `upload` and `delete` tools (and the `upload`/`delete`/
  `DELETE /documents` endpoints) track every server-uploaded file in a
  per-corpus manifest (`uploaded.json` in the corpus directory). Uploading
  over an existing filename is now refused unless the server uploaded that
  file itself or the corpus sets `upload.replace: {<corpus>: true}` in the
  config; deleting a file is refused unless it is tracked in the manifest,
  has an allowed extension, and is not a reserved name (`uploaded.json`,
  `.guaipeca*`, `*.tmp`). Deleting a tracked file whose content was edited
  outside the API is refused as drift. The delete-then-upload cycle still
  works: deleting removes the manifest entry, freeing the name for the
  replacement. Two new commands/tools inspect and repair the manifest:
  `guaipeca uploads-status --corpus C [--json]` (MCP `uploads_status`)
  reports tracked, drifted, orphan and missing files, and
  `guaipeca uploads-prune --corpus C [--apply] [--json]` (MCP
  `uploads_prune`) removes stale manifest entries (dry run without
  `--apply`; never deletes files).
- **A public bind without auth is refused, not warned about.** Binding
  `server.host` to anything other than loopback (`0.0.0.0`, `::`, a LAN address,
  a hostname) while no `server.auth_token` is configured now raises at startup
  instead of logging a warning and serving. Every route was reachable — read
  via `/download`, write and delete via the `upload`/`delete` tools — by any
  client that could route to the host (#53). There is no override flag; set a
  token, or keep the bind on `127.0.0.1`. The default bind was already
  `127.0.0.1`, so only configurations that opt into a wider bind are affected.
- **The container token comes from the environment.** `config/guaipeca.container.yaml`
  binds `0.0.0.0` for port mapping, which requires auth, so the token is supplied
  as `GUAIPECA_AUTH_TOKEN` rather than written into the config file. The sample
  carries no token key at all — a placeholder that works as a real credential is
  worse than none, because it looks configured — and `docker-compose.yml`
  declares the variable as required, so compose refuses to start with a message
  naming it. The README quick start exports a generated token before starting.

### Fixed

- **MCP `search` arguments are validated, and tool exceptions no longer leak
  to clients.** A numeric string for `top_k` (e.g. `"5"`) is coerced to an
  integer and out-of-range values are clamped to 1..200; a non-numeric value
  is rejected with an error naming `top_k` instead of raising a `TypeError`
  out of the handler. A bare string for `corpora` is wrapped in a one-element
  list (it was previously iterated character by character, searching
  one-character "corpora"), and non-string list entries are rejected with an
  error naming `corpora`. `return_mode` must be `chunks`, `documents` or
  `auto`; anything else is rejected with an error naming `return_mode`. The
  tool schema now advertises the constraints (`maximum`, `maxItems`, `enum`).
  Any exception raised by the searcher or the upload adapters is logged with
  the full traceback server-side and returned to the client as a sanitised
  error result — no absolute paths, no exception class name — instead of the
  raw exception (#55).
- **CORS preflights advertise only the methods each route actually serves.**
  The preflight answered every path with a hardcoded `GET, POST, DELETE,
  OPTIONS`, inviting cross-origin requests that the route would then 405
  (`/health` and `/tools` serve GET only, `/documents` DELETE only, `/sse` GET
  only). The list now comes from the app's route table (#73).
- **A `*` in `server.allowed_origins` is a clean startup error, not a
  traceback.** The wildcard guard raised `ValueError` but nothing caught it, so
  `guaipeca serve` printed a raw traceback. The CLI now validates the allowlist
  before constructing the server (same pre-construction pass as the public-bind
  refusal) and `serve()` catches it for direct callers: the operator gets
  `Error: server.allowed_origins entry ... contains '*'` on stderr and exit 1
  (#74).
- **A preflight for a path the app does not serve no longer claims success.**
  The middleware answered every `OPTIONS` with a blanket `204`, telling the
  browser to proceed with a request that would 404. Unknown paths are now
  delegated to the app, so the preflight gets the same 404 the real request
  would (#75).
- **`Access-Control-Allow-Origin` echoes the matched allowlist entry, not the
  raw request origin.** A request origin with a trailing slash
  (`https://ui.example.com/`) matched the allowlist but was echoed verbatim,
  so the browser saw an ACAO value it did not send and refused the response.
  The header now carries the allowlist entry, normalised to no trailing slash;
  with no allowlist the request origin is echoed as before (#76).
- **Malformed `Origin` headers are rejected before anything is echoed.**
  An Origin containing control bytes (below 0x21 or 0x7F) or longer than 2048
  bytes is answered `400` instead of being matched and echoed — a hand-built
  request could no longer smuggle header bytes into an echoed
  `Access-Control-Allow-Origin` (#77).
- **The response carries one `Vary: Origin` header, not two.** When the inner
  app sent its own `Vary` (e.g. `Accept-Encoding`), the middleware appended a
  second `Vary` header instead of combining. The values are now merged into a
  single header, and the inner app's value is preserved (#78).
- **A modified file no longer leaves stale chunks in the index.** Incremental
  reindexing overwrote a file's stored hash before computing the set of
  deleted files, so a file whose content changed was never cleaned up: its old
  chunks stayed in the index and in FAISS while the new chunks were appended on
  top. The index grew on every edit, superseded content stayed retrievable,
  and one chunk ID could sit at more than one FAISS position. A changed file is
  now treated like a deleted file for cleanup, and any deletion or change
  triggers a full rebuild of the FAISS index from the surviving chunks, so
  reindexing after an edit returns only the current content (#62).
- **A corpus with chunks but zero FAISS vectors is no longer reported as
  "No indexed content found".** The search-time guard counted only the FAISS
  vector count; a populated BM25 index now also counts as indexed content.
- **`config/guaipeca.yaml` and README no longer describe `0.0.0.0` as a plain
  "network access" toggle.** Both now state that it requires auth and that the
  server refuses to start otherwise.

## [0.6.0] — 2026-11-20

Fixes and hardening since 0.5.0. No breaking changes.

### Added

- **`guaipeca --version`.** Prints the bare package version, the same string
  `/health` and the MCP `initialize` response report, and exits 0. Previously
  the flag did not exist, so a shell check of a deployed host had no CLI
  surface at all (#45).
- **Container images are tagged by version.** `ghcr.io/.../guaipeca:<version>`
  joins `latest` and the short sha, so an image can be pinned to a release
  rather than looked up by commit (#45).

### Changed

- **Faster CLI startup.** `numpy` was imported at module scope by
  `embedding.py` and `index.py`, so every command — including `status`,
  `--help` and `list-documents`, which never compute an array — paid for it.
  On this Pi 5 `import guaipeca.mcp_server` drops from ~950ms to ~72ms; the
  figure is host-specific, the direction is not. `fastembed` and `bm25s` were
  already deferred. Commands that embed or search now pay that import on their
  first call instead of at startup — the cost moves, it does not vanish. In a
  broken install (numpy missing or ABI-mismatched) the failure therefore
  surfaces at first use rather than at startup (#32).
- **A `v*` tag must match the declared version.** CI now runs
  `tools/release_check.py` on tag builds and fails when `v0.6.1` is pushed on a
  tree declaring `0.6.0`. The two version files were already checked against
  each other; the release tag was not (#45).

### Fixed

- **A Bearer token containing non-ASCII characters returned 500, not 401.**
  `hmac.compare_digest` raised `TypeError` on str input, so every authenticated
  route errored instead of refusing. Both Bearer paths now compare bytes,
  keeping the comparison constant-time (fail closed) (#41).
- **A legitimately configured non-ASCII secret rejected every real client.**
  Re-encoding starlette's latin-1-decoded header as UTF-8 double-encoded it; the
  presented token is now re-encoded with latin-1 so the compare is against the
  actual wire bytes (#41).
- **A secret containing lone surrogates (non-UTF-8 locale) was a 500 on every
  authenticated route.** The token is now encoded once at construction, and a
  secret that cannot be encoded fails closed (#41).
- **Two threads could each build an embedding model.** The lazy `model` property
  had no lock, so concurrent first use constructed two ONNX sessions. Now
  thread-safe and fail-fast (#31).
- **A fresh clone silently indexed nothing.** Copying the sample config to a
  missing `~/.guaipeca/` fell back to the bundled sample, whose corpora point at
  `/path/to/your/docs`, and `index` printed `Files indexed: 0` with exit 0. Three
  guards now distinguish an unedited sample (exit 2), a nonexistent corpus path
  (exit 1) and a genuinely empty folder (warning, exit 0) (#33).

### Removed

- Dead code left by the MCP SDK migration: an uncalled `_cors_origin` duplicating
  the origin policy, a docstring promising a check the body never performed, and
  references to functions deleted with the hand-rolled server (#38).

### Notes

- **Reporting a version is not the same as running it.** An installed copy keeps
  executing its old code until it is reinstalled and the service restarted —
  `sudo systemctl restart guaipeca`. `/health` will report the version of the
  binary it is actually running, not the newest release (#45).

## [0.5.0] — MCP SDK migration

The MCP transport layer now runs on the official [`mcp`](https://pypi.org/project/mcp/)
Python SDK instead of a hand-written JSON-RPC/HTTP implementation.

### Breaking

- **BM25 no longer returns zero-score padding.** `bm25s` is asked for `top_k * 3` rows regardless
  of relevance, so non-matches arrived with score `0.0` and were fused as if they were weak hits.
  They are now dropped. Ranking of real hits is unchanged (the sparse list is already
  rank-ordered); only padding disappears.
- **Index lock failures no longer fail open.** The lock file is opened without truncation, and a
  failure to open it now refuses the index run instead of proceeding unlocked. Contention keeps
  the existing "indexing in progress" message. Platforms with no locking primitive still index
  with a warning.
- **The legacy SSE transport is deprecated, not removed.** `GET /sse` and
  `POST /messages` are still served, but `POST /mcp` (Streamable HTTP) is the
  preferred transport and upstream has deprecated SSE. The server says so
  wherever a client can see it: `initialize` instructions, the `/tools`
  response, and a `Deprecation: true` + `Link: </mcp>` header on the SSE
  stream. Expect removal in a future release.
- **`transport: "sse"` is rejected** by config validation. Valid values are
  `stdio`, `http`, and `both`.
- **`GET /mcp` / `DELETE /mcp` behaviour is now the SDK's**, not ours. Responses
  keep their shape, but the routing decisions (405, 404 on an unknown session)
  come from the SDK's session manager.
- **Protocol version negotiation errors are visible on the modern era.** A
  2026-07-28 request carrying an unsupported `protocolVersion` now gets JSON-RPC
  `-32022` ("Unsupported protocol version") listing the versions the server
  supports, instead of the previous silent downgrade. On the legacy handshake
  the server still selects a version it supports and returns 200, which is what
  that revision specifies.

### Added

- **Relevance floor for search (`max_distance`).** Dense hits below the floor are dropped, so an
  off-topic query can return an empty result set instead of the least-bad chunk. Configurable per
  corpus and globally, plus `--max-distance` on the CLI. Distance is `1 - cosine similarity`, so
  lower is stricter. BM25-only hits are never filtered (they have no dense score, and exact-token
  matches are often low-similarity and high-value). An all-filtered search is a success with
  `results: []` and a `filtered_by_distance` count, not an error. **No default is shipped** — the
  value depends on corpus and model; measure with `tools/eval_retrieval.py --calibrate`.
- **Results report `distance`** (`1 - raw_score`) on dense hits, `null` for BM25-only hits.
- **`status` reports the active relevance floor**, so an empty result can be attributed to
  filtering rather than a failed index.
- **Both protocol eras on one endpoint.** `POST /mcp` serves the handshake era
  (`2025-11-25` and earlier) and the stateless era (`2026-07-28`) from the same
  port, dispatching on how the client opens.
- **`server.max_body_size` is enforced by the SDK** and configured from your
  existing config key rather than a hardcoded constant.
- Origin / DNS-rebinding validation is now `TransportSecuritySettings`, driven by
  `server.allowed_origins` with the same policy as before (no `Origin` allowed;
  loopback only by default; an explicit allowlist replaces that).

### Changed

- **HTTP is served by uvicorn.** Graceful shutdown is uvicorn's; the
  `os._exit(0)` workaround is gone. Verified: `SIGTERM` exits in ~0.2s for both
  `http` and `both`, with stdin held open.
- `mcp_server.py` dropped ~730 lines of hand-rolled transport code (1578 → 850).
- Blocking retrieval runs on a worker thread via `anyio.to_thread`, so a long
  search does not stall the event loop. Guarded by a test that fails if any SDK
  handler is a bare blocking `def`.

### Fixed

- **CORS response headers.** The SDK validates `Origin` but emits no
  `Access-Control-Allow-Origin`, so a browser client would pass the origin check
  and then have its response withheld. A small ASGI middleware restores the
  previous behaviour (echo a validated origin; `*` without auth, `null` with).
- **Auth wiring.** `token_verifier` alone does not work with the SDK's
  `streamable_http_app`: it wraps the route in auth middleware without installing
  the backend that validates tokens, so every request 401s. Auth now passes both
  `auth=AuthSettings(...)` and `token_verifier`.

### Removed

- Hand-rolled `ThreadingHTTPServer` transport, session registry, and message
  queues.
- `tests/test_streamable_http.py` and `tests/test_origin_validation.py` as
  active suites. Their still-relevant assertions were **ported** to
  `tests/test_mcp_sdk_http.py`; the rest were dropped with a stated reason
  (`/sse` removal, uvicorn owning HTTP parsing). Both files remain, skipped, so
  the mapping is auditable rather than implied.

### Notes

- **`mcp` is pinned to `==2.3.0` in `pyproject.toml`, not given a range.** The SSE
  transport reaches through `MCPServer._lowlevel_server`, which is private API
  with no public equivalent (issue #25). `MCPServer` has no `__slots__`, so on a
  release that renamed that attribute our assignment would still succeed —
  `sse_app()` would then drive the SDK's own empty server and `/sse` would serve
  **zero tools**, with no exception and no log line. A range would let a rebuild
  pull such a release in. Bump the pin deliberately: change the line, run the
  suite, and the runtime guard in `_build_sse_app` plus its tests will report a
  moved hook immediately.
- `both` still means "stdio when launched as a subprocess, HTTP when launched as
  a daemon" — it does not run two listeners, because the SDK runs one server per
  transport.
- The embedding model is still warmed eagerly at construction; see issue #24 for
  lazy warmup.
