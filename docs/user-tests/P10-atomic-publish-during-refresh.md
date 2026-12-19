# P10 — A reader sees the complete old or complete new index while a refresh publishes

**ID:** P10
**Purpose:** A long-running `guaipeca serve --transport http` process answers every read — `search`
and `status` — as exactly one complete generation, the previous index or the newly published one,
while a `guaipeca index` of the same corpus runs concurrently; after the publish it serves the new
corpus without a restart.

**Executable form.** `tests/user/p10_atomic_publish.sh`, run as `tests/user/run.sh P10 --rebuild`.
The script sources `tests/user/_lib.sh` (`ut_require_clean_workspace`, `ut_seed_cache`,
`pass`/`fail`/`assert_*`/`finish`), declares `# ut-network: none` on line 2, and runs in a fresh
container built from `Dockerfile.usertest`: `HOME=/home/tester`, `UT_DATA=/ut/data`,
`UT_CACHE=/cache` (seeded per run from `/opt/model-cache`), `guaipeca` on PATH, no `ss`/`lsof`
(use `/proc/net/tcp{,6}` as `p9_ui_bind_refusal.sh` does), no egress. The existing
`guaipeca:usertest` image may predate the tree under test (0.6.1 vs 0.7.0), so the operator MUST
pass `--rebuild`; `tests/user/run.sh` then builds from `Dockerfile.usertest` and the worktree root.

Run every command in one bash shell: later steps reuse `$UT_DATA/p10-*` files and `$RPID`. On a
host (outside the harness) set the same variables once:

```bash
export UT_DATA="${UT_DATA:-/tmp/p10-ut}"
export UT_CACHE="${UT_CACHE:-$HOME/.guaipeca/models}"
mkdir -p "$UT_DATA" "$HOME"
```

Commands and citations were checked against `e9d1a9f00916d437eb6894b73bae420baa5c3b44` (branch
`user-test/atomic-publish-acceptance`; its only change over `e7cfdbc7d1d12b18d4183d2f16eb94d1e074da92`
is this procedure and its index row — product code is identical to `e7cfdbc`). The branch tip
adds `tests/user/p10_atomic_publish.sh` (commit `9998d20e80609264933936c28df2e56e8dde704c`,
verified: 42 passed, 0 failed, log `tests/user/logs/p10_20261219T211802Z.log`) and docs-only status
updates, so the product tree and every citation below still hold.

## Preconditions

1. **Tree under test.** The checkout used for the image must match the product tree under test.
   Substitute your checkout path for `/path/to/guaipeca`:
   ```bash
   git -C /path/to/guaipeca rev-parse --abbrev-ref HEAD
   git -C /path/to/guaipeca rev-parse HEAD
   git -C /path/to/guaipeca diff --stat e7cfdbc7d1d12b18d4183d2f16eb94d1e074da92..HEAD
   ```
   Expected: branch `user-test/atomic-publish-acceptance`; `HEAD` is the branch tip (the
   tree under audit was `e9d1a9f00916d437eb6894b73bae420baa5c3b44`, and the branch tip
   `9998d20e80609264933936c28df2e56e8dde704c` adds the executable form and docs-only updates;
   further commits on this branch are equally valid); the diff lists only
   `docs/user-tests/P10-atomic-publish-during-refresh.md`, `docs/user-tests/README.md` and
   `tests/user/p10_atomic_publish.sh` and nothing under `src/`, `config/`, `Dockerfile*` or
   `pyproject.toml` — product code identical to `e7cfdbc`. Compare the diff, not a literal HEAD
   hash: the procedure's `file:line` citations are against that product tree.
2. **Harness and Docker reachable.** The runner re-executes under `newgrp docker` when the socket
   is not reachable; on this host plain `docker` is not:
   ```bash
   test -f tests/user/p10_atomic_publish.sh && echo "P10 executable form present"
   test -f tests/user/run.sh && test -f tests/user/_lib.sh && echo "harness present"
   (docker info >/dev/null 2>&1 && echo "docker ok") || (sg docker -c 'docker info >/dev/null' \
     && echo "docker ok via sg docker")
   ```
   Expected: `P10 executable form present`, `harness present`, `docker ok` (direct or via `sg`).
   The image must be rebuilt from the tree under test: `tests/user/run.sh P10 --rebuild` (the
   stale `guaipeca:usertest` reports `0.6.1`; see Assumptions).
3. **Container starts clean.** `run.sh` guarantees a fresh container and a disposable
   `$HOME=/home/tester`; the script also asserts it. Nothing from a previous run exists:
   ```bash
   test ! -e "$HOME/p10-corpus" && test ! -e "$HOME/p10-data" && test ! -e "$HOME/.guaipeca/p10.yaml" \
     && echo "clean slate: ok"
   ```
   Expected: `clean slate: ok`. `ut_require_clean_workspace` recreates an empty
   `$HOME/.guaipeca` (the shared `~/.guaipeca/guaipeca.yaml` is not read or written by this
   procedure; the script writes only `p10.yaml`).
4. **Port 8094 is free.** The runtime image has no `ss`/`lsof` (`tests/user/p9_ui_bind_refusal.sh:59`);
   check `/proc/net/tcp{,6}` the same way:
   ```bash
   python3 - <<'PY'
import socket, sys
port = 8094
for fam, path in ((socket.AF_INET, "/proc/net/tcp"), (socket.AF_INET6, "/proc/net/tcp6")):
    try:
        lines = open(path).read().splitlines()[1:]
    except OSError:
        continue
    for line in lines:
        f = line.split()
        if len(f) >= 4 and f[3] == "0A" and int(f[1].rsplit(":", 1)[1], 16) == port:
            sys.exit(0)
sys.exit(1)
PY
   echo "EXIT=$? (1 = port 8094 free, 0 = in use)"
   ```
   Expected: `EXIT=1 (1 = port 8094 free, 0 = in use)`. If `0`, stop the listener before continuing.
