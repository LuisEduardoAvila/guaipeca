#!/usr/bin/env bash
# P2 — Index a small corpus and prove the search round trip.
#
# What this file is for now: a *user* session that builds a real corpus, indexes
# it through the console script, and gets a cited chunk back — then feeds that
# chunk back through get-chunk, and shows incremental indexing works. It exists
# to catch wiring/regression bugs between the installed CLI, the config file and
# the on-disk index, which unit tests cannot see.
#
# WHAT WAS DROPPED AND WHY (reviewer: this procedure duplicated unit tests):
#   * `--json` parses / prints only JSON  -> tests/test_cli_json_output.py
#     (test_search_json_is_valid_json asserts json-only stdout, no prose).
#   * `--json` on error exits 1, empty stdout -> tests/test_cli_json_output.py
#     (test_search_json_error_exits_1_empty_stdout). The P2 copy used an
#     unknown corpus, which additionally pins a message no unit test owns; that
#     one assertion is KEPT below, the JSON-ness of it is not re-tested.
#   * `status --json` shape (files_tracked / total_chunks / bm25_available)
#     -> tests/test_cli_json_output.py (test_status_json_is_valid_json).
#   * `--top-k` honoured (len(results) <= k) -> tests/test_cli_json_output.py
#     plus test_hybrid.py's top_k tests; the flag parse was also redundant with
#     `Results:` count coverage that is not observable end-to-end otherwise, so
#     it is gone entirely.
#   * `--corpora` scoping, `--return-mode documents`, `--section-filter`,
#     `--hybrid` / `Mode: hybrid` line -> tests/test_cli_search_output.py
#     (per-mode rendering incl. section filter), tests/test_hybrid.py (fusion,
#     hybrid flag, config override), tests/test_rrf_rebalance.py (ranking).
#     These were CLI-rendering assertions over canned searcher output; the
#     unit tests cover them with the same dict shapes and no model load.
# What is kept: the four-file fixture, `index` (fresh + incremental + a newly
# added file), one human `search` proving a relevant cited chunk, and the
# get-chunk round trip from that hit. That is the part only a real run shows.

source "$(dirname "$0")/_lib.sh"
ut_require_clean_workspace
ut_seed_cache

echo "== build a corpus of four documents =="
mkdir -p "$HOME/docs/notes"
cat > "$HOME/docs/notes/faiss.md" <<'DOC'
# FAISS Index

## Vector Search

FAISS stores dense embedding vectors and answers nearest-neighbour queries.
Each corpus keeps its own FAISS index and a backup file written before writes.
DOC
cat > "$HOME/docs/notes/chunking.md" <<'DOC'
# Chunking

## Structure-Aware Splitting

The chunker splits on headings and treats markdown tables as atomic units so a
row never separates from its header. Chunk size defaults to 2000 characters.
DOC
cat > "$HOME/docs/notes/deploy.md" <<'DOC'
# Deployment

## Docker

The container image binds 0.0.0.0 on port 8090 and requires a bearer token when
the bind is not loopback. Mount a data volume at /data.
DOC
cat > "$HOME/docs/notes/cooking.md" <<'DOC'
# Cooking

## Bread

Sourdough needs a starter, flour, water and salt. Let it proof overnight in a
cool place and bake at 240 degrees in a covered dutch oven.
DOC

cat > "$HOME/.guaipeca/guaipeca.yaml" <<YAML
corpora:
  - name: notes
    path: $HOME/docs/notes
    topic: "Notes"
    weight: 1.0
    extensions: [.md]

embedding:
  model: all-MiniLM-L6-v2
  dimensions: 384
  cache_dir: $UT_CACHE

chunking:
  max_size: 2000
  overlap: 200
  table_aware: true
  split_on_headings: true

indexing:
  data_dir: $HOME/.guaipeca/data

search:
  hybrid: true
YAML

echo "== guaipeca index =="
guaipeca index > "$UT_DATA/index.txt" 2>&1
assert_eq "$?" "0" "index exits 0"
assert_contains "$UT_DATA/index.txt" "Files indexed: 4" "all four files indexed"

echo
echo "== search: the round trip a user actually performs =="
guaipeca search "nearest neighbour vectors" --top-k 2 > "$UT_DATA/s1.txt" 2>&1
assert_eq "$?" "0" "search exits 0"
assert_contains "$UT_DATA/s1.txt" "Results: " "reports a result count"
assert_contains "$UT_DATA/s1.txt" "faiss.md" "the relevant document is cited"
assert_contains "$UT_DATA/s1.txt" "Chunk ID: " "the hit carries a chunk id"

echo
echo "== an unknown corpus is a user error: exit 1, stderr, no stdout =="
# Kept from the trimmed --json block: the message/exit is a user-facing
# contract no unit test exercises (the JSON *rendering* around it was dropped).
guaipeca search "anything" --corpora nope --json > "$UT_DATA/s7.out" 2> "$UT_DATA/s7.err"
RC=$?
assert_eq "$RC" "1" "unknown corpus exits 1"
assert_file "$UT_DATA/s7.err" "error written to stderr"
if [ ! -s "$UT_DATA/s7.out" ]; then pass "stdout empty on error"; else fail "stdout not empty on error"; fi

echo
echo "== get-chunk round-trip from the search hit =="
CHUNK=$(python3 - "$UT_DATA/s1.txt" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
m = re.search(r"Chunk ID:\s*(\S+)", text)
print(m.group(1) if m else "")
PY
)
echo "chunk: $CHUNK"
if [ -n "$CHUNK" ]; then pass "a chunk id was scraped from human output"; else
    fail "no chunk id in search output"
    sed -n '1,30p' "$UT_DATA/s1.txt" | sed 's/^/      | /'
fi
guaipeca get-chunk "$CHUNK" > "$UT_DATA/chunk.json" 2>/dev/null
assert_eq "$?" "0" "get-chunk exits 0"
python3 - "$UT_DATA/chunk.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
assert d.get("text"), d
print("chunk chars:", len(d["text"]))
PY
assert_eq "$?" "0" "get-chunk returns text for the search hit"

echo
echo "== re-index is incremental; a new file is picked up =="
guaipeca index > "$UT_DATA/index2.txt" 2>&1
assert_eq "$?" "0" "re-index exits 0"
assert_contains "$UT_DATA/index2.txt" "Files skipped: 4" "unchanged files skipped"

cat > "$HOME/docs/notes/new.md" <<'DOC'
# Release Notes

## Version Notes

This release adds hybrid search over BM25 and FAISS with reciprocal rank fusion.
DOC
guaipeca index > "$UT_DATA/index3.txt" 2>&1
assert_eq "$?" "0" "index after adding a file exits 0"
assert_contains "$UT_DATA/index3.txt" "Files indexed: 1" "only the new file indexed"
guaipeca search "reciprocal rank fusion release" --top-k 1 > "$UT_DATA/s8.txt" 2>&1
assert_contains "$UT_DATA/s8.txt" "new.md" "the new document becomes searchable"

finish
