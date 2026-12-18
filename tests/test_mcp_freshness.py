"""AC3: a running MCP server adopts a published generation (guaipeca#193, T5).

The detector is the one the browser UI already uses — ``index_signature()``
plus a bounded retry — applied to the request path. No restart, no second
signature function.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

from guaipeca import index as index_module
from guaipeca.mcp_server import GuaipecaMCPServer
from guaipeca.search import Searcher


def make_searcher(config, embedder, converter) -> Searcher:
    return Searcher(config=config, embedding_service=embedder, converter=converter)


def make_server(config, searcher) -> GuaipecaMCPServer:
    server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    server.config = config
    server.searcher = searcher
    return server


def test_one_signature_function_only():
    """AC3's reminder: reuse the idiom, do not add a second detector.

    ``index.py`` owns the fingerprint (``index_signature`` plus the BM25 sidecar
    helper and the per-generation helper it delegates to); ``ui/state.py`` and
    the new MCP adapter only *read* it.
    """
    found = []
    for path in Path("src/guaipeca").rglob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"\s*def .*signature", line):
                found.append((path.name, line.strip()))

    by_file: dict[str, list[str]] = {}
    for name, line in found:
        by_file.setdefault(name, []).append(line)

    assert set(by_file) == {"index.py", "state.py"}, found
    assert any("def index_signature" in line for line in by_file["index.py"])
    # The UI keeps only its per-corpus reader, not a detector of its own.
    assert [line for line in by_file["state.py"] if "def signatures_for" in line]
    assert len(by_file["state.py"]) == 1, by_file["state.py"]


def test_stable_attempts_is_defined_once():
    definitions = []
    for path in Path("src/guaipeca").rglob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.match(r"_STABLE_ATTEMPTS\s*=", line.strip()):
                definitions.append(path.name)
    assert definitions == ["index.py"], definitions

    from guaipeca.ui import state as ui_state

    assert ui_state._STABLE_ATTEMPTS is index_module._STABLE_ATTEMPTS


def test_mcp_request_adopts_a_new_generation_without_a_restart(
    small_indexed_corpus, tmp_path
):
    """The AC3 shape: a second Searcher publishes, the server's next request sees it."""
    searcher = small_indexed_corpus
    config = searcher.config
    server = make_server(config, searcher)

    first = server._handle_tool_call(
        {"name": "list_documents", "arguments": {"corpus": "test-docs"}}
    )
    assert '"small.md"' in first["content"][0]["text"]

    docs = Path(config.corpora[0].path)
    (docs / "gamma.md").write_text(
        "# Gamma\n\n## Section\n\nGamma marker for a live adoption.\n",
        encoding="utf-8",
    )

    # A separate Searcher acts as `guaipeca index`: it publishes a generation.
    writer = make_searcher(config, searcher.embedder, searcher.converter)
    result = writer.index_corpus("test-docs")
    assert "error" not in result, result

    second = server._handle_tool_call(
        {"name": "list_documents", "arguments": {"corpus": "test-docs"}}
    )
    assert '"gamma.md"' in second["content"][0]["text"]


def test_mcp_search_sees_the_new_chunk(small_indexed_corpus):
    searcher = small_indexed_corpus
    config = searcher.config
    server = make_server(config, searcher)

    docs = Path(config.corpora[0].path)
    (docs / "zeta.md").write_text(
        "# Zeta\n\n## S\n\nzebraword appears only in the second generation.\n",
        encoding="utf-8",
    )
    writer = make_searcher(config, searcher.embedder, searcher.converter)
    assert "error" not in writer.index_corpus("test-docs")

    result = server._handle_tool_call(
        {"name": "search", "arguments": {"query": "zebraword", "corpora": ["test-docs"]}}
    )
    assert "zebraword" in result["content"][0]["text"].lower()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX /proc only")
def test_no_request_leaves_a_corpus_artefact_open(small_indexed_corpus):
    """Q3's probe (i) as a test: nothing in ``corpora/`` stays open per request."""
    searcher = small_indexed_corpus
    config = searcher.config
    server = make_server(config, searcher)

    def open_corpus_handles() -> list[str]:
        hits = []
        fd_dir = Path("/proc/self/fd")
        if not fd_dir.exists():  # pragma: no cover - non-Linux POSIX
            pytest.skip("/proc/self/fd is not available")
        for entry in fd_dir.iterdir():
            try:
                target = os.readlink(entry)
            except OSError:
                continue
            if "corpora/" in target:
                hits.append(target)
        return hits

    for _ in range(3):
        server._handle_tool_call(
            {"name": "search", "arguments": {"query": "alpha", "corpora": ["test-docs"]}}
        )
        server._handle_tool_call(
            {"name": "status", "arguments": {}}
        )
        server._handle_tool_call(
            {"name": "get_toc", "arguments": {"corpus": "test-docs"}}
        )
        assert open_corpus_handles() == []
