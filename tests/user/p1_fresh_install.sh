#!/usr/bin/env bash
# P1 — Fresh install, first index, first search.
#
# A user unpacks the image, writes the config by hand (one corpus, a folder
# with two markdown files), checks the model is present, indexes, and
# searches. Asserts the console script works, ~/.guaipeca is writable, the
# model is served from the cache (no download), the index lands in the data
# dir, and search returns a relevant chunk.

source "$(dirname "$0")/_lib.sh"
ut_require_clean_workspace
ut_seed_cache

echo "== guaipeca on PATH =="
assert_eq "$(command -v guaipeca)" "/opt/venv/bin/guaipeca" "console script is installed on PATH"
guaipeca --version > "$UT_DATA/version.txt" 2>&1
assert_contains "$UT_DATA/version.txt" "0." "guaipeca --version prints a version"

echo
echo "== user writes ~/.guaipeca/guaipeca.yaml =="
mkdir -p "$HOME/docs/corpus"
cat > "$HOME/docs/corpus/rag-overview.md" <<'DOC'
# RAG Overview

## Retrieval-Augmented Generation

Retrieval-Augmented Generation combines a document retriever with a language
model. Documents are chunked, embedded into vectors with an embedding model,
and stored in a FAISS index. At query time the question is embedded with the
same model and the nearest chunks are returned as grounding context.

## Hybrid Search

Hybrid search fuses BM25 sparse keyword hits with dense FAISS vectors using
Reciprocal Rank Fusion, so exact identifiers and semantic matches both survive.
DOC

cat > "$HOME/docs/corpus/deployment.md" <<'DOC'
# Deployment Notes

## Container Deployment

The container binds 0.0.0.0 and therefore requires a bearer token. Mount the
data volume at /data and index with the guaipeca CLI inside the container.

## Systemd Deployment

Install the unit, then run guaipeca serve with the http transport on port 8090.
DOC

cat > "$HOME/.guaipeca/guaipeca.yaml" <<YAML
corpora:
  - name: notes
    path: $HOME/docs/corpus
    topic: "User notes"
    weight: 1.0
    extensions: [.md, .txt]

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
  incremental: true

server:
  transport: both
  port: 8090
  host: 127.0.0.1
YAML
assert_file "$HOME/.guaipeca/guaipeca.yaml" "config written under HOME (~/.guaipeca)"

echo
echo "== unedited sample config is refused with exit 2 =="
# The reported user case: copy the sample config to ~/.guaipeca/ and never edit
# it. The CLI must fail closed with exit 2 (not 1, not 0) and no traceback, so a
# script can tell "misconfigured" from "index failed".
#
# The sample is carried as a fixture (fixtures/sample-config.yaml, a verbatim
# copy of the repo's config/guaipeca.yaml) rather than located inside the
# image. An installed wheel does not ship config/, which is exactly the defect
# this asserts (#183): asking the image where the sample is would skip the test
# precisely when the bug is present. A fixture keeps the assertion running, so
# the defect shows up as a FAIL on the exit code, where it belongs.
SAMPLE="$(dirname "$0")/fixtures/sample-config.yaml"
if [ -f "$SAMPLE" ]; then
    cp "$HOME/.guaipeca/guaipeca.yaml" "$UT_DATA/real-config.yaml"
    cp "$SAMPLE" "$HOME/.guaipeca/guaipeca.yaml"
    guaipeca index > "$UT_DATA/sample-index.txt" 2>&1
    assert_eq "$?" "2" "unedited sample config exits 2 (not 1, not 0)"
    assert_contains "$UT_DATA/sample-index.txt" "refusing to index with the unmodified sample config" "sample guard message"
    assert_not_contains "$UT_DATA/sample-index.txt" "Traceback" "sample guard prints no traceback"
    assert_not_contains "$UT_DATA/sample-index.txt" "Files indexed:" "sample guard does not partially index"
    cp "$UT_DATA/real-config.yaml" "$HOME/.guaipeca/guaipeca.yaml"
else
    echo "FAIL  sample fixture missing: $SAMPLE"
    fail "sample config fixture is present"
fi

echo
echo "== guaipeca --check-model (must hit the pre-cached model) =="
# Belt and braces: if anything tried to fetch, this would be the place.
guaipeca --check-model > "$UT_DATA/check_model.txt" 2>&1
assert_eq "$?" "0" "guaipeca --check-model exits 0"
assert_contains "$UT_DATA/check_model.txt" "is cached at $UT_CACHE" "model reported as cached in the volume"
assert_contains "$UT_DATA/check_model.txt" "Model 'all-MiniLM-L6-v2'" "reported model name"
assert_not_contains "$UT_DATA/check_model.txt" "Failed to download" "no download attempted"

echo
echo "== guaipeca index =="
guaipeca index > "$UT_DATA/index.txt" 2>&1
assert_eq "$?" "0" "guaipeca index exits 0"
assert_contains "$UT_DATA/index.txt" "[notes]" "index reports the corpus"
assert_contains "$UT_DATA/index.txt" "Files indexed: 2" "both markdown files indexed"

assert_file "$HOME/.guaipeca/data/corpora/notes/faiss_index.fai" "FAISS index written under ~/.guaipeca/data/corpora"
assert_file "$HOME/.guaipeca/data/corpora/notes/metadata.json" "metadata.json written"
assert_file "$HOME/.guaipeca/data/corpora/notes/file_hashes.json" "file_hashes.json written"

echo
echo "== guaipeca index again (incremental) =="
guaipeca index > "$UT_DATA/index2.txt" 2>&1
assert_eq "$?" "0" "second index exits 0"
assert_contains "$UT_DATA/index2.txt" "Files skipped: 2" "unchanged files skipped on re-index"

echo
echo "== guaipeca status =="
guaipeca status > "$UT_DATA/status.txt" 2>&1
assert_eq "$?" "0" "guaipeca status exits 0"
assert_contains "$UT_DATA/status.txt" "[notes]" "status lists the corpus"

echo
echo "== guaipeca search =="
guaipeca search "how does reciprocal rank fusion combine keyword and vector results" \
    --top-k 3 > "$UT_DATA/search.txt" 2>&1
assert_eq "$?" "0" "search exits 0"
assert_contains "$UT_DATA/search.txt" "Results: " "search reports a result count"
assert_contains "$UT_DATA/search.txt" "[notes]" "top hit comes from the corpus"
assert_contains "$UT_DATA/search.txt" "rag-overview.md" "top hit is the RAG document"

echo
echo "== guaipeca search --json (scripting surface) =="
guaipeca search "container bearer token" --json > "$UT_DATA/search.json" 2>"$UT_DATA/search.json.err"
assert_eq "$?" "0" "search --json exits 0"
python - "$UT_DATA/search.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
results = data.get("results") or []
print("total:", data.get("total"), "first:", results[0].get("filename") if results else None)
assert data.get("total", 0) > 0, "no results"
assert any("deployment.md" in (r.get("filename") or "") for r in results), "deployment.md not in results"
PY
assert_eq "$?" "0" "JSON parse + deployment.md among results"

echo
echo "== guaipeca list-documents =="
guaipeca list-documents > "$UT_DATA/list.txt" 2>&1
assert_eq "$?" "0" "list-documents exits 0"
assert_contains "$UT_DATA/list.txt" "deployment.md" "deployment.md listed"

finish
