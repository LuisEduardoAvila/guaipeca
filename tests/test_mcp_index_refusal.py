"""Q1: the in-process index tools refuse the reindex (guaipeca#193, T9).

``index`` always refuses; ``upload``/``delete`` still perform the file
operation and the manifest update, and report the refusal instead of silently
building. ``index=false`` keeps working exactly as before.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from guaipeca import layout
from guaipeca.mcp_server import GuaipecaMCPServer


def _server(searcher, config) -> GuaipecaMCPServer:
    server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    server.config = config
    server.searcher = searcher
    return server


def _payload(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


def _generations(config, corpus="test-docs"):
    return layout.list_generations(Path(config.indexing.data_dir) / "corpora" / corpus)


@pytest.mark.parametrize("arguments", [
    {},
    {"corpus": "test-docs"},
    {"corpus": "all"},
    {"corpus": "test-docs", "force": True},
    {"corpus": "nope", "force": True},
])
def test_index_tool_always_refuses(small_indexed_corpus, arguments):
    searcher = small_indexed_corpus
    server = _server(searcher, searcher.config)

    result = server._handle_tool_call({"name": "index", "arguments": arguments})

    assert result.get("isError") is True
    payload = _payload(result)
    assert "guaipeca index" in payload["error"]


def test_index_refusal_builds_nothing(small_indexed_corpus):
    searcher = small_indexed_corpus
    config = searcher.config
    before = [p.name for p in _generations(config)]

    server = _server(searcher, config)
    server._handle_tool_call({"name": "index", "arguments": {"corpus": "test-docs", "force": True}})

    assert [p.name for p in _generations(config)] == before


def test_upload_with_index_true_saves_and_refuses_the_build(small_indexed_corpus):
    searcher = small_indexed_corpus
    config = searcher.config
    before = [p.name for p in _generations(config)]

    server = _server(searcher, config)
    result = server._handle_tool_call({
        "name": "upload",
        "arguments": {
            "corpus": "test-docs",
            "filename": "refused-upload.md",
            "content": base64.b64encode(b"# R\n\nrefused upload content\n").decode(),
            "index": True,
        },
    })

    payload = _payload(result)
    assert payload["saved"] is True
    assert payload["indexed"] is False
    assert "guaipeca index" in payload["index_refused"]
    assert "index" not in payload, "no index stats may be reported"
    assert [p.name for p in _generations(config)] == before, "a generation was published"
    assert (Path(config.corpora[0].path) / "refused-upload.md").exists()


def test_delete_with_index_true_deletes_and_refuses_the_build(small_indexed_corpus):
    searcher = small_indexed_corpus
    config = searcher.config
    server = _server(searcher, config)

    server._handle_tool_call({
        "name": "upload",
        "arguments": {
            "corpus": "test-docs",
            "filename": "refused-delete.md",
            "content": base64.b64encode(b"# D\n\ndelete me\n").decode(),
            "index": False,
        },
    })
    before = [p.name for p in _generations(config)]

    result = server._handle_tool_call({
        "name": "delete",
        "arguments": {
            "corpus": "test-docs",
            "filename": "refused-delete.md",
            "index": True,
        },
    })

    payload = _payload(result)
    assert payload["deleted"] is True
    assert payload["indexed"] is False
    assert "guaipeca index" in payload["index_refused"]
    assert [p.name for p in _generations(config)] == before
    assert not (Path(config.corpora[0].path) / "refused-delete.md").exists()


def test_upload_with_index_false_is_unchanged(small_indexed_corpus):
    """Regression: the `index=false` path never had a refusal key."""
    searcher = small_indexed_corpus
    config = searcher.config
    server = _server(searcher, config)

    result = server._handle_tool_call({
        "name": "upload",
        "arguments": {
            "corpus": "test-docs",
            "filename": "plain-upload.md",
            "content": base64.b64encode(b"# P\n\nplain\n").decode(),
            "index": False,
        },
    })

    payload = _payload(result)
    assert payload["saved"] is True
    assert payload["indexed"] is False
    assert "index_refused" not in payload


def test_delete_with_index_false_is_unchanged(small_indexed_corpus):
    searcher = small_indexed_corpus
    config = searcher.config
    server = _server(searcher, config)

    server._handle_tool_call({
        "name": "upload",
        "arguments": {
            "corpus": "test-docs",
            "filename": "plain-delete.md",
            "content": base64.b64encode(b"# P\n\nplain\n").decode(),
            "index": False,
        },
    })
    result = server._handle_tool_call({
        "name": "delete",
        "arguments": {
            "corpus": "test-docs",
            "filename": "plain-delete.md",
            "index": False,
        },
    })

    payload = _payload(result)
    assert payload["deleted"] is True
    assert payload["indexed"] is False
    assert "index_refused" not in payload


def test_the_cli_builder_still_builds():
    """Q1 is a tool-boundary refusal: Searcher.index_corpus stays the builder."""
    import inspect

    from guaipeca.index import CorpusIndex
    from guaipeca.search import Searcher

    source = inspect.getsource(Searcher.index_corpus)
    assert "index(force=force)" in source
    assert "refuse" not in source.lower()
    assert "def index(" in inspect.getsource(CorpusIndex)


# ---------------------------------------------------------------------------
# F5: the advertised tools/list descriptions must not promise a build
# ---------------------------------------------------------------------------


def test_tools_list_descriptions_do_not_advertise_a_build():
    """The machine-readable surface said `index` builds and upload/delete reindex.

    Those statements became false with Q1 (indexing is CLI-only); the docs were
    corrected but ``TOOLS`` — served verbatim by ``tools/list`` — was not.
    """
    from guaipeca.mcp_server import TOOLS

    tools = {tool["name"]: tool for tool in TOOLS}

    index_desc = tools["index"]["description"]
    assert "CLI-only" in index_desc
    assert "guaipeca index" in index_desc
    assert "Trigger indexing" not in index_desc
    assert "Incremental by default" not in index_desc

    upload_desc = tools["upload"]["inputSchema"]["properties"]["index"]["description"]
    assert "CLI-only" in upload_desc
    assert "index the corpus after upload" not in upload_desc

    delete_desc = tools["delete"]["description"]
    assert "re-indexed after deletion" not in delete_desc
    assert "CLI-only" in delete_desc
    delete_flag = tools["delete"]["inputSchema"]["properties"]["index"]["description"]
    assert "CLI-only" in delete_flag
    assert "re-index the corpus after deletion" not in delete_flag
