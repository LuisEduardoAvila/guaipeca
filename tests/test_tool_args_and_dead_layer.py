"""Acceptance tests for #55 (argument validation + error guard) and #58 (dead layer).

Both issues land in one PR because deleting the dead pre-migration JSON-RPC
block removes the last trace of the sanitising intent without fixing the leak.
This file is the gate for both: the #55 tests must pass after the guard commit,
and the #58 tests after the deletion commit.

These tests fail on unfixed code.
"""

from __future__ import annotations

import base64
import importlib
import json

import pytest

from guaipeca.mcp_server import GuaipecaMCPServer

# --------------------------------------------------------------------------
# #55.1 — arguments are validated, not passed through
# --------------------------------------------------------------------------

@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server whose searcher is a stub, so no model loads."""
    from guaipeca.config import CorpusConfig, GuaipecaConfig, UploadConfig

    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("# A\n\nalpha\n")

    cfg = GuaipecaConfig(
        corpora=[CorpusConfig(name="docs", path=str(corpus), extensions=[".md"])],
        upload=UploadConfig(allow=["docs"], allowed_extensions=[".md"]),
    )
    cfg.indexing.data_dir = str(tmp_path / "idx")
    cfg.embedding.cache_dir = str(tmp_path / "emb")

    srv = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    srv.config = cfg

    calls = {}

    class _StubSearcher:
        def search(self, query, **kwargs):
            calls["search"] = {"query": query, **kwargs}
            return {"results": [], "total": 0, "query": query}

        def list_documents(self, corpus=None):
            return {"documents": [], "total": 0}

        def index_corpus(self, corpus_name="all", force=False):
            return {"corpus": corpus_name, "indexed": True}

        def status(self, corpus=None):
            return {"corpora": []}

    srv.searcher = _StubSearcher()
    srv._calls = calls
    return srv


def _call(server, name, **arguments):
    return server._handle_tool_call({"name": name, "arguments": arguments})


def test_top_k_as_string_is_coerced_not_crashed(server):
    """`top_k="5"` raised TypeError out of the handler before the guard."""
    result = _call(server, "search", query="alpha", top_k="5")

    assert not isinstance(result, Exception)
    assert server._calls["search"]["top_k"] == 5, "a numeric string should coerce to int"


def test_top_k_non_numeric_is_a_clear_error(server):
    result = _call(server, "search", query="alpha", top_k="abc")

    assert result.get("isError") or "error" in result, (
        f"expected an error result, got {result!r}"
    )
    text = json.dumps(result).lower()
    assert "top_k" in text
    assert "not supported between" not in text, "a Python TypeError leaked to the client"


@pytest.mark.parametrize("value,expected", [(0, 1), (-1, 1), (10**6, 200)])
def test_top_k_is_clamped(server, value, expected):
    _call(server, "search", query="alpha", top_k=value)

    assert server._calls["search"]["top_k"] == expected


def test_bare_string_corpora_is_wrapped(server):
    """`corpora="docs"` was iterated character by character."""
    _call(server, "search", query="alpha", corpora="docs")

    assert server._calls["search"]["corpora"] == ["docs"]


def test_non_string_corpora_entries_are_rejected(server):
    result = _call(server, "search", query="alpha", corpora=["docs", 123])

    assert result.get("isError") or "error" in result
    assert "corpora" in json.dumps(result).lower()


def test_return_mode_is_validated(server):
    result = _call(server, "search", query="alpha", return_mode="foobar")

    assert result.get("isError") or "error" in result
    assert "return_mode" in json.dumps(result).lower()


def test_valid_return_mode_still_works(server):
    _call(server, "search", query="alpha", return_mode="documents")

    assert server._calls["search"]["return_mode"] == "documents"


# --------------------------------------------------------------------------
# #55.2 — an exception from a tool is caught and sanitised
# --------------------------------------------------------------------------

def test_tool_exception_returns_sanitised_error(server):
    """A raised exception must become a result, not escape to the transport."""
    def boom(*a, **k):
        raise RuntimeError("/home/secret/path/to/file.py exploded")

    server.searcher.search = boom

    result = _call(server, "search", query="alpha")

    assert result.get("isError") or "error" in result, (
        f"the exception escaped: {result!r}"
    )
    text = json.dumps(result)
    assert "/home/secret" not in text, f"an absolute path leaked to the client: {text}"
    assert "RuntimeError" not in text or "exploded" not in text


# --------------------------------------------------------------------------
# #58 — the dead pre-migration layer is gone
# --------------------------------------------------------------------------

DEAD_SYMBOLS = [
    "_process_jsonrpc",
    "_sanitize_error_message",
    "handle_request",
]

DEAD_CONSTANTS = [
    "MCP_VERSION",
    "KNOWN_PROTOCOL_VERSIONS",
    "MIN_STREAMABLE_VERSION",
]


@pytest.mark.parametrize("name", DEAD_SYMBOLS)
def test_dead_symbol_is_removed(name):
    mod = importlib.import_module("guaipeca.mcp_server")
    assert not hasattr(mod, name), f"{name} is still defined"
    assert not hasattr(GuaipecaMCPServer, name), f"{name} is still a method"


@pytest.mark.parametrize("name", DEAD_CONSTANTS)
def test_dead_constant_is_removed(name):
    mod = importlib.import_module("guaipeca.mcp_server")
    assert not hasattr(mod, name), f"{name} is still defined"


def test_module_docstring_no_longer_advertises_the_hand_rolled_transport():
    """The header described transports that were removed in the SDK migration."""
    mod = importlib.import_module("guaipeca.mcp_server")
    doc = (mod.__doc__ or "").lower()
    # The hand-rolled layer was newline-delimited JSON-RPC over stdin/stdout.
    # The SDK now owns both transports, so the header must not promise it.
    assert "newline-delimited json-rpc over stdin" not in doc, (
        "the module docstring still describes the removed hand-rolled transport"
    )
    assert "hand-rolled" not in doc


def test_live_dispatch_still_works_after_deletion(server):
    """The SDK's on_call_tool delegates to _handle_tool_call; it must survive."""
    result = _call(server, "search", query="alpha")
    assert "error" not in result or not result.get("isError")
    assert "search" in server._calls


