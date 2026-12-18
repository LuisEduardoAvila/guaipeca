# Browser UI

`guaipeca ui` starts a separate, read-only web app: browse corpora and documents, read the
converted text, and search from a browser. It reuses the same `Searcher` and `manifest_status`
code as the CLI and MCP tools; no upload, delete or adopt action is reachable from the
browser. It is optional — the MCP server and the CLI do not need it.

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
`guaipeca ui` on the host, or install the separate `guaipeca-ui` unit in
[`systemd-service.md`](systemd-service.md#browser-ui-service).
