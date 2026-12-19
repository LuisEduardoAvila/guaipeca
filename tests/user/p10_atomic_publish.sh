#!/usr/bin/env bash
# ut-network: none
#
# P10 — A reader sees the complete old or complete new index while a refresh
# publishes.
#
# A user starts a long-running `guaipeca serve --transport http` process, then
# runs `guaipeca index` over the same corpus while the MCP reader keeps calling
# `search` and `status`. Every read must be exactly one complete generation
# (old or new), never a mix and never an error, and after the publish the
# running server must serve the new corpus without a restart.
#
# Contract: docs/user-tests/P10-atomic-publish-during-refresh.md

source "$(dirname "$0")/_lib.sh"
ut_require_clean_workspace
ut_seed_cache

PORT=8094

port_listening() {  # port_listening <port> -> 0 if anything listens
    # No ss/lsof in the runtime image; /proc/net/tcp{,6} is the ground truth.
    python3 - "$1" <<'PY'
import socket, sys
port = int(sys.argv[1])
for fam, path in ((socket.AF_INET, "/proc/net/tcp"), (socket.AF_INET6, "/proc/net/tcp6")):
    try:
        lines = open(path).read().splitlines()[1:]
    except OSError:
        continue
    for line in lines:
        f = line.split()
        if len(f) < 4:
            continue
        local, state = f[1], f[3]
        if state != "0A":  # LISTEN
            continue
        if int(local.rsplit(":", 1)[1], 16) == port:
            sys.exit(0)
sys.exit(1)
PY
}

SERVER_PID=""
RPID=""

stop_pid() {  # stop_pid <pid>
    local pid="$1"
    [ -n "$pid" ] || return 0
    kill "$pid" 2>/dev/null || true
    for _i in $(seq 1 40); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.25
    done
    if kill -0 "$pid" 2>/dev/null; then
        kill -9 "$pid" 2>/dev/null || true
    fi
    wait "$pid" 2>/dev/null || true
}

cleanup() {
    stop_pid "$SERVER_PID"
    stop_pid "$RPID"
    if command -v pkill >/dev/null 2>&1; then
        pkill -f 'p10-reader.py' 2>/dev/null || true
        pkill -f 'guaipeca .*--config .*p10.yaml.* serve' 2>/dev/null || true
    fi
    rm -f "$UT_DATA/p10-serve.log" "$UT_DATA/p10-serve.pid" "$UT_DATA/p10-health.json" \
          "$UT_DATA/p10-reader.py" "$UT_DATA/p10-reader.jsonl" "$UT_DATA/p10-reader.out" \
          "$UT_DATA/p10.stop" "$UT_DATA/p10-window" "$UT_DATA/p10-index.log"
    rm -rf "$HOME/p10-corpus" "$HOME/p10-data" "$HOME/.guaipeca/p10.yaml"
    unset GUAIPECA_AUTH_TOKEN
}
trap cleanup EXIT

echo "== preconditions =="
# Fresh container: nothing from a previous run exists.
if [ ! -e "$HOME/p10-corpus" ] && [ ! -e "$HOME/p10-data" ] \
    && [ ! -e "$HOME/.guaipeca/p10.yaml" ]; then
    pass "clean slate: ok"
else
    fail "clean slate: ok (leftover p10 state under HOME)"
fi

# Port 8094 must be free (no ss/lsof in the image; /proc/net/tcp{,6}).
if port_listening "$PORT"; then
    fail "port $PORT is free before the run (already listening)"
else
    pass "port $PORT is free before the run"
fi

# A stray bearer token makes /health and /mcp 401 (P7 covers the token path).
unset GUAIPECA_AUTH_TOKEN
if env | grep '^GUAIPECA_AUTH_TOKEN=' >/dev/null; then
    fail "no auth token in env"
else
    echo "no auth token in env"
    pass "no auth token in env"
fi

# Model cache seeded from /opt/model-cache by ut_seed_cache above.
ls -A "$UT_CACHE" 2>/dev/null | head -n 10 || true
if [ -n "$(ls -A "$UT_CACHE" 2>/dev/null)" ] \
    && [ -d "$UT_CACHE/models--Qdrant--all-MiniLM-L6-v2-onnx" ]; then
    pass "model cache present"
