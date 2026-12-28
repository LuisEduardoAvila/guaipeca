"""MCP tool descriptions must state the contract a weak model needs.

Reported failure: an agent called ``search`` with ``corpus`` (singular) for a
corpus that did not exist. Two things made that likely, and neither was the
model being stupid:

* ``search`` takes ``corpora`` (array) while six other tools take ``corpus``
  (string), and no description said so.
* ``corpora`` had no ``enum`` and no pointer to ``status``, so a caller with
  no knowledge of the deployment had to invent a name.

These tests pin the wording that fixes both, plus the runtime enum.
"""

from __future__ import annotations

import json
import re

from guaipeca.mcp_server import TOOLS, GuaipecaMCPServer


def _tool(name: str) -> dict:
    return next(t for t in TOOLS if t["name"] == name)


FORBIDDEN_PHRASES = ("has no effect", "is ignored")  # the only two the code contradicts
ALONE_MARKERS = ("alone", "on its own", "by itself", "without targets", "without a narrowing")
NARROW_MARKERS = ("targets", "domains")

_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_BREAK.split(text) if part.strip()]


def _describes_both_shapes(text: str) -> bool:
    """True when the text states both measured row shapes, sentence by sentence.

    A document-wide keyword check cannot tell the two branches apart: the
    shipped false sentence contains both "chunk" and "section". So each branch
    is required **within one sentence** — a chunk sentence that also says the
    filter is alone, and a section sentence that also names the narrowing. No
    connective is required or forbidden.
    """
    low = text.lower()
    if any(phrase in low for phrase in FORBIDDEN_PHRASES):
        return False
    sentences = _sentences(low)
    alone = any(
        "chunk" in sentence and any(marker in sentence for marker in ALONE_MARKERS)
        for sentence in sentences
    )
    narrowed = any(
        "section" in sentence and any(marker in sentence for marker in NARROW_MARKERS)
        for sentence in sentences
    )
    return alone and narrowed


def _server(corpora=("alpha", "beta")):
    class FakeSearcher:
        pass

    searcher = FakeSearcher()
    searcher.corpora = {name: None for name in corpora}

    server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    server.config = None
    server.searcher = searcher
    return server


class TestSearchDescription:
    def test_states_corpora_is_a_list(self):
        text = _tool("search")["description"].lower()
        assert "corpora=" in text or "corpora=[" in text
        assert "list" in text

    def test_warns_omitting_searches_everything(self):
        """The actual footgun: no corpora means all corpora."""
        text = _tool("search")["description"].lower()
        assert "every corpus" in text

    def test_points_at_status_for_names(self):
        assert "status" in _tool("search")["description"].lower()

    def test_corpora_param_is_named_plural(self):
        desc = _tool("search")["inputSchema"]["properties"]["corpora"]["description"]
        assert "list" in desc.lower()
        assert "singular" in desc.lower()

    def test_hybrid_does_not_claim_default_false(self):
        """Config may enable hybrid; a hard default:false in the schema lies."""
        prop = _tool("search")["inputSchema"]["properties"]["hybrid"]
        assert prop.get("default") is not False
        assert "config" in prop["description"].lower()

    def test_section_filter_documents_section_mode_dependency(self):
        prop = _tool("search")["inputSchema"]["properties"]["section_filter"]
        desc = prop["description"]
        # The composition is the correct behaviour: with a narrowing, the
        # filter is an intersection inside normal retrieval, so section_mode
        # still applies. The old wording described the filter-alone legacy
        # route only — chunk rows whose target_id is the document's — and
        # generalised it to every call, which is false.
        assert "section_mode" in desc
        assert _describes_both_shapes(desc), desc

        # The predicate does not require a connective: a hedged and a
        # split-sentence paraphrase both satisfy it.
        admissible = (
            (
                "section_filter restricts search whenever it is provided. A filter "
                "alone returns chunk rows whose target_id is the document's, each "
                "with a chunk_id, unless the call is also narrowed with targets or "
                "domains; then section_mode applies and section rows carry both ids."
            ),
            (
                "section_filter restricts search whenever it is provided. Without "
                "targets or domains, the filter returns chunk rows whose target_id "
                "is the document's, each with a chunk_id. With targets or domains, "
                "section_mode applies: the call returns section rows carrying both "
                "ids and no chunk_id."
            ),
        )
        for text in admissible:
            assert _describes_both_shapes(text), text

        # ... and it is red on the shipped sentence and on an "always
        # honoured" swing, so the rewrite cannot be a no-op.
        rejected = (
            (
                "Restrict search to a section ID or heading path prefix. Restricts "
                "results whenever provided; with a filter set, section_mode is "
                "ignored and results are returned as chunks."
            ),
            (
                "section_filter restricts search to a section; section_mode is "
                "always honoured and results are returned as section rows."
            ),
        )
        for text in rejected:
            assert not _describes_both_shapes(text), text

    def test_section_filter_advertises_non_empty_contract(self):
        """The schema must mirror Searcher.search: empty/whitespace is invalid."""
        prop = _tool("search")["inputSchema"]["properties"]["section_filter"]
        assert prop["minLength"] == 1
        assert "empty" in prop["description"].lower()
        assert "whitespace" in prop["description"].lower()

    def test_status_describes_itself_as_discovery(self):
        assert "corpus names" in _tool("status")["description"].lower()


class TestSingularCorpusTools:
    def test_every_singular_tool_says_not_a_list(self):
        holders = [
            t for t in TOOLS if "corpus" in (t.get("inputSchema") or {}).get("properties", {})
        ]
        assert holders, "expected tools with a corpus parameter"
        for tool in holders:
            desc = tool["inputSchema"]["properties"]["corpus"]["description"].lower()
            assert "not a list" in desc, f"{tool['name']} does not warn it is singular"


class TestCorpusEnum:
    def test_search_advertises_live_corpus_names(self):
        tools = _server(["epm-docs", "sam"])._tools_with_corpus_enum()
        search = next(t for t in tools if t["name"] == "search")
        assert search["inputSchema"]["properties"]["corpora"]["items"]["enum"] == [
            "epm-docs",
            "sam",
        ]

    def test_singular_tools_advertise_names(self):
        tools = _server(["a", "b"])._tools_with_corpus_enum()
        for name in ("get_document", "list_documents", "get_toc"):
            tool = next(t for t in tools if t["name"] == name)
            assert tool["inputSchema"]["properties"]["corpus"]["enum"] == ["a", "b"]

    def test_index_keeps_all_sentinel(self):
        tools = _server(["a"])._tools_with_corpus_enum()
        index = next(t for t in tools if t["name"] == "index")
        assert index["inputSchema"]["properties"]["corpus"]["enum"] == ["a", "all"]

    def test_global_tools_are_unchanged(self):
        """TOOLS is module-level and shared; enum injection must not mutate it.

        Compared by value rather than by the absence of "enum": the search
        schema carries a static return_mode enum, so the word legitimately
        appears in TOOLS; what must not happen is the injection writing into
        it.
        """
        before = json.dumps(TOOLS, sort_keys=True)
        _server(["x"])._tools_with_corpus_enum()
        assert json.dumps(TOOLS, sort_keys=True) == before

    def test_falls_back_when_corpora_unavailable(self):
        server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
        server.config = None
        server.searcher = None
        assert server._tools_with_corpus_enum() == TOOLS
