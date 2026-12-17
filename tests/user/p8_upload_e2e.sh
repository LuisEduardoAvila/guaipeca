#!/usr/bin/env bash
# ut-network: none
#
# P8 — Upload a document through MCP, find it, delete it, watch it disappear.
#
# The write half of the MCP surface had no end-to-end user test: P3 only calls
# `status`, so the `upload` tool was never exercised through tools/call, and no
# test proved that an uploaded file actually reaches the index rather than just
# landing on disk. A user here:
#   1. writes a config whose corpus is upload-enabled (`upload.allow`);
#   2. indexes it (one hand-written file, so an empty index is not the reason a
#      search misses);
#   3. starts `guaipeca serve --transport http` behind a dummy bearer token;
#   4. initializes an MCP session and lists tools (upload must be advertised);
#   5. calls `upload` with base64 content for a new .md file;
#   6. searches for a phrase that exists ONLY in that uploaded file — a hit
#      proves the upload was really indexed, not merely written;
#   7. deletes it with DELETE /documents and re-runs the search — the hit must
#      be gone from the returned results;
#   8. stops the server with SIGTERM.
#
# Every JSON payload is parsed with python3; every assertion goes through
# _lib.sh so the PASS/FAIL counts and the exit code are the runner's.

source "$(dirname "$0")/_lib.sh"
ut_require_clean_workspace
ut_seed_cache

TOKEN="$(ut_token)"
PORT=8094

# The phrase below appears nowhere else in the corpus. It is unusual enough
# that a dense search cannot drift onto an unrelated chunk and produce a
# false positive; it must come back from the uploaded text itself.
NEEDLE="quartzwood"

mkdir -p "$HOME/docs/uploads"
cat > "$HOME/docs/uploads/overview.md" <<'DOC'
# Corpus Overview

## Purpose

This folder holds operational notes for the archive service.

## Storage

Objects are stored on two mirrored disks and verified nightly.
DOC

cat > "$HOME/.guaipeca/guaipeca.yaml" <<YAML
corpora:
  - name: notes
    path: $HOME/docs/uploads
    topic: "Notes"
    weight: 1.0
    extensions: [.md]

embedding:
  model: all-MiniLM-L6-v2
  dimensions: 384
  cache_dir: $UT_CACHE

indexing:
  data_dir: $HOME/.guaipeca/data

upload:
  allow:
    - notes
  auto_index: true

server:
  transport: http
  host: 127.0.0.1
  port: $PORT
YAML

echo "== guaipeca index (seed document) =="
guaipeca index > "$UT_DATA/index.txt" 2>&1
assert_eq "$?" "0" "index exits 0"
assert_contains "$UT_DATA/index.txt" "Files indexed: 1" "the seed document is indexed"

echo
echo "== guaipeca serve --transport http (daemon, port $PORT) =="
GUAIPECA_AUTH_TOKEN="$TOKEN" guaipeca serve --transport http --port "$PORT" \
    > "$UT_DATA/serve.log" 2>&1 &
SERVER_PID=$!
stop_server() {
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
}
trap 'stop_server' EXIT