5. **No bearer token in the environment.** A stray `GUAIPECA_AUTH_TOKEN` makes `/health` and `/mcp`
   401 (config.py:491-492; P7 covers the token path). The container does not set it; the script
   still asserts it:
   ```bash
   unset GUAIPECA_AUTH_TOKEN
   env | grep '^GUAIPECA_AUTH_TOKEN=' || echo "no auth token in env"
   ```
   Expected: `no auth token in env`.
6. **Model cache seeded (no network needed).** The container runs with `--network none`; the model
   `all-MiniLM-L6-v2` must come from the seeded `$UT_CACHE` (default cache at config/guaipeca.yaml:58;
   `_lib.sh` `ut_seed_cache` copies it from `/opt/model-cache`). `EMBEDDING_CACHE_DIR=$UT_CACHE` is
   set by `tests/user/run.sh:166` and `Dockerfile.usertest:83` but is not read anywhere in
   `src/guaipeca`; the config's `embedding.cache_dir: $UT_CACHE` is what actually selects the
   cache (config.py:147, 152-153).
   The script calls `ut_seed_cache` before the first `guaipeca` command. Check:
   ```bash
   ls -A "$UT_CACHE" | head
   ls -A "$UT_CACHE" | grep -q . && echo "model cache present" || echo "no model cache yet"
   ```
   Expected: the cache entries (including `models--Qdrant--all-MiniLM-L6-v2-onnx`) and
   `model cache present`. If empty, the image build or `UT_CACHE` wiring is wrong — this is a
   harness defect, not a product failure.

## Steps

### 1. Write the reader probe

This temporary client talks to `POST /mcp` (the SDK's Streamable HTTP route, configured at
mcp_sdk/http.py:1402; `_ROUTE_METHODS` records POST at mcp_sdk/http.py:738) with an `initialize`
handshake (`protocolVersion` `2025-11-25`, `Mcp-Session-Id` — tests/test_mcp_sdk_http.py:40,
118-142; tests/user/p3_serve_mcp.sh:114-124), then calls the `search` and `status` tools
(mcp_server.py:117-154, 287-298, 806-868, 901-902). It checks each response in isolation: a
search must carry either exactly the old markers or exactly the new ones, never both; a status
must report chunk/vector/file counts of one complete generation with BM25 present
(index.py:2317-2327; search.py:1149-1167). It also reads the pointer
`$HOME/p10-data/corpora/p10/current.json` (layout.py:70, 82-84) on every iteration and rejects any
unreadable pointer, unsupported version, invalid generation name, or missing generation folder
(layout.py:103-151).

```bash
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
            except Exception as exc:
                violations.append({"kind": "window", "detail": repr(exc)})
        else:
            violations.append({"kind": "window", "detail": "fewer than two timestamps"})
    else:
        violations.append({"kind": "window", "detail": "window file missing"})

    summary = {
        "overlapping_search_requests": overlaps,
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
python3 "$UT_DATA/p10-reader.py" --help > /dev/null && echo "reader ready"
```

Expected: `reader ready`, exit 0.

### 2. Create the config and the old-only corpus, validate it, check the model

One corpus `p10` at `$HOME/p10-corpus`, data at `$HOME/p10-data` (`indexing.data_dir`,
config/guaipeca.yaml:72; config.py:166-176), loopback server on 8094 (`server.host`/`server.port`,
config/guaipeca.yaml:85-86), model cache at `$UT_CACHE` (config/guaipeca.yaml:58; config.py:143-153).
The corpus holds two small `.md` files whose headings carry the markers the reader looks for;
each file is one chunk (chunking.py:35-51, 111-118; verified: `chunk_text` on the four seed strings
yields 1 chunk each).

`--config` is the global flag at cli.py:1109; the config is validated by `cmd_config_validate`
(cli.py:1333-1341, 1033-1074) and the model is checked by `--check-model` (cli.py:1115-1119,
1361-1363, 899-928). With `ut_seed_cache` run and `cache_dir: $UT_CACHE`, `--check-model` prints
the cached line and does not download (no network).

```bash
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
grep -R -E 'P10MARK-ALPHA-NEW|P10MARK-BETA-NEW' "$HOME/p10-corpus" || echo "old-only corpus confirmed"
guaipeca --config "$HOME/.guaipeca/p10.yaml" config validate; echo "EXIT=$?"
guaipeca --config "$HOME/.guaipeca/p10.yaml" --check-model; echo "EXIT=$?"
```

Expected: `alpha.md` and `gamma.md`; `old-only corpus confirmed`;
`Config is valid: /home/tester/.guaipeca/p10.yaml` and `EXIT=0`; then

Note for the harness script: assert the file set (`alpha.md`, `gamma.md`) first — `grep -R`
also exits non-zero on an empty or missing directory, so the echoed line alone is not a pass.
`✓ Model 'all-MiniLM-L6-v2' is cached at /cache` and `EXIT=0`.

### 3. Publish the initial (old) generation

`guaipeca index p10` uses the global `--config` flag (cli.py:1109) and the `index` subcommand
(cli.py:1124-1130); `cmd_index` prints the stats and the published generation (cli.py:324-336,
343-419).

```bash
guaipeca --config "$HOME/.guaipeca/p10.yaml" index p10; echo "EXIT=$?"
python3 - <<'PY'
import json, pathlib
corpus = pathlib.Path.home() / "p10-data/corpora/p10"
pointer = json.loads((corpus / "current.json").read_text())
print(pointer)
assert pointer["version"] == 1 and (corpus / pointer["generation"]).is_dir()
print("pointer ok")
PY
```