# --------------------------------------------------------------------------
# J1/J2/J3 - the three P1s the adversarial review required before merge.
# --------------------------------------------------------------------------

def test_quoted_path_from_oserror_is_sanitised(server):
    """J1: CPython renders OSError filenames with repr(), so the path is quoted."""
    def boom(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "/home/example/corpus/secret.md")

    server.searcher.search = boom
    result = _call(server, "search", query="alpha")
    text = json.dumps(result)

    assert "/home/example" not in text, f"quoted absolute path leaked: {text}"


def test_quoted_path_shapes_are_all_sanitised():
    from guaipeca.mcp_server import _client_error_message

    for exc in (
        FileNotFoundError(2, "No such file or directory", "/home/a/b/c.md"),
        OSError(2, "No such file or directory: '/home/a/b/c.md'"),
        RuntimeError('\"/home/a/b/c.md\" is not readable'),
        RuntimeError("[/home/a/b/c.md] rejected"),
    ):
        out = _client_error_message(exc)
        assert "/home" not in out, f"leaked from {exc!r}: {out!r}"


@pytest.mark.parametrize(
    "message",
    [
        "cannot read /home/alice/My Documents/corpus/secret.pdf",
        "cannot read /home/alice/My Documents/corpus/secret.pdf: permission denied",
        r"C:\Users\alice\corpus\secret.pdf",
        r"\\server\share\corpus\a.md",
        "file:///home/alice/corpus/a.md",
        "lock file could not be opened: '/home/alice/My Documents/corpus.lock'",
    ],
)
def test_path_shapes_with_spaces_windows_and_file_urls_are_sanitised(message):
    """J4: a space, a drive/UNC prefix or a file:// URL must not leak the tail."""
    from guaipeca.mcp_server import _client_error_message

    out = _client_error_message(message)

    assert "alice" not in out, f"leaked a user path: {out!r}"
    assert "My Documents" not in out, f"leaked a spaced path: {out!r}"
    assert "secret.pdf" not in out and "corpus.lock" not in out, out
    assert "C:\\Users" not in out and "\\\\server" not in out, out
    assert "file://" not in out, out
    assert "[path]" in out, out


def test_index_error_masks_spaced_path_without_leaking_the_tail():
    """J4: the per-file error text is fixed, so a spaced path cannot leak."""
    from guaipeca.mcp_server import _sanitise_index_errors

    clean = _sanitise_index_errors(
        {
            "corpus": "docs",
            "errors": [
                {
                    "file": "/home/alice/My Documents/corpus/secret.pdf",
                    "error": (
                        "OSError: cannot read "
                        "/home/alice/My Documents/corpus/secret.pdf"
                    ),
                }
            ],
        }
    )
    text = json.dumps(clean)

    assert "alice" not in text and "My Documents" not in text, text
    assert "secret.pdf" in text, "the basename must still identify the file"
    assert "cannot read" not in text, text
    assert "[path]" in text, text


