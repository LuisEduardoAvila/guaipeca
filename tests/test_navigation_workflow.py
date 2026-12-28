"""The agent navigation chain, driven only through the MCP entry point.

Criterion C4: an agent should be able to discover, inspect, select, retrieve
and recover using the ids each response hands it, with no descriptor parsing
and no knowledge of the server's filesystem layout.  Every test below calls
``GuaipecaMCPServer._handle_tool_call`` and takes every value it feeds into
the next call from the previous response — no literal id appears in a test.

The corpus is ``tests/fixtures/scope-isolation-corpus``: ``b1.md`` and
``b2.md`` are the two-chunk navigation targets, ``d01``-``d10`` are decoys.
No taxonomy is written, so the rows carry ``domains: []`` (irrelevant here).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.converter import Converter
from guaipeca.mcp_server import TOOLS
from guaipeca.search import Searcher

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ISOLATION_CORPUS = PROJECT_ROOT / "tests" / "fixtures" / "scope-isolation-corpus"
QUERY = "crew briefing on the crossing harbour store"


@pytest.fixture(scope="module")
def iso(tmp_path_factory):
    """One ``Searcher`` over the isolation corpus, indexed once per module."""
    data_dir = tmp_path_factory.mktemp("nav-data")
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(name="iso", path=str(ISOLATION_CORPUS), extensions=[".md"])
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(data_dir)),
    )
    from guaipeca.embedding import EmbeddingService

    searcher = Searcher(
        config,
        embedding_service=EmbeddingService(
            model_name="all-MiniLM-L6-v2",
            cache_dir=(Path.home() / ".guaipeca" / "models"),
            dimensions=384,
        ),
        converter=Converter(),
    )
    searcher.index_corpus("iso")
    return searcher


@pytest.fixture()
def server(iso):
    from guaipeca.mcp_server import GuaipecaMCPServer

    server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    server.config = iso.config
    server.searcher = iso
    return server


def call(server, name, **arguments):
    """Call one MCP tool; return ``(is_error, body, raw_result)``."""
    raw = server._handle_tool_call({"name": name, "arguments": arguments})
    text = raw["content"][0]["text"]
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        body = {"__text__": text}
    return raw.get("isError", False), body, raw


def broad(server, **extra):
    """Step 1/8: the unscoped broad search."""
    return call(server, "search", query=QUERY, corpora=["iso"], **extra)


# ---------------------------------------------------------------------------
# 1. Broad rows carry both the document target and the section id
# ---------------------------------------------------------------------------


def test_broad_rows_carry_source_path_and_both_ids(server):
    is_error, body, _ = broad(server, top_k=5)
    assert not is_error, body
    top = body["results"][0]
    assert top["filename"] == "b1.md"
    assert top["source_path"].endswith("scope-isolation-corpus/b1.md")
    assert top["target_id"].startswith("gpc://iso/document/doc-")
    assert top["section_id"]
    assert top["chunk_id"] in {r["chunk_id"] for r in body["results"]}
    assert top["score"] > body["results"][1]["score"], "top row must be distinct"


# ---------------------------------------------------------------------------
# 2. The join: the listing row, the document listing and the search row agree
# ---------------------------------------------------------------------------


def test_the_listing_row_joins_to_the_search_row(server):
    _, found, _ = broad(server, top_k=5)
    top = found["results"][0]

    _, targets, _ = call(server, "list_targets", corpus="iso", kind="document")
    row = next(t for t in targets["targets"]
               if t["source_path"] == top["source_path"])

    assert row["target_id"] == top["target_id"]
    assert row["descriptor"] == f"iso:{top['source_path']}"

    _, documents, _ = call(server, "list_documents", corpus="iso")
    doc = next(d for d in documents["documents"]
               if d["source_path"] == top["source_path"])
    assert doc["source_path"] == row["source_path"]
    assert doc["chunk_count"] == row["chunk_count"] == 2


# ---------------------------------------------------------------------------
# 3. The scoped search returns only the named document's chunks
# ---------------------------------------------------------------------------


def test_the_scoped_search_stays_inside_the_document(server):
    _, found, _ = broad(server, top_k=5)
    target = found["results"][0]["target_id"]
    source_path = found["results"][0]["source_path"]

    _, scoped, _ = call(
        server, "search", query=QUERY, corpora=["iso"], targets=[target], top_k=10
    )

    assert scoped["total"] == 2
    for row in scoped["results"]:
        assert row["source_path"] == source_path
        assert row["target_id"] == target


# ---------------------------------------------------------------------------
# 4. section_mode is the shape that carries the section target
# ---------------------------------------------------------------------------


def test_section_mode_rows_carry_the_section_target_or_the_document(server):
    _, found, _ = broad(server, top_k=5)
    target = found["results"][0]["target_id"]

    _, sections, _ = call(
        server, "search", query=QUERY, corpora=["iso"], targets=[target],
        section_mode=True, top_k=10,
    )

    assert sections["total"] == 2
    heading_rows = [r for r in sections["results"] if r["heading"]]
    assert [r["heading"] for r in heading_rows] == ["Scope of work"]
    section_row = heading_rows[0]
    assert section_row["target_id"].startswith("gpc://iso/section/sec-")
    assert len(section_row["section_id"]) == 16
    assert "chunk_id" not in section_row, "a section_mode row has no chunk_id"

    # No section target: the pseudo-section of the headingless first chunk.
    plain_row = next(r for r in sections["results"] if not r["heading"])
    assert plain_row["target_id"] == target
    assert "chunk_id" not in plain_row


# ---------------------------------------------------------------------------
# 5. section_id -> section_filter -> chunk_id -> get_chunk
# ---------------------------------------------------------------------------


def test_the_section_filter_then_get_chunk_composes(server):
    _, found, _ = broad(server, top_k=5)
    target = found["results"][0]["target_id"]
    _, sections, _ = call(
        server, "search", query=QUERY, corpora=["iso"], targets=[target],
        section_mode=True, top_k=10,
    )
    section_id = next(r["section_id"] for r in sections["results"] if r["heading"])

    _, chunks, _ = call(server, "search", query="erosion", corpora=["iso"],
                        section_filter=section_id)

    assert chunks["total"] == 1
    row = chunks["results"][0]
    assert row["section_id"] == section_id

    _, chunk, _ = call(server, "get_chunk", chunk_id=row["chunk_id"])

    assert chunk["chunk_id"] == row["chunk_id"]
    assert chunk["section_id"] == section_id
    assert chunk["text"].startswith("## Scope of work")

# ---------------------------------------------------------------------------
# 6. Recovery: a wrong-but-live target is a success with no marker
# ---------------------------------------------------------------------------


def test_a_wrong_but_live_target_succeeds_and_is_recovered_unscoped(server):
    _, documents, _ = call(server, "list_targets", corpus="iso", kind="document")
    wrong = next(t for t in documents["targets"]
                 if t["source_path"].endswith("/d01.md"))
    right_path = broad(server, top_k=5)[1]["results"][0]["source_path"]
    assert wrong["source_path"] != right_path

    is_error, body, _ = call(
        server, "search", query=QUERY, corpora=["iso"],
        targets=[wrong["target_id"]], top_k=2,
    )

    # Stated as measured: the wrong-but-live target is not an error, carries
    # no marker, and returns that document's chunks. The whole success
    # envelope is pinned: exactly these five keys, no more.
    assert not is_error, body
    assert set(body) == {"hybrid", "query", "results", "return_mode", "total"}, sorted(body)
    assert set(dict(body, target_mismatch=False)) != {
        "hybrid", "query", "results", "return_mode", "total"
    }
    assert body["total"] == 2
    assert {row["source_path"] for row in body["results"]} == {wrong["source_path"]}
    assert all(row["target_id"] == wrong["target_id"] for row in body["results"])

    # Recovery is a composed call: re-issue without targets.
    _, recovered, _ = broad(server, top_k=5)
    assert recovered["results"][0]["source_path"] == right_path


# ---------------------------------------------------------------------------
# 7. The description's two shapes are the two the server measures
# ---------------------------------------------------------------------------


def test_the_section_filter_description_matches_both_measured_shapes(server):
    """D1's tie: the text names the row kind each branch actually returns."""
    tool = next(t for t in TOOLS if t["name"] == "search")
    desc = tool["inputSchema"]["properties"]["section_filter"]["description"]
    low = desc.lower()
    assert "chunk" in low and "section" in low
    assert "targets" in low or "domains" in low, (
        "the description must name the narrowing that keeps section rows"
    )

    _, found, _ = broad(server, top_k=5)
    target = found["results"][0]["target_id"]
    _, sections, _ = call(
        server, "search", query=QUERY, corpora=["iso"], targets=[target],
        section_mode=True, top_k=10,
    )
    section_id = next(r["section_id"] for r in sections["results"] if r.get("heading"))

    # Shape (ii): the filter alone takes the legacy route — chunk rows whose
    # target_id is the document's, never a section row.
    is_error, alone, _ = call(
        server, "search", query=QUERY, corpora=["iso"],
        section_filter=section_id, section_mode=True, top_k=50,
    )
    assert not is_error, alone
    assert alone["total"] >= 1, "an empty list would make the shape checks vacuous"
    for row in alone["results"]:
        assert "chunk_id" in row
        assert "heading" not in row
        assert "chunk_count" not in row
        assert "/document/" in row["target_id"]

    # Shape (iii): with a narrowing the filter intersects normal retrieval,
    # so section_mode applies and the row carries both ids.
    is_error, narrowed, _ = call(
        server, "search", query=QUERY, corpora=["iso"], targets=[target],
        section_filter=section_id, section_mode=True, top_k=50,
    )
    assert not is_error, narrowed
    heading_rows = [r for r in narrowed["results"] if r.get("heading")]
    assert len(heading_rows) == 1
    row = heading_rows[0]
    assert row["heading"] == "Scope of work"
    assert row["chunk_count"] >= 1
    assert row["section_id"] == section_id
    assert "chunk_id" not in row
    assert row["target_id"].startswith("gpc://iso/section/sec-")