Expected: `[p10]`, `Files indexed: 2`, `Chunks created: 2`, `Files skipped: 0`,
`Published generation: gen-... (previous: none)`, `EXIT=0`; then a pointer object with
`"version": 1` and a `gen-...` generation whose folder exists, followed by `pointer ok`.

### 4. Start the long-running server

`serve --transport http --port 8094` uses the flags at cli.py:1182-1185 and `cmd_serve`
(cli.py:592-634); `--port` overrides `server.port` (cli.py:598) and `host` comes from config
(cli.py:599). `GET /health` is the custom route at mcp_sdk/http.py:1380 whose handler returns
status/server/version (mcp_sdk/http.py:1076-1080). Loopback without a token is accepted
(cli.py:613-615; mcp_sdk/http.py:1076-1082) — the script still passes no token, as a user with a
loopback config would.

```bash
guaipeca --config "$HOME/.guaipeca/p10.yaml" serve --transport http --port 8094 \
  > "$UT_DATA/p10-serve.log" 2>&1 &
echo $! > "$UT_DATA/p10-serve.pid"
sleep 8
python3 - <<'PY'
import socket, sys
port = 8094
for fam, path in ((socket.AF_INET, "/proc/net/tcp"), (socket.AF_INET6, "/proc/net/tcp6")):
    try:
        lines = open(path).read().splitlines()[1:]
    except OSError:
        continue
    for line in lines:
        f = line.split()
        if len(f) >= 4 and f[3] == "0A" and int(f[1].rsplit(":", 1)[1], 16) == port:
            print("8094 LISTENING"); sys.exit(0)
print("8094 NOT LISTENING"); sys.exit(1)
PY
curl -sS -o "$UT_DATA/p10-health.json" -w 'health HTTP %{http_code}\n' http://127.0.0.1:8094/health
cat "$UT_DATA/p10-health.json"; echo
```

Expected: `8094 LISTENING`; `health HTTP 200`; body has `"status":"ok"`,
`"server":"guaipeca"`, and `"version"` equal to the installed CLI version
(`guaipeca --version`).

### 5. Baseline read: the server must serve the old generation

`search` is invoked with `query`, `top_k`, `corpora` and `hybrid` (MCP tool schema
mcp_server.py:117-154; handler mcp_server.py:806-868); its payload is the JSON of the search
envelope (`results`, `total`, `hybrid`, `return_mode` — search.py:373-384). The reported counts
checked here are the `status` tool's per-corpus `total_chunks`, `total_vectors`, `files_tracked`
and `bm25_available` (mcp_server.py:287-298, 901-902; search.py:1149-1167; index.py:2317-2327).

```bash
python3 "$UT_DATA/p10-reader.py" \
  --url http://127.0.0.1:8094/mcp \
  --pointer "$HOME/p10-data/corpora/p10/current.json" \
  --once --expect old; echo "EXIT=$?"
```

Expected: exit 0 and the JSON below — 2 old chunks, no `ALPHA-NEW`/`BETA-NEW` marker, status
counts `(2, 2, 2)` with `bm25_available: true`, pointer valid, no violations:
```json
{
  "pointer_ok": true,
  "search_class": "old",
  "search_hybrid": true,
  "search_markers": ["P10MARK-ALPHA-OLD", "P10MARK-GAMMA-SHARED"],
  "search_total": 2,
  "status_class": "old",
  "status_counts": {"bm25_available": true, "files_tracked": 2, "total_chunks": 2, "total_vectors": 2},
  "violations": []
}
```

### 6. Write the new corpus version — not indexed yet

Two of the three files now carry the new markers; `gamma.md` is unchanged and keeps the shared
marker. The server has not seen this yet.

```bash
cat > "$HOME/p10-corpus/alpha.md" <<'MD'
# P10MARK-ALPHA-NEW
P10MARK alpha new body.
MD
cat > "$HOME/p10-corpus/beta.md" <<'MD'
# P10MARK-BETA-NEW
P10MARK beta new body.
MD
ls "$HOME/p10-corpus"
grep -R -E 'P10MARK-ALPHA-OLD' "$HOME/p10-corpus" || echo "old marker removed from files"
```

Expected: `alpha.md`, `beta.md`, `gamma.md`; `old marker removed from files`. As in step 2,
the script must assert the file set before treating the echoed line as a pass.

### 7. Start the reader loop and wait until it is serving the old generation

The reader runs until `$UT_DATA/p10.stop` exists and logs one JSON line per search+status pair to
`$UT_DATA/p10-reader.jsonl`. The loop is continuous (no sleep) so its requests overlap the index
command in step 8.

```bash
rm -f "$UT_DATA/p10-reader.jsonl" "$UT_DATA/p10-reader.out" "$UT_DATA/p10.stop" "$UT_DATA/p10-window"
python3 "$UT_DATA/p10-reader.py" \
  --url http://127.0.0.1:8094/mcp \
  --pointer "$HOME/p10-data/corpora/p10/current.json" \
  --log "$UT_DATA/p10-reader.jsonl" \
  --stop "$UT_DATA/p10.stop" \
  --window "$UT_DATA/p10-window" > "$UT_DATA/p10-reader.out" 2>&1 &
RPID=$!
for i in $(seq 1 60); do
  grep -q 'P10MARK-ALPHA-OLD' "$UT_DATA/p10-reader.jsonl" 2>/dev/null && break
  sleep 0.25
done
grep -q 'P10MARK-ALPHA-OLD' "$UT_DATA/p10-reader.jsonl" \
  && echo "reader is serving OLD" || echo "NO OLD RESPONSE - stop"
```

Expected: `reader is serving OLD`. If you see `NO OLD RESPONSE - stop`, do not continue: the run is
not a verdict (see Failure signals).

### 8. Run the publish (`guaipeca index`) while the reader is in flight

The timestamp window brackets the whole CLI run; the reader records each search request's
`search_t0`/`search_t1` for the overlap count. The CLI reports the new generation and the one it
replaced (cli.py:324-336; index.py:1808-1828).