else
    fail "model cache present (harness setup: UT_CACHE is empty)"
fi

echo
echo "== 1. reader probe =="
cat > "$UT_DATA/p10-reader.py" <<'PY'
#!/usr/bin/env python3
"""P10 reader: probe the MCP read surface and the index pointer until stopped."""
import argparse
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request

MARKERS_OLD = ["P10MARK-ALPHA-OLD", "P10MARK-GAMMA-SHARED"]
MARKERS_NEW = ["P10MARK-ALPHA-NEW", "P10MARK-BETA-NEW", "P10MARK-GAMMA-SHARED"]
OLD_EXCL = {"P10MARK-ALPHA-OLD"}
NEW_EXCL = {"P10MARK-ALPHA-NEW", "P10MARK-BETA-NEW"}
ALL_MARKERS = sorted(set(MARKERS_OLD) | set(MARKERS_NEW))
GEN_RE = re.compile(r"^gen-[a-z0-9][a-z0-9._-]*$")
SEARCH_ARGS = {"query": "P10MARK", "top_k": 10, "corpora": ["p10"], "hybrid": True}


def post(url, payload, sid=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if sid:
        headers["Mcp-Session-Id"] = sid
        headers["MCP-Protocol-Version"] = "2025-11-25"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.headers, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read().decode("utf-8", "replace")


def json_payload(raw):
    if raw.lstrip().startswith("event:"):
        for line in raw.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise ValueError("SSE response had no data: line")
    return json.loads(raw)


def initialize(url):
    status, headers, raw = post(url, {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "p10-reader", "version": "1.0"},
        },
    })
    if status != 200:
        raise RuntimeError(f"initialize HTTP {status}: {raw[:200]}")
    sid = None
    for key, value in headers.items():
        if key.lower() == "mcp-session-id":
            sid = value
    if not sid:
        raise RuntimeError("initialize returned no Mcp-Session-Id header")
    return sid


def tool_call(url, sid, name, arguments, req_id):
    try:
        status, _headers, raw = post(url, {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }, sid)
    except Exception as exc:
        return {"http": None, "error": f"transport error: {exc!r}"}
    rec = {"http": status}
    if status != 200:
        rec["error"] = f"HTTP {status}: {raw[:200]}"
        return rec
    try:
        body = json_payload(raw)
    except Exception as exc:
        rec["error"] = f"response is not JSON: {exc!r}; body={raw[:200]!r}"
        return rec
    if body.get("error") is not None:
        rec["error"] = f"JSON-RPC error: {body['error']}"
        return rec
    result = body.get("result") or {}
    rec["isError"] = bool(result.get("isError"))
    content = result.get("content") or []
    text = content[0].get("text", "") if content else ""
    rec["text"] = text
    if rec["isError"]:
        return rec
    try:
        rec["envelope"] = json.loads(text)
    except Exception as exc:
        rec["error"] = f"tool result text is not JSON: {exc!r}"
    return rec


