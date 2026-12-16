# Task list — guaipeca#68 index/core pass

Base 768dacc. Committed before implementation so the implementer reads a hash.
Derived from triage.md and premises.md; premises.md wins on conflict.

- [ ] **1. SI-9 — one sha256 helper (pure refactor).**
  Files: new `src/guaipeca/hashing.py` `sha256_file(path: str | Path) -> str` (8192-byte reads); `index.py` delete `CorpusIndex._file_hash` and rewrite `:1000`; `converter.py` delete `_file_hash` and rewrite `:650`; `uploads.py` delete `_sha256_file`, rewrite the seven call sites.
  Decision: "add `src/guaipeca/hashing.py` with `sha256_file(path: str | Path) -> str` (8192-byte reads, same digest). Replace all three." `_file_hash` is deleted, not delegated.
  Tests: none new — digest bytes unchanged; rely on the existing `tests/test_uploads_core.py`, `tests/test_incremental_stale_chunks.py`, `tests/test_hybrid.py`.
  Docs: none (internal helper); CHANGELOG: none (same digest). Accept: `grep -rn "_file_hash\|_sha256_file" src/` is empty and the full suite is green.
- [ ] **2. SI-5 — delete dead ToC properties.**
  Files: `index.py` delete `CorpusIndex.toc_trees` (`:1400`) and `CorpusIndex.section_map` (`:1407`); keep `_toc_trees`/`_section_map` internals.
  Decision: "delete both properties. Do not add replacements."
  Tests: none new — no production or test caller; `tests/test_toc_features.py` reads `_section_map`, not the property.
  Docs: none (uncalled internal API); CHANGELOG: none. Accept: neither property resolves and the full suite is green.
- [ ] **3. SI-7 — single cache lookup in `embed_query`.**
  Files: `embedding.py` `EmbeddingService.embed_query`: delete the `_cache_key`/`_cache.get` pre-check and the "embed() already cached it" comment; return `self.embed([text])[0]`.
  Decision: "one lookup path ... delete the pre-check and let `embed()` do it ... Delete the false comment."
  Tests: none new — `tests/test_fmem_port.py::TestEmbeddingServiceCache::test_embed_uses_cache` still records a hit on the second call.
  Docs: none (no behaviour difference); CHANGELOG: none. Accept: one cache read per query and the existing suite is green.
- [ ] **4. SI-8 — deterministic pressure tests for the cache knob.**
  Files: new `tests/test_embedding_cache_pressure.py` exercising `EmbeddingCache.put`/`_is_memory_pressure_high`; set `sys.modules["psutil"] = None` and monkeypatch `builtins.open` with fake `/proc/meminfo` lines — patch the reader, not the filesystem.
  Decision: "keep the knob ... Add unit tests that drive it deterministically ... assert `put()` evicts down to `int(maxsize * 0.7)` under pressure."
  Cases: a 900/1000 MiB meminfo makes 10→7 then insert→8; no-pressure keeps 10; no psutil and unreadable meminfo → `False`.
  Docs: none (tests only); CHANGELOG: none. Accept: the new tests pass and the full suite is green.
- [ ] **5. SI-4e — drop unused `headings` parameter.**
  Files: `embedding.py` `EmbeddingService.embed`: remove `headings`, its docstring lines and the `effective_texts` branch. Current callers pass texts only (`index.py:913,1050`, `embedding.py:299,393`, `mcp_server.py:688`, `cli.py:805`) — no edit to the deferred files.
  Decision: "remove the parameter and its branch. If the branch contains behaviour that `index.py` reimplements, note it, do not port it." It preprocesses via `zip(texts, headings)`; `index.py` already calls `preprocess_text` — do not port.
  Tests: none to update — no test passes `headings=` (`grep` finds only `split_on_headings=`); rely on the existing suite.
  Docs: `docs/ARCHITECTURE.md` "Embedding Pipeline → Content preprocessing" (`:143`) now says `index.py` preprocesses; CHANGELOG: none (internal signature). Accept: `embed` has no `headings` parameter, suite green.