```bash
date +%s.%N > "$UT_DATA/p10-window"
guaipeca --config "$HOME/.guaipeca/p10.yaml" index p10 > "$UT_DATA/p10-index.log" 2>&1 &
IPID=$!
wait "$IPID"; INDEX_EXIT=$?
date +%s.%N >> "$UT_DATA/p10-window"
echo "INDEX_EXIT=$INDEX_EXIT"
cat "$UT_DATA/p10-index.log"
```

Expected: `INDEX_EXIT=0`; `Files indexed: 2`, `Chunks created: 2`, `Files skipped: 1`;
`Published generation: gen-... (previous: gen-...)` with both names present.

### 9. Wait for the long-running server to adopt the new generation, then stop the reader

Freshness is adopted per read request by the MCP server (`_FRESHNESS_TOOLS` at
mcp_server.py:501-503; the call at mcp_server.py:798-804; `Searcher.refresh_if_changed` at
search.py:1121-1146; `CorpusIndex.refresh_if_changed` at index.py:1170-1216).

```bash
for i in $(seq 1 240); do
  grep -Eq 'P10MARK-ALPHA-NEW|P10MARK-BETA-NEW' "$UT_DATA/p10-reader.jsonl" 2>/dev/null && break
  sleep 0.25
done
grep -Eq 'P10MARK-ALPHA-NEW|P10MARK-BETA-NEW' "$UT_DATA/p10-reader.jsonl" \
  && echo "reader saw NEW" || echo "NO NEW RESPONSE - stop"
touch "$UT_DATA/p10.stop"
wait "$RPID"; READER_EXIT=$?
echo "READER_EXIT=$READER_EXIT"
cat "$UT_DATA/p10-reader.out"
```

Expected: `reader saw NEW`; `READER_EXIT=0`; then the summary JSON. Its keys are exactly these and
every counter is an integer (the numbers vary):
- `overlapping_search_requests` ≥ 1 (searches that were in flight during the index window)
- `search_old` ≥ 1, `search_new` ≥ 1
- `status_old` ≥ 1, `status_new` ≥ 1
- `pointer_violations` 0, `search_errors` 0, `status_errors` 0
- `violations` `[]`

Shape:
```json
{
  "overlapping_search_requests": 42,
  "pointer_violations": 0,
  "search_errors": 0,
  "search_new": 11,
  "search_old": 31,
  "status_errors": 0,
  "status_new": 11,
  "status_old": 31,
  "violations": []
}
```

### 10. Control read after the publish on the same server process

This is a new MCP session against the same long-running server (`$UT_DATA/p10-serve.pid` was not
killed or restarted); it must now be wholly new.

```bash
python3 "$UT_DATA/p10-reader.py" \
  --url http://127.0.0.1:8094/mcp \
  --pointer "$HOME/p10-data/corpora/p10/current.json" \
  --once --expect new; echo "EXIT=$?"
kill -0 "$(cat "$UT_DATA/p10-serve.pid")" && echo "server PID unchanged and alive"
```

Expected: exit 0 and:
```json
{
  "pointer_ok": true,
  "search_class": "new",
  "search_hybrid": true,
  "search_markers": ["P10MARK-ALPHA-NEW", "P10MARK-BETA-NEW", "P10MARK-GAMMA-SHARED"],
  "search_total": 3,
  "status_class": "new",
  "status_counts": {"bm25_available": true, "files_tracked": 3, "total_chunks": 3, "total_vectors": 3},
  "violations": []
}
```
followed by `server PID unchanged and alive`.

### 11. Check the pointer and the generation folders on disk

```bash
python3 - <<'PY'
import json, pathlib
corpus = pathlib.Path.home() / "p10-data/corpora/p10"
pointer = json.loads((corpus / "current.json").read_text())
print("pointer:", pointer)
gens = sorted(p.name for p in corpus.glob("gen-*"))
staging = sorted(p.name for p in corpus.glob(".tmp-gen-*"))
print("generations:", gens)
print("staging leftovers:", staging)
assert pointer["version"] == 1 and (corpus / pointer["generation"]).is_dir()
assert len(gens) == 2 and not staging
PY
```

Expected: `pointer:` names the new `gen-...`; its folder exists; `generations:` lists exactly two
`gen-*` folders (the new one and the retained previous one); `staging leftovers: []`; exit 0.

## Expected observable

Each row is one assertion group the script records through `_lib.sh` (`pass`/`fail`); the script
exits non-zero if any `fail` was recorded (`finish`).

