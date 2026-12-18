# P7 — Auth is required on every endpoint; exposure and origin guards refuse

**ID:** P7
**Purpose:** With a token configured, every MCP and custom endpoint answers `401` for a missing or wrong
token; an unauthenticated public bind is refused at startup; and a disallowed `Origin` is rejected before
authentication.

## Preconditions

- Working index/config from P2 (`~/.guaipeca/guaipeca.yaml`, corpus `docs`).
- A copy of the config with the token set and the bind kept on loopback — do **not** edit the shared one:
  ```bash
  cp ~/.guaipeca/guaipeca.yaml ~/.guaipeca/p7-token.yaml
  guaipeca --config ~/.guaipeca/p7-token.yaml config set server.auth_token 'p7-secret-token-abc123'
  guaipeca --config ~/.guaipeca/p7-token.yaml config get server.auth_token
  ```
  Expected from `config set`: `server.auth_token = (set, value hidden)` (cli.py `cmd_config_set`, token
  branch). Expected from `config get`: `(set, value hidden)` **too** — verified in `config_cli.get_value`
  (src/guaipeca/config_cli.py:232-235): both `server.auth_token` and `ui.auth_token` are always masked,
  whether set or null (`null` only when unset). If `config get` prints the token in clear, that is a
  defect ([Configuration reference, Reading effective values](../configuration.md#reading-effective-values-with-guaipeca-config-get) / CHANGELOG 0.6.1 §"config get/set").
- Ports 8092 (token server) and 8093 (public-bind attempt) free.
- Unset any stray `GUAIPECA_AUTH_TOKEN` in the shell: `unset GUAIPECA_AUTH_TOKEN`.

## Steps

### 1. Start the token-protected server on loopback

```bash
guaipeca --config ~/.guaipeca/p7-token.yaml serve --transport http --port 8092 > /tmp/p7-serve.log 2>&1 &
PID=$!
sleep 8
ss -ltnp | grep :8092
```

### 2. Missing token on every endpoint → 401

```bash
for path in /health /tools /sse /mcp; do
  curl -sS -o /dev/null -w "$path %{http_code}\n" http://127.0.0.1:8092$path
done
curl -sS -o /dev/null -w "POST /mcp %{http_code}\n" -X POST \
  -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"ping"}' \
  http://127.0.0.1:8092/mcp
curl -sS -o /dev/null -w "POST /messages %{http_code}\n" -X POST \
  -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"ping"}' \
  http://127.0.0.1:8092/messages
curl -sS -o /dev/null -w "DELETE /documents %{http_code}\n" -X DELETE \
  'http://127.0.0.1:8092/documents?corpus=docs&filename=x.md'
curl -sS -o /dev/null -w "GET /download %{http_code}\n" \
  http://127.0.0.1:8092/download/docs/x.md
```

### 3. Wrong token → 401; correct token → 200

```bash
curl -sS -o /dev/null -w "health wrong-token %{http_code}\n" \
  -H 'Authorization: Bearer nope' http://127.0.0.1:8092/health
curl -sS -o /dev/null -w "health correct-token %{http_code}\n" \
  -H 'Authorization: Bearer p7-secret-token-abc123' http://127.0.0.1:8092/health
curl -sS -o /dev/null -w "tools correct-token %{http_code}\n" \
  -H 'Authorization: Bearer p7-secret-token-abc123' http://127.0.0.1:8092/tools
```

### 4. A disallowed Origin is rejected with 403 before auth

```bash
curl -sS -o /dev/null -w "evil origin, no token %{http_code}\n" \
  -H 'Origin: http://evil.example.com' http://127.0.0.1:8092/health
curl -sS -o /dev/null -w "evil origin, correct token %{http_code}\n" \
  -H 'Origin: http://evil.example.com' \
  -H 'Authorization: Bearer p7-secret-token-abc123' http://127.0.0.1:8092/health
curl -sS -o /dev/null -w "loopback origin, correct token %{http_code}\n" \
  -H 'Origin: http://127.0.0.1:8092' \
  -H 'Authorization: Bearer p7-secret-token-abc123' http://127.0.0.1:8092/health
```

### 5. CORS preflight

```bash
curl -sS -o /dev/null -w "OPTIONS /health (loopback origin) %{http_code}\n" -X OPTIONS \
  -H 'Origin: http://127.0.0.1:8092' -H 'Access-Control-Request-Method: GET' \
  http://127.0.0.1:8092/health
curl -sS -o /dev/null -w "OPTIONS /health (evil origin) %{http_code}\n" -X OPTIONS \
  -H 'Origin: http://evil.example.com' -H 'Access-Control-Request-Method: GET' \
  http://127.0.0.1:8092/health
```

### 6. Stop, then attempt an unauthenticated public bind

```bash
kill $PID; wait $PID 2>/dev/null

cp ~/.guaipeca/guaipeca.yaml ~/.guaipeca/p7-public.yaml
guaipeca --config ~/.guaipeca/p7-public.yaml config set server.host '0.0.0.0'
guaipeca --config ~/.guaipeca/p7-public.yaml config set server.port 8093
guaipeca --config ~/.guaipeca/p7-public.yaml serve --transport http; echo "EXIT=$?"
ss -ltnp | grep :8093 || echo "8093 not listening (good)"
```

### 7. Public bind WITH a token is allowed (control)

```bash
GUAIPECA_AUTH_TOKEN='p7-secret-token-abc123' \
  guaipeca --config ~/.guaipeca/p7-public.yaml serve --transport http > /tmp/p7-public.log 2>&1 &
PID2=$!
sleep 8
curl -sS -o /dev/null -w "public /health no token %{http_code}\n" http://127.0.0.1:8093/health
curl -sS -o /dev/null -w "public /health with token %{http_code}\n" \
  -H 'Authorization: Bearer p7-secret-token-abc123' http://127.0.0.1:8093/health
grep -i 'interface\|allowed host\|wildcard' /tmp/p7-public.log | head -5
kill $PID2; wait $PID2 2>/dev/null
```

### 8. Compose refuses to start without the token

```bash
cd /path/to/guaipeca
env -u GUAIPECA_AUTH_TOKEN docker compose config > /dev/null; echo "EXIT=$?"
```

### 9. Bind-exposure refusal via `config validate` (no process started)

```bash
guaipeca --config ~/.guaipeca/p7-public.yaml config validate --transport http; echo "EXIT=$?"
```

## Expected observable

| Step | Pass looks like |
|---|---|
| 1 | `127.0.0.1:8092` listening; log shows no token value. `config get server.auth_token` printed
  `(set, value hidden)`. |
| 2 | **Every** line `401` — including `DELETE /documents` and `GET /download`. Body is `{"error":"unauthorized"}` (mcp_sdk/http.py:463-465) or the SDK's 401; the status code is the contract. |
| 3 | `health wrong-token 401`; `health correct-token 200`; `tools correct-token 200`. |
| 4 | `evil origin, no token 403`; `evil origin, correct token 403` (origin check precedes auth); `loopback origin, correct token 200`. |
| 5 | Loopback-origin preflight `200` (or `204`) with `Access-Control-Allow-Origin`; evil-origin preflight `403`. |
| 6 | `EXIT=1`; **stderr contains** `refusing to serve`, `0.0.0.0`, `auth_token`, `127.0.0.1`, `GUAIPECA_AUTH_TOKEN`; **no** `Traceback` (tests/test_bind_exposure.py::test_cmd_serve_exits_nonzero_with_one_clean_error pins exactly these). Nothing listening on 8093. |
| 7 | Server starts; log names the wildcard bind + interface addresses (mcp_sdk/http.py `_validate_allowed_hosts` / wildcard path); `/health` without token `401`, with token `200`. |
| 8 | Compose interpolation fails, message names `GUAIPECA_AUTH_TOKEN`, exit non-zero. |
| 9 | `config validate --transport http` prints an `Error:` line about the public bind without a token and exits `1` (cli.py `cmd_config_validate` runs the same guards as `serve`). |

## Failure signals

**FAIL (defect):**
- **Any** `200` in step 2. Each unauthenticated `200` is a security defect — name the exact path.
- `/sse` or `/messages` answering without a token (README.md / mcp_sdk/http.py:35-39: these routes are
  guarded by `_guard_asgi` precisely because they sit outside the SDK's auth wrapper). This is the
  highest-severity regression this procedure guards.
- Step 4 returning `401` instead of `403` for an evil origin (the origin check must run **before** auth;
  `test_evil_origin_gets_403_not_401_with_auth_enabled`).
- Step 6 starting anyway (exit `0`), printing a traceback, or binding the port — the bind-exposure guard
  is the only thing between a LAN client and `/download`.
- Step 6 succeeding but the error not naming the remedies (`auth_token`, loopback).
- Step 8 starting compose with no token.
- Step 9 saying `Config is valid` for a public bind without a token.

**NOT a failure (false alarm):**
- `GET /mcp` returning `405` **with** a token — documented; without a token it must be `401` first.
- `POST /messages` returning `4xx` other than `401` **with** a correct token (unknown session id is
  `4xx` by design, `test_post_messages_unknown_session_is_4xx`).
- `/download/docs/x.md` returning `404` **with** the correct token (file does not exist) — expected.
- A `Warning:` for loopback without a token (step on a config with no token) — expected and silent here
  because a token **is** set.
- `config get server.auth_token` printing the token in clear — that would be a **defect**; the verified
  behaviour is `(set, value hidden)` (config_cli.py:232-235).

## Teardown / cleanup

```bash
kill $PID $PID2 2>/dev/null; pkill -f 'guaipeca .* serve' 2>/dev/null
rm -f ~/.guaipeca/p7-token.yaml ~/.guaipeca/p7-public.yaml /tmp/p7-*.log
unset GUAIPECA_AUTH_TOKEN
```

## Covers

- `guaipeca.mcp_sdk.http:_check_bind_exposure` / `_check_bind_exposure_and_announce` (refusal text,
  exit 1, no traceback).
- `guaipeca.mcp_sdk.http:_guard_asgi` (Bearer gate in front of `/sse` and `/messages`).
- `guaipeca.mcp_sdk.http:_check_bearer` (constant-time byte compare for `/health`, `/tools`, `/download`,
  `DELETE /documents`).
- `guaipeca.mcp_sdk.http:_CorsMiddleware` (403 before auth; `_origin_is_well_formed`; `_matched_origin`
  echo) and `_HostMiddleware` (421 for a foreign Host, not exercised here but in the same chain).
- `guaipeca.mcp_server:_origin_allowed` (loopback default when no `allowed_origins`).
- `guaipeca.cli:cmd_config_validate` / `config_cli.validate_config` (same startup guards, no process).
- `docker-compose.yml` required interpolation `${GUAIPECA_AUTH_TOKEN:?…}`.

## Assumptions / gaps

- The `/sse` unauthenticated request uses `Accept: text/event-stream` in the unit test
  (`test_sse_requires_auth_when_configured`); for `curl` without `-N` the `401` status arrives before the
  stream opens — the status line is the observable. If your client hangs, add `--max-time 5`.
- Step 7's expected **log lines** about wildcard-bind interface addresses are read from
  mcp_sdk/http.py `_validate_allowed_hosts`/`_announce_unauthenticated_loopback`; the exact wording is not
  pinned by a test. Treat "the server starts and clients on the bind address are reachable with the
  token" as the real contract; the log grep is informational.
- `config get server.auth_token` is masked (`(set, value hidden)`), so this procedure cannot confirm the
  token was written by reading it back; confirm instead by restarting step 1 and observing that unauthenticated
  requests are `401` and the configured value authenticates `200`.
- Not covered by this procedure: Host-header validation (`421`) and malformed/multi-`Origin` rejection
  (`400`). Those are covered by unit tests (`test_cors_cluster.py`, `test_host_validation.py`) and are
  adjacent; add a step here if the test host can send a custom `Host:` header.
