# P2 — Index then search (the README happy path)

**ID:** P2
**Purpose:** A user who followed P1 (or already has a working config) can index a small corpus and get
back cited chunks from `guaipeca search`, in both human and JSON form, with `--hybrid` working.

## Preconditions

- Guaipeca installed in a venv (`pip install -e ".[all]"`), shell activated.
- Model already cached OR network available for the first embed (`guaipeca --check-model` first if unsure).
- A config at `~/.guaipeca/guaipeca.yaml` with **one** corpus named `docs` pointing at a folder that
  exists, e.g. copied from P1 step 6. Verify:
  ```bash
  guaipeca config validate
  ```
  Expected: `Config is valid: /home/<you>/.guaipeca/guaipeca.yaml`, exit `0` (cli.py `cmd_config_validate`).
- A corpus of at least 3 small `.md` files with distinct topics. Reproducible seed:
  ```bash
  rm -rf ~/corpus && mkdir -p ~/corpus
  printf '# Retention policy\n\nBackups are kept for thirty days, then purged.\n' > ~/corpus/retention.md
  printf '# On-call rotation\n\nThe on-call engineer is paged via the phone tree at 02:00 UTC.\n' > ~/corpus/oncall.md
  printf '# Oracle HFM\n\nHFM metadata changes require a change ticket and a validation run.\n' > ~/corpus/hfm.md
  ```

## Steps

### 1. Fresh index

```bash
guaipeca index; echo "EXIT=$?"
```

### 2. Search, human output

```bash
guaipeca search "how long are backups kept"; echo "EXIT=$?"
```

### 3. Search, JSON output

```bash
guaipeca search "how long are backups kept" --json | tee /tmp/p2-search.json | python3 -m json.tool > /dev/null; echo "EXIT=$?"
jq -r '.results[0].chunk_id' /tmp/p2-search.json
jq -e '.results | length > 0' /tmp/p2-search.json
```

(`jq` is only a convenience for reading the payload — `python3 -m json.tool` already proves it parses.)

### 4. Hybrid search

```bash
guaipeca search "Oracle HFM validation" --hybrid; echo "EXIT=$?"
```

### 5. Top-k and corpus filter

```bash
guaipeca search "policy" --top-k 1 --corpora docs; echo "EXIT=$?"
```

### 6. Incremental re-index

```bash
guaipeca index; echo "EXIT=$?"
```

## Expected observable

| Step | Pass looks like |
|---|---|
| 1 | `[docs]` / `Files indexed: 3` / `Chunks created:` ≥ 3 / `Files skipped: 0` / `Duration: Nms`; exit `0`. |
| 2 | `Query: how long are backups kept`, `Results: N` with `N >= 1`, then numbered results, each with `[docs] <summary>`, `Location:`, `Topic:`, `Score:`, `Chunk ID:` (format `docs:<id>`) — cli.py `cmd_search` chunk branch. The top result's text concerns the thirty-day retention. Exit `0`. |
| 2 first result | The `Chunk ID:` value is non-empty and can be fed to `guaipeca get-chunk <chunk_id>`, which returns JSON containing the chunk `text`. |
| 3 | `--json` prints **only** a JSON document (no `Query:` prose). Keys include `query`, `results`, `total`. `jq -e` exits `0`. |
| 4 | Output begins with `Mode: hybrid (BM25 + FAISS)` (cli.py `cmd_search`, `result.get('hybrid')`), results ≥ 1, top hit is the HFM chunk. Exit `0`. |
| 5 | Exactly one result block (or `Results: 1`); exit `0`. |
| 6 | `Files indexed: 0`, `Files skipped: 3` (incremental hash match, [Incremental indexing](../../README.md#features)). Exit `0`. **No** `0 files matched` warning. |

## Failure signals

**FAIL (defect):**
- `Results: 0` on step 2 for a query whose answer is plainly in the corpus (and the corpus is not
  empty per step 1). Empty results in chunks mode with no `max_distance` configured is a retrieval bug.
- `--json` output is not valid JSON, or is prefixed by human text (breaks `| jq`).
- `--json` on an **error** writes anything to stdout instead of stderr ([output contract](../CLI.md#commands) promises empty
  stdout + exit 1).
- `--hybrid` prints `Mode: hybrid` but the top hit is clearly off-topic while a dense-only search
  (step 2) found the right chunk — that is silent ranking loss in RRF fusion.
- `--hybrid` fails with an error mentioning a missing BM25 index on a corpus that step 1 just indexed
  (`search_bm25` fails closed by design — if the index was never built after a successful `index`, that is
  a defect in the BM25 build path).
- Step 6 reports `Files indexed: 3` again (incremental hashing broken — every run re-embeds).
- Any command exits `1` with `Chunk not found`/`corpus not found` for a corpus you just indexed.

**NOT a failure (false alarm):**
- A lower-ranked chunk about the on-call rotation appears for the "policy" query — that word appears in
  nothing; check the seeded files before calling it a ranking bug.
- `--top-k 1` returning `Results: 1` when more chunks exist — that is the flag working.
- Scores differ slightly between runs with and without `--hybrid` — expected; RRF re-ranks.
- The first `index` being slow — model load + first embedding.

## Teardown / cleanup

```bash
rm -f /tmp/p2-search.json
# Keep ~/corpus and ~/.guaipeca if you are continuing to P3; otherwise:
# rm -rf ~/corpus ~/.guaipeca
```

To re-run from scratch deterministically: `guaipeca index --force` (cli.py `p_index --force`) then repeat.

## Covers

- `guaipeca.cli:cmd_index` → `Searcher.index_corpus` (incremental SHA256 path, `indexing.incremental: true`).
- `guaipeca.cli:cmd_search` and `_create_services` (converter + embedder + searcher wiring).
- `guaipeca.search:Searcher.search` (dense ranking, `top_k`, `corpora`, `hybrid` override).
- `guaipeca.search:Searcher.search_bm25` and RRF fusion (`search.rrf_k`, `bm25_weight`, `dense_weight`
  in config/guaipeca.yaml).
- `guaipeca.cli:_emit` / `_print_json` (JSON payload identical to the MCP `search` tool's content).
- `guaipeca.cli:cmd_get_chunk` via the round-trip on the returned `chunk_id`.
