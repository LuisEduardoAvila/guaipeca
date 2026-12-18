# P6 — Browser UI: login with the configured token, rejection, session cookie

**ID:** P6
**Purpose:** A user runs `guaipeca ui`, opens it in a browser, logs in with the configured token, gets a
session cookie that survives a page reload, is rejected with a wrong token, and can log out.

## Preconditions

- Working index from P2 (`~/.guaipeca/guaipeca.yaml`, corpus `docs` with ≥3 files, already indexed).
- **No** `ui.auth_token` and **no** `GUAIPECA_UI_AUTH_TOKEN` in the environment yet; the config's
  `server.auth_token` is also unset. This is the default state of `config/guaipeca.yaml`.
- Ports 8091 (UI) and, optionally, 8090 (server) free. `ss -ltnp | grep -E ':(8091|8090)'` prints nothing.
- A terminal with `curl` and a browser (or use `curl` for every step — all observables below are
  reproducible headless; browser-only checks are marked).

The UI is loopback-only by default (`ui.host: 127.0.0.1`, `ui.port: 8091`, config/guaipeca.yaml).

## Steps

### 1. Start the UI with NO token configured

```bash
env -u GUAIPECA_UI_AUTH_TOKEN -u GUAIPECA_AUTH_TOKEN \
  guaipeca --config ~/.guaipeca/guaipeca.yaml ui --port 8091 > /tmp/p6-ui-notoken.log 2>&1 &
PID=$!
sleep 5
curl -sS -o /dev/null -w 'GET / = %{http_code}\n' http://127.0.0.1:8091/
curl -sS -o /dev/null -w 'GET /login = %{http_code}\n' -D /tmp/p6-login-open.headers http://127.0.0.1:8091/login
grep -i '^location:' /tmp/p6-login-open.headers
kill $PID; wait $PID 2>/dev/null
```

### 2. Start the UI WITH a token

```bash
export P6TOKEN='p6-secret-token-0123456789'
env GUAIPECA_UI_AUTH_TOKEN="$P6TOKEN" -u GUAIPECA_AUTH_TOKEN \
  guaipeca --config ~/.guaipeca/guaipeca.yaml ui --port 8091 > /tmp/p6-ui.log 2>&1 &
PID=$!
sleep 5
ss -ltnp | grep :8091
```

