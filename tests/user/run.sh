#!/usr/bin/env bash
# Run one user-test procedure in a FRESH container.
#
#   tests/user/run.sh P1            # build (if needed) and run p1_fresh_install.sh
#   tests/user/run.sh p2            # case-insensitive; any script in this dir works
#   tests/user/run.sh p3 --rebuild  # force an image rebuild first
#
# Guarantees:
#   * a fresh container per invocation (--rm, generated name, no reuse);
#   * a disposable data dir and a model-cache volume, both created per run and
#     removed afterwards, so one test cannot see another's index or HOME;
#   * stdout, stderr and the exit code captured under tests/user/logs/;
#   * exit code = the procedure's, so a FAIL is a non-zero run.
#
# Environment:
#   GUAIPECA_UT_IMAGE   image tag (default: guaipeca:usertest)
#   DOCKER              docker client, if it is not the default `docker`
#
# Docker access: this host's docker socket needs the `docker` group. run.sh
# re-executes itself under `newgrp docker` when the socket is not reachable,
# so callers do not have to remember the dance.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
LOG_DIR="$HERE/logs"
IMAGE="${GUAIPECA_UT_IMAGE:-guaipeca:usertest}"
DOCKER_BIN="${DOCKER:-docker}"
DOCKERFILE="$REPO/Dockerfile.usertest"

# ---- re-exec under newgrp if docker is not reachable ------------------------
# The probe runs the client as the *current* user; a permission error means the
# group membership is missing in this process, which newgrp fixes. Under
# newgrp the probe passes and the flag stops the loop.
if [ "${_GUAIPECA_UT_NEWGRP:-0}" != "1" ]; then
    if ! "$DOCKER_BIN" info >/dev/null 2>&1; then
        export _GUAIPECA_UT_NEWGRP=1
        _SELF="$HERE/$(basename "${BASH_SOURCE[0]}")"
        # Forward the original argv as one shell-quoted word list.
        _ARGS=""
        for _a in "$@"; do
            _ARGS="$_ARGS $(printf '%q' "$_a")"
        done
        exec newgrp docker <<EOF
cd "$PWD" || exit 1
exec bash "$_SELF"$_ARGS
EOF
    fi
fi

usage() {
    sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit 2
}

[ $# -ge 1 ] || usage
PROC="$(echo "$1" | tr '[:lower:]' '[:upper:]')"
shift

REBUILD=0
for arg in "$@"; do
    case "$arg" in
        --rebuild) REBUILD=1 ;;
        -h|--help) usage ;;
        *) echo "run.sh: unknown option: $arg" >&2; usage ;;
    esac
done

SCRIPT=""
PROC_LC="${PROC,,}"
# Accept "P1", "p1", or a full script name ("p1_fresh_install"). A short stem
# matches the first script whose basename starts with it (p1 -> p1_*.sh).
for candidate in \
    "$HERE/${PROC_LC}.sh" \
    "$HERE/${PROC_LC}" \
    "$HERE"/"${PROC_LC}"_*.sh; do
    if [ -f "$candidate" ]; then SCRIPT="$candidate"; break; fi
done
if [ -z "$SCRIPT" ]; then
    echo "run.sh: no procedure named '$PROC' in $HERE" >&2
    echo "        available: $(cd "$HERE" && ls p*.sh 2>/dev/null | sed 's/\.sh$//' | tr '\n' ' ')" >&2
    exit 2
fi

# Short display tag for log names: P1 from p1_fresh_install.sh.
if [[ "$PROC_LC" == p[0-9]*_* ]]; then
    TAG="${PROC_LC%%_*}"
else
    TAG="$PROC_LC"
fi

mkdir -p "$LOG_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$LOG_DIR/${TAG}_${STAMP}.log"
META="$LOG_DIR/${TAG}_${STAMP}.meta"