# ---------------------------------------------------------------------------
# 8. No id-shaped literal in this module
# ---------------------------------------------------------------------------

COMPLETE_ID = re.compile(
    r"gpc://[A-Za-z0-9_-]+/(?:document|section)/(?:doc-[0-9a-f]{4,}|sec-[0-9a-f]{4,})"
)
BARE_HEX = re.compile(r"(?<![0-9A-Za-z_])[0-9a-f]{16}(?![0-9A-Za-z_])")


def _id_literal_violations(text: str) -> list[tuple[int, str]]:
    return [
        (lineno, match.group(0))
        for lineno, line in enumerate(text.splitlines(), 1)
        for pattern in (COMPLETE_ID, BARE_HEX)
        for match in pattern.finditer(line)
    ]


def test_this_module_carries_no_id_shaped_literal():
    """The chain tests must take every id from a response, never a literal.

    Caught: id-shaped literals in this module, whether asserted or passed as
    a call argument, anywhere in the text — a complete ``gpc://…`` target or
    a bare 16-hex run. Not caught: non-id literals fed into calls
    (``section_filter="Audit pack"``, ``corpora=["iso"]``, ``top_k=5``),
    id-shaped literals in ``src/``, id-shaped literals in other test modules
    (the scan is this file), and a false positive is possible for an
    id-shaped run in a comment or a documentation string.
    """
    text = Path(__file__).read_text(encoding="utf-8")
    assert "def test_" in text and len(text) > 1000, "the scan must read this module"
    assert _id_literal_violations(text) == [], _id_literal_violations(text)

    # The predicate must fail on the shapes it claims to catch: a bare id in
    # an assertion, a complete target in an assertion, and both passed as
    # call arguments. The samples are built at runtime, so this module still
    # carries no id-shaped literal of its own.
    zeros = "0" * 16
    line = len(text.splitlines()) + 1
    document = f"gpc://iso/document/doc-{zeros}"
    cases = (
        f"assert row['id'] == '{zeros}'\n",
        f"assert row['target_id'] == '{document}'\n",
        f"call(server, 'search', section_filter='{zeros}')\n",
        f"call(server, 'search', targets=['{document}'])\n",
    )
    for case in cases:
        violations = _id_literal_violations(text + case)
        assert violations, case
        assert violations[0][0] == line, (case, violations)