`GUAIPECA_UI_AUTH_TOKEN` overrides `ui.auth_token` (config.py, `env_ui_token`; [Security operations, Browser UI](../security.md#security-operations)).

### 3. Anonymous access is redirected to /login

```bash
curl -sS -o /dev/null -w 'GET / = %{http_code}\n' -D /tmp/p6-anon.headers http://127.0.0.1:8091/
grep -i '^location:' /tmp/p6-anon.headers
curl -sS -o /dev/null -w 'GET /search?q=hfm = %{http_code}\n' 'http://127.0.0.1:8091/search?q=hfm'
curl -sS -o /dev/null -w 'GET /login = %{http_code}\n' http://127.0.0.1:8091/login
```

### 4. Log in with a WRONG token

```bash
curl -sS -o /tmp/p6-bad.html -w 'POST /login (wrong) = %{http_code}\n' \
  -H "Origin: http://127.0.0.1:8091" \
  -d 'token=definitely-not-it' \
  http://127.0.0.1:8091/login
grep -o 'Invalid token\.' /tmp/p6-bad.html
curl -sS -I -o /dev/null -D - http://127.0.0.1:8091/ | grep -i 'set-cookie' || echo "no set-cookie (good)"
```

### 5. Log in with the CORRECT token

```bash
curl -sS -c /tmp/p6-cookies.txt -o /dev/null -w 'POST /login (correct) = %{http_code}\n' \
  -H "Origin: http://127.0.0.1:8091" \
  -d "token=$P6TOKEN" \
  http://127.0.0.1:8091/login
cat /tmp/p6-cookies.txt | grep guaipeca_ui_session
```

`guaipeca_ui_session` is the cookie name (src/guaipeca/ui/security.py:21).

### 6. Session cookie works on a fresh request (simulates a reload)

```bash
curl -sS -b /tmp/p6-cookies.txt -o /dev/null -w 'GET / with cookie = %{http_code}\n' http://127.0.0.1:8091/
curl -sS -b /tmp/p6-cookies.txt -o /dev/null -w 'GET /search with cookie = %{http_code}\n' 'http://127.0.0.1:8091/search?q=retention'
curl -sS -b /tmp/p6-cookies.txt http://127.0.0.1:8091/ | grep -o 'docs' | head -1
```

### 7. Cookie flags: HttpOnly + SameSite=Strict

```bash
curl -sS -D /tmp/p6-login.headers -c /tmp/p6-c2.txt -o /dev/null \
  -H "Origin: http://127.0.0.1:8091" -d "token=$P6TOKEN" http://127.0.0.1:8091/login
grep -i '^set-cookie:' /tmp/p6-login.headers
```

### 8. Logout revokes the session

```bash
curl -sS -b /tmp/p6-cookies.txt -c /tmp/p6-cookies.txt -o /dev/null -w 'POST /logout = %{http_code}\n' \
  -H "Origin: http://127.0.0.1:8091" -X POST http://127.0.0.1:8091/logout
curl -sS -b /tmp/p6-cookies.txt -o /dev/null -w 'GET / after logout = %{http_code}\n' -D /tmp/p6-after.headers http://127.0.0.1:8091/
grep -i '^location:' /tmp/p6-after.headers
```

### 9. Stop the UI

```bash
kill $PID; wait $PID 2>/dev/null
unset P6TOKEN
```

## Expected observable

| Step | Pass looks like |
|---|---|
| 1 | `GET /` = `200` (no token configured → no login gate; `SessionAuthMiddleware` is a no-op when `token` is falsy, ui/security.py:230-234). `GET /login` = `303` with `Location: /` (`login_page` redirects when no token). |
| 2 | `ss` shows `127.0.0.1:8091` listening. No traceback in `/tmp/p6-ui.log`. |
| 3 | `GET /` = `303` with `Location: /login` (safe method, no valid session). `GET /search?...` = `303` as well. `GET /login` = `200`. |
| 4 | `POST /login (wrong)` = `401`; body contains `Invalid token.`; **no** `Set-Cookie: guaipeca_ui_session`. |
| 5 | `POST /login (correct)` = `303` with `Location: /` and `Set-Cookie: guaipeca_ui_session=...`; the cookie jar contains the entry. |
| 6 | All requests with the cookie = `200`; the homepage mentions the `docs` corpus. |
| 7 | `Set-Cookie` line contains `HttpOnly` and `SameSite=strict` (Starlette serialises as `samesite=strict` — case-insensitive grep). No `Secure` flag is expected over plain HTTP (loopback). |
| 8 | `POST /logout` = `303`; after logout `GET /` = `303` → `/login` (session revoked, cookie cleared). |
| All steps | No absolute filesystem path or token value appears in any HTML body or header. |

## Failure signals

**FAIL (defect):**
- With a token configured (step 2 onward), `GET /` returns `200` **without** a cookie — the login gate is
  bypassed. This is a security defect.
- Wrong token (step 4) returns `200`, or `303` to `/`, or sets a session cookie.
- Correct token (step 5) returns anything other than `303` + `Set-Cookie`, e.g. `401` (a correct token
  rejected) or `500`.
- The cookie is missing `HttpOnly` or `SameSite=Strict` ([Browser UI](../browser-ui.md) promises both).
- Step 8: after `POST /logout`, the **same** cookie still returns `200` — sessions not revoked on logout
  (SessionStore.revoke broken).
- Any page renders a `server.auth_token` / `ui.auth_token` value, or a raw absolute path such as
  `/home/<user>/...` (documents are addressed by an opaque `sha256(path)[:32]` id, [Browser UI](../browser-ui.md)).
- Step 2 with `GUAIPECA_UI_AUTH_TOKEN` set but the UI serving `200` on `GET /` without auth — the env
  override did not reach the middleware.
- Response missing the `default-src 'none'` CSP or `no-store` ([Browser UI](../browser-ui.md)) — check
  `curl -sS -D - http://127.0.0.1:8091/ | grep -i -E 'content-security-policy|cache-control'`.

**NOT a failure (false alarm):**
- `POST /login` without an `Origin` header returning `400`/`403` — the origin check is intentional; all
  POSTs above send `Origin: http://127.0.0.1:8091` (same-origin). The cross-origin case is P7's concern
  for the MCP server; for the UI it is checked by the same-origin rule ([Browser UI](../browser-ui.md)).
- `303` instead of `302` on redirects — that is what the handlers return on purpose.
- `GET /login` while already authenticated showing the login page again — check `login_page`; it only
  redirects when **no token** is configured, not when already logged in. Not a defect.

## Teardown / cleanup

```bash
kill $PID 2>/dev/null; pkill -f 'guaipeca .* ui' 2>/dev/null
unset P6TOKEN
rm -f /tmp/p6-*.log /tmp/p6-*.headers /tmp/p6-*.txt /tmp/p6-*.html
```

## Covers

- `guaipeca.cli:cmd_ui` (port override, `_check_bind_exposure_and_announce` with `section="ui"`).
- `guaipeca.config:effective_ui_auth_token` (`ui.auth_token` → `GUAIPECA_UI_AUTH_TOKEN` →
  `server.auth_token`).
- `guaipeca.ui.app:build_ui` routing (`/`, `/corpus/...`, `/search`, `/login`, `/logout`).
- `guaipeca.ui.app:login_page` / `login_submit` / `logout` (token compare via `token_matches`, 401 on
  mismatch, 303 + `set_cookie` on success).
- `guaipeca.ui.security:SessionAuthMiddleware`, `SecurityHeadersMiddleware`, `OriginCheckMiddleware`,
  `BodyLimitMiddleware`; `guaipeca.ui.sessions:SessionStore` (create/valid/revoke).
- `guaipeca.ui.state:UiState` for the corpus/document listing on `/`.

## Assumptions

- `GET /search?q=...` accepts a `q` query parameter — README lists `GET /search` but not the exact
  parameter name. The procedure uses `GET /` for the strongest assertions and treats the `/search`
  parameter as best-effort; if `q` is rejected (`400`), that is a documentation gap to report, not an
  automatic FAIL.
- No `Secure` cookie flag on a loopback HTTP bind is acceptable; a `Secure`-less cookie over plain HTTP on
  loopback is the documented deployment.
- The UI does not serve on 0.0.0.0 here; the public-bind refusal for the UI is a P7-adjacent check and is
  exercised where `ui.host` is changed. This procedure covers the token/session behaviour only.
