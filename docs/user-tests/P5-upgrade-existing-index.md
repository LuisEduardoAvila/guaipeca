# P5 — Upgrade over an existing index from a previous release

**ID:** P5
**Purpose:** A user who indexed with the previous release (v0.6.0) upgrades the binary in place; the new
binary either keeps serving the old data dir, or says plainly why it cannot — it must **never** return
silent empty results over an index it cannot read.

**Re-scoped by guaipeca#193.** The index now lives in `corpora/<name>/gen-<id>/` named by
`corpora/<name>/current.json`; a flat v0.6.0 data dir has no pointer and is therefore **not read at
all**. Step 5's verdict is now deterministic: case (b), a loud `No indexed content found. Run
'guaipeca index' first.` with exit 1, and step 7 must perform a full rebuild
(`Files indexed: 3`). What this procedure still guards is the requirement that the refusal is loud,
clean and actionable — never exit 0 with empty results.

## Preconditions

- Two worktrees/clones of the repo: one at `v0.6.0` (previous release) and one at `HEAD` (current, v0.6.1).
- Two throwaway venvs, one per release. Both pinned to the same Python (3.13).
- A data dir shared by both runs: e.g. `$HOME/.guaipeca-p5/data` with its own config
  `$HOME/.guaipeca-p5/guaipeca.yaml`.
- A corpus of 3 small `.md` files (reuse P2's seed).
- Tags present: `git tag` lists `v0.5.0`, `v0.6.0`, `v0.6.1` (verified in this repo).

## Steps

### 1. Prepare config and corpus

```bash
rm -rf ~/.guaipeca-p5 && mkdir -p ~/.guaipeca-p5/data
rm -rf ~/corpus && mkdir -p ~/corpus
printf '# Retention policy\n\nBackups are kept for thirty days, then purged.\n' > ~/corpus/retention.md
printf '# On-call rotation\n\nThe on-call engineer is paged at 02:00 UTC.\n' > ~/corpus/oncall.md
printf '# Oracle HFM\n\nHFM metadata changes require a change ticket.\n' > ~/corpus/hfm.md

cat > ~/.guaipeca-p5/guaipeca.yaml <<EOF
corpora:
  - name: docs
    path: $HOME/corpus
    topic: "P5 docs"
    weight: 1.0
    extensions: [.md]
embedding:
  model: all-MiniLM-L6-v2
  dimensions: 384
  cache_dir: ~/.guaipeca-p5/models
indexing:
  data_dir: ~/.guaipeca-p5/data
server:
  transport: http
  port: 18090
  host: 127.0.0.1
EOF
```

The config shape and every key above appear in the sample (config/guaipeca.yaml) and
`tests/test_bind_exposure.py::TestServeRefusalIsClean` (indexing/server/corpora minimal shape).

### 2. Install the previous release (v0.6.0) into its own venv

```bash
cd /tmp && rm -rf gp-060 && git -C ~/src/guaipeca worktree add /tmp/gp-060 v0.6.0 2>/dev/null \
  || git clone --branch v0.6.0 --depth 1 https://github.com/LuisEduardoAvila/guaipeca.git /tmp/gp-060