def check_pointer(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"unreadable pointer: {exc!r}"
    if not isinstance(data, dict):
        return False, "pointer is not a JSON object"
    if data.get("version") != 1:
        return False, f"pointer version {data.get('version')!r}"
    generation = data.get("generation")
    if not isinstance(generation, str) or not GEN_RE.match(generation):
        return False, f"invalid generation name {generation!r}"
    if not (path.parent / generation).is_dir():
        return False, f"generation folder {generation!r} missing"
    return True, generation


def marker_set(summaries):
    found = []
    for summary in summaries:
        hits = [m for m in ALL_MARKERS if m in summary]
        if len(hits) != 1:
            return None, summary
        found.append(hits[0])
    return sorted(found), None


def classify_search(rec):
    if rec.get("error"):
        return "error", rec["error"]
    if rec.get("isError"):
        return "error", "isError: " + rec.get("text", "")[:160]
    env = rec.get("envelope")
    if not isinstance(env, dict):
        return "error", "tool result is not a JSON object"
    if env.get("error"):
        return "error", "envelope error: " + str(env["error"])
    if env.get("hybrid") is not True:
        return "error", f"hybrid not active: {env.get('hybrid')!r}"
    results = env.get("results")
    if not isinstance(results, list):
        return "error", "results missing or not a list"
    if env.get("total") != len(results):
        return "error", f"total {env.get('total')!r} != len(results) {len(results)}"
    summaries = []
    for entry in results:
        if not isinstance(entry, dict):
            return "error", "result entry is not an object"
        summaries.append(entry.get("summary", ""))
    markers, bad = marker_set(summaries)
    if markers is None:
        return "error", f"unrecognised summary {bad!r}"
    if (OLD_EXCL & set(markers)) and (NEW_EXCL & set(markers)):
        return "error", f"mixed generations in one response: {markers}"
    if markers == sorted(MARKERS_OLD):
        return "old", ""
    if markers == sorted(MARKERS_NEW):
        return "new", ""
    return "error", f"unexpected marker set: {markers}"


def status_counts(rec):
    env = rec.get("envelope") if isinstance(rec.get("envelope"), dict) else {}
    for entry in env.get("corpora") or []:
        if isinstance(entry, dict) and entry.get("corpus") == "p10":
            return {
                key: entry.get(key)
                for key in ("total_chunks", "total_vectors", "files_tracked", "bm25_available")
            }
    return None


def classify_status(rec):
    if rec.get("error"):
        return "error", rec["error"]
    if rec.get("isError"):
        return "error", "isError: " + rec.get("text", "")[:160]
    env = rec.get("envelope")
    if not isinstance(env, dict):
        return "error", "tool result is not a JSON object"
    if env.get("error"):
        return "error", "envelope error: " + str(env["error"])
    counts = status_counts(rec)
    if counts is None:
        return "error", "corpus p10 missing from status"
    if counts["bm25_available"] is not True:
        return "error", f"bm25_available={counts['bm25_available']!r}"
    triple = (counts["total_chunks"], counts["total_vectors"], counts["files_tracked"])
    if triple == (2, 2, 2):
        return "old", ""
    if triple == (3, 3, 3):
        return "new", ""
    return "error", f"counts are not one complete generation: {triple}"


def once(args):
    summary = {"violations": []}
    ok, detail = check_pointer(pathlib.Path(args.pointer))
    summary["pointer_ok"] = ok
    if not ok:
        summary["violations"].append(f"pointer: {detail}")
    try:
        sid = initialize(args.url)
    except Exception as exc:
        summary["violations"].append(f"initialize: {exc!r}")
        summary["search_class"] = "error"
        summary["status_class"] = "error"
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 1
    srec = tool_call(args.url, sid, "search", SEARCH_ARGS, 2)
    strec = tool_call(args.url, sid, "status", {}, 3)
    sklass, swhy = classify_search(srec)
    stklass, stwhy = classify_status(strec)
    env = srec.get("envelope") if isinstance(srec.get("envelope"), dict) else {}
    markers = []
    for entry in env.get("results") or []:
        if isinstance(entry, dict):
            for marker in ALL_MARKERS:
                if marker in entry.get("summary", ""):
                    markers.append(marker)
                    break
    summary.update({
        "search_class": sklass,
        "search_hybrid": env.get("hybrid"),
        "search_markers": sorted(markers),
        "search_total": env.get("total"),
        "status_class": stklass,
        "status_counts": status_counts(strec),
    })
    if swhy:
        summary["violations"].append(f"search: {swhy}")
    if stwhy:
        summary["violations"].append(f"status: {stwhy}")
    if args.expect and (sklass != args.expect or stklass != args.expect):
        summary["violations"].append(
            f"expected {args.expect}, got search={sklass}, status={stklass}"
        )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if not summary["violations"] else 1


def loop(args):
    log_path = pathlib.Path(args.log)
    stop_path = pathlib.Path(args.stop)
    window_path = pathlib.Path(args.window)
    pointer_path = pathlib.Path(args.pointer)
    if stop_path.exists():
        print(json.dumps({"fatal": f"stop file already exists: {stop_path}"}, indent=2))
        return 1
    try:
        sid = initialize(args.url)
    except Exception as exc:
        print(json.dumps({"fatal": f"initialize failed: {exc!r}"}, indent=2))
        return 1
    counts = {
        key: 0
        for key in (
            "search_old", "search_new", "search_error",
            "status_old", "status_new", "status_error",
            "pointer_violations",
        )
    }
    violations = []
    next_id = 10
    log = open(log_path, "w", encoding="utf-8", buffering=1)
    try:
        while not stop_path.exists():
            rec = {}
            ok, detail = check_pointer(pointer_path)
            rec["pointer_ok"] = ok
            if not ok:
                rec["pointer_detail"] = detail
                counts["pointer_violations"] += 1
                violations.append({"kind": "pointer", "detail": detail})
            next_id += 1
            t0 = time.time()
            srec = tool_call(args.url, sid, "search", SEARCH_ARGS, next_id)
            t1 = time.time()
            sklass, swhy = classify_search(srec)
            rec.update({
                "search": srec,
                "search_class": sklass,
                "search_t0": t0,
                "search_t1": t1,
            })
            if swhy:
                rec["search_why"] = swhy
            counts["search_" + sklass] += 1
            if sklass == "error":
                violations.append({"kind": "search", "detail": swhy})
            next_id += 1
            t2 = time.time()
            strec = tool_call(args.url, sid, "status", {}, next_id)
            t3 = time.time()
            stklass, stwhy = classify_status(strec)
            rec.update({
                "status": strec,
                "status_class": stklass,
                "status_t0": t2,
                "status_t1": t3,
            })
            if stwhy:
                rec["status_why"] = stwhy
            counts["status_" + stklass] += 1
            if stklass == "error":
                violations.append({"kind": "status", "detail": stwhy})
            log.write(json.dumps(rec) + "\n")
    finally:
        log.close()

    overlaps = 0
    status_overlaps = 0
    if window_path.exists():
        lines = [line.strip() for line in window_path.read_text().splitlines() if line.strip()]
        if len(lines) >= 2:
            try:
                w0, w1 = float(lines[0]), float(lines[1])
                with open(log_path, encoding="utf-8") as fh:
                    for line in fh:
                        row = json.loads(line)
                        if (
                            row.get("search_t0") is not None
                            and row["search_t1"] >= w0
                            and row["search_t0"] <= w1
                        ):
                            overlaps += 1
                        if (
                            row.get("status_t0") is not None
                            and row["status_t1"] >= w0
                            and row["status_t0"] <= w1
                        ):
                            status_overlaps += 1
            except Exception as exc:
                violations.append({"kind": "window", "detail": repr(exc)})
        else:
            violations.append({"kind": "window", "detail": "fewer than two timestamps"})
    else:
        violations.append({"kind": "window", "detail": "window file missing"})

    summary = {
        "overlapping_search_requests": overlaps,
        "overlapping_status_requests": status_overlaps,
        "pointer_violations": counts["pointer_violations"],
        "search_errors": counts["search_error"],
        "search_new": counts["search_new"],
        "search_old": counts["search_old"],
        "status_errors": counts["status_error"],
        "status_new": counts["status_new"],
        "status_old": counts["status_old"],
        "violations": violations[:20],
    }
    print(json.dumps(summary, indent=2, sort_keys=True))
    ok = (
        counts["search_old"] >= 1
        and counts["search_new"] >= 1
        and counts["status_old"] >= 1
        and counts["status_new"] >= 1
        and not violations
        and overlaps >= 1
        and status_overlaps >= 1
    )
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description="P10 MCP reader probe")
    parser.add_argument("--url", required=True, help="MCP endpoint, e.g. http://127.0.0.1:8094/mcp")
    parser.add_argument("--pointer", required=True, help="path to corpora/<corpus>/current.json")
    parser.add_argument("--once", action="store_true", help="one search+status, then exit")
    parser.add_argument("--expect", choices=["old", "new"], help="with --once: expected generation")
    parser.add_argument("--log", default="/tmp/p10-reader.jsonl")
    parser.add_argument("--stop", default="/tmp/p10.stop")
    parser.add_argument("--window", default="/tmp/p10-window")
    args = parser.parse_args()
    if args.once:
        return once(args)
    return loop(args)