# ---- build ------------------------------------------------------------------
echo "==> image: $IMAGE"
if [ "$REBUILD" = "1" ] || ! "$DOCKER_BIN" image inspect "$IMAGE" >/dev/null 2>&1; then
    echo "==> building $IMAGE from Dockerfile.usertest"
    BUILD_LOG="$LOG_DIR/build_${STAMP}.log"
    if ! "$DOCKER_BIN" build -t "$IMAGE" -f "$DOCKERFILE" "$REPO" 2>&1 | tee "$BUILD_LOG"; then
        echo "run.sh: BUILD FAILED (see $BUILD_LOG)" >&2
        tail -40 "$BUILD_LOG" >&2
        exit 3
    fi
    echo "==> build ok ($BUILD_LOG)"
else
    echo "==> using existing image (pass --rebuild to force a rebuild)"
fi

# ---- per-run disposable state ----------------------------------------------
UT_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/guaipeca-ut-$TAG.XXXXXX")"
DATA_DIR="$UT_ROOT/data"          # /ut/data   – config, corpora, index
mkdir -p "$DATA_DIR"
# Model cache volume: seeded in-container from the image's pre-cached /cache
# (see the procedure preamble) so a test can never write into the image layer
# and still starts warm — no live model download.
CACHE_DIR="$UT_ROOT/cache"
mkdir -p "$CACHE_DIR"

NAME="guaipeca-ut-$TAG-$(date +%s)-$$"
TOKEN_FILE="$UT_ROOT/auth_token"   # dummy test token, never committed
printf 'usertest-not-a-secret-%s\n' "$$" > "$TOKEN_FILE"

cleanup() {
    "$DOCKER_BIN" rm -f "$NAME" >/dev/null 2>&1 || true
    rm -rf "$UT_ROOT"
}
trap cleanup EXIT INT TERM

echo "==> container: $NAME (fresh)"
echo "==> data: $DATA_DIR"
echo "==> cache: $CACHE_DIR"
echo "==> log: $LOG"
echo

set -o pipefail
# Default: no network at all. Every implemented procedure drives its own server
# over the container's loopback, which exists with --network none, so none of
# them needs egress; the model comes from the seeded cache instead.
#
# A procedure may declare `# ut-network: host` on line 2 if it genuinely needs
# the host network namespace. That is a real loss of isolation: the container
# then shares the host's interfaces and its outbound connections, and its
# listeners collide with host ports. Prefer `none`.
NETWORK="${UT_NETWORK:-}"
if [ -z "$NETWORK" ]; then
    if grep -qE '^# *ut-network: *host' "$SCRIPT"; then
        NETWORK_MODE=host
    else
        NETWORK_MODE=none
    fi
else
    NETWORK_MODE="$NETWORK"
fi
echo "==> network: $NETWORK_MODE"

"$DOCKER_BIN" run --rm --name "$NAME" \
    --network "$NETWORK_MODE" \
    --volume "$DATA_DIR:/ut/data" \
    --volume "$CACHE_DIR:/cache" \
    --tmpfs /tmp:rw,size=256m \
    --env HOME=/home/tester \
    --env EMBEDDING_CACHE_DIR=/cache \
    --env UT_DATA=/ut/data \
    --env UT_CACHE=/cache \
    --env UT_IMAGE_CACHE=/opt/model-cache \
    --env UT_LOG_PATH="$(basename "$LOG")" \
    --env GUAIPECA_UT_DUMMY_TOKEN_FILE=/run/usertest/auth_token \
    --volume "$TOKEN_FILE:/run/usertest/auth_token:ro" \
    --volume "$HERE:/ut/procedure:ro" \
    "$IMAGE" \
    bash "/ut/procedure/$(basename "$SCRIPT")" 2>&1 | tee "$LOG"
RC=${PIPESTATUS[0]}

{
    echo "procedure=$PROC"
    echo "script=$(basename "$SCRIPT")"
    echo "image=$IMAGE"
    echo "container=$NAME"
    echo "utc=$STAMP"
    echo "exit_code=$RC"
} > "$META"

echo
echo "==> exit code: $RC"
echo "==> log tail:"
tail -20 "$LOG"
exit "$RC"
