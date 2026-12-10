# Tasks: Prove BM25 ran in the hybrid-default test

Issue: [#100](https://github.com/LuisEduardoAvila/guaipeca/issues/100) — the
hybrid-default test (#94) passes even when BM25 never ran: `result["hybrid"]`
is a config echo and `total >= 1` is dense-satisfiable. Assert the BM25 path
directly. The hybrid default itself is issue #94; the issue body's "#95" is
wrong and must not be copied.

Anchors are on `origin/main` at `32dd9db`. Every task is done when the observable
behaviour holds and the named test fails without the change.

Design gate: `BUILD AS DESIGNED` — Option A: assert through the public
`has_bm25_index` accessor (`src/guaipeca/index.py:437`) and a direct
`CorpusIndex.search_bm25` retrieval of the rare token, then prove the sparse
hits reach the fused result with dense stubbed to an empty list. Option B was
rejected as model-dependent.

## Phase 1 — BM25 evidence in the hybrid-default test

- [x] 1.1 `tests/test_hybrid_default.py:78` — immediately after
      `searcher.index_corpus(corpus_name="test-docs", force=True)` (base line
      78), add `corpus_idx = searcher.corpora["test-docs"]` and
      `assert corpus_idx.has_bm25_index is True` through the public property at
      `src/guaipeca/index.py:437`. Read it after `search_bm25`, which performs
      the `_load()` under the read lock the property's contract requires, so
      False means not built rather than not loaded. Include the
      `index_corpus` stats in the failure message so a conversion, lock, or
      embedding error is not misattributed to bm25s. Do not touch the private
      `_bm25_retriever`: a public accessor exists and already has its own test.
      Done: with bm25s blocked (the sabotage probe), the test fails at this
      assertion, naming the missing retriever and the index stats.
      Test: `tests/test_hybrid_default.py::test_hybrid_default_returns_bm25_hits`.
- [x] 1.2 `tests/test_hybrid_default.py` — add
      `bm25_hits = corpus_idx.search_bm25("zebracorn", top_k=5)`; assert it is
      non-empty and that some hit has `filename == "bm25-test.md"`. Match on
      `filename` (`os.path.basename(source_path)`, `src/guaipeca/index.py:515`),
      NOT `summary` — the summary may be the heading "BM25 Test". Read the key
      with `.get` and report the hit keys on failure, so a result dict that
      lost `filename` fails with a clear assertion instead of a `KeyError`.
      Done: the BM25 path returns the zebracorn document on the indexed corpus.
      Test: `::test_hybrid_default_returns_bm25_hits`.
- [x] 1.3 `tests/test_hybrid_default.py:83-86` — keep
      `"error" not in result` and `result["hybrid"] is True`; they still check
      the #94 default. Drop `result["total"] >= 1`: it is subsumed by the fused
      hit assertion in 1.4 (a hit implies a non-zero total) and adds no
      evidence. Do not read `total` as evidence that BM25 ran.
      Done: the remaining envelope assertions pass with BM25 available.
      Test: `::test_hybrid_default_returns_bm25_hits`.
- [x] 1.4 `tests/test_hybrid_default.py` — prove the sparse hits reach the
      fused result: patch `corpus_idx.search` to return `[]`, wrap
      `Searcher._rrf_fuse` to record its arguments, call
      `searcher.search("zebracorn", top_k=5)`, and assert fusion received an
      empty dense list and a non-empty sparse list, and that
      `result["results"]` still contains `filename == "bm25-test.md"`. This
      proves contribution, not mere invocation, and the wrapper catches a
      `Searcher.search` that bypasses the stubbed `corpus_idx.search`.
      Done: with BM25 returning `[]`, the fused-result assertion fails.
      Test: `::test_hybrid_default_returns_bm25_hits`.
- [x] 1.5 `tests/test_hybrid_default.py:60-62,91-93` — update the docstring
      and the trailing comment to describe what the test now proves: a live
      retriever, the direct rare-token retrieval, and the sparse-only hit in
      the fused result. State that `result["hybrid"]` is only a config echo and
      `total` is dense-satisfiable, so neither alone proves BM25 ran.
      Done: the test text no longer claims BM25 ran from the parsed config or
      the hit count alone.
      Test: `::test_hybrid_default_returns_bm25_hits`.

## Out of scope

- Hybrid fusion calls `CorpusIndex.search_bm25` directly at
  `src/guaipeca/search.py:219` and degrades silently, while the dedicated
  `Searcher.search_bm25` (`src/guaipeca/search.py:324`) fails closed. Making
  fusion fail closed is a production behaviour change and belongs in its own
  issue.
- The `hybrid` default (#94) — unchanged here.
- Relevance benchmarks.