if __name__ == "__main__":
    sys.exit(main())
PY
if python3 "$UT_DATA/p10-reader.py" --help > /dev/null; then
    pass "reader probe --help exits 0"
    echo "reader ready"
else
    fail "reader probe --help exits 0"
fi

echo
echo "== 2. config and old-only corpus =="
mkdir -p "$HOME/.guaipeca" "$HOME/p10-corpus"
cat > "$HOME/.guaipeca/p10.yaml" <<YAML
corpora:
  - name: p10
    path: $HOME/p10-corpus
    topic: "P10 atomic publish"
    weight: 1.0
    extensions: [.md]

embedding:
  model: all-MiniLM-L6-v2
  dimensions: 384
  cache_dir: $UT_CACHE

indexing:
  data_dir: $HOME/p10-data

server:
  transport: http
  host: 127.0.0.1
  port: 8094
YAML
cat > "$HOME/p10-corpus/alpha.md" <<'MD'
# P10MARK-ALPHA-OLD
P10MARK alpha old body.
MD
cat > "$HOME/p10-corpus/gamma.md" <<'MD'
# P10MARK-GAMMA-SHARED
P10MARK gamma body.
MD
ls "$HOME/p10-corpus"
# Assert the file set first: grep on a missing/empty dir also exits non-zero.
FILES="$(cd "$HOME/p10-corpus" && ls -A | sort | tr '\n' ' ')"
assert_eq "$FILES" "alpha.md gamma.md " "old corpus holds exactly alpha.md and gamma.md"
if grep -R -E -q 'P10MARK-ALPHA-NEW|P10MARK-BETA-NEW' "$HOME/p10-corpus"; then
    fail "old-only corpus has no new markers"