| Step | Pass looks like |
|---|---|
| 1 | `python3 "$UT_DATA/p10-reader.py" --help` exits 0 (stdout to `/dev/null`); `reader ready` is printed. |
| 2 | `ls` shows `alpha.md`, `gamma.md`; `old-only corpus confirmed`; `Config is valid: /home/tester/.guaipeca/p10.yaml` with `EXIT=0`; `✓ Model 'all-MiniLM-L6-v2' is cached at /cache` with `EXIT=0`. |
| 3 | Exit `0`; stdout contains `[p10]`, `Files indexed: 2`, `Chunks created: 2`, `Files skipped: 0`, `Published generation: gen-... (previous: none)`; the `current.json` object has `"version": 1`, a `gen-...` `"generation"`, and that folder is a directory; `pointer ok` printed. |
| 4 | `8094 LISTENING`; `health HTTP 200`; body has `"status":"ok"`, `"server":"guaipeca"`, and `"version"` equal to the installed CLI version (`guaipeca --version`). |
| 5 | Exit `0`; JSON has `search_class: "old"`, `search_hybrid: true`, `search_total: 2`, `search_markers: ["P10MARK-ALPHA-OLD", "P10MARK-GAMMA-SHARED"]`, `status_class: "old"`, `status_counts` `{bm25_available: true, files_tracked: 2, total_chunks: 2, total_vectors: 2}`, `pointer_ok: true`, `violations: []`. |
| 6 | `ls` shows `alpha.md`, `beta.md`, `gamma.md`; `old marker removed from files` printed. |
| 7 | `reader is serving OLD`; `$UT_DATA/p10-reader.jsonl` has at least one line. |
| 8 | `INDEX_EXIT=0`; log contains `Files indexed: 2`, `Chunks created: 2`, `Files skipped: 1`, and `Published generation: gen-... (previous: gen-...)` with two different `gen-...` names. |
| 9 | `reader saw NEW`; `READER_EXIT=0`; the summary JSON has `overlapping_search_requests >= 1`, `search_old >= 1`, `search_new >= 1`, `status_old >= 1`, `status_new >= 1`, `pointer_violations == 0`, `search_errors == 0`, `status_errors == 0`, `violations == []`. |
| 10 | Exit `0`; `search_class: "new"`, `search_hybrid: true`, `search_total: 3`, `search_markers: ["P10MARK-ALPHA-NEW", "P10MARK-BETA-NEW", "P10MARK-GAMMA-SHARED"]`, `status_class: "new"`, `status_counts` `{bm25_available: true, files_tracked: 3, total_chunks: 3, total_vectors: 3}`, `pointer_ok: true`, `violations: []`; `server PID unchanged and alive`. |
| 11 | `pointer:` has `"version": 1` and a `gen-...` generation whose folder exists; `generations:` has exactly two `gen-*` names; `staging leftovers: []`; exit `0`. |

## Failure signals

**FAIL (defect):**
- **Any mixed-generation response.** A `search` response whose result summaries (or whose `total`)
  contain both an old-exclusive marker (`P10MARK-ALPHA-OLD`) and a new-exclusive marker
  (`P10MARK-ALPHA-NEW` or `P10MARK-BETA-NEW`), or otherwise do not equal one complete generation's
  marker set. This is the core property under test; a hybrid response whose dense and BM25 halves
  come from different generations shows up here (search.py:188-201, 253-281).
- **Any failed read.** Any `search`/`status` response with `isError: true`, a JSON-RPC `error`
  object, a non-200 HTTP status, an unparseable body, or a transport error — including
  `No indexed content found. Run 'guaipeca index' first.` (search.py:211-217) or the BM25 refusal
  `No BM25 index found...` / `No BM25 index for ...` (search.py:219-232, 455-501) on the hybrid
  search that step 5/7/9 sends.
- **A status that is not one complete generation.** `total_chunks != total_vectors`,
  `bm25_available` not `true`, `files_tracked` inconsistent with the chunk count, or counts other
  than `(2, 2, 2)` (old) or `(3, 3, 3)` (new). A status reporting 0 chunks while the corpus has a
  live generation is a defect.
- **An invalid or missing pointer during the run.** `current.json` unreadable, not a JSON object,
  `version != 1`, `generation` not matching `gen-*`, or its named folder absent — the pointer was
  observed not atomically replaced (layout.py:103-151, 154-191).
- **The long-running process never adopts the new generation** after the index exits
  (`search_new == 0`/`status_new == 0`, or `NO NEW RESPONSE`), or the control in step 10 is not
  new — the freshness path (mcp_server.py:798-804; search.py:1121-1146; index.py:1170-1216) or
  the publish did not take effect without a restart.
- **`guaipeca index` fails**: `INDEX_EXIT != 0` or a traceback; or the log reports a published
  generation but the old generation remains the pointer target afterward.
- **A staging or retention anomaly**: `.tmp-gen-*` left behind, the pointer target missing, or
  more than the expected two `gen-*` folders after a clean run (index.py:1843-1888,
  1890-1946).
- **A reader summary with any entry in `violations`** other than the setup miss below; each entry
  names its own defect.

**NOT a failure (false alarm):**
- **Old results before the publish and new results after it.** A response is allowed to be the
  complete old generation until the pointer rename, and the complete new generation afterwards;
  observing old on one request and new on the next is the expected transition, not a mix.
- **Different generations across two separate requests** (e.g. a `search` that is old and the
  following `status` that is new) — each response is individually one generation.
- **Two `gen-*` folders after the run.** One step of previous generation is retained on purpose
  (retain at index.py:1887; `_prune` at index.py:1890-1946); only an extra beyond those two or a
  `.tmp-gen-*` folder is a problem.
- **A loopback-no-token notice in `$UT_DATA/p10-serve.log`.** The config sets
  `server.host: 127.0.0.1` and no `auth_token`; a one-time notice is expected (mcp_sdk/http.py;
  see P3).
- **A slow first index or health check** because the embedding model loads per CLI process; the
  step-4 sleep and step-7/9 polling windows allow for it. A model load from the seeded
  `$UT_CACHE` is expected; a download attempt under `--network none` is not.
- **`overlapping_search_requests: 0` with an empty `violations` list** is a setup miss: the
  reader and the index window did not overlap. Re-run; this is not a PASS and not a product
  defect. Likewise `NO OLD RESPONSE - stop` after step 7 means the run did not reach the starting
  state; fix the setup and re-run. Record this as an inconclusive run (or fail the harness setup
  assertion), never as PASS.
- **`MCP-Protocol-Version: 2025-11-25`** is sent explicitly; on the legacy handshake the server
  treats an absent header as the baseline, and an unknown value as `400` (docs/security.md:107).
  A `400` on the handshake means the client is talking to a different protocol surface, not the
  atomicity path.
- **`ut_seed_cache` output / `/cache` contents.** Seeding the model cache is harness setup; its
  messages are not product output and not a failure.

## Teardown / cleanup

The script installs a `trap` on `EXIT` that stops the server and the reader; the same commands
run by hand:

