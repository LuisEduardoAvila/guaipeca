"""MCP tool-call hardening: unknown arguments and error reporting.

Two defects, both found while debugging a caller whose agent believed it had
scoped a search to one corpus and had not:

1. ``_handle_tool_call`` read arguments with ``arguments.get(...)`` and never
   validated their names. A caller passing ``corpus`` (singular) instead of
   ``corpora`` had the key silently dropped; ``search`` then treated a missing
   ``corpora`` as "search everything". Verified against a live deployment: the
   bogus argument returned hits from two corpora instead of one, with no error.

   Silent scope widening is the worst failure shape here because the answer
   looks valid.

2. ``search()`` reports validation failures as ``{"results": [], "error": ...}``.
   The MCP layer wrapped that in a normal result, so a wrong corpus name was
   indistinguishable from a legitimate zero-hit search over the wire.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from guaipeca.config import GuaipecaConfig, SearchConfig
from guaipeca.mcp_server import TOOLS, GuaipecaMCPServer
from guaipeca.search import Searcher


def _server(searcher=None):
    server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    server.config = None
    server.searcher = searcher
    return server


def _real_search_searcher() -> Searcher:
    """A Searcher that never loads a model (the __new__ pattern used in
    tests/test_search_input_caps.py), so the wire test exercises the real
    Searcher.search validation rather than a hand-copied message."""
    searcher = Searcher.__new__(Searcher)
    searcher.config = GuaipecaConfig(corpora=[], search=SearchConfig())
    searcher.embedder = SimpleNamespace(embed_query=lambda q: [0.0])
    searcher.corpora = {}
    return searcher


class _RecordingSearcher:
    """Records the corpora it was asked to search; never loads a model."""

    def __init__(self, result=None, index_result=None):
        self.calls = []
        self.index_calls = []
        self._result = result or {"results": [], "total": 0, "query": "q", "return_mode": "chunks"}
        self._index_result = index_result or {"indexed": 0, "corpus": "test"}

    def search(self, query, **kwargs):
        self.calls.append({"query": query, **kwargs})
        return self._result

    def index_corpus(self, corpus_name, force=False):
        self.index_calls.append(corpus_name)
        return self._index_result


class TestUnknownArgumentsRejected:
    def test_singular_corpus_is_rejected(self):
        """The reported bug: ``corpus`` instead of ``corpora`` must not be ignored."""
        result = GuaipecaMCPServer._reject_unknown_arguments(
            "search", {"query": "x", "corpus": "sam"}
        )
        assert result is not None
        assert result["isError"] is True
        text = result["content"][0]["text"]
        assert "'corpus'" in text
        assert "corpora" in text  # suggests the intended name

    def test_rejected_before_searching(self):
        """A rejected call must not reach the searcher at all."""
        searcher = _RecordingSearcher()
        server = _server(searcher)

        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "x", "corpus": "sam"}}
        )

        assert result["isError"] is True
        assert searcher.calls == []

    def test_camel_case_key_is_rejected(self):
        result = GuaipecaMCPServer._reject_unknown_arguments(
            "get_chunk", {"chunkId": "sam:abc"}
        )
        assert result["isError"] is True
        assert "chunk_id" in result["content"][0]["text"]

    def test_empty_schema_rejects_any_argument(self):
        result = GuaipecaMCPServer._reject_unknown_arguments("status", {"foo": 1})
        assert result["isError"] is True

    @pytest.mark.parametrize(
        "tool,args",
        [
            ("search", {"query": "x"}),
            ("search", {"query": "x", "corpora": ["a"], "top_k": 3}),
            ("status", {}),
            ("list_folders", {}),
            ("get_chunk", {"chunk_id": "a:b"}),
            ("get_document", {"corpus": "c", "source_path": "/p"}),
            ("index", {"corpus": "all", "force": True}),
            ("delete", {"corpus": "c", "filename": "f"}),
            ("upload", {"corpus": "c", "filename": "f", "content": "eA=="}),
            ("get_toc", {"corpus": "c"}),
        ],
    )
    def test_declared_arguments_pass(self, tool, args):
        assert GuaipecaMCPServer._reject_unknown_arguments(tool, args) is None

    def test_every_tool_is_reachable_by_its_own_schema(self):
        """Every declared property name must be accepted for its own tool."""
        for tool in TOOLS:
            props = (tool.get("inputSchema") or {}).get("properties", {})
            args = {name: None for name in props}
            assert GuaipecaMCPServer._reject_unknown_arguments(tool["name"], args) is None


class TestSearchErrorsAreMCPErrors:
    def test_unknown_corpus_sets_is_error(self):
        """A wrong corpus name must not look like a valid empty search."""
        searcher = _RecordingSearcher(
            result={"results": [], "total": 0, "query": "q", "error": "corpus not found: nope"}
        )
        server = _server(searcher)

        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "corpora": ["nope"]}}
        )

        assert result.get("isError") is True
        assert "corpus not found: nope" in result["content"][0]["text"]

    def test_non_string_section_filter_is_mcp_error(self):
        """A non-string section_filter must arrive as isError with a useful
        message, not as the interpreter's TypeError text."""
        server = _server(_real_search_searcher())

        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "section_filter": 123}}
        )

        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "section_filter" in text
        assert "object of type 'int' has no len()" not in text

    def test_successful_search_is_not_flagged(self):
        searcher = _RecordingSearcher(
            result={"results": [{"chunk_id": "a:b"}], "total": 1, "query": "q"}
        )
        server = _server(searcher)

        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "corpora": ["sam"]}}
        )

        assert not result.get("isError")
        assert json.loads(result["content"][0]["text"])["total"] == 1

    def test_correct_arguments_reach_searcher(self):
        searcher = _RecordingSearcher()
        server = _server(searcher)

        server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "corpora": ["sam"], "top_k": 2}}
        )

        assert searcher.calls[0]["corpora"] == ["sam"]
        assert searcher.calls[0]["top_k"] == 2


