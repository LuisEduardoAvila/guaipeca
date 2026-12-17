#!/usr/bin/env bash
# ut-network: none
#
# P9 — `guaipeca ui` refuses a public bind with no token, as a real process.
#
# The refusal text ("no ui.auth_token is configured", "Set
# GUAIPECA_UI_AUTH_TOKEN ...") is covered by unit tests, but those replace
# run_ui with a fake, so the *process-level* exit path — config load, the bind
# check, sys.exit(1), no traceback, nothing left listening — was never run.
# A user who edits ui.host to 0.0.0.0 and restarts the service must see one
# clean error and an exit code their supervisor can act on. This procedure runs
# the real console script and asserts exactly that, plus:
#   * the same config with GUAIPECA_UI_AUTH_TOKEN set is NOT refused (the
#     message's suggested remedy really works) — it starts and answers;
#   * with the token, `127.0.0.1` remains fine without one (loopback default).
#
# No network is needed: 0.0.0.0 is refused before a socket is opened, and the
# positive case binds the container's own loopback.

source "$(dirname "$0")/_lib.sh"
ut_require_clean_workspace
ut_seed_cache

PORT=8095

mkdir -p "$HOME/docs/corpus"
cat > "$HOME/docs/corpus/notes.md" <<'DOC'
# Notes

## Contents

A short document so the UI has something to list.
DOC

write_config() {  # write_config <ui-host>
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

ui:
  host: $1
  port: $PORT
YAML
}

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

write_config "0.0.0.0"

echo "== guaipeca ui --port $PORT with ui.host 0.0.0.0 and no token =="
# -u is explicit: the container may carry a stale token in the environment and
# the point is the "nothing configured" path.
env -u GUAIPECA_UI_AUTH_TOKEN -u GUAIPECA_AUTH_TOKEN -u GUAIPECA_SERVER_AUTH_TOKEN \
    guaipeca ui --port "$PORT" > "$UT_DATA/ui-refusal.log" 2> "$UT_DATA/ui-refusal.err"
RC=$?
assert_eq "$RC" "1" "public UI bind with no token exits 1"
assert_file "$UT_DATA/ui-refusal.err" "refusal is written to stderr"
assert_contains "$UT_DATA/ui-refusal.err" "refusing to serve an unauthenticated public bind" \
    "stderr explains the refusal"
assert_contains "$UT_DATA/ui-refusal.err" "ui.host='0.0.0.0'" "stderr names the offending ui.host"
assert_contains "$UT_DATA/ui-refusal.err" "ui.auth_token" "stderr names ui.auth_token"
assert_contains "$UT_DATA/ui-refusal.err" "GUAIPECA_UI_AUTH_TOKEN" "stderr names GUAIPECA_UI_AUTH_TOKEN"
assert_not_contains "$UT_DATA/ui-refusal.err" "Traceback" "no traceback on refusal"
assert_not_contains "$UT_DATA/ui-refusal.log" "Traceback" "no traceback on stdout either"
if [ ! -s "$UT_DATA/ui-refusal.log" ]; then
    pass "nothing on stdout (a supervisor logs one line, not a banner)"
else
    fail "stdout not empty on refusal"
    sed -n '1,10p' "$UT_DATA/ui-refusal.log" | sed 's/^/      | /'
fi
if port_listening "$PORT"; then
    fail "something is still listening on $PORT after the refusal"
else
    pass "nothing listens on $PORT after the refusal"
fi

echo
echo "== the same bind WITH GUAIPECA_UI_AUTH_TOKEN starts and serves =="
TOKEN="$(ut_token)"
GUAIPECA_UI_AUTH_TOKEN="$TOKEN" guaipeca ui --port "$PORT" \
    > "$UT_DATA/ui-token.log" 2>&1 &
UI_PID=$!
stop_ui() {
    kill "$UI_PID" 2>/dev/null || true
    wait "$UI_PID" 2>/dev/null || true
}
trap 'stop_ui' EXIT

READY=0
for i in $(seq 1 120); do
    if ! kill -0 "$UI_PID" 2>/dev/null; then break; fi
    if port_listening "$PORT"; then READY=1; break; fi
    sleep 0.5
done
if [ "$READY" = "1" ]; then pass "UI with a token listens on $PORT"; else
    fail "UI with a token did not start listening"
    sed -n '1,40p' "$UT_DATA/ui-token.log" | sed 's/^/      | /'
fi
# Anonymous request is redirected to the login page (the gate is on).
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" || true)
assert_eq "$CODE" "303" "an anonymous GET / is redirected to /login"
LOC=$(curl -s -o /dev/null -D - "http://127.0.0.1:$PORT/" 2>/dev/null \
    | awk 'BEGIN{IGNORECASE=1} /^location:/ {gsub(/\r/,"",$2); print $2}')
assert_eq "$LOC" "/login" "redirect target is /login"
assert_not_contains "$UT_DATA/ui-token.log" "Traceback" "started server logged no traceback"
stop_ui
trap - EXIT
if port_listening "$PORT"; then
    fail "port $PORT still listening after the UI was stopped"
else
    pass "port $PORT is free after the UI stopped"
fi

echo
echo "== ui.host 127.0.0.1 with no token is allowed (loopback default) =="
write_config "127.0.0.1"
env -u GUAIPECA_UI_AUTH_TOKEN -u GUAIPECA_AUTH_TOKEN -u GUAIPECA_SERVER_AUTH_TOKEN \
    guaipeca ui --port "$PORT" > "$UT_DATA/ui-loopback.log" 2>&1 &
UI_PID=$!
trap 'stop_ui' EXIT
READY=0
for i in $(seq 1 120); do
    if ! kill -0 "$UI_PID" 2>/dev/null; then break; fi
    if port_listening "$PORT"; then READY=1; break; fi
    sleep 0.5
done
if [ "$READY" = "1" ]; then pass "loopback UI with no token starts"; else
    fail "loopback UI with no token did not start"
    sed -n '1,40p' "$UT_DATA/ui-loopback.log" | sed 's/^/      | /'
fi
CODE=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" || true)
assert_eq "$CODE" "200" "without a token the loopback UI serves without a login gate"
stop_ui
trap - EXIT

finish
