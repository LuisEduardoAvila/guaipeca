# Shared preamble for user-test procedures — sourced, not executed.
#
# Contract with run.sh:
#   UT_DATA      writable dir, mounted per run and thrown away afterwards
#   UT_CACHE     writable model-cache volume, seeded from the image cache here
#   UT_IMAGE_CACHE  the build-time model cache inside the image (read-only)
#
# A procedure is a *user session*: everything it does goes through the installed
# `guaipeca` console script, under $HOME, with the config a user would write.
# It never imports the package or runs from the source tree.

set -uo pipefail

PASSED=0
FAILED=0

pass() { PASSED=$((PASSED + 1)); printf 'PASS  %s\n' "$*"; }
fail() { FAILED=$((FAILED + 1)); printf 'FAIL  %s\n' "$*"; }

# assert_contains <haystack-file> <needle> <label>
assert_contains() {
    if grep -qF -- "$2" "$1"; then pass "$3"; else
        fail "$3 (missing: $2)"; sed -n '1,40p' "$1" | sed 's/^/      | /'
    fi
}

# assert_not_contains <haystack-file> <needle> <label>
assert_not_contains() {
    if grep -qF -- "$2" "$1"; then
        fail "$3 (unexpected: $2)"
    else pass "$3"; fi
}

# assert_eq <actual> <expected> <label>
assert_eq() {
    if [ "$1" = "$2" ]; then pass "$3"; else fail "$3 (expected '$2', got '$1')"; fi
}

# assert_file <path> <label>
assert_file() {
    if [ -s "$1" ]; then pass "$2"; else fail "$2 (missing or empty: $1)"; fi
}

finish() {
    printf '\n== %s: %d passed, %d failed\n' "$(basename "$0")" "$PASSED" "$FAILED"
    [ "$FAILED" -eq 0 ] || exit 1
    exit 0
}

# ut_seed_cache — copy the image's pre-cached model into the writable volume.
# Done here (not in the Dockerfile) so the image layer stays immutable and each
# run gets an independent cache that no run can leave in a half-written state.
ut_seed_cache() {
    if [ -n "$(ls -A "$UT_CACHE" 2>/dev/null)" ]; then
        echo "cache already seeded: $UT_CACHE"
        return 0
    fi
    echo "seeding model cache: $UT_IMAGE_CACHE -> $UT_CACHE"
    cp -a "$UT_IMAGE_CACHE"/. "$UT_CACHE"/
}

# ut_require_clean_workspace — a user starts with nothing under ~/.guaipeca.
ut_require_clean_workspace() {
    rm -rf "$HOME/.guaipeca"
    mkdir -p "$HOME/.guaipeca"
}

ut_token() {
    tr -d '\n' < "$GUAIPECA_UT_DUMMY_TOKEN_FILE"
}