```bash
kill "$(cat "$UT_DATA/p10-serve.pid")" 2>/dev/null; wait "$(cat "$UT_DATA/p10-serve.pid")" 2>/dev/null
pkill -f 'p10-reader.py' 2>/dev/null
pkill -f 'guaipeca .*--config .*p10.yaml.* serve' 2>/dev/null
rm -f "$UT_DATA/p10-serve.log" "$UT_DATA/p10-serve.pid" "$UT_DATA/p10-health.json" \
      "$UT_DATA/p10-reader.py" "$UT_DATA/p10-reader.jsonl" "$UT_DATA/p10-reader.out" \
      "$UT_DATA/p10.stop" "$UT_DATA/p10-window" "$UT_DATA/p10-index.log"
rm -rf "$HOME/p10-corpus" "$HOME/p10-data" "$HOME/.guaipeca/p10.yaml"
unset GUAIPECA_AUTH_TOKEN
```

This procedure never touches the shared `~/.guaipeca/guaipeca.yaml` or the model cache. In the
harness container (`run.sh` uses `--rm` and removes its `UT_ROOT` afterward) the `rm` of
`$HOME/p10-corpus`, `$HOME/p10-data` and the `$UT_DATA/p10-*` files is moot when the container is
discarded, but the server and the reader must still be killed before `finish` so the script does
not hang and no process outlives the assertion. The procedure must leave `$UT_CACHE` unchanged.

## Covers

- **Publish by one rename**: `CorpusIndex.index` (index.py:1489) -> `_do_index` (stats and
  generation, index.py:1808-1828) -> `_build_and_publish` (index.py:1843-1888): staging folder
  index.py:1858, final folder rename index.py:1878, pointer write index.py:1881,
  `layout.write_pointer` (layout.py:154-191, `os.replace` at :184), prune at index.py:1887 and
  `_prune` index.py:1890-1946.
- **Pointer resolution per request**: `layout.read_pointer` (layout.py:103-151),
  `layout.live_generation_dir` (layout.py:239-244), `CorpusIndex.generation_dir`
  (index.py:305-308).
- **Whole-generation load with retry and previous-snapshot fallback**: `_STABLE_ATTEMPTS`
  (index.py:48), `_load_unlocked` (index.py:978-1036), `_load_generation` (index.py:1061-1131),
  `_snapshot_state` (index.py:1133-1145), `_apply_loaded_state` (index.py:1147-1168).
- **Per-request freshness in the long-running MCP server**: `_FRESHNESS_TOOLS`
  (mcp_server.py:501-503), the refresh call in `_handle_tool_call` (mcp_server.py:798-804),
  `search` (mcp_server.py:806-868), `status` (mcp_server.py:901-902),
  `Searcher.refresh_if_changed` (search.py:1121-1146) and `CorpusIndex.refresh_if_changed`
  (index.py:1170-1216).
- **One snapshot per search request**: `Searcher.search` pins each corpus's
  `(chunks, faiss, bm25)` trio and uses it for dense, BM25 and RRF (search.py:188-201, 253-281),
  refusing a missing BM25 half (search.py:219-232, 455-501).
- **Reported counts**: `CorpusIndex.stats` (index.py:2317-2327) through `Searcher.status`
  (search.py:1149-1167) and the MCP `status` tool (mcp_server.py:287-298, 901-902); the search
  envelope's `total` (search.py:373-384).
- **HTTP surface**: `GET /health` (mcp_sdk/http.py:1380, handler :1076-1080) and the SDK
  Streamable HTTP `POST /mcp` (mcp_sdk/http.py:1402; method table :738); CLI publishing/reporting
  (cli.py:324-336, 343-419).
- **Chunking and summaries**: `Chunk.summary` (chunking.py:35-51) and `chunk_text`
  (chunking.py:111-118).
- Scenario anchors: `docs/atomic-index-publish-design.md:24-57` (mechanism), `:148-173` (loader
  primary-only/refusal), `:221-230` (freshness per read request).

## Assumptions

- **Executable form.** `tests/user/p10_atomic_publish.sh` exists at the branch tip
  (`9998d20e80609264933936c28df2e56e8dde704c`) and runs as `tests/user/run.sh P10 --rebuild`; the
  index row Status is `script`. It was verified on 2026-12-19: `tests/user/run.sh P10 --rebuild`
  exited 0 with `== p10_atomic_publish.sh: 42 passed, 0 failed`, log
  `tests/user/logs/p10_20261219T211802Z.log` (the log is not committed). At `e9d1a9f` the script
  did not exist and the row read `spec only`; that is the historical state this section used to
  describe. What would confirm a re-run: `test -f tests/user/p10_atomic_publish.sh` and
  `tests/user/run.sh P10 --rebuild` exiting 0 on a clean pass.
- **Commit and install.** The tree under audit was at
  `e9d1a9f00916d437eb6894b73bae420baa5c3b44`; product code equals
  `e7cfdbc7d1d12b18d4183d2f16eb94d1e074da92` (`git diff --stat e7cfdbc..HEAD` is the two
  `docs/user-tests/` files only, for any docs-only commit on this branch), so the citations
  remain valid. `guaipeca --version`
  prints `0.7.0` (pyproject.toml:7; src/guaipeca/__init__.py:3). A different tree makes the
  `file:line` citations and the result non-comparable.
- **Image rebuild required.** The existing `guaipeca:usertest` image was built 2026-12-17 and
  reports `0.6.1`; `tests/user/run.sh` reuses an existing image unless `--rebuild` is passed
  (`run.sh` build step). Without `--rebuild` the run tests the wrong code — a wrong-code-under-test
  failure, not a product result. What would confirm: build log shows `pip install ... guaipeca`
  from the worktree and in-container `guaipeca --version` prints `0.7.0`.