- [ ] **6. SI-11 — make heading validation linear.**
  Files: `converter.py` `_validate_heading_tree` signal 1: replace the inner `for j in range(i + 1, len(headings))` with one right-to-left pass carrying "a level ≥3 heading was seen since the last level ≤2 heading".
  Decision: "single right-to-left pass ... Must be arithmetically identical: same `h2_with_children` count, same `collapse_ratio`, same reasons."
  Tests: `tests/test_heading_validation.py` add a 1500-heading case (1 H1, 998 H2 of which 499 have 501 H3 children) asserting `h2_with_children == 499`, `collapse_ratio == 0.5`, `is_valid is True`; a 0.75 variant asserts the collapse reason.
  Docs: `docs/heading-validation.md` "Signal 1" describes one pass; CHANGELOG `### Changed` "heading validation is linear on large documents". Accept: every pre-existing signal case returns an identical verdict and reason.
- [ ] **7. CR-5 — fix root `chunk_count` (failing-first).**
  Files: `index.py` `_build_toc_tree_for_doc`: initialise `root["chunk_count"]` to `0` (currently `len(doc_chunks)` at `:322`); increment root and every node entered during the heading walk, so each node counts its subtree.
  Decision: "initialise the root to `0` and let the increments count." Ancestor increments are what make "root equals the sum of its children" true; existing root assertions at `tests/test_toc_os_shadowing.py:91,103` must stay 2.
  Tests: `tests/test_toc_os_shadowing.py` add 3 chunks with `heading_path=["Root"]` → root 3; nested `["Root","A"]`, `["Root","A","B"]`, `["Root","C"]` → root 3 == sum children; write first.
  Docs: none (no doc states the counting rule); CHANGELOG `### Fixed` "ToC root no longer double-counts chunks". Accept: new tests fail before, pass after, suite green.
- [ ] **8. CR-6 — `search_section` fills `top_k` (failing-first).**
  Files: `index.py` `search_section`: iterate the whole `sorted_indices`, `continue` on `not os.path.exists(chunk.source_path)`, `break` when `len(results) >= top_k` (the `search()` shape).
  Decision: "iterate over the whole ranked list and stop when `top_k` valid results are collected — the same shape `search()` already uses."
  Tests: new `tests/test_search_section_stale.py` (seed 6 chunks in one section, remove 3 source files): `top_k=5` → 3 results, not 2; `top_k=2` → exactly 2; write first.
  Docs: `docs/ARCHITECTURE.md` "Search → Stale filtering" notes truncation never drops valid hits; CHANGELOG `### Fixed`. Accept: stale test fails on base (2 results), passes after.
- [ ] **9. SP-6 — skip symlinked files in the scan (failing-first).**
  Files: `index.py` `_scan_files`: after the extension check, `if os.path.islink(file_path): logger.debug(...); continue`; count skipped symlinks and log the tally like other skips.
  Decision: "skip `os.path.islink(file_path)` with a debug log; count skipped symlinks the same way other skips are logged."
  Tests: new `tests/test_index_scan_symlinks.py`: a link inside the corpus to an outside `.md` is absent from `_scan_files()`; a symlinked directory is still not followed; write first.
  Docs: `docs/ARCHITECTURE.md` indexing scan bullet (`:175`) says symlinks are skipped; CHANGELOG `### Fixed`. Accept: the outside link is never returned, suite green.
- [ ] **10. SP-8 — validate `corpus.name` (failing-first).**
  Files: `config.py` `GuaipecaConfig.type_errors()` corpus loop: non-empty, no `/`, `\`, NUL or `:`; not `.`/`..`; leading dots allowed. `index.py` `CorpusIndex.__init__`: same check before `index_dir`, `ValueError` names the corpus.
  Decision: "validate in `GuaipecaConfig.type_errors()` ... Also guard defensively in `CorpusIndex.__init__` with a `ValueError` carrying the corpus name"; REJECTED: "do not add an allowlist of `[A-Za-z0-9._-]`".
  Tests: new `tests/test_corpus_name.py`: one config rejection per character class plus empty/`.`/`..`, one `CorpusIndex` `ValueError`; write first.
  Docs: `docs/ARCHITECTURE.md` "## Configuration" corpus row notes the name rule; CHANGELOG `### Fixed`. Accept: `config validate` reports each bad name and no invalid name reaches `data_dir`.