def test_non_dict_arguments_do_not_escape_the_guard(server):
    """J2: _reject_unknown_arguments ran before the try, so 123 escaped uncaught."""
    for bad in (123, 1.5, ["a"], ("a",)):
        try:
            # Call the handler directly: _call() wraps its kwargs into a dict,
            # which would make every one of these a valid dict and prove nothing.
            result = server._handle_tool_call({"name": "search", "arguments": bad})
        except Exception as exc:
            raise AssertionError(
                f"arguments={bad!r} raised {type(exc).__name__} out of the handler"
            ) from exc
        assert result.get("isError") or "error" in result, (
            f"arguments={bad!r} should return an error result, got {result!r}"
        )


def test_oversized_corpora_list_is_rejected(server):
    """J3: the schema advertises maxItems 20; the handler must enforce it."""
    result = _call(server, "search", query="alpha", corpora=["docs"] * 10_000)

    assert result.get("isError") or "error" in result, (
        "10,000 corpora accepted; one request does 10,000 index searches"
    )
    assert "corpora" in json.dumps(result).lower()
    assert "search" not in server._calls, "the searcher was reached with an oversized list"


def test_corpora_at_the_limit_is_still_accepted(server):
    """The bound is 20, not 0 - a legitimate request at the limit must work."""
    result = _call(server, "search", query="alpha", corpora=["docs"] * 20)

    assert not result.get("isError"), result
    assert len(server._calls["search"]["corpora"]) == 20


# --------------------------------------------------------------------------
# #109 N2 - per-file index errors must not reach the client verbatim.
# --------------------------------------------------------------------------

def _index_stats_with_error() -> dict:
    return {
        "corpus": "docs",
        "errors": [
            {
                "file": "/tmp/private/corpus/a.md",
                "error": "OSError: cannot read /tmp/private/corpus/a.md",
            }
        ],
    }


@pytest.mark.parametrize("aggregated", [False, True])
def test_index_errors_are_sanitised(server, aggregated):
    """N2, kept at the sanitiser level: the index tool no longer returns stats.

    Since guaipeca#193 (Q1) the tool refuses the reindex instead of running it,
    so the per-file error dict can no longer reach the client through this
    branch. The sanitiser still has to strip the absolute path and the raw
    message from both shapes it used to receive — upload/delete results may
    still nest index statistics — and it must not mutate the caller's dict.
    """
    from guaipeca.mcp_server import _sanitise_index_errors

    stats = _index_stats_with_error()
    original = {"corpora": [stats]} if aggregated else stats
    text = json.dumps(_sanitise_index_errors(original))

    assert "a.md" in text
    assert "/tmp/private" not in text
    assert "[path]" in text
    # The caller's dict keeps its full path and raw message.
    assert stats["errors"][0]["file"] == "/tmp/private/corpus/a.md"
    assert "cannot read" in stats["errors"][0]["error"]

    # And the tool itself refuses without asking the searcher to build anything.
    calls = []
    server.searcher.index_corpus = lambda **kwargs: calls.append(kwargs)
    result = server._handle_tool_call({"name": "index", "arguments": {}})
    assert result.get("isError") is True
    assert calls == []


def test_upload_sanitises_nested_index_errors_and_drops_absolute_path(server):
    """J5: upload embeds the index result; it must get the index tool's treatment.

    Since guaipeca#193 (Q1) the tool still performs the file operation but does
    not reindex, so the nested result is a refusal — never the index statistics
    that carried absolute paths.
    """
    stats = _index_stats_with_error()
    calls = []
    server.searcher.index_corpus = lambda **kwargs: calls.append(kwargs) or stats

    result = _call(
        server,
        "upload",
        corpus="docs",
        filename="new.md",
        content=base64.b64encode(b"hello").decode(),
        index=True,
    )
    text = result["content"][0]["text"]
    payload = json.loads(text)

    assert payload["saved"] is True
    assert "new.md" in text
    assert "path" not in payload, f"absolute destination path leaked: {payload}"
    assert str(server.config.corpora[0].path) not in text
    assert "/tmp/private" not in text
    assert "cannot read" not in text
    assert payload["indexed"] is False
    assert "guaipeca index" in payload["index_refused"]
    assert calls == [], "the upload tool must not start a build"