READY=0
for i in $(seq 1 90); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then break; fi
    CODE=$(curl -s -o /dev/null -w '%{http_code}' \
        -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:$PORT/health" || true)
    if [ "$CODE" = "200" ]; then READY=1; break; fi
    sleep 0.5
done
if [ "$READY" = "1" ]; then pass "server answered /health on port $PORT"; else
    fail "server did not become ready on port $PORT"
    sed -n '1,60p' "$UT_DATA/serve.log" | sed 's/^/      | /'
    finish
fi

# ---- helper: POST one JSON-RPC message on the session -----------------------
MCP_POST() {  # mcp_post <body> <out-file> [<id-header-file>]
    if [ -n "${3:-}" ]; then
        curl -s -D "$3" -o "$2" \
            -H "Authorization: Bearer $TOKEN" \
            -H "Accept: application/json, text/event-stream" \
            -H "Content-Type: application/json" \
            -X POST "http://127.0.0.1:$PORT/mcp" --data "$1"
    else
        curl -s -o "$2" \
            -H "Authorization: Bearer $TOKEN" \
            -H "Accept: application/json, text/event-stream" \
            -H "Content-Type: application/json" \
            -H "Mcp-Session-Id: $SESSION" \
            -H "MCP-Protocol-Version: 2025-11-25" \
            -X POST "http://127.0.0.1:$PORT/mcp" --data "$1"
    fi
}

# Streamable HTTP may answer either as one JSON document or as SSE frames; the
# parser below normalises both. `err` is the JSON-RPC error object (if any) and
# `text` is the first content block's text, which is what a client shows.
cat > "$UT_DATA/mcp_parse.py" <<'PY'
import json, sys

def payload(path):
    raw = open(path).read().strip()
    if not raw:
        raise SystemExit("empty response body: " + path)
    if raw.startswith("event:") or raw.startswith("data:"):
        data = [l[5:].strip() for l in raw.splitlines() if l.startswith("data:")]
        raw = data[-1]
    return json.loads(raw)
PY

echo
echo "== initialize (handshake) =="
MCP_POST '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"usertest-p8","version":"1.0"}}}' \
    "$UT_DATA/init.json" "$UT_DATA/init.headers"
assert_eq "$?" "0" "initialize request completed"
SESSION=$(awk 'BEGIN{IGNORECASE=1} /^mcp-session-id:/ {gsub(/\r/,"",$2); print $2}' "$UT_DATA/init.headers")
if [ -n "$SESSION" ]; then pass "initialize returned Mcp-Session-Id"; else
    fail "no Mcp-Session-Id header"
    sed -n '1,40p' "$UT_DATA/init.headers" | sed 's/^/      | /'
    finish
fi

echo
echo "== tools/list advertises upload =="
MCP_POST '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' "$UT_DATA/list.json"
assert_eq "$?" "0" "tools/list request completed"
python - "$UT_DATA/mcp_parse.py" "$UT_DATA/list.json" > "$UT_DATA/list.summary" 2>&1 <<'PY'
import sys
sys.path.insert(0, "/")
exec(compile(open(sys.argv[1]).read(), sys.argv[1], "exec"))
d = payload(sys.argv[2])
assert "error" not in d, d["error"]
names = {t["name"] for t in d["result"]["tools"]}
assert "upload" in names, sorted(names)
assert "delete" in names, sorted(names)
print("tools:", len(names), "| upload schema required:",
      d["result"]["tools"][next(i for i, t in enumerate(d["result"]["tools"])
                                if t["name"] == "upload")]["inputSchema"]["required"])
PY
if [ "$?" = "0" ]; then pass "tools/list includes upload and delete"; else
    fail "tools/list missing upload/delete"
    sed -n '1,20p' "$UT_DATA/list.summary" | sed 's/^/      | /'
fi

echo
echo "== tools/call upload (base64 markdown) =="
python - "$UT_DATA/upload_body.json" "$NEEDLE" <<'PY'
import base64, json, sys
doc = (
    "# Archive Audit\n\n"
    "## Quarter Close\n\n"
    f"The {sys.argv[2]} retention register records every audit trail entry\n"
    "and is reviewed by the records officer before the quarter closes.\n"
)
body = {
    "jsonrpc": "2.0", "id": 3, "method": "tools/call",
    "params": {
        "name": "upload",
        "arguments": {
            "corpus": "notes",
            "filename": "archive-audit.md",
            "content": base64.b64encode(doc.encode()).decode(),
        },
    },
}
open(sys.argv[1], "w").write(json.dumps(body))
PY
MCP_POST "@$UT_DATA/upload_body.json" "$UT_DATA/upload.json"
assert_eq "$?" "0" "upload request completed"
assert_file "$HOME/docs/uploads/archive-audit.md" "uploaded file exists in the corpus directory"
python - "$UT_DATA/mcp_parse.py" "$UT_DATA/upload.json" > "$UT_DATA/upload.summary" 2>&1 <<'PY'
import sys
exec(compile(open(sys.argv[1]).read(), sys.argv[1], "exec"))
d = payload(sys.argv[2])
assert "error" not in d, d["error"]
res = d["result"]
assert not res.get("isError"), res
text = " ".join(c.get("text", "") for c in res.get("content") or [])
print("upload result:", text[:400])
assert "archive-audit.md" in text, text[:400]
PY
if [ "$?" = "0" ]; then pass "tools/call upload reports success"; else
    fail "tools/call upload did not report success"
    sed -n '1,20p' "$UT_DATA/upload.summary" | sed 's/^/      | /'
    sed -n '1,40p' "$UT_DATA/upload.json" | sed 's/^/      | /'
fi
sed 's/^/      /' "$UT_DATA/upload.summary"

# ---- helper: search, print the filenames and whether the needle is present ---
SEARCH() {  # search <query> <json-out>
    python - "$UT_DATA/search_body.json" "$1" <<'PY'
import json, sys
open(sys.argv[1], "w").write(json.dumps({
    "jsonrpc": "2.0", "id": 4, "method": "tools/call",
    "params": {"name": "search", "arguments": {"query": sys.argv[2], "top_k": 5}},
}))
PY
    MCP_POST "@$UT_DATA/search_body.json" "$2"
}

echo
echo "== search finds a phrase that exists only in the uploaded file =="
SEARCH "$NEEDLE retention register audit trail" "$UT_DATA/search1.json"
assert_eq "$?" "0" "search request completed"
python - "$UT_DATA/mcp_parse.py" "$UT_DATA/search1.json" > "$UT_DATA/search1.summary" 2>&1 <<'PY'
import re, sys
exec(compile(open(sys.argv[1]).read(), sys.argv[1], "exec"))
d = payload(sys.argv[2])
assert "error" not in d, d["error"]
res = d["result"]
assert not res.get("isError"), res
text = " ".join(c.get("text", "") for c in res.get("content") or [])
files = re.findall(r"archive-audit\.md|overview\.md", text)
print("files in result text:", sorted(set(files)))
assert "archive-audit.md" in files, text[:800]
PY
if [ "$?" = "0" ]; then pass "search hits the uploaded document (upload was indexed)"; else
    fail "search did not return the uploaded document"
    sed -n '1,30p' "$UT_DATA/search1.summary" | sed 's/^/      | /'
fi
sed 's/^/      /' "$UT_DATA/search1.summary"
# The seed document is indexed too, so a miss on the needle is about the upload
# and not about an empty index — assert the seed is reachable as a constant.
SEARCH "mirrored disks verified nightly" "$UT_DATA/search_seed.json"
python - "$UT_DATA/mcp_parse.py" "$UT_DATA/search_seed.json" > "$UT_DATA/search_seed.summary" 2>&1 <<'PY'
import re, sys
exec(compile(open(sys.argv[1]).read(), sys.argv[1], "exec"))
d = payload(sys.argv[2])
text = " ".join(c.get("text", "") for c in d["result"].get("content") or [])
assert "overview.md" in text, text[:600]
PY
assert_eq "$?" "0" "the pre-upload seed document is searchable (index was not empty)"

echo
echo "== DELETE /documents removes the file =="
CODE=$(curl -s -o "$UT_DATA/delete.json" -w '%{http_code}' \
    -H "Authorization: Bearer $TOKEN" \
    -X DELETE "http://127.0.0.1:$PORT/documents?corpus=notes&filename=archive-audit.md")
assert_eq "$CODE" "200" "DELETE /documents answers 200"
if [ ! -e "$HOME/docs/uploads/archive-audit.md" ]; then
    pass "uploaded file is gone from the corpus directory"
else fail "uploaded file still on disk after delete"; fi

echo
echo "== search for the same phrase now misses =="
SEARCH "$NEEDLE retention register audit trail" "$UT_DATA/search2.json"
assert_eq "$?" "0" "second search request completed"
python - "$UT_DATA/mcp_parse.py" "$UT_DATA/search2.json" > "$UT_DATA/search2.summary" 2>&1 <<'PY'
import sys
exec(compile(open(sys.argv[1]).read(), sys.argv[1], "exec"))
d = payload(sys.argv[2])
assert "error" not in d, d["error"]
text = " ".join(c.get("text", "") for c in d["result"].get("content") or [])
print("result text:", text[:400])
assert "archive-audit.md" not in text, "deleted document still returned by search"
PY
if [ "$?" = "0" ]; then pass "the deleted document no longer appears in results"; else
    fail "the deleted document is still returned by search"
    sed -n '1,20p' "$UT_DATA/search2.summary" | sed 's/^/      | /'
fi
sed 's/^/      /' "$UT_DATA/search2.summary"
# And the seed document still answers, so the miss above is not a dead server.
SEARCH "mirrored disks verified nightly" "$UT_DATA/search_seed2.json"
python - "$UT_DATA/mcp_parse.py" "$UT_DATA/search_seed2.json" > /dev/null 2>&1 <<'PY'
import sys
exec(compile(open(sys.argv[1]).read(), sys.argv[1], "exec"))
d = payload(sys.argv[2])
text = " ".join(c.get("text", "") for c in d["result"].get("content") or [])
assert "overview.md" in text
PY
assert_eq "$?" "0" "the server still answers after the delete"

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
assert_not_contains "$UT_DATA/serve.log" "Traceback" "server log has no traceback"
trap - EXIT

finish