else
    echo "old-only corpus confirmed"
    pass "old-only corpus contains no new markers"
fi
guaipeca --config "$HOME/.guaipeca/p10.yaml" config validate > "$UT_DATA/p10-config-validate.log" 2>&1
assert_eq "$?" "0" "config validate exits 0"
assert_contains "$UT_DATA/p10-config-validate.log" "Config is valid: $HOME/.guaipeca/p10.yaml" \
    "config validate names the config path"
guaipeca --config "$HOME/.guaipeca/p10.yaml" --check-model > "$UT_DATA/p10-check-model.log" 2>&1
assert_eq "$?" "0" "--check-model exits 0"
assert_contains "$UT_DATA/p10-check-model.log" "✓ Model 'all-MiniLM-L6-v2' is cached at $UT_CACHE" \
    "model is cached in UT_CACHE"
assert_not_contains "$UT_DATA/p10-check-model.log" "Attempting to download" "no download attempted"

echo
echo "== 3. initial publish (old generation) =="
guaipeca --config "$HOME/.guaipeca/p10.yaml" index p10 > "$UT_DATA/p10-index0.log" 2>&1
assert_eq "$?" "0" "initial index exits 0"
assert_contains "$UT_DATA/p10-index0.log" "[p10]" "index reports corpus [p10]"
assert_contains "$UT_DATA/p10-index0.log" "Files indexed: 2" "2 files indexed"
assert_contains "$UT_DATA/p10-index0.log" "Chunks created: 2" "2 chunks created"
assert_contains "$UT_DATA/p10-index0.log" "Files skipped: 0" "0 files skipped"
assert_contains "$UT_DATA/p10-index0.log" "Published generation: gen-" "index reports a published generation"
assert_contains "$UT_DATA/p10-index0.log" "(previous: none)" "initial publish replaces none"
python3 - > "$UT_DATA/p10-pointer0.out" 2>&1 <<'PY'
import json, pathlib, re
corpus = pathlib.Path.home() / "p10-data/corpora/p10"
pointer = json.loads((corpus / "current.json").read_text())
print(pointer)
assert pointer["version"] == 1
assert re.fullmatch(r"gen-[a-z0-9][a-z0-9._-]*", pointer["generation"])
assert (corpus / pointer["generation"]).is_dir()
print("pointer ok")
PY
assert_eq "$?" "0" "current.json has version 1 and a gen-* folder"
assert_contains "$UT_DATA/p10-pointer0.out" "pointer ok" "pointer ok printed"

