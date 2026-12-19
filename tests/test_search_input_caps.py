"""Input caps and corpora semantics for Searcher.search (issue #61).

Five survivors from the #61 triage live in Searcher.search (not the MCP
handler), so CLI and direct callers get them too. Search_bm25 mirrors the
corpora semantics (dedupe, explicit []) for its eval-harness caller:

1. corpora dedupe — the same name twice must not search the corpus twice
2. section_filter cap — a filter is a section id/heading prefix, not prose;
   enforcing it bounds the O(chunks x filter_len) scan in the matcher. Type
   and emptiness are validated in the same block: a non-string raised
   TypeError before any corpus access, and a falsy non-string silently ran an
   unfiltered search.
3. filter_lower hoist — the filter is lower-cased once per request, not
   once per chunk
4. corpora=[] semantics — an explicit empty list searches nothing: an
   empty success, not the old falsy fallthrough to all corpora

#55 already landed the top_k clamp and the raw 20-corpus cap in the MCP
handler (mcp_server.py); the raw cap stays there on purpose — it must run
on the raw list BEFORE dedupe, so 1000 repeated names are still rejected.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from guaipeca.config import GuaipecaConfig, SearchConfig
from guaipeca.search import MAX_SECTION_FILTER_LENGTH, Searcher


class _RWLock:
    def read_lock(self):
        return nullcontext()


class _StubCorpus:
    """Counts the calls Searcher.search makes per corpus entry.

    Provides the surface search() touches: the read lock, _load, the FAISS
    ntotal probe, and the per-corpus search methods. Dense search returns
    nothing — these tests count calls, not results.
    """

    def __init__(self):
        self.search_calls = 0
        self.search_section_calls = 0
        self.search_bm25_calls = 0
        self.load_calls = 0
        self.last_section_filter = None
        self._rwlock = _RWLock()
        self._faiss_index = SimpleNamespace(ntotal=10)
        self._bm25_retriever = None
        self._bm25_corpus_texts: list[str] = []
        self.corpus = SimpleNamespace(weight=1.0)
        self._section_map: dict = {}
        self._stable_id_to_pos: dict = {}
        self._chunks: list = []

    def _load(self):
        self.load_calls += 1

    def _snapshot_state(self):
        # The real reader takes these together under the reload lock (F10).
        return (self._chunks, self._faiss_index, self._bm25_retriever)

    @property
    def has_bm25_index(self) -> bool:
        return self._bm25_retriever is not None

    def search(self, query_vector, top_k=None, *, snapshot=None):
        self.search_calls += 1
        return []

    def search_section(
        self, query_vector, section_filter, top_k=None, require_floor=None,
        snapshot=None,
    ):
        self.search_section_calls += 1
        self.last_section_filter = section_filter
        return []

    def search_bm25(self, query, top_k=None, *, snapshot=None):
        self.search_bm25_calls += 1
        return []


def _make_searcher(corpora: dict) -> Searcher:
    """A Searcher that never loads a model (Searcher.__new__ pattern from
    tests/test_dedup_sections.py) with the given name -> stub map."""
    cfg = GuaipecaConfig(corpora=[], search=SearchConfig())
    searcher = Searcher.__new__(Searcher)
    searcher.config = cfg
    searcher.embedder = SimpleNamespace(embed_query=lambda q: [0.0])
    searcher.corpora = corpora
    return searcher


# ---------------------------------------------------------------------------
# corpora dedupe
# ---------------------------------------------------------------------------


def test_duplicate_corpora_are_searched_once():
    """['docs']*20 is one corpus said 20 times, not 20 searches."""
    stub = _StubCorpus()
    searcher = _make_searcher({"docs": stub})

    result = searcher.search("q", top_k=5, corpora=["docs"] * 20, hybrid=False)

    assert stub.search_calls == 1, (
        f"dense search ran {stub.search_calls} times for one corpus named 20 "
        f"times; duplicates must be deduped before any corpus access"
    )
    assert result["total"] == 0  # the stub returns nothing; the point is the call count


def test_bm25_duplicate_corpora_are_searched_once():
    """search_bm25 must use the same dedupe as search()."""
    stub = _StubCorpus()
    stub._bm25_retriever = object()  # pretend the corpus has a BM25 index
    searcher = _make_searcher({"docs": stub})

    result = searcher.search_bm25("q", top_k=5, corpora=["docs"] * 20)

    assert stub.search_bm25_calls == 1, (
        f"BM25 search ran {stub.search_bm25_calls} times for one corpus named "
        f"20 times; duplicates must be deduped before any corpus access"
    )
    assert result["total"] == 0


# ---------------------------------------------------------------------------
# corpora=[] semantics
# ---------------------------------------------------------------------------


def test_empty_corpora_list_is_empty_success():
    """An explicit [] is 'search nothing': an empty success, no error, no access."""
    stub = _StubCorpus()
    searcher = _make_searcher({"docs": stub})

    result = searcher.search("q", top_k=5, corpora=[], hybrid=False)

    assert result["results"] == []
    assert result["total"] == 0
    assert result["query"] == "q"
    assert "error" not in result, (
        f"corpora=[] must be an empty success, got error: {result.get('error')!r}"
    )
    assert stub.search_calls == 0, "corpora=[] must not search any corpus"
    assert stub.load_calls == 0, "corpora=[] must not even load an index"


def test_bm25_empty_corpora_list_is_empty_success():
    """search_bm25 mirrors search(): an explicit [] searches nothing, no error."""
    stub = _StubCorpus()
    stub._bm25_retriever = object()
    searcher = _make_searcher({"docs": stub})

    result = searcher.search_bm25("q", top_k=5, corpora=[])

    assert result["results"] == []
    assert result["total"] == 0
    assert result["query"] == "q"
    assert "error" not in result, (
        f"corpora=[] must be an empty success, got error: {result.get('error')!r}"
    )
    assert stub.load_calls == 0, "corpora=[] must not even load an index"
    assert stub.search_bm25_calls == 0, "corpora=[] must not search any corpus"


# ---------------------------------------------------------------------------
# section_filter cap
# ---------------------------------------------------------------------------


def test_section_filter_over_cap_is_rejected_before_corpus_access():
    """4097 chars is prose, not a section id: rejected before any lookup.

    The corpora dict is empty, so any access past the cap would surface as
    a 'corpus not found' error (or a KeyError) instead of the cap's message.
    """
    searcher = _make_searcher({})

    result = searcher.search(
        "q", top_k=5, corpora=["docs"], hybrid=False,
        section_filter="x" * 4097,
    )

    assert "error" in result
    assert "section_filter" in result["error"]
    assert "4096" in result["error"]
    assert "corpus not found" not in result["error"]


def test_over_cap_whitespace_section_filter_is_rejected_as_too_long():
    """Length is checked before strip(), so whitespace cannot hide an over-cap value.

    An all-whitespace value over the cap must be reported as too long, not
    as empty: the length guard is the first thing that rejects it.
    """
    searcher = _make_searcher({})

    result = searcher.search(
        "q", top_k=5, hybrid=False,
        section_filter=" " * (MAX_SECTION_FILTER_LENGTH + 1),
    )

    assert "error" in result
    assert "section_filter too long" in result["error"]
    assert "must not be empty" not in result["error"]


def test_section_filter_at_cap_is_not_a_length_error():
    """Exactly 4096 chars is legal: the length error must not fire.

    On an empty searcher the search then reports no indexed content — that
    is the expected next error, not the cap.
    """
    searcher = _make_searcher({})

    result = searcher.search(
        "q", top_k=5, hybrid=False, section_filter="x" * 4096,
    )

    assert "section_filter too long" not in result.get("error", "")
    assert MAX_SECTION_FILTER_LENGTH == 4096


@pytest.mark.parametrize(
    "bad_filter",
    [123, True, [], {}, (), ""],
    ids=["int", "bool", "list", "dict", "tuple", "empty-string"],
)
def test_non_string_or_empty_section_filter_is_rejected_before_corpus_access(bad_filter):
    """A non-string raised TypeError; a falsy non-string silently ran unfiltered.

    Both are validation failures and must be reported as one before any
    corpus access, with a message that names the argument instead of leaking
    the interpreter's ``has no len()`` text.
    """
    stub = _StubCorpus()
    searcher = _make_searcher({"docs": stub})

    result = searcher.search(
        "q", top_k=5, corpora=["docs"], hybrid=False,
        section_filter=bad_filter,
    )

    assert "error" in result, (
        f"section_filter={bad_filter!r} must be rejected, got a normal result"
    )
    error = result["error"]
    assert "section_filter" in error
    assert "has no len()" not in error
    assert "object of type" not in error
    assert stub.load_calls == 0, "the rejection must happen before loading an index"
    assert stub.search_calls == 0, "the rejection must happen before a dense search"
    assert stub.search_section_calls == 0, (
        "the rejection must happen before a section search"
    )


def test_none_section_filter_still_runs_a_plain_search():
    """None keeps its meaning: no filter, an ordinary dense search."""
    stub = _StubCorpus()
    searcher = _make_searcher({"docs": stub})

    result = searcher.search(
        "q", top_k=5, corpora=["docs"], hybrid=False, section_filter=None,
    )

    error = result.get("error", "")
    assert "section_filter" not in error
    assert stub.search_calls == 1
    assert stub.search_section_calls == 0


def test_non_empty_section_filter_reaches_the_section_path():
    """A valid filter still routes to the section-restricted search."""
    stub = _StubCorpus()
    searcher = _make_searcher({"docs": stub})

    searcher.search(
        "q", top_k=5, corpora=["docs"], hybrid=False, section_filter="sec1",
    )

    assert stub.search_section_calls == 1
    assert stub.search_calls == 0


def test_padded_section_filter_is_stripped_before_the_section_search():
    """A padded filter is validated by its stripped value, so match the stripped one.

    Validation already strips to decide emptiness; forwarding the raw value
    made "  sec1  " fail to match "sec1" after a corpus scan.
    """
    stub = _StubCorpus()
    searcher = _make_searcher({"docs": stub})

    searcher.search(
        "q", top_k=5, corpora=["docs"], hybrid=False,
        section_filter="  sec1  ",
    )

    assert stub.search_section_calls == 1
    assert stub.last_section_filter == "sec1"


# ---------------------------------------------------------------------------
# filter_lower hoist
# ---------------------------------------------------------------------------


def test_section_filter_is_lowered_once_not_per_chunk():
    """The matcher must lower the filter once per request, not per chunk.

    A str subclass counts its own lower() calls. The filter matches by
    heading prefix in the hybrid branch, but only on the LAST chunk, so an
    un-hoisted matcher calls lower() once per chunk examined.
    """

    class _CountingFilter(str):
        calls = 0

        def lower(self):
            _CountingFilter.calls += 1
            return super().lower()

    n = 20
    chunks = [
        SimpleNamespace(id=f"docs:{i}", section_id="sec1", heading_path=["Intro"])
        for i in range(n - 1)
    ]
    chunks.append(
        SimpleNamespace(
            id=f"docs:{n - 1}", section_id="sec1",
            heading_path=["Chapter", "Final"],
        )
    )
    stub = _StubCorpus()
    # Hybrid refuses when BM25 is absent (guaipeca#193, AC5), so the stub has to
    # carry one for the matcher below to run at all.
    stub._bm25_retriever = object()
    stub._section_map = {"sec1": [f"docs:{i}" for i in range(n)]}
    stub._stable_id_to_pos = {f"docs:{i}": i for i in range(n)}
    stub._chunks = chunks
    searcher = _make_searcher({"docs": stub})

    _CountingFilter.calls = 0
    searcher.search(
        "q", top_k=5, corpora=["docs"], hybrid=True,
        section_filter=_CountingFilter("Chapter"),
    )

    # The last chunk's heading joins to "Chapter Final", so the request
    # matched by prefix — the matcher really ran, and it examined all 20
    # chunks before finding the match.
    assert stub.search_section_calls == 1
    assert _CountingFilter.calls <= 2, (
        f"section_filter.lower() ran {_CountingFilter.calls} times for one "
        f"request over {n} chunks; it must be O(1) per request, hoisted out "
        f"of the per-chunk loop"
    )
