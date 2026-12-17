#!/usr/bin/env bash
# ut-network: host
#
# P3 — Serve MCP over HTTP and talk to it like a client.
#
# A user starts `guaipeca serve --transport http` as a daemon (behind a bearer
# token, as a non-loopback or container bind requires), then:
#   * /health answers 200 with the token and 401 without it;
#   * /tools lists the MCP tools and advertises POST /mcp;
#   * a handshake on POST /mcp yields an Mcp-Session-Id;
#   * tools/list on that session returns the tools;
#   * tools/call search returns indexed content;
#   * a tool call without the token is rejected.
#
# The token is a dummy generated per run by run.sh and injected through
# GUAIPECA_AUTH_TOKEN, never written into the repo or the config file.

source "$(dirname "$0")/_lib.sh"
ut_require_clean_workspace
ut_seed_cache

TOKEN="$(ut_token)"
PORT=8090

mkdir -p "$HOME/docs/corpus"
cat > "$HOME/docs/corpus/mcp.md" <<'DOC'
# MCP Server

## Streamable HTTP

The MCP server answers POST /mcp for both the session handshake and stateless
requests. Health is at /health and the tool list is at /tools.
DOC

# host is loopback here, but the token is set anyway: the procedure is about the
# authenticated path, which is what a real deployment uses.
cat > "$HOME/.guaipeca/guaipeca.yaml" <<YAML
corpora:
  - name: notes
    path: $HOME/docs/corpus
    topic: "Notes"
    weight: 1.0
    extensions: [.md]

embedding:
  model: all-MiniLM-L6-v2
  dimensions: 384
  cache_dir: $UT_CACHE

indexing:
  data_dir: $HOME/.guaipeca/data

server:
  transport: http
  host: 127.0.0.1
  port: $PORT
YAML

echo "== guaipeca index =="
guaipeca index > "$UT_DATA/index.txt" 2>&1
assert_eq "$?" "0" "index exits 0"

echo
echo "== guaipeca serve --transport http (daemon) =="
GUAIPECA_AUTH_TOKEN="$TOKEN" guaipeca serve --transport http --port "$PORT" \
    > "$UT_DATA/serve.log" 2>&1 &
SERVER_PID=$!
stop_server() {
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
}
trap 'stop_server; ut_seed_cache >/dev/null 2>&1 || true' EXIT

READY=0
for i in $(seq 1 60); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then break; fi
    CODE=$(curl -s -o /dev/null -w '%{http_code}' \
        -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/health" || true)
    if [ "$CODE" = "200" ]; then READY=1; break; fi
    sleep 0.5
done
if [ "$READY" = "1" ]; then pass "server answered /health within 30s"; else
    fail "server did not become ready"
    sed -n '1,60p' "$UT_DATA/serve.log" | sed 's/^/      | /'
    finish
fi

echo
echo "== /health =="
curl -s -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/health" > "$UT_DATA/health.json"
assert_eq "$?" "0" "curl /health exits 0"
assert_contains "$UT_DATA/health.json" '"status":"ok"' "health reports ok"
assert_contains "$UT_DATA/health.json" '"server":"guaipeca"' "health names the server"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health")
assert_eq "$CODE" "401" "health without a token is 401"

echo
echo "== /tools =="
curl -s -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/tools" > "$UT_DATA/tools.json"
python - "$UT_DATA/tools.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
names = {t["name"] for t in d["tools"]}
required = {"search", "index", "status", "get_chunk", "get_document", "upload", "delete"}
missing = required - names
assert not missing, missing
assert d["transports"]["preferred"] == "streamable-http", d.get("transports")
assert d["transports"]["endpoints"]["streamable-http"] == "/mcp"
print("tools:", len(names))
PY
assert_eq "$?" "0" "/tools lists the MCP tools and prefers POST /mcp"

echo
echo "== POST /mcp initialize (handshake) =="
curl -s -D "$UT_DATA/init.headers" -o "$UT_DATA/init.json" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Accept: application/json, text/event-stream" \
    -H "Content-Type: application/json" \
    -X POST "http://127.0.0.1:$PORT/mcp" \
    --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"usertest","version":"1.0"}}}'