- **`POST /mcp` is the SDK route, not a custom handler.** `build_app`'s custom routes are
  `/health`, `/tools`, `/mcp/`, `/download/...` and `DELETE /documents`
  (mcp_sdk/http.py:1379-1392); `/mcp` itself comes from `streamable_http_path` set at
  mcp_sdk/http.py:1402, and `_ROUTE_METHODS` records its verbs at :738. If a future SDK moves the
  mount, the probe's URL would need updating; that is a docs/probe change, not the atomicity
  property.
- **Handshake shape.** The initialize/tools-call exchange used by the probe mirrors
  tests/test_mcp_sdk_http.py:118-186 and tests/user/p3_serve_mcp.sh:114-173: `initialize` with
  `protocolVersion` `2025-11-25` returns `Mcp-Session-Id`; `tools/call` sends `Mcp-Session-Id`
  and `MCP-Protocol-Version: 2025-11-25` (docs/security.md:107). The probe also accepts an
  SSE-framed response in case `json_response` is not inline.
- **Marker counts.** The seed files produce exactly one chunk each, so the old generation has 2
  chunks and the new generation 3; verified with `chunk_text` on the four seed strings at this
  commit (one chunk each, `chunking.py:111-118`; summary contains the marker,
  chunking.py:35-51). Changing chunking settings or the seed files changes the expected counts
  and marker sets.
- **`search` result completeness.** With 2-3 chunks and `top_k: 10`, dense retrieval returns every
  chunk (`fetch_k = min(top_k * 3, ntotal)`, index.py:1984-1994), and the `P10MARK` token matches
  every heading in BM25; the fused response therefore carries the whole generation's marker set.
  A ranking change that drops a chunk would trip the exact-marker assertion; the property under
  test is uniform markers, not the ranking.