class TestIndexToolRefuses:
    """guaipeca#193 (Q1): the in-process index tool refuses every call.

    The reindex builds a whole generation under the corpus lock; that is the
    CLI's act, and a tool that did it inside a request would be a second
    builder. The #56 shape is kept — a refusal must never look like a valid
    empty success — but the outcome is now a named error for every corpus,
    including one that exists.
    """

    def test_index_refuses_and_sets_is_error(self):
        searcher = _RecordingSearcher(
            index_result={"error": "corpus not found: nope"}
        )
        server = _server(searcher)

        result = server._handle_tool_call(
            {"name": "index", "arguments": {"corpus": "nope"}}
        )

        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "error" in text
        assert "guaipeca index" in text

    def test_index_refuses_a_valid_corpus_too(self):
        searcher = _RecordingSearcher(index_result={"indexed": 10, "corpus": "test"})
        server = _server(searcher)

        result = server._handle_tool_call(
            {"name": "index", "arguments": {"corpus": "test"}}
        )

        assert result.get("isError") is True
        assert "guaipeca index" in result["content"][0]["text"]
        # The refusal happens at the tool boundary: nothing is built.
        assert searcher.index_calls == []


# --------------------------------------------------------------------------
# guaipeca#236 — typed MCP arguments are validated before they are used
# --------------------------------------------------------------------------

