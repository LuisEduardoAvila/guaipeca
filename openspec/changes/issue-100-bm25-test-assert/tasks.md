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
`CorpusIndex.search_bm25` retrieval of the rare token. Option B was rejected
as model-dependent.

## Phase 1 — BM25 evidence in the hybrid-default test

- [ ] 1.1 `tests/test_hybrid_default.py:80` — immediately after
      `searcher.index_corpus(corpus_name="test-docs", force=True)`, add
      `corpus_idx = searcher.corpora["test-docs"]` and
      `assert corpus_idx.has_bm25_index is True` through the public property at
      `src/guaipeca/index.py:437`. Do not touch the private `_bm25_retriever`:
      a public accessor exists and already has its own test.
      Done: with bm25s blocked (the sabotage probe), the test fails at this
      first new assertion, naming the missing retriever.
      Test: `tests/test_hybrid_default.py::test_hybrid_default_returns_bm25_hits`.
- [ ] 1.2 `tests/test_hybrid_default.py` — add
      `bm25_hits = corpus_idx.search_bm25("zebracorn", top_k=5)`; assert it is
      non-empty and that some hit has `filename == "bm25-test.md"`. Match on
      `filename` (`os.path.basename(source_path)`, `src/guaipeca/index.py:515`),
      NOT `summary` — the summary may be the heading "BM25 Test". If the result
      dict has no `filename` key, stop and report its keys rather than inventing
      one or falling back to `summary` silently.
      Done: the BM25 path returns the zebracorn document on the indexed corpus.
      Test: `::test_hybrid_default_returns_bm25_hits`.
- [ ] 1.3 `tests/test_hybrid_default.py:104-111` — keep the three existing
      assertions exactly as they are (`"error" not in result`,
      `result["hybrid"] is True`, `result["total"] >= 1`). They still check the
      #94 default and a non-empty envelope; they are simply no longer the BM25
      evidence. Do not tighten `total >= 1`.
      Done: the envelope assertions are byte-identical to before; the test still
      passes with BM25 available.
      Test: `::test_hybrid_default_returns_bm25_hits`.
- [ ] 1.4 `tests/test_hybrid_default.py:60-64,112-115` — update the docstring
      to describe what the test now proves (live retriever plus rare-token
      retrieval) instead of claiming BM25 ran on the strength of the parsed
      config, and replace the trailing comment so it says the evidence is the
      two BM25 assertions above: `result["hybrid"]` is only a config echo and
      `total >= 1` is dense-satisfiable, so neither alone proves BM25 ran.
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