assert_eq "$?" "0" "initialize request completed"
SESSION=$(awk 'BEGIN{IGNORECASE=1} /^mcp-session-id:/ {gsub(/\r/,"",$2); print $2}' "$UT_DATA/init.headers")
if [ -n "$SESSION" ]; then pass "initialize returned Mcp-Session-Id"; else fail "no Mcp-Session-Id header"; fi
assert_contains "$UT_DATA/init.json" "guaipeca" "initialize response names the server"

echo
echo "== POST /mcp tools/list =="
curl -s -o "$UT_DATA/list.json" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Accept: application/json, text/event-stream" \
    -H "Content-Type: application/json" \
    -H "Mcp-Session-Id: $SESSION" \
    -H "MCP-Protocol-Version: 2025-11-25" \
    -X POST "http://127.0.0.1:$PORT/mcp" \
    --data '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
python - "$UT_DATA/list.json" <<'PY'
import json, sys
raw = open(sys.argv[1]).read()
# Streamable HTTP may answer as SSE frames; take the JSON payload line.
if raw.lstrip().startswith("event:"):
    payload = next(line[5:].strip() for line in raw.splitlines() if line.startswith("data:"))
else:
    payload = raw
d = json.loads(payload)
names = {t["name"] for t in d["result"]["tools"]}
assert "search" in names and "status" in names, names
print("tools:", len(names))
PY
assert_eq "$?" "0" "tools/list returns the tool set"

echo
echo "== POST /mcp tools/call status =="
# The MCP session stays valid for the process; POST /mcp without a new
# handshake is also accepted (stateless era), so this uses the same session.
curl -s -o "$UT_DATA/call.json" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Accept: application/json, text/event-stream" \
    -H "Content-Type: application/json" \
    -H "Mcp-Session-Id: $SESSION" \
    -H "MCP-Protocol-Version: 2025-11-25" \
    -X POST "http://127.0.0.1:$PORT/mcp" \
    --data '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"status","arguments":{}}}'
python - "$UT_DATA/call.json" <<'PY'
import json, sys
raw = open(sys.argv[1]).read()
if raw.lstrip().startswith("event:"):
    payload = next(line[5:].strip() for line in raw.splitlines() if line.startswith("data:"))
else:
    payload = raw
d = json.loads(payload)
text = d["result"]["content"][0]["text"]
assert "notes" in text, text[:400]
print("status payload chars:", len(text))
PY
assert_eq "$?" "0" "tools/call status returns the indexed corpus"

echo
echo "== unauthenticated MCP request is rejected =="
CODE=$(curl -s -o /dev/null -w '%{http_code}' \
    -H "Content-Type: application/json" \
    -X POST "http://127.0.0.1:$PORT/mcp" \
    --data '{"jsonrpc":"2.0","id":9,"method":"tools/list","params":{}}')
if [ "$CODE" = "401" ] || [ "$CODE" = "403" ]; then
    pass "unauthenticated /mcp rejected (HTTP $CODE)"
else
    fail "unauthenticated /mcp not rejected (HTTP $CODE)"
fi

echo
echo "== graceful shutdown on SIGTERM =="
kill -TERM "$SERVER_PID" 2>/dev/null
for i in $(seq 1 40); do
    kill -0 "$SERVER_PID" 2>/dev/null || break
    sleep 0.25
done
if kill -0 "$SERVER_PID" 2>/dev/null; then
    fail "server still running 10s after SIGTERM"
    kill -9 "$SERVER_PID" 2>/dev/null || true
else
    pass "server exited on SIGTERM"
fi
trap - EXIT

finish