- **Pointer path.** `corpora/<name>/current.json` is the documented on-disk layout
  (docs/atomic-index-publish-design.md:29; layout.py:70, 82-84), not an internal symbol. If the
  layout moves, the on-disk check (step 11 and the probe's pointer check) needs a matching docs
  update; the reader-observable PASS in steps 5/9/10 does not depend on the file path.
- **Model cache path in the container.** The procedure sets `embedding.cache_dir: $UT_CACHE`
  (`/cache`) and the harness seeds it from `/opt/model-cache` (`ut_seed_cache`,
  Dockerfile.usertest:83 sets `EMBEDDING_CACHE_DIR=/cache`, which `src/guaipeca` does not read;
  the `embedding.cache_dir: $UT_CACHE` key written in step 2 is what selects the cache). A host
  run without the seeded cache may
  download once; the `--check-model` expectation is then the download lines, not the cached
  line.
- **No network.** `# ut-network: none`; the only network traffic is the container's own loopback
  (`127.0.0.1:8094`). Any download attempt is a harness setup failure, not a product defect.
- **Known defects expected.** The case set names none for this scenario, and every command,
  flag, path, port and endpoint cited above was checked against the tree with a `confirmed`
  verdict (table below). A non-empty `violations` list is therefore a new defect report, not a
  known seed.

## Verification of cited commands, flags, ports, paths and endpoints

Checked at `e9d1a9f00916d437eb6894b73bae420baa5c3b44` in the worktree
`/tmp/wt-user-test-atomic-publish-acceptance` (product code identical to `e7cfdbc`; the branch
tip `9998d20` adds `tests/user/p10_atomic_publish.sh` and docs-only updates on top of that
product tree).

| Claim in this procedure | Source (`file:line`) | Verdict |
|---|---|---|
| Global `--config` option and explicit config path | `src/guaipeca/cli.py:1109`, `:190-197` | confirmed |
| `guaipeca --version` exits 0 and prints bare `0.7.0` | `src/guaipeca/cli.py:1113`; `src/guaipeca/__init__.py:3`; `pyproject.toml:7` | confirmed |
| `guaipeca config validate` prints `Config is valid: <path>` and exits 0 on a valid config | `src/guaipeca/cli.py:1333-1341`, `:1033-1074` (print at `:1074`) | confirmed |
| `guaipeca --check-model` (top-level flag) loads config and checks/downloads the model | `src/guaipeca/cli.py:1115-1119`, `:1361-1363`, `:899-928` (cached line at `:919`) | confirmed |
| `guaipeca index [corpus]` subcommand and its stats/generation output | `src/guaipeca/cli.py:1124-1130`, `:343-419`, `:324-336` | confirmed |
| `guaipeca serve --transport http --port 8094` flags and override of `server.port` | `src/guaipeca/cli.py:1182-1185`, `:592-634` (port at `:598`, host at `:599`) | confirmed |
| Port `8094` on loopback `127.0.0.1` is a valid config; `server.host` example is loopback | `config/guaipeca.yaml:84-86`; `src/guaipeca/cli.py:599`, `:598` | confirmed (the port number is harness-chosen) |
| Corpus path `~/p10-corpus` via `corpora[].path` (tilde expanded) | `config/guaipeca.yaml:17-18`; `src/guaipeca/config.py:116-130` | confirmed |
| Data dir `~/p10-data` via `indexing.data_dir` (tilde expanded) | `config/guaipeca.yaml:72`; `src/guaipeca/config.py:166-176` | confirmed |
| Model cache `~/.guaipeca/models` default; `cache_dir` override to `$UT_CACHE` | `config/guaipeca.yaml:58`; `src/guaipeca/config.py:143-153` | confirmed |
| `~/.guaipeca/p10.yaml` is accepted as an explicit config path (harness-chosen) | `src/guaipeca/cli.py:190-197` | confirmed |
| Corpus directory is `<data_dir>/corpora/<corpus>`; pointer file is `current.json` | `src/guaipeca/index.py:248-250`; `src/guaipeca/layout.py:70`, `:82-84` | confirmed |
| Pointer JSON has `version`, `generation`, `published_at_unix`, `published_at_iso` | `src/guaipeca/layout.py:171-176` | confirmed |
| Pointer is validated fail-closed (missing/unreadable/version/name/folder) | `src/guaipeca/layout.py:103-151` | confirmed |
| Generation folders are named `gen-...`; staging folders are `.tmp-gen-...` | `src/guaipeca/layout.py:62-63`, `:87-100`, `:68`; `src/guaipeca/index.py:1858` | confirmed |
| `GET /health` is a custom route; handler returns status/server/version | `src/guaipeca/mcp_sdk/http.py:735`, `:1380`, `:1076-1080` | confirmed |
| `POST /mcp` is the SDK Streamable HTTP route at `streamable_http_path`, not a custom route; `_ROUTE_METHODS` records POST | `src/guaipeca/mcp_sdk/http.py:738`, `:1402-1405`, `:1379-1392` | confirmed |
| MCP `initialize` with `protocolVersion` `2025-11-25` returns `Mcp-Session-Id` | `tests/test_mcp_sdk_http.py:40`, `:118-142`; `tests/user/p3_serve_mcp.sh:114-124`; `docs/security.md:107` | confirmed |
| `Mcp-Session-Id` and `MCP-Protocol-Version: 2025-11-25` headers are accepted on subsequent POSTs | `tests/user/p3_serve_mcp.sh:133`, `:160`; `docs/security.md:107`; `tests/test_mcp_sdk_http.py:140-141` | confirmed |
| `Accept: application/json, text/event-stream` request header | `tests/test_mcp_sdk_http.py:122`; `tests/user/p3_serve_mcp.sh:117` | confirmed |
| `tools/call` tool `search` with `query`, `top_k`, `corpora`, `hybrid`; tool result is JSON in `content[0].text` | `src/guaipeca/mcp_server.py:117-154`, `:806-868`, `:990-999`; `src/guaipeca/search.py:373-384` | confirmed |
| `tools/call` tool `status`; fields `total_chunks`, `total_vectors`, `files_tracked`, `bm25_available` | `src/guaipeca/mcp_server.py:287-298`, `:901-902`; `src/guaipeca/search.py:1149-1167`; `src/guaipeca/index.py:2317-2327` | confirmed |
| Search envelope carries `results`, `total`, `hybrid`, `return_mode`; `total == len(final)` | `src/guaipeca/search.py:373-384` | confirmed |
| `No indexed content found. Run 'guaipeca index' first.` is the error when total indexed is zero | `src/guaipeca/search.py:211-217` (message at `:216`) | confirmed |
| Missing BM25 half is refused (`No BM25 index found...` / `No BM25 index for ...`) | `src/guaipeca/search.py:219-232`, `:436-437`, `:455-501` (`_missing_bm25_error`) | confirmed |
| Per-request freshness: `_FRESHNESS_TOOLS` includes `search` and `status`; `refresh_if_changed` is called before serving | `src/guaipeca/mcp_server.py:501-503`, `:798-804`; `src/guaipeca/search.py:1121-1146`; `src/guaipeca/index.py:1170-1216` | confirmed |
| A search request pins one corpus snapshot for dense+BM25+fusion | `src/guaipeca/search.py:188-201`, `:253-281` | confirmed |
| Publish is one pointer rename; staging folder assembled then renamed; pointer written after | `src/guaipeca/index.py:1843-1888` (`:1858`, `:1878`, `:1881`); `src/guaipeca/layout.py:154-191` (`os.replace` at `:184`) | confirmed |
| Load retry (`_STABLE_ATTEMPTS`), previous-snapshot fallback, `GenerationUnstable`, single swap | `src/guaipeca/index.py:48`, `:978-1036`, `:1061-1131`, `:1133-1145`, `:1147-1168` | confirmed |
| Previous generation retained; staging leftovers removed by prune | `src/guaipeca/index.py:1887`, `:1890-1946` (staging cleanup `:1930-1946`) | confirmed |
| `/health` body version equals the package version | `src/guaipeca/mcp_sdk/http.py:1080`; `src/guaipeca/__init__.py:3` | confirmed |
| Health route without a token on loopback answers 200 | `src/guaipeca/mcp_sdk/http.py:1076-1082`, `:1398-1399`; `src/guaipeca/cli.py:613-615` | confirmed |
| Seed chunking: one chunk per small `.md`; summary carries the heading text | `src/guaipeca/chunking.py:35-51`, `:111-118` | confirmed (checked with `chunk_text` on the four seed strings at this commit) |
| Scenario anchors: mechanism, loader refusal chain, per-request freshness | `docs/atomic-index-publish-design.md:24-57`, `:148-173`, `:221-230` | confirmed |
| Harness shape: `ut_*` helpers, `$UT_DATA`, `$UT_CACHE`, `$HOME`, `# ut-network: none`, fresh container, no `ss` | `tests/user/run.sh:1-191`, `tests/user/_lib.sh:1-70`, `tests/user/p9_ui_bind_refusal.sh:59`; `tests/user/p3_serve_mcp.sh:2`; `tests/user/p8_upload_e2e.sh:2` | confirmed |
| Temporary `$UT_DATA/p10-*` files and the reader script are procedure-created harness paths, removed in Teardown | not product paths; this procedure | confirmed (harness, not a product claim) |

No `wrong` or `not found` items. Line-number corrections made during this audit: `config/guaipeca.yaml`
server block is `:84-86` (not `:83-86`); `CorpusIndex.stats` is `:2317-2327` (not `:2316-2327`);
`_do_index` stats is `:1808-1828`; `mcp_server.py` result conversion is `:990-999`. Known defect
expected to surface: none named for this scenario at `e9d1a9f00916d437eb6894b73bae420baa5c3b44`
(product code `e7cfdbc`).
