# P3 — Serve over Streamable HTTP and answer MCP clients on port 8090

**ID:** P3
**Purpose:** `guaipeca serve --transport http` opens a real HTTP endpoint; `GET /health` returns 200; a
real MCP client can complete the handshake and call the `search` tool through `POST /mcp`.

## Preconditions

- A working index and config from P2 (`~/.guaipeca/guaipeca.yaml`, corpus `docs` indexed).
- Port 8090 free on the host: `ss -ltnp | grep :8090` prints nothing.
- Host is loopback-only for this test (`server.host: 127.0.0.1` in the config — the shipped default,
  config/guaipeca.yaml `server.host`). No `server.auth_token` set, so `/health` should answer without
  a Bearer header (mcp_sdk/http.py:6-9: unauthenticated `/health` only when no token is configured).
- An MCP client available for step 5. Two options, pick one:
  - `npx -y @modelcontextprotocol/inspector` (interactive; heavier)
  - the Python SDK already installed as the `mcp` dependency (`mcp==2.3.0`, pyproject.toml) — use a tiny
    inline client, see step 5b.

## Steps

### 1. Start the server in the background

```bash
guaipeca serve --transport http --port 8090 > /tmp/p3-serve.log 2>&1 &
echo "PID=$!"
sleep 8          # embedding model load (~3s) + uvicorn bind
ss -ltnp | grep :8090
```

`--transport http` and `--port` are the flags from `p_serve` (cli.py `build_parser`), documented in
[CLI.md](../CLI.md#commands).

### 2. Health check

```bash
curl -sS -o /tmp/p3-health.json -w '%{http_code}\n' http://127.0.0.1:8090/health
cat /tmp/p3-health.json
```

### 3. Tool listing endpoint

```bash
curl -sS http://127.0.0.1:8090/tools | python3 -c \
  "import json,sys; d=json.load(sys.stdin); print(d['transports']['preferred']); print([t['name'] for t in d['tools']])"
```

### 4a. Raw MCP handshake with curl (legacy 2025-11-25 era)

```bash
curl -sS -D /tmp/p3-init.headers -o /tmp/p3-init.json \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"p3-test","version":"1.0"}}}' \
  http://127.0.0.1:8090/mcp
grep -i '^mcp-session-id:' /tmp/p3-init.headers
SID=$(grep -i '^mcp-session-id:' /tmp/p3-init.headers | tr -d '\r' | awk '{print $2}')
echo "SID=$SID"

curl -sS -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search","arguments":{"query":"how long are backups kept"}}}' \
  http://127.0.0.1:8090/mcp
```

The initialize/tools-call flow mirrors `tests/test_mcp_sdk_http.py::_initialize` and
`test_legacy_tools_call_runs_the_existing_dispatcher`.

### 4b. A "real MCP client" via the Python SDK

```bash
python3 - <<'PY'
import asyncio, json
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async def main():
    async with streamablehttp_client("http://127.0.0.1:8090/mcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("TOOLS:", sorted(t.name for t in tools.tools))
            res = await s.call_tool("search", {"query": "how long are backups kept"})
            print("CONTENT:", res.content[0].text[:400])
asyncio.run(main())
PY
```

If your installed `mcp` uses a different helper name (e.g. `streamablehttp_client` vs
`streamable_http_client`), `python3 -c "import mcp.client.streamable_http as m; print(dir(m))"` names the
right one — the handshake is the thing under test, not the import path.

### 5. Stop the server

```bash
kill "$PID"; wait "$PID" 2>/dev/null; echo "EXIT=$?"
```

## Expected observable

| Step | Pass looks like |
|---|---|
| 1 | `ss` shows `LISTEN ... 127.0.0.1:8090`. `/tmp/p3-serve.log` may contain a one-time loopback-no-token notice (mcp_sdk/http.py `_announce_unauthenticated_loopback`) — expected, not a failure. |
| 2 | HTTP `200`; body `{"status":"ok","server":"guaipeca","version":"<ver>"}` (mcp_sdk/http.py:878-884), where `<ver>` is the installed package version. Compare with `guaipeca --version` — they must be equal (the repo at v0.6.1 declares `0.6.1` in pyproject.toml). |
| 3 | First line `streamable-http`; tool list contains `search`, `get_chunk`, `status`, etc. (13 tools). |
| 4a init | HTTP `200` and a `Mcp-Session-Id:` header present. |
| 4a call | HTTP `200`; body is JSON-RPC with `"id":2` and `result.content[0].type == "text"`; parsing `content[0].text` as JSON yields the same object shape as `guaipeca search --json` (`query`, `results`, `total`) with `total >= 1`. |
| 4b | `TOOLS:` includes `'search'`; `CONTENT:` contains a `chunk_id` or `results` text for the retention doc. |
| 5 | Process exits without a traceback; port 8090 is free afterwards. |

## Failure signals

**FAIL (defect):**
- `GET /health` returns anything other than `200` with `{"status":"ok",...}` on a loopback bind with no
  token. A `403`/`421` here means the no-Origin / Host middleware rejects plain localhost `curl`.
- `/health` returns `200` but with a version that differs from `guaipeca --version` (they are meant to be
  the same string, CHANGELOG.md:575-576). (Stale docs elsewhere quote `0.1.0` in example output, e.g.
  docs/container-deployment.md:65 — that is example text, not the running version.)
- `POST /mcp` `initialize` returns `200` but **no** `Mcp-Session-Id` header.
- The `tools/call` for `search` returns a JSON-RPC `error` object, or `content[0].text` is a sanitised
  error (`no absolute paths` clause, README.md Error messages) — the tool itself failed server-side.
- Server dies during step 1 with a traceback in `/tmp/p3-serve.log` (a clean `Error: refusing to serve...`
  would be expected only if the config had a public bind + no token — check the config first).
- `--transport http` binds but `POST /mcp` answers `404` or `405` on POST.

**NOT a failure (false alarm):**
- `GET /mcp` returning `405` — documented (`GET /mcp` — returns `405 Method Not Allowed`, [HTTP endpoints](../security.md#operator-checklist)).
- The loopback-no-token notice in the log — documented behaviour.
- `npx` inspector being slow to start — it downloads packages on first run.
- Step 1 needing more than 8 s on a Pi 5 — re-check `ss` rather than assuming failure.

## Teardown / cleanup

```bash
kill "$PID" 2>/dev/null; pkill -f 'guaipeca serve' 2>/dev/null
rm -f /tmp/p3-serve.log /tmp/p3-health.json /tmp/p3-init.headers /tmp/p3-init.json
```

## Covers

- `guaipeca.cli:cmd_serve` (transport/port override, pre-construction guard `_check_bind_exposure`).
- `guaipeca.mcp_sdk.http:build_app` — custom routes `/health` (`_health`) and `/tools` (`_tools`),
  Streamable HTTP mount on `/mcp`, `_HostMiddleware`, `_CorsMiddleware`.
- `guaipeca.mcp_server:GuaipecaMCPServer` `tools/list` and `tools/call` dispatch → `search` tool →
  `Searcher.search`.
- Session handshake wiring (`Mcp-Session-Id`) from the pinned `mcp==2.3.0` SDK.

## Assumptions

- `/tools` returns `{"tools": [...], "transports": {"preferred": ...}}` exactly as mcp_sdk/http.py:887-912
  builds it; the shape is asserted by reading the handler, not by a test that hits the network — a
  mismatch here is itself a finding.
- The `search` tool's successful `content[0].text` is the JSON string of the search result (same as
  `--json`), per `_emit`/`_print_json` parity ([output contract](../CLI.md#commands)).