- [ ] **11. CR-7 — fsync directory and FAISS temp.**
  Files: `index.py` new `_fsync_dir(path: Path)`: `os.open(parent, os.O_RDONLY)` + `os.fsync`, swallow `OSError`/`AttributeError`; call after both `os.replace`; in `_atomic_write_faiss` reopen `tmp_path` and `os.fsync` before replace.
  Decision: "add `_fsync_dir(path: Path)` ... tolerating platforms where that fails (`OSError`, `AttributeError`); call it after both replaces. In `_atomic_write_faiss`, reopen the temp path after `faiss.write_index` and `os.fsync` it before replace."
  Tests: `tests/test_windows_atomic_writes.py` new `TestFsyncDurability`, patch `os.open`/`os.fsync`: one directory fsync per JSON/FAISS write, FAISS temp fsynced; a raising `os.open` still writes.
  Docs: `docs/ARCHITECTURE.md` "Atomic writes" (`:180-186`) and crash-safe ordering; CHANGELOG `### Fixed`. Accept: recorded fsync calls match exactly, suite green.
- [ ] **12. SI-12 — one result-dict builder (accepted additive change).**
  Files: `index.py` add `CorpusIndex._result_dict(chunk, score, raw_score, distance)` building every key; call from `search_bm25`, `search`, `search_section` (three shapes today); sparse passes `distance=None`, dense `1.0 - raw_score`; all carry `heading_path`/`section_id`.
  Decision: "one `_result_dict()` ... Sparse-only results pass `distance=None` (documented as "no dense score"); the two dense builders pass `1.0 - raw_score`"; "Behaviour change accepted: `search_bm25` gains `distance` (None), `heading_path`, `section_id`."
  Tests: update `tests/test_hybrid.py::TestBM25Search::test_bm25_search_results_have_required_fields` to require the three keys; add a parity assertion in `tests/test_search_distance.py` that BM25 and dense key sets are equal.
  Docs: none (no section documents the dict shape); CHANGELOG `### Changed` BM25 results gain the fields. Accept: all three builders return identical key sets, suite green.
- [ ] **13. SI-10 — remove `toc_metadata.json` (behaviour change).**
  Files: `index.py` `_load_unlocked`: delete the read block `:657-672`, call `_rebuild_toc_metadata()` unconditionally after metadata load; `_save`: delete `:714-721`; keep `_rebuild_toc_metadata`; a stale file is left untouched and unread.
  Decision: "remove the file entirely — the read block at `:657-672`, the write block at `:714-721`, and the now-unused `_rebuild_toc_metadata` call path becomes unconditional `_rebuild_toc_metadata()` on load. Keep the method (tests call it). Leave a stale `toc_metadata.json` on existing installs untouched and ignored."
  Tests: `tests/test_toc_features.py` `TestBackwardCompat`: `_save` creates no `toc_metadata.json`; a stale junk file does not affect load; write first.
  Docs: `docs/ARCHITECTURE.md:491,511-521` describe rebuild-on-load, drop persisted-file claims; CHANGELOG `### Changed` + `### Migration note`. Accept: cold load from `metadata.json` alone yields a correct ToC, suite green.
- [ ] **14. CC-4 — uploads honour umask (behaviour change, failing-first).**
  Files: `uploads.py` `save_upload`: inside the `os.fdopen` block, before close, `os.fchmod(f.fileno(), 0o666 & ~umask)` where `umask = os.umask(0); os.umask(umask)` is restored in `finally`; manifest write stays 0600.
  Decision: "before closing, `os.fchmod(f.fileno(), 0o666 & ~umask)` where `umask` is read with `os.umask(0); os.umask(prev)` and restored immediately"; "the manifest is internal state, 0600 is fine."
  Tests: `tests/test_uploads_core.py` under `os.umask(0o022)` upload → `st_mode & 0o777 == 0o644`, and `0o027` → `0o640`; write first.
  Docs: none (no doc covers upload file mode); CHANGELOG `### Fixed` "uploads no longer ignore umask". Accept: fails at 0600 on base, passes after, umask restored.

TOTAL=14 tasks
