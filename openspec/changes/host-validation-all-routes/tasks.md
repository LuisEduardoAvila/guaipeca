# Tasks: Host validation on every route

Issue: [#59](https://github.com/LuisEduardoAvila/guaipeca/issues/59) — Host validation
is applied to the wrong routes and inverted on a wildcard bind.

Anchors are on `origin/main` at `044242e`. Every task is done when the observable
behaviour holds and the named test fails without the change.

Design gate: `BUILD AS DESIGNED` on the changed fork — explicit `server.allowed_hosts`
plus interface derivation as the no-config default, warning instead of a startup
refusal, one settings object, the SDK's own matcher, and `_guard_asgi`.

Sanitisation: committed text uses only `192.168.x.y`, `192.168.x.0/16`,
`100.x.y.z`, `2001:db8::5`, `evil.example`, `guaipeca.example.com`. Never commit a
real LAN/tailnet address from the issue body or a test host.

## Phase 1 — One Host allowlist, one matcher

- [ ] 1.1 `src/guaipeca/config.py:194-206` — add
      `ServerConfig.allowed_hosts: list[str] | None = None` beside `allowed_origins`,
      commented as exact Host header values; a trailing `:*` matches any port; all
      other `*` is rejected at startup.
      Validate in `_validate_types` beside the `allowed_origins` check at `:483-489`:
      a list of strings or None, else `ValueError("server.allowed_hosts must be a
      list of strings or null, got: ...")`. `_build` carries the YAML key; no
      `from_yaml` change.
      Done: the key round-trips; a string or a non-string entry raises.
      Test: `tests/test_config.py::test_allowed_hosts_round_trip`,
      `::test_allowed_hosts_wrong_type_raises`; add the key to
      `_full_config_dict`'s server section.
- [ ] 1.2 `src/guaipeca/mcp_sdk/http.py:123-172` — add
      `_validate_allowed_hosts(allowed_hosts)`: strip entries; skip-and-warn on an
      empty entry (#79 precedent); `ValueError` naming the entry for a `*` that is
      not a trailing `:*` and for an entry carrying a scheme (`http://`/`https://`),
      which would never match a Host header. Do not lowercase: the SDK matches exact
      bytes.
      Done: each bad form raises a message naming the key and the entry.
      Test: `tests/test_host_validation.py::test_allowed_hosts_rejects_wildcards_cleanly`.
- [ ] 1.3 `src/guaipeca/mcp_sdk/http.py:192-221` — extend
      `_allowed_host_patterns(host, allowed_origins, allowed_hosts=None)`: loopback
      always (`_LOOPBACK_HOST_PATTERNS`); the non-wildcard bind host and `<bind>:*`;
      hostnames from `allowed_origins`; then, on a wildcard bind, either the explicit
      `allowed_hosts` entries or the host's own addresses. Add each derived address
      as `<ip>` and `<ip>:*` (`[v6]` and `[v6]:*` for IPv6). De-duplicate in order.
      Add `_is_wildcard_bind(host)` using `ipaddress.ip_address(host).is_unspecified`
      (False for a hostname) and use it here: the current
      `bind.startswith(("0.0.0.0", "::"))` at `:200` wrongly treats `::1` as a
      wildcard.
      Done: a wildcard bind yields `<ip>` and `<ip>:*` for each derived address and
      still the six loopback patterns; an explicit list replaces the derived set;
      `::1` adds the bind form and derives nothing.
      Test: `tests/test_host_validation.py::test_wildcard_bind_derives_interface_hosts`,
      `::test_ipv6_loopback_bind_is_not_a_wildcard`.
- [ ] 1.4 `src/guaipeca/mcp_sdk/http.py` — add
      `_interface_host_candidates() -> list[str]`: stdlib
      `socket.getaddrinfo(socket.gethostname(), None)`; when psutil is importable,
      also add `psutil.net_if_addrs()` addresses (precedent:
      `src/guaipeca/embedding.py:126-137`). Keep parseable IPs only; strip an IPv6
      `%zone` suffix. Best effort: catch `OSError`/`socket.gaierror`, return what
      was found, never raise at startup.
      Done: with getaddrinfo patched to a fixed set, the candidates are exactly that
      set; a `socket.gaierror` leaves the app buildable.
      Test: `::test_build_app_survives_interface_enumeration_failure`.
- [ ] 1.5 `src/guaipeca/mcp_sdk/http.py:224-231` — extend `_security_settings(host,
      allowed_origins, allowed_hosts=None)` to thread the new parameter through both
      call sites, and build **one** settings object in `build_app` that feeds the
      streamable-HTTP app, `_build_sse_app` and the outer middleware. `_build_sse_app`
      takes `transport_security: TransportSecuritySettings` instead of
      `host`/`allowed_origins`; update its call in
      `tests/test_mcp_sdk_tools.py:344-350`.
      Done: `/mcp`, `/sse`, `/messages` and every custom route see the same list.
      Test: `::test_host_middleware_matches_sdk_verdict` builds one app and compares
      the middleware's verdict with `TransportSecurityMiddleware(settings)._validate_host`.

## Phase 2 — Apply it to every route, with one bearer wrapper

- [ ] 2.1 `src/guaipeca/mcp_sdk/http.py:838-942` — add `_HostMiddleware(app, security)`
      and return `_HostMiddleware(_CorsMiddleware(...), security)` from `build_app`.
      Pass non-http/lifespan scopes through. Read the Host exactly as the SDK does
      (`Headers(scope).get("host")`, first header) and call
      `TransportSecurityMiddleware(security)._validate_host(host)`; on False answer
      `Response("Invalid Host header", status_code=421)` (byte-identical to `/mcp`).
      Guard the SDK-private method with `hasattr` and a loud `RuntimeError`, the
      `_lowlevel_server` pattern at `:571-585`. Host only: do not also run
      `validate_request`'s origin arm; `_CorsMiddleware` owns 403.
      Done: `/health`, `/tools`, `/download`, `DELETE /documents`, `/mcp/`, `/mcp`,
      `/sse` answer 421 for `Host: evil.example` and the expected status for loopback
      and an allowed LAN/configured host; a bad Host is 421 before auth and before
      origin.
      Test: `tests/test_host_validation.py::test_custom_routes_answer_421_on_disallowed_host`,
      `::test_host_matrix_on_tools`, `::test_host_matrix_on_mcp`,
      `::test_missing_host_header_is_421`,
      `::test_host_middleware_matches_sdk_verdict`.
- [ ] 2.2 `src/guaipeca/mcp_sdk/http.py:648-746,868-884` — build the four custom
      routes, then wrap each `route.app` with the existing
      `_guard_asgi(route.app, auth_token)` exactly as the SSE loop does at `:934-938`.
      Delete the four inline `_check_bearer` calls; `_health`/`_tools` stop
      recomputing the token from `_server_config`, and `_download`/
      `_delete_documents` stop taking it. `build_app` remains the only place the token
      is read (`:855`).
      Done: changing `config.server.auth_token` after `build_app` does not change the
      accepted token; all four routes still 401 without it.
      Test: `::test_bearer_wrapper_is_built_once_from_build_app`; existing
      `tests/test_mcp_sdk_http.py::test_health_requires_auth_when_configured`,
      `::test_delete_documents_requires_auth`.
- [ ] 2.3 `src/guaipeca/mcp_sdk/http.py:838-880` — on startup log the effective host
      allowlist once at INFO; on a wildcard bind log a WARNING naming the derived
      addresses and the escape hatch: a published/NAT address or a proxy hostname is
      invisible from inside the process (a bridge-mode container sees only its
      internal addresses) and must be listed in `server.allowed_hosts`. Never refuse
      to start: the documented container shape publishes on 127.0.0.1 while binding
      0.0.0.0 inside.
      Done: caplog shows the derived addresses and `server.allowed_hosts`; a
      loopback-only wildcard list still starts and serves loopback.
      Test: `::test_wildcard_bind_logs_derived_hosts`.
- [ ] 2.4 `src/guaipeca/cli.py:482-496` — in the existing pre-construction try block,
      call `_validate_allowed_hosts(config.server.allowed_hosts)` so `serve` exits 1
      with `Error:` and no traceback before the embedding model loads.
      Done: `allowed_hosts: ["*"]` exits 1 naming the key.
      Test: shape of `tests/test_cors_cluster.py::test_star_in_allowed_origins_is_a_clean_error`;
      add the analogous case to `tests/test_host_validation.py`.

## Phase 3 — Docs and sample config

- [ ] 3.1 `README.md` Security section (~:683) — document Host validation on every
      route, the wildcard-bind derived addresses, and `server.allowed_hosts` for
      hostnames, reverse proxies and a container's published address; only a trailing
      `:*` wildcard; loopback and the bind host stay allowed.
- [ ] 3.2 `docs/container-deployment.md` (~:254-278) and
      `docs/deployment-security-posture.md` — the tailnet publish example gains
      `allowed_hosts` for the published address, with the reason. Say that adding the
      key means editing the file.
- [ ] 3.3 `docs/network-access-design.md` and `docs/ARCHITECTURE.md:266,273` — record
      that Host validation covers every route through one middleware, and that
      `_check_bind_exposure` is unchanged.
- [ ] 3.4 `config/guaipeca.yaml:79-84` and `config/guaipeca.container.yaml:58-68` —
      commented `allowed_hosts` example that parses to the previous default.
- [ ] 3.5 `CHANGELOG.md` `[Unreleased]` — Fixed: Host validation on every route,
      wildcard bind no longer loopback-only; Added: `server.allowed_hosts`; migration
      note for a container published on a non-loopback address.

## Out of scope

- `allowed_origins` semantics (#37/#39/#76/#79).
- The bind-exposure policy (#53/#69); `_check_bind_exposure` is unchanged.
- TLS / tailscale cert (#69).
- `config validate|get|set` (#71/#115/#116/#129): not on `origin/main`; on rebase,
  `allowed_hosts` must be added to that branch's `CONFIG_SECTIONS`.
