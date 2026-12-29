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

# #278's reported rewrite: the branch outcomes are exchanged while the
# vocabulary is not. The guard must reject it by direction, not by wording.
SECTION_FILTER_SWAPPED = (
    "The filter restricts results whenever it is provided. Used alone it returns section rows carrying "
    "both ids and no chunk_id; combine it with targets or domains and section_mode no longer applies, so "
    "the call returns chunk rows whose target_id is the document's. Empty or whitespace-only values are "
    "rejected, and leading or trailing whitespace is stripped before matching."
)
# The same inversion in one sentence: no sentence boundary separates the two
# branches, so a presence rule cannot lean on the split.
SECTION_FILTER_SWAPPED_COMPRESSED = (
    "Used alone the filter returns section rows; with targets or domains it returns chunk rows."
)
# The same inversion with the row nouns qualified. It reds for one reason only:
# the row noun is "section rows", not the bare word "section", so a predicate
# that matched bare `chunk`/`section` would read "chunk-scoped" as the row noun
# and accept this inverted text. Pinned because no other case in this module
# notices that regression (#278 negative-control).
SECTION_FILTER_SWAPPED_QUALIFIED = (
    "Used alone the call returns chunk-scoped section rows; with targets or domains it returns "
    "section-scoped chunk rows."
)

_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")

# A marker claims the first row noun that follows it in the same sentence.
# Longest pattern first: "without targets or domains" must be consumed as one
# alone span, before "without targets", which in turn must beat "targets" —
# the narrow marker is a substring of the alone marker.
_ROW_NOUN = re.compile(r"\b(chunk|section) rows?\b")
_NEGATED_ALONE = re.compile(
    r"without\s+(?:a\s+narrowing|targets|domains)(?:\s+or\s+(?:a\s+narrowing|targets|domains))*"
)
_MARKER = re.compile(
    "|".join(
        sorted(
            (_NEGATED_ALONE.pattern, *ALONE_MARKERS, *NARROW_MARKERS),
            key=len,
            reverse=True,
        )
    )
)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_BREAK.split(text) if part.strip()]


def _marker_branch(match: re.Match[str]) -> str:
    """The branch a marker names: the filter alone, or the narrowed filter."""
    text = match.group(0)
    if text.startswith("without"):
        return "alone"
    return "alone" if text in ALONE_MARKERS else "narrow"


def _describes_both_shapes(text: str) -> bool:
    """True when no forbidden phrase appears, both branches are claimed, and
    each marker's first row noun is right.

    A document-wide keyword check cannot tell the two branches apart: the
    shipped false sentence contains both "chunk" and "section", and one
    sentence may name both branches. So each marker is paired, in order and
    within one sentence, with the first row noun that follows it: an alone
    marker ("on its own", "without targets or domains") must claim chunk rows,
    and a narrowing marker ("targets", "domains") must claim section rows.

    The check is deliberately narrow. It reads only the first row noun after a
    marker, and only for a marker spelling it knows; a row noun that no marker
    precedes, any row noun after the one a marker claims, and predicate
    negation ("not", "never", "cannot") are not modelled, so a text can state
    a right branch and then deny or contradict it without the guard noticing.
    A marker with no row noun after it in its sentence is dropped rather than
    treated as a refusal; a text with no marker-claim at all returns False.
    """
    low = text.lower()
    if any(phrase in low for phrase in FORBIDDEN_PHRASES):
        return False
    alone_claim = False
    narrow_claim = False
    for sentence in _sentences(low):
        for match in _MARKER.finditer(sentence):
            noun = _ROW_NOUN.search(sentence, match.end())
            if noun is None:
                continue
            branch = _marker_branch(match)
            if branch == "alone":
                if noun.group(1) != "chunk":
                    return False
                alone_claim = True
            else:
                if noun.group(1) != "section":
                    return False
                narrow_claim = True
    return alone_claim and narrow_claim


def _swap_row_nouns(text: str) -> str:
    """Exchange the two row nouns, keeping every other byte and token."""
    return (
        text.replace("chunk rows", "\x00")
        .replace("section rows", "chunk rows")
        .replace("\x00", "section rows")
    )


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

        # The predicate does not require an explicit connective: a hedged and
        # a split-sentence paraphrase both satisfy it. It does require a known
        # marker spelling before the row noun.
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
            SECTION_FILTER_SWAPPED,
            SECTION_FILTER_SWAPPED_COMPRESSED,
            SECTION_FILTER_SWAPPED_QUALIFIED,
        )
        for text in rejected:
            assert not _describes_both_shapes(text), text

        # AC7: the swap is derived from the live description at test time, so
        # it carries every one of its tokens and no token-presence pin can
        # separate the two. Only the row nouns change places — the derivation
        # is checked, not trusted.
        swapped = _swap_row_nouns(desc)
        assert swapped != desc
        assert _swap_row_nouns(swapped) == desc
        live_tokens = set(re.findall(r"[a-z_][a-z0-9_-]*", desc.lower()))
        swap_tokens = set(re.findall(r"[a-z_][a-z0-9_-]*", swapped.lower()))
        assert live_tokens == swap_tokens, (len(live_tokens), len(swap_tokens))
        # Stripping every row noun leaves the same text on both sides, and no
        # row noun was added or dropped: the two changed spans are exactly the
        # two row nouns.
        assert _ROW_NOUN.sub("", desc) == _ROW_NOUN.sub("", swapped)
        assert len(_ROW_NOUN.findall(desc)) == len(_ROW_NOUN.findall(swapped))
        assert not _describes_both_shapes(swapped)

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