echo
echo "== 4. long-running server =="
guaipeca --config "$HOME/.guaipeca/p10.yaml" serve --transport http --port "$PORT" \
    > "$UT_DATA/p10-serve.log" 2>&1 &
SERVER_PID=$!
echo "$SERVER_PID" > "$UT_DATA/p10-serve.pid"
READY=0
for i in $(seq 1 60); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then break; fi
    if port_listening "$PORT"; then READY=1; break; fi
    sleep 0.5
done
if [ "$READY" = "1" ]; then
    pass "8094 LISTENING"
else
    fail "8094 LISTENING"
    sed -n '1,60p' "$UT_DATA/p10-serve.log" | sed 's/^/      | /'
    finish
fi
CODE=000
for i in $(seq 1 60); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then break; fi
    CODE=$(curl -s -o "$UT_DATA/p10-health.json" -w '%{http_code}' \
        "http://127.0.0.1:$PORT/health" 2>/dev/null || true)
    [ "$CODE" = "200" ] && break
    sleep 0.5
done
echo "health HTTP $CODE"
assert_eq "$CODE" "200" "health HTTP 200"
cat "$UT_DATA/p10-health.json" 2>/dev/null; echo
INSTALLED_VERSION=$(guaipeca --version 2>/dev/null)
VERSION_EXIT=$?
assert_eq "$VERSION_EXIT" "0" "guaipeca --version exits 0"
INSTALLED_VERSION=$(printf '%s' "$INSTALLED_VERSION" | tr -d '[:space:]')
python3 - "$UT_DATA/p10-health.json" "$INSTALLED_VERSION" <<'PY'
import json, sys
body = json.load(open(sys.argv[1]))
installed = sys.argv[2]
print(
    "health body status=%s server=%s version=%s (installed %s)"
    % (body.get("status"), body.get("server"), body.get("version"), installed)
)
expected = {"status": "ok", "server": "guaipeca", "version": installed}
assert body == expected, body
print("health body matches installed CLI version")
PY
assert_eq "$?" "0" "health body is status=ok server=guaipeca version=$INSTALLED_VERSION (installed CLI version)"

echo
echo "== 5. baseline read: old generation =="
python3 "$UT_DATA/p10-reader.py" \
    --url "http://127.0.0.1:$PORT/mcp" \
    --pointer "$HOME/p10-data/corpora/p10/current.json" \
    --once --expect old > "$UT_DATA/p10-once-old.json" 2>&1
assert_eq "$?" "0" "reader --once --expect old exits 0"
python3 - "$UT_DATA/p10-once-old.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
assert d.get("pointer_ok") is True, d
assert d.get("search_class") == "old", d
assert d.get("search_hybrid") is True, d
assert d.get("search_total") == 2, d
assert d.get("search_markers") == ["P10MARK-ALPHA-OLD", "P10MARK-GAMMA-SHARED"], d
assert d.get("status_class") == "old", d
assert d.get("status_counts") == {
    "bm25_available": True, "files_tracked": 2,
    "total_chunks": 2, "total_vectors": 2,
}, d
assert d.get("violations") == [], d
print("baseline read: old generation")
PY
assert_eq "$?" "0" "baseline read JSON matches old generation"

echo
echo "== 6. write new corpus version (not indexed yet) =="
cat > "$HOME/p10-corpus/alpha.md" <<'MD'
# P10MARK-ALPHA-NEW
P10MARK alpha new body.
MD
cat > "$HOME/p10-corpus/beta.md" <<'MD'
# P10MARK-BETA-NEW
P10MARK beta new body.
MD
ls "$HOME/p10-corpus"
# Assert the file set first: grep on a missing/empty dir also exits non-zero.
FILES="$(cd "$HOME/p10-corpus" && ls -A | sort | tr '\n' ' ')"
assert_eq "$FILES" "alpha.md beta.md gamma.md " "new corpus holds exactly alpha.md, beta.md, gamma.md"
if grep -R -E -q 'P10MARK-ALPHA-OLD' "$HOME/p10-corpus"; then
    fail "old marker removed from files"
else
    echo "old marker removed from files"
    pass "old marker removed from corpus files"
fi

