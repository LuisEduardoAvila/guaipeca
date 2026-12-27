"""The MCP surface for scoped search (T9).

The two narrowing arguments reach ``Searcher.search`` from a client, typed and
bounded, and the new refusals keep their code through the adapter: a refusal
has to look like an error to the protocol (``isError``) **and** like a result
to a client that parses the body, so both are set.  Legacy errors (a corpus
name that does not exist) keep today's text-only ``isError``, byte for byte.
"""

from __future__ import annotations

import json

from guaipeca.mcp_server import TOOLS, GuaipecaMCPServer
from guaipeca.search import MAX_SCOPE_DOMAINS, MAX_SCOPE_TARGETS

STALE_BODY = {
    "results": [],
    "total": 0,
    "query": "q",
    "error": "target is stale: gpc://alpha/document/doc-0123456789abcdef",
    "error_code": "target_stale",
    "error_details": {
        "target_id": "gpc://alpha/document/doc-0123456789abcdef",
        "state": "stale",
    },
}


def _server(searcher):
    server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
    server.config = None
    server.searcher = searcher
    return server


class _Recorder:
    def __init__(self, result=None):
        self.calls: list[dict] = []
        self._result = result or {
            "results": [], "total": 0, "query": "q", "return_mode": "chunks",
        }

    def search(self, query, **kwargs):
        self.calls.append({"query": query, **kwargs})
        return self._result


# ---- the schema --------------------------------------------------------


def test_the_search_schema_advertises_the_two_arguments():
    assert len(TOOLS) == 14
    search = next(tool for tool in TOOLS if tool["name"] == "search")
    schema = search["inputSchema"]
    assert len(schema["properties"]) == 11
    assert schema["required"] == ["query"]
    assert "targets" in schema["properties"]
    assert "domains" in schema["properties"]
    assert schema["properties"]["targets"]["maxItems"] == MAX_SCOPE_TARGETS == 20
    assert schema["properties"]["domains"]["maxItems"] == MAX_SCOPE_DOMAINS == 16
    for name in ("targets", "domains"):
        assert schema["properties"][name]["type"] == "array"
        assert schema["properties"][name]["items"] == {"type": "string"}
    assert "ids, not descriptors" in schema["properties"]["targets"]["description"]
    assert "Omit = no narrowing" in schema["properties"]["targets"]["description"]
    assert "Omit = no narrowing" in schema["properties"]["domains"]["description"]


# ---- typing and caps ---------------------------------------------------


def test_a_bare_string_is_one_id():
    recorder = _Recorder()
    result = _server(recorder)._handle_tool_call({
        "name": "search",
        "arguments": {"query": "q", "targets": "gpc://alpha/document/doc-0123456789abcdef"},
    })
    assert not result.get("isError"), result
    assert recorder.calls[0]["targets"] == [
        "gpc://alpha/document/doc-0123456789abcdef"
    ]


def test_a_non_list_is_refused_naming_the_argument():
    recorder = _Recorder()
    result = _server(recorder)._handle_tool_call({
        "name": "search", "arguments": {"query": "q", "targets": 5},
    })
    assert result["isError"] is True
    assert "targets must be a list of ids" in result["content"][0]["text"]
    assert recorder.calls == []


def test_a_non_string_element_is_refused_with_its_index():
    recorder = _Recorder()
    result = _server(recorder)._handle_tool_call({
        "name": "search",
        "arguments": {"query": "q", "domains": ["dom:finance@1", 3]},
    })
    assert result["isError"] is True
    assert "domains[1] must be a string, got int" in result["content"][0]["text"]
    assert recorder.calls == []


def test_the_raw_list_is_capped_before_dedupe():
    recorder = _Recorder()
    result = _server(recorder)._handle_tool_call({
        "name": "search",
        "arguments": {
            "query": "q",
            "targets": ["gpc://alpha/document/doc-0123456789abcdef"] * 21,
        },
    })
    assert result["isError"] is True
    assert "at most 20 ids" in result["content"][0]["text"]
    assert recorder.calls == []

    result = _server(recorder)._handle_tool_call({
        "name": "search",
        "arguments": {"query": "q", "domains": ["dom:finance@1"] * 17},
    })
    assert result["isError"] is True
    assert "at most 16 ids" in result["content"][0]["text"]


# ---- error-code pass-through -------------------------------------------


def test_a_stale_target_is_an_error_with_a_parseable_body():
    server = _server(_Recorder(result=STALE_BODY))
    result = server._handle_tool_call({
        "name": "search",
        "arguments": {"query": "q", "targets": ["gpc://alpha/document/doc-0123456789abcdef"]},
    })
    assert result["isError"] is True
    body = json.loads(result["content"][0]["text"])
    assert body["error"] == STALE_BODY["error"]
    assert body["error_code"] == "target_stale"
    assert body["error_details"]["state"] == "stale"


def test_a_legacy_corpus_error_stays_text_only():
    server = _server(_Recorder(
        result={"results": [], "total": 0, "query": "q", "error": "corpus not found: nope"}
    ))
    result = server._handle_tool_call({
        "name": "search", "arguments": {"query": "q", "corpora": ["nope"]},
    })
    assert result["isError"] is True
    assert result["content"][0]["text"] == "corpus not found: nope"


# ---- unknown arguments -------------------------------------------------


def test_the_new_keys_are_declared_and_a_typo_still_refused():
    assert GuaipecaMCPServer._reject_unknown_arguments(
        "search", {"query": "q", "targets": [], "domains": []}
    ) is None
    rejection = GuaipecaMCPServer._reject_unknown_arguments(
        "search", {"query": "q", "target": ["gpc://alpha/document/doc-0123456789abcdef"]}
    )
    assert rejection is not None
    assert rejection["isError"] is True
    assert "'target'" in rejection["content"][0]["text"]
    assert "targets" in rejection["content"][0]["text"]