def test_delete_sanitises_nested_index_errors_and_drops_absolute_path(server):
    """J5: delete returns the same refusal-instead-of-reindex result as upload."""
    _call(
        server,
        "upload",
        corpus="docs",
        filename="new.md",
        content=base64.b64encode(b"hello").decode(),
        index=False,
    )
    stats = _index_stats_with_error()
    calls = []
    server.searcher.index_corpus = lambda **kwargs: calls.append(kwargs) or stats

    result = _call(server, "delete", corpus="docs", filename="new.md", index=True)
    text = result["content"][0]["text"]
    payload = json.loads(text)

    assert payload["deleted"] is True
    assert "path" not in payload, f"absolute path leaked: {payload}"
    assert str(server.config.corpora[0].path) not in text
    assert "/tmp/private" not in text
    assert "cannot read" not in text
    assert payload["indexed"] is False
    assert "guaipeca index" in payload["index_refused"]
    assert calls == [], "the delete tool must not start a build"


# --------------------------------------------------------------------------
# MCP-ERROR-BYPASS (P1) - top-level, non-per-file server errors embed paths
# (lock file, upload manifest) and used to reach the client verbatim.
# --------------------------------------------------------------------------

_LOCK_ERROR = (
    "could not acquire lock for corpus docs: lock file could not be opened: "
    "[Errno 13] Permission denied: '/srv/private/data/docs.lock'; refusing to index"
)
_MANIFEST_ERROR = (
    "Failed to write upload manifest: [Errno 13] Permission denied: "
    "'/srv/private/data/uploaded.json'"
)


def test_single_corpus_lock_error_is_sanitised(server):
    """The index tool refuses before any build, so a lock error cannot surface.

    The tool used to run the build in-process and return its lock failure; now
    it refuses first. The leak guard is kept: nothing from a lock error, path
    included, may appear in the refusal.
    """
    server.searcher.index_corpus = lambda **kwargs: {"corpus": "docs", "error": _LOCK_ERROR}

    result = _call(server, "index", corpus="docs")
    text = result["content"][0]["text"]

    assert "/srv/private" not in text, text
    assert "docs.lock" not in text, text
    assert "Permission denied" not in text, text
    assert "guaipeca index" in text, text


def test_aggregated_lock_error_is_sanitised(server):
    """Same as above for the aggregated shape (``corpus="all"``)."""
    server.searcher.index_corpus = lambda **kwargs: {
        "corpora": [{"corpus": "docs", "error": _LOCK_ERROR}]
    }

    result = _call(server, "index", corpus="all")
    text = result["content"][0]["text"]

    assert "/srv/private" not in text, text
    assert "docs.lock" not in text, text
    assert "Permission denied" not in text, text
    assert "guaipeca index" in text, text


@pytest.mark.parametrize("tool", ["uploads_prune", "uploads_adopt"])
def test_manifest_write_error_is_sanitised(server, monkeypatch, tool):
    error = {"error": _MANIFEST_ERROR}
    if tool == "uploads_prune":
        monkeypatch.setattr(
            "guaipeca.mcp_server.prune_orphans", lambda *a, **k: dict(error)
        )
        arguments = {"corpus": "docs"}
    else:
        monkeypatch.setattr(
            "guaipeca.mcp_server.adopt_uploads", lambda *a, **k: dict(error)
        )
        arguments = {"corpus": "docs", "source": "index"}

    result = server._handle_tool_call({"name": tool, "arguments": arguments})
    text = result["content"][0]["text"]

    assert "/srv/private" not in text, text
    assert "uploaded.json" not in text, text
    assert "[path]" in text, text


# --------------------------------------------------------------------------
# PATH-REGEX-TAIL-LEAK (P1) - the final POSIX segment must not stop at
# whitespace, must allow apostrophes, and a root-level path must match.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message, leaked",
    [
        ("cannot read /home/alice/corpus/my report.pdf", "report.pdf"),
        (
            "cannot read /home/alice/corpus/my report.pdf: permission denied",
            "report.pdf",
        ),
        ("cannot read /secret.md", "secret.md"),
    ],
)
def test_path_tail_after_space_and_root_path_are_sanitised(message, leaked):
    from guaipeca.mcp_server import _client_error_message

    out = _client_error_message(message)

    assert leaked not in out, f"leaked the tail of the path: {out!r}"
    assert "[path]" in out, out


def test_path_containing_apostrophe_is_sanitised():
    from guaipeca.mcp_server import _client_error_message

    exc = FileNotFoundError(
        2, "No such file or directory", "/home/o'brien/corpus/secret.pdf"
    )
    out = _client_error_message(exc)

    assert "brien" not in out, f"leaked the apostrophe path tail: {out!r}"
    assert "secret.pdf" not in out, out
    assert "[path]" in out, out