echo
echo "== 7. reader loop: waits for old generation =="
rm -f "$UT_DATA/p10-reader.jsonl" "$UT_DATA/p10-reader.out" "$UT_DATA/p10.stop" "$UT_DATA/p10-window"
python3 "$UT_DATA/p10-reader.py" \
    --url "http://127.0.0.1:$PORT/mcp" \
    --pointer "$HOME/p10-data/corpora/p10/current.json" \
    --log "$UT_DATA/p10-reader.jsonl" \
    --stop "$UT_DATA/p10.stop" \
    --window "$UT_DATA/p10-window" > "$UT_DATA/p10-reader.out" 2>&1 &
RPID=$!
OLD_SEEN=0
for i in $(seq 1 60); do
    if grep -q 'P10MARK-ALPHA-OLD' "$UT_DATA/p10-reader.jsonl" 2>/dev/null; then OLD_SEEN=1; break; fi
    if ! kill -0 "$RPID" 2>/dev/null; then break; fi
    sleep 0.25
done
if grep -q 'P10MARK-ALPHA-OLD' "$UT_DATA/p10-reader.jsonl" 2>/dev/null; then OLD_SEEN=1; fi
if [ "$OLD_SEEN" = "1" ] && kill -0 "$RPID" 2>/dev/null; then
    pass "reader is serving OLD"
    if [ -s "$UT_DATA/p10-reader.jsonl" ]; then
        pass "reader log has at least one line"
    else
        fail "reader log has at least one line"
    fi
else
    echo "NO OLD RESPONSE - stop"
    fail "reader is serving OLD (NO OLD RESPONSE - stop: run did not reach the starting state)"
    sed -n '1,40p' "$UT_DATA/p10-reader.out" 2>/dev/null | sed 's/^/      | /'
    finish
fi

echo
echo "== 8. concurrent publish (guaipeca index) =="
date +%s.%N > "$UT_DATA/p10-window"
guaipeca --config "$HOME/.guaipeca/p10.yaml" index p10 > "$UT_DATA/p10-index.log" 2>&1 &
IPID=$!
wait "$IPID"; INDEX_EXIT=$?
date +%s.%N >> "$UT_DATA/p10-window"
echo "INDEX_EXIT=$INDEX_EXIT"
cat "$UT_DATA/p10-index.log"
assert_eq "$INDEX_EXIT" "0" "INDEX_EXIT=0"
assert_contains "$UT_DATA/p10-index.log" "Files indexed: 2" "publish indexes 2 files"
assert_contains "$UT_DATA/p10-index.log" "Chunks created: 2" "publish creates 2 chunks"
assert_contains "$UT_DATA/p10-index.log" "Files skipped: 1" "publish skips the unchanged file"
python3 - "$UT_DATA/p10-index.log" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
m = re.search(
    r"Published generation:\s+(gen-[a-z0-9][a-z0-9._-]*)\s+\(previous:\s+(gen-[a-z0-9][a-z0-9._-]*)\)",
    text,
)
assert m, "no 'Published generation: gen-... (previous: gen-...)' line"
assert m.group(1) != m.group(2), f"same generation before and after: {m.group(1)}"
print("published", m.group(1), "previous", m.group(2))
PY
assert_eq "$?" "0" "publish reports different new and previous gen-* names"

echo
echo "== 9. wait for new generation, stop reader =="
NEW_SEEN=0
for i in $(seq 1 240); do
    if grep -Eq 'P10MARK-ALPHA-NEW|P10MARK-BETA-NEW' "$UT_DATA/p10-reader.jsonl" 2>/dev/null; then NEW_SEEN=1; break; fi
    if ! kill -0 "$RPID" 2>/dev/null; then break; fi
    sleep 0.25
done
if grep -Eq 'P10MARK-ALPHA-NEW|P10MARK-BETA-NEW' "$UT_DATA/p10-reader.jsonl" 2>/dev/null; then NEW_SEEN=1; fi
if [ "$NEW_SEEN" = "1" ]; then
    pass "reader saw NEW"
else
    echo "NO NEW RESPONSE - stop"
    fail "reader saw NEW (NO NEW RESPONSE - stop: server did not adopt or setup failed)"
