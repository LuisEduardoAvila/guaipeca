# Security operations

How to expose Guaipeca safely: binding, authentication, origin and Host validation, and the
HTTP endpoint list. This page is the operator's checklist. The trust model — which deployment
shapes are supported and which are not — is a separate document,
[`deployment-security-posture.md`](deployment-security-posture.md). The README carries the one
rule that matters before anything else: a non-loopback bind
[requires `auth_token`](../README.md#security).

## Operator checklist

- **Default binding:** The HTTP server binds to `127.0.0.1` (localhost) by default.
  Change `host: 0.0.0.0` in config only if you need network access.
  `server.host` also accepts an IPv6 literal or a host name: `::1` (IPv6
  loopback) and a concrete address such as `2001:db8::1` (or `::`, the IPv6
  wildcard) all start, are probed on the address family the name resolves
  to, and appear bracketed in the startup lines (`http://[::1]:8090`) and
  in the auth issuer/resource URLs. Those URLs carry the port the server
  actually bound — the configured `server.port`, or the next free port when
  it is busy — not the value in the file.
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
  [network-access-design.md](network-access-design.md) for the trust-class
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
  origins are accepted, over `http` or `https`, any port:
  `localhost`, `127.0.0.1`, `[::1]`, and the two loopback aliases
  `ip6-localhost` and `ip6-loopback` that a standard `/etc/hosts` maps to
  `::1` — each in its port and portless spelling, e.g. `http://localhost:8090`
  and `http://ip6-localhost:8090`. Requests with **no** `Origin` header (curl,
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
  falls back to `server.auth_token`. See [Browser UI](browser-ui.md).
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
  automatically, bracketed when it is an IPv6 literal: a `server.host:
  2001:db8::1` bind adds `[2001:db8::1]` and `[2001:db8::1]:*`, and a
  `server.host: ::1` bind adds nothing because `[::1]` and `[::1]:*` are
  already loopback; a wildcard bind has no Host form. "Loopback" here is the
  same set the Origin default uses — `localhost`, `127.0.0.1`, `[::1]`,
  `ip6-localhost`, `ip6-loopback` — and the server logs the resolved list at
  startup (`Host allowlist for DNS-rebinding protection: …`), so read it there
  rather than deriving it by hand. A non-empty list is
  added on top of those and, on a wildcard bind, replaces the derived
  interface addresses (an empty list is treated as unset). A bracketed
  IPv6 `Host` header is accepted — `Host: [2001:db8::1]` and
  `Host: [2001:db8::1]:8090` — while the bare form (`Host: 2001:db8::1`,
  `Host: 2001:db8::1:8090`) is refused with `421`, because no client spells
  an IPv6 authority that way. Entries are
  exact and case-sensitive — the SDK compares the raw header bytes, so
  only a trailing `:*` is a wildcard; any other `*`, or a known scheme
  word with a non-numeric tail, is rejected at startup with a message
  naming the entry. The same check rejects a path, an empty port,
  a port combined with `:*` (`host:8090:*`), and an unbracketed IPv6
  literal; write an IPv6 entry in brackets (`[addr]` or `[addr]:port`),
  which is the form a `Host` header carries. A known scheme word followed
  by digits is a legal `host:port` and is accepted (`https:8090`), and an
  unknown `word:word` such as `smtp:example.com` is accepted verbatim. The
  derived set is a startup snapshot: a new DHCP/VPN address needs a restart
  or an explicit entry.

  **Where those interface addresses come from.** `psutil` is not a core
  dependency: four extras name it (`all`, `monitor`, `monitoring`, `dev`), and
  a plain install currently obtains it transitively through `pymupdf`, the PDF
  dependency. That is not a contract: a `pymupdf` release that stops requiring
  `psutil` takes it away again. Without an importable `psutil` the derivation
  falls back to `socket.getaddrinfo(socket.gethostname(), None)`, and Debian
  and Ubuntu's default `/etc/hosts` maps the hostname to `127.0.1.1`, so the
  derived set is loopback only, and on a wildcard bind any `Host` outside the
  allowlist gets `421`: every client on the network, unless
  `server.allowed_origins` names the host it sends. Startup now says which of
  the two happened and names `server.allowed_hosts` and
  `server.allowed_origins` as the escape hatches; a `psutil` import that fails
  with anything other than "not installed" is logged and treated the same way
  rather than aborting startup.

  The spelling matters: a bare `addr` entry matches only a portless `Host`,
  while `addr:*` matches `Host: addr:port` — and an IPv6 entry is bracketed
  (`[addr]:*`), the form a `Host` header carries. List both forms to accept
  both.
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