cd /tmp/gp-060 && python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[all]"
guaipeca --version
```

`guaipeca --version` in v0.6.0 prints a bare version (the flag exists as of 0.6.0, CHANGELOG.md:575-576 /
CHANGELOG 0.6.0 §Added). Expect `0.6.0`.

### 3. Index with the old release

```bash
. /tmp/gp-060/.venv/bin/activate
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml index; echo "EXIT=$?"
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml search "how long are backups kept"; echo "EXIT=$?"
ls -la ~/.guaipeca-p5/data/corpora/docs
deactivate
```

### 4. Install the current release into a fresh venv

```bash
cd /path/to/guaipeca   # your current checkout
python3 -m venv /tmp/gp-current-venv && . /tmp/gp-current-venv/bin/activate
pip install -e ".[all]"
guaipeca --version; echo "EXIT=$?"
```

### 5. Point the NEW binary at the OLD data dir

```bash
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml search "how long are backups kept"; echo "EXIT=$?"
```

### 6. Status + JSON search on the old data dir

```bash
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml status; echo "EXIT=$?"
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml search "how long are backups kept" --json --hybrid
echo "EXIT=$?"
```

### 7. Re-index with the current binary (incremental on the old data)

```bash
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml index; echo "EXIT=$?"
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml search "how long are backups kept"; echo "EXIT=$?"
```

### 8. Serve the upgraded data dir on the current binary

```bash
guaipeca --config ~/.guaipeca-p5/guaipeca.yaml serve --transport http --port 18090 > /tmp/p5-serve.log 2>&1 &
PID=$!
sleep 8
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18090/health
kill $PID; wait $PID 2>/dev/null
deactivate
```

## Expected observable

| Step | Pass looks like |
|---|---|
| 2 | `0.6.0`. |
| 3 | Old release indexes (`Files indexed: 3`), searches with `Results: >=1`, and writes `~/.guaipeca-p5/data/corpora/docs/` containing the **flat** FAISS index, metadata and (v0.6.0+) a BM25 dir — no `current.json`, no `gen-*`. Record the file list. |
| 5 | Case (b) only, since #193: a **loud** refusal — exit `1`, `Error: No indexed content found. Run 'guaipeca index' first.` on stderr, no traceback. `status` reports 0 chunks and no BM25: it must not claim a healthy index over data it cannot read. |
| 6 | Same verdict as step 5. `--json` produces a parseable document; if results are empty, the document carries no `error` **only if** the index is genuinely readable and the corpus is empty (it is not — it holds 3 files). |
| 7 | A complete rebuild (`Files indexed: 3`) — the flat artefacts are not adopted — ending in working search and a `Published generation: gen-…` line. `ls ~/.guaipeca-p5/data/corpora/docs` then shows `current.json` and one `gen-*` folder; the old flat files are left in place and must be deleted by hand after verifying the rebuild. |
| 8 | `/health` returns `200`. |

## Failure signals

**FAIL (defect):**
- Step 5 returns exit `0`, `Results: 0`, **and** no error — while step 3 (old binary) returned ≥1 result
  from the same files. This is exactly the "silent empty results" class P5 exists to catch: the new
  binary cannot read the old index but reports success.
- Step 5/6 emits a Python traceback (uncaught exception) instead of a clean `Error:` line + exit `1`.
- Step 5 returns a stale/wrong chunk (e.g. a document that no longer exists) without triggering a rebuild
  — old chunks surviving a read by the new binary is a data-integrity bug.
- Step 6 `--hybrid` fails closed with "no BM25 index" **and** step 7's re-index never builds one
  (`status` shows `BM25 index: unavailable` after a successful re-index).
- Step 7 reports success but step 7's search still returns 0 results.
- Step 8 `/health` fails on a data dir the CLI could read.

**NOT a failure (false alarm):**
- A one-line warning on stderr that the index needs rebuilding, with exit `0` **and** working results
  after an automatic rebuild — if the current binary rebuilds transparently that is a valid outcome for
  step 7, but step 5 (read-only path) still must not claim empty results as success.
- `BM25 index: unavailable` right after upgrading **before** a re-index (the BM25 sidecar from v0.6.0 may
  be in a different generation directory; `_load_bm25` deliberately fails closed and stays silent to the
  user). Only report FAIL if it remains unavailable after step 7.
- Dimension mismatch is NOT expected here (both releases default to `all-MiniLM-L6-v2`, 384 dims); if you
  see "dimensions" in an error, your config was edited — fix the config before concluding anything.

## Teardown / cleanup

```bash
deactivate 2>/dev/null
rm -rf /tmp/gp-060 /tmp/gp-current-venv ~/.guaipeca-p5 ~/corpus /tmp/p5-serve.log
# if you used a worktree:
# git -C /path/to/guaipeca worktree remove /tmp/gp-060
```

## Covers

- `guaipeca.index:CorpusIndex` load path (pointer resolution; primary FAISS only — a missing or
  unreadable primary is refused, not substituted from `.fai.bak` or a previous generation folder;
  retry → whole previous snapshot → `GenerationUnstable` → previous snapshot kept; next reindex
  rebuilds; metadata read; `_load_bm25` signature check). The layout and the old → new path map are
  in `docs/atomic-index-publish-design.md`.
- `guaipeca.embedding:EmbeddingService` model cache reuse across releases (`cache_dir`).
- `guaipeca.search:Searcher.search` on a pre-existing data dir; `Searcher.status` (`bm25_available`).
- `guaipeca.cli:cmd_index` incremental path (`incremental: true`, SHA256 file hashing).
- `guaipeca.cli:cmd_serve` on an upgraded data dir.
- CHANGELOG `[0.6.1]` / `[0.6.0]` compatibility claims (v0.6.0 §Fixes: "No breaking changes").

## Assumptions / gaps

- **There is no explicit index schema-version constant** found in `src/guaipeca/index.py` (grep for
  `schema_version` matches only benchmark artifacts per CHANGELOG:43). So "fails loudly" depends on the
  loader's actual exception handling. This procedure does **not** assert a specific error string — it
  asserts the *observable contract* (≥1 result, or non-zero exit with a message). If the codebase adds a
  schema version later, tighten step 5's expected output to quote it.
- Using a `worktree add` requires running from a git checkout of the repo. The `git clone --branch v0.6.0`
  fallback needs network; if neither is possible, run only steps 4-8 against a data dir produced by a
  colleague's older run and mark step 2-3 unverified.
