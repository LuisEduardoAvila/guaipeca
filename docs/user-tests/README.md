# User-test procedures — Guaipeca

Black-box procedures written from the point of view of a person installing and running Guaipeca. Each
file is a self-contained checklist: copy/pasteable commands, the exact observable that means PASS, the
signals that mean FAIL, and what to clean up afterwards. They are Markdown procedures; their executable
form lives in [`tests/user/`](../../tests/user/) and runs through `tests/user/run.sh`.

**Not every procedure is automated yet.** The Status column below is authoritative.

Every flag, port, path and endpoint cited here was checked against `README.md`, `config/`, `Dockerfile`,
`docker-compose.yml`, `pyproject.toml`, `src/guaipeca/cli.py`, `src/guaipeca/mcp_sdk/http.py`,
`src/guaipeca/ui/` and the tests under `tests/`. Where something could not be verified from source, the
procedure says so in an **Assumptions** section rather than inventing a flag.

## Index

| ID | Procedure | Status | What a PASS proves | Main evidence sources |
|---|---|---|---|---|
| [P1](P1-fresh-install.md) | Fresh install from a clean environment | **script** | `pip install` works, `--version` is bare, the unedited sample config is refused with exit 2, a real corpus indexes with exit 0, model download + `~/.guaipeca` creation work | [Quick Start](../../README.md#quick-start) (incl. the PEP 668 note); [CLI.md](../CLI.md); cli.py `_is_unedited_sample`, `cmd_index`, `cmd_check_model`; config/guaipeca.yaml |
| [P2](P2-index-search.md) | Index then search (README happy path) | **script** | `guaipeca index` then `guaipeca search "..."` returns cited chunks; incremental re-index skips unchanged files | [Quick Start](../../README.md#quick-start) (index/search steps), [Incremental indexing](../../README.md#features), [CLI.md](../CLI.md) (command list and output contract); cli.py `cmd_search`; search.py `Searcher.search`, `search_bm25` |
| [P3](P3-serve-mcp.md) | Serve over HTTP; MCP client search | **script** | `serve --transport http --port 8090` listens, `GET /health` → 200, `POST /mcp` handshake + `tools/call search` returns a real result | [CLI.md](../CLI.md) (`serve` flags), [HTTP endpoints](../security.md#operator-checklist); mcp_sdk/http.py `build_app`, `_health`, `_tools`; tests/test_mcp_sdk_http.py |
| [P4](P4-docker-healthcheck.md) | Docker build, compose health, volume persistence | **spec only** | The real Dockerfile builds, compose starts, `HEALTHCHECK` reaches `healthy`, `/data` keeps the index across restart | Dockerfile; docker-compose.yml; docker-healthcheck.py; docs/container-deployment.md |
| [P5](P5-upgrade-existing-index.md) | Upgrade over an index from a previous release | **spec only** | A v0.6.0 data dir either serves on the current binary or fails loudly — never silent empty results | index.py `CorpusIndex` load path, `_load_bm25`; CHANGELOG 0.6.1/0.6.0 |
| [P6](P6-web-ui-auth.md) | Browser UI login, rejection, session | **spec only** | `guaipeca ui` gated by token, wrong token 401, correct token 303 + `guaipeca_ui_session` HttpOnly/SameSite cookie that survives reload, logout revokes | [Browser UI](../browser-ui.md); ui/app.py `login_submit`, `logout`; ui/security.py:21,223-243; config.py `effective_ui_auth_token` |
| [P7](P7-auth-rejection.md) | Auth required everywhere; exposure + origin guards | **spec only** | Missing/wrong token → 401 on every endpoint (incl. `/sse`, `/messages`); `0.0.0.0` without token refused at startup with exit 1 and no traceback; evil `Origin` → 403 before auth | [Security operations](../security.md); mcp_sdk/http.py `_check_bind_exposure`, `_guard_asgi`, `_CorsMiddleware`; tests/test_bind_exposure.py, test_mcp_sdk_http.py, test_cors_cluster.py |
| P8 (script) | Upload over MCP HTTP | **script** | `tools/call upload` stores bytes in an `upload.allow` corpus, auto-index makes the new text searchable, `DELETE /documents` removes the hit while a control search still answers | mcp_server.py `upload`; mcp_sdk/http.py `/documents`; tests/user/p8_upload_e2e.sh |
| P9 (script) | `guaipeca ui` public-bind refusal | **script** | `ui.host: 0.0.0.0` with no token exits 1 as a real process, stderr names the remedies, no traceback, nothing left listening; a token or loopback binds normally | ui/app.py; cli.py `cmd_ui`; tests/user/p9_ui_bind_refusal.sh |
| [P10](P10-atomic-publish-during-refresh.md) | Search while a refresh publishes a new generation | **spec only** (executable form to be `tests/user/p10_atomic_publish.sh`, run via `tests/user/run.sh P10 --rebuild`) | A long-running `serve --transport http` process answers every `search`/`status` read as wholly the previous or wholly the newly published generation during a concurrent `guaipeca index` of the same corpus — never a mixed chunk/BM25/vector set, never “No indexed content found” or a missing BM25 half — and serves the new corpus without a restart | [Atomic index publish design](../atomic-index-publish-design.md); layout.py `read_pointer`, `write_pointer`; index.py `_load_unlocked`, `_load_generation`, `refresh_if_changed`, `stats`; search.py `Searcher.search`, `refresh_if_changed`; mcp_server.py `_FRESHNESS_TOOLS`; mcp_sdk/http.py `/health`, `/mcp` |

## Suggested order

P1 → P2 → P3 → P6 → P7 are cheap and run on one host with a small corpus. P4 needs Docker and a ~700 MB
build; P5 needs the previous release installed in a second venv. P3 and P7 can share the same data dir
from P2.

## Evidence gaps and assumptions (summary)

These are the items a reviewer should treat as **unverified by source** and confirm on first run:

1. **`/tools` response shape** (P3) — `{"tools": [...], "transports": {"preferred": ...}}` is read from
   `mcp_sdk/http.py:887-912`, but no end-to-end test hits it over a socket.
2. **Wildcard-bind startup log wording** (P7 step 7) — informational only; the real contract is
   "starts + token required + reachable".
3. **`GET /search` query parameter name** (P6) — README lists the route but not the parameter; that step
   is best-effort and a `400` there is a docs gap, not a FAIL.
4. **Index schema version** (P5) — no `schema_version` constant exists in `src/guaipeca/index.py`; "fails
   loudly" is asserted as an observable contract (non-zero exit + message), not a specific error string.
5. **`~/.guaipeca/data` creation** (P1) — `CorpusIndex.__init__` creates it (`index.py:194`); the
   procedure asserts it exists after a successful index and treats an early `FileNotFoundError` as a
   defect.
6. **`guaipeca config get server.auth_token`** — verified masked (`config_cli.py:232-235`); the earlier
   expectation that it would print in clear was wrong and has been corrected.
7. **Docker / previous-release availability** — P4 and P5 assume Docker and either the `v0.6.0` tag or a
   peer-produced old data dir. If unavailable, report the procedure as **unverified**, not FAILED.

## Current expected failures

None. P1's `unedited sample config is refused with exit 2` assertion **passes** as of the #183 fix: an
installed package now recognises the sample config without a `config/` directory to compare against,
so the guard exits 2 as designed. The sample is still carried as
`tests/user/fixtures/sample-config.yaml` so this assertion runs instead of skipping. If it ever fails
again, that is the defect — do not weaken the assertion to get green.

Everything else (P2, P3, P8, P9) passes.

## Rules for running these

- Reproduce, don't trust a report. Run the command; record the exit code and the exact line.
- One FAIL = a defect with a minimal reproduction: command, expected, actual, severity.
- A warning with exit 0 is not a failure unless this file says so.
- Keep the shared config (`~/.guaipeca/guaipeca.yaml`) untouched when a procedure needs a variant — copy it
  to a `pN-*.yaml` file first.
- Do not change production code or `tests/` while running these procedures; if a procedure needs a
  code change to pass, that is itself the finding.
