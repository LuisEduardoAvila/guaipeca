# Task list — guaipeca#139 stale BM25 generation invalidation (bug fix)

Worktree HEAD 62f7377 (main + PR #170). Reproduction confirmed on current code (see triage.md). Equal-count trap: chunk.id excludes text, so a signature must hash ordered texts, not ids/counts. Derived from triage.md + premises.md; premises.md wins on conflict. Branches on a shared PR #170; publish deferred to pre-push.

- [ ] **T1 — Add failing reproductions (red checkpoint, no commit).**
  Files: new `tests/test_bm25_stale_index.py`; helpers `_make_index`, `_chunk`, `_reload`.
  Tests: `test_failed_equal_count_rebuild_discards_stale_generation`,
  `test_empty_rebuild_removes_dir_and_reload_has_no_index`,
  `test_crash_window_new_metadata_old_bm25_dir_fails_closed`,
  `test_missing_signature_sidecar_fails_closed`; green guard
  `test_successful_save_reload_keeps_live_retriever`.
  Failure injection: monkeypatch `bm25s.BM25.index` to raise, then `_build_bm25_index(new)` + `_save()`.
  Decision (P3): "The signature must be computed from the ordered texts the BM25 build consumed."
  Equal-count trap: old and new are both one chunk with the same id (source+heading+offset
  unchanged), so a count/id check would pass the repro and must not be used; assert the ids
  are equal and that HEAD returns one stale `oldtoken` hit mapped to the new text.
  Acceptance: on 62f7377, `pytest -q tests/test_bm25_stale_index.py` = 4 failed, 1 passed;
  failures show stale dir present and `has_bm25_index is True`.

- [ ] **T2 — Implement P1/P2/P3 in `src/guaipeca/index.py`; commit tests+fix (first commit, green).**
  Symbols: module `_bm25_signature(texts)` (SHA256 over NUL-joined ordered texts),
  `BM25_SIGNATURE_FILE`, rewritten `_save_bm25`/`_load_bm25`; stdlib `hashlib`, `shutil`.
  P1: "when `_bm25_retriever is None`, it must remove `self.bm25_path` (recursively,
  tolerating absence)" — directory or legacy file, log and swallow `OSError`.
  P2: "Write into a sibling temp dir ... place the signature sidecar ... then swap it over
  the live dir" — `mkdtemp(dir=index_dir)`, `save(tmp, corpus=_bm25_corpus_texts)`, sidecar
  `{"signature": _bm25_signature(_bm25_corpus_texts)}`, rmtree old, `os.replace(tmp, live)`,
  `_fsync_dir`, remove temp on any pre-swap failure.
  P3: "At load time, compute it from the current `self._chunks` texts and compare to the
  sidecar. On mismatch, missing sidecar, or any load error, set `self._bm25_retriever = None`"
  — warning, no disk mutation. P4: `has_bm25_index` unchanged.
  Library check (bm25s 0.3.17): `save()` creates `path` (`mkdir(parents=True, exist_ok=True)`)
  and writes `data.csc.index.npy`, `indices.csc.index.npy`, `indptr.csc.index.npy`,
  `vocab.index.json`, `params.index.json`, `corpus.jsonl`, `corpus.mmindex.json`; `load()`
  reads params+vocab+the three arrays (`corpus.jsonl` only with `load_corpus=True`), so an
  extra sidecar is inert.
  Acceptance: all five T1 tests pass; `/tmp/opencode/repro139.py` shows failed-rebuild dir
  False and reload `has_bm25_index` False. Commit `fix #139: invalidate stale BM25 generations`.

- [ ] **T3 — Regression pass (no commit unless a break appears).**
  Decision: none; P4 verification.
  Tests: all of `tests/test_searcher_bm25.py`, `tests/test_hybrid.py`,
  `tests/test_hybrid_default.py`, `tests/test_eval_retrieval.py`, `tests/test_eval_benchmark.py`,
  then `pytest -q`.
  Happy-path check: `test_searcher_bm25.py` builds/uses BM25 in memory and never saves or
  loads; `test_hybrid_default_returns_bm25_hits` and the `indexed_corpus` fixture call
  `index_corpus`, which builds+saves a signed generation in one pass; `test_bm25_index_dir_exists`
  and `test_bm25_index_persists_to_disk` still see the swapped dir; eval benchmark indexes
  then evaluates in-process; eval retrieval uses mocks. Baseline confirmed green: 16 passed
  in `test_searcher_bm25.py`, 2 in `test_hybrid_default.py`.
  Acceptance: green; any break is fixed only in `index.py` and folded into T2.

- [ ] **T4 — CHANGELOG; commit (docs-only, green).**
  File: `CHANGELOG.md`, `## [Unreleased]` → `### Fixed`, one bullet: failed/empty BM25
  rebuilds delete the generation; saves swap a signature-stamped generation; loads validate
  the signature over current ordered chunk texts and fail closed until reindex.
  Tests: none. Acceptance: `python3 tools/check_sanitised.py` exits 0; commit `docs: changelog for #139`.