fi
touch "$UT_DATA/p10.stop"
wait "$RPID"; READER_EXIT=$?
echo "READER_EXIT=$READER_EXIT"
cat "$UT_DATA/p10-reader.out"
assert_eq "$READER_EXIT" "0" "READER_EXIT=0"
python3 - "$UT_DATA/p10-reader.out" <<'PY'
import json, pathlib, sys
d = json.loads(pathlib.Path(sys.argv[1]).read_text())
expected_keys = {
    "overlapping_search_requests", "overlapping_status_requests", "pointer_violations",
    "search_errors", "search_new", "search_old",
    "status_errors", "status_new", "status_old", "violations",
}
assert set(d) == expected_keys, sorted(d)
for key in expected_keys - {"violations"}:
    assert isinstance(d[key], int) and not isinstance(d[key], bool), (key, d[key])
assert isinstance(d["violations"], list), d["violations"]
assert d["overlapping_search_requests"] >= 1, (
    "overlapping_search_requests is 0: setup miss (reader and index did not overlap), not PASS"
)
assert d["overlapping_status_requests"] >= 1, (
    "overlapping_status_requests is 0: setup miss (reader status calls and index did not overlap), not PASS"
)
assert d["search_old"] >= 1, d
assert d["search_new"] >= 1, d
assert d["status_old"] >= 1, d
assert d["status_new"] >= 1, d
assert d["pointer_violations"] == 0, d
assert d["search_errors"] == 0, d
assert d["status_errors"] == 0, d
assert d["violations"] == [], d
print("summary ok")
PY
assert_eq "$?" "0" "reader summary has all counters, overlap >= 1, zero errors/violations"

echo
echo "== 10. control read after publish on the same server =="
python3 "$UT_DATA/p10-reader.py" \
    --url "http://127.0.0.1:$PORT/mcp" \
    --pointer "$HOME/p10-data/corpora/p10/current.json" \
    --once --expect new > "$UT_DATA/p10-once-new.json" 2>&1
assert_eq "$?" "0" "reader --once --expect new exits 0"
python3 - "$UT_DATA/p10-once-new.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
assert d.get("pointer_ok") is True, d
assert d.get("search_class") == "new", d
assert d.get("search_hybrid") is True, d
assert d.get("search_total") == 3, d
assert d.get("search_markers") == [
    "P10MARK-ALPHA-NEW", "P10MARK-BETA-NEW", "P10MARK-GAMMA-SHARED"
], d
assert d.get("status_class") == "new", d
assert d.get("status_counts") == {
    "bm25_available": True, "files_tracked": 3,
    "total_chunks": 3, "total_vectors": 3,
}, d
assert d.get("violations") == [], d
print("control read: new generation")
PY
assert_eq "$?" "0" "control read JSON matches new generation"
if [ "$(cat "$UT_DATA/p10-serve.pid" 2>/dev/null)" = "$SERVER_PID" ] \
    && kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "server PID unchanged and alive"
    pass "server PID unchanged and alive"
else
    fail "server PID unchanged and alive"
fi

echo
echo "== 11. pointer and generation folders on disk =="
python3 - "$UT_DATA/p10-index.log" <<'PY'
import json, pathlib, re, sys
corpus = pathlib.Path.home() / "p10-data/corpora/p10"
pointer = json.loads((corpus / "current.json").read_text())
print("pointer:", pointer)
gens = sorted(p.name for p in corpus.glob("gen-*"))
staging = sorted(p.name for p in corpus.glob(".tmp-gen-*"))
print("generations:", gens)
print("staging leftovers:", staging)
assert pointer["version"] == 1 and (corpus / pointer["generation"]).is_dir()
m = re.search(r"Published generation:\s+(gen-[a-z0-9][a-z0-9._-]*)", pathlib.Path(sys.argv[1]).read_text())
assert m, "index log has no published generation"
assert pointer["generation"] == m.group(1), (pointer["generation"], m.group(1))
assert len(gens) == 2 and not staging, (gens, staging)
print("disk checks ok")
PY
assert_eq "$?" "0" "pointer names the new gen, exactly two gen-* folders, no staging leftovers"

echo
cleanup
trap - EXIT
finish