class TestStrictArgumentTypes:
    """The SDK does not validate against inputSchema, so the adapter must.

    A client sending ``"false"`` instead of ``false``, or ``"0.5"`` instead of
    ``0.5``, must get a clear error naming the argument and the type received,
    not a silent wrong boolean or a leaked ``TypeError``.
    """

    def test_uploads_prune_apply_string_is_rejected(self):
        server = _server()
        result = server._handle_tool_call(
            {"name": "uploads_prune", "arguments": {"corpus": "c", "apply": "false"}}
        )
        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "apply" in text
        assert "str" in text

    def test_uploads_prune_apply_int_is_rejected(self):
        server = _server()
        result = server._handle_tool_call(
            {"name": "uploads_prune", "arguments": {"corpus": "c", "apply": 0}}
        )
        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "apply" in text
        assert "int" in text

    def test_uploads_prune_apply_none_is_rejected(self):
        server = _server()
        result = server._handle_tool_call(
            {"name": "uploads_prune", "arguments": {"corpus": "c", "apply": None}}
        )
        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "apply" in text
        assert "NoneType" in text

    def test_uploads_prune_apply_bool_still_passes_the_guard(self):
        """A real boolean apply is not rejected for its type.

        (Whether prune itself runs depends on a real config; the point here is
        the type guard passes a bool through.)
        """
        server = _server()
        result = server._handle_tool_call(
            {"name": "uploads_prune", "arguments": {"corpus": "c", "apply": True}}
        )
        text = result.get("content", [{}])[0].get("text", "")
        assert "apply must be a boolean" not in text

    def test_search_hybrid_string_is_rejected(self):
        server = _server(_real_search_searcher())
        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "hybrid": "false"}}
        )
        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "hybrid" in text
        assert "str" in text

    def test_search_hybrid_bool_still_works(self):
        searcher = _RecordingSearcher()
        server = _server(searcher)
        server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "hybrid": False}}
        )
        assert searcher.calls[0]["hybrid"] is False

    def test_search_hybrid_true_bool_still_works(self):
        searcher = _RecordingSearcher()
        server = _server(searcher)
        server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "hybrid": True}}
        )
        assert searcher.calls[0]["hybrid"] is True

    def test_search_max_distance_string_is_rejected(self):
        server = _server(_real_search_searcher())
        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "max_distance": "0.5"}}
        )
        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "max_distance" in text
        assert "str" in text
        # The client-visible text must not leak the operand-type TypeError.
        assert "unsupported operand type" not in text

    def test_search_max_distance_float_still_works(self):
        searcher = _RecordingSearcher()
        server = _server(searcher)
        server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "max_distance": 0.5}}
        )
        assert searcher.calls[0]["max_distance"] == 0.5

    def test_search_max_distance_int_still_works(self):
        searcher = _RecordingSearcher()
        server = _server(searcher)
        server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "max_distance": 1}}
        )
        assert searcher.calls[0]["max_distance"] == 1

    def test_search_max_distance_none_is_default(self):
        searcher = _RecordingSearcher()
        server = _server(searcher)
        server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "max_distance": None}}
        )
        assert searcher.calls[0]["max_distance"] is None

    def test_search_max_distance_bool_is_rejected(self):
        """A bool is an int subclass; it must not pass as a number."""
        server = _server(_real_search_searcher())
        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "max_distance": True}}
        )
        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "max_distance" in text
        assert "bool" in text

    def test_search_hybrid_int_is_rejected(self):
        """An int must not pass as a boolean for hybrid."""
        server = _server(_real_search_searcher())
        result = server._handle_tool_call(
            {"name": "search", "arguments": {"query": "q", "hybrid": 1}}
        )
        assert result.get("isError") is True
        text = result["content"][0]["text"]
        assert "hybrid" in text
        assert "int" in text

    def test_uploads_adopt_apply_false_string_is_rejected(self, monkeypatch):
        """uploads_adopt's apply guard (now on the shared helper) rejects
        non-boolean apply before the core is reached."""
        from guaipeca import mcp_server

        calls = []

        def fake_adopt(*args, **kwargs):
            calls.append((args, kwargs))
            return {}

        monkeypatch.setattr(mcp_server, "adopt_uploads", fake_adopt)
        server = _server()
        result = server._handle_tool_call(
            {
                "name": "uploads_adopt",
                "arguments": {"corpus": "uploads", "source": "all", "apply": "false"},
            }
        )
        assert result.get("isError") is True
        assert "apply must be a boolean" in result["content"][0]["text"]
        # The core must not be reached for a wrongly-typed apply.
        assert calls == []
