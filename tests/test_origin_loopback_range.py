"""The assembled app must serve a loopback Origin its own predicate accepts (#300).

With the server bound to ``127.0.0.2`` and no ``server.allowed_origins``, a
genuine same-origin request (``Origin`` equal to ``Host``) is refused
``403 Invalid Origin header`` by the SDK's ``TransportSecurityMiddleware``
(gate B) although this repository's ``_origin_allowed`` (gate A) accepts the
same origin.  The refusal is a false one: ``/tools`` and ``/health`` serve the
identical request.

The fix canonicalises the Origin *inside* ``_CorsMiddleware`` -- after gate A
has decided on the client's bytes and after the ``Access-Control-Allow-Origin``
echo has been computed, so the echo stays the client's value -- and only for
the paths whose endpoint runs gate B.  These tests drive the assembled app, so
they cover the placement and not just the rule:

* the same-origin request is served (AC3);
* every non-loopback and malformed Origin is still refused by gate A, with
  gate A's own body, on ``/tools`` and ``/health`` as well as the guarded
  paths (AC4) -- an ``/mcp``-only assertion passes an app that accepts every
  origin on every route, because under that wrong shape ``/mcp`` merely
  answers the SDK's ``400``;
* the allowlist still replaces the loopback default and is not canonicalised
  through, and a port ``urlsplit`` cannot read stays a client error (AC4).

Every app here is built with :func:`build_app`: a ``_CorsMiddleware`` built
directly defaults to today's behaviour (``guarded_paths=()``) and measures gate
A alone.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

# Ensure project root is on sys.path (same preamble as the other HTTP tests)
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from guaipeca.config import ServerConfig
from guaipeca.mcp_sdk.http import build_app
from guaipeca.mcp_server import TOOLS

BIND = "127.0.0.2"
PORT = 8090
SAME_ORIGIN = f"http://{BIND}:{PORT}"
CONTROL_ORIGIN = f"http://127.0.0.1:{PORT}"
HANDSHAKE_VERSION = "2025-11-25"

# The paths whose endpoint runs the SDK's gate B: /mcp (streamable HTTP), and
# the legacy SSE transport's two routes.
GUARDED_PATHS = ("/mcp", "/sse", "/messages/")
# Every route, including the two that never reach gate B.  A rewrite placed
# above _CorsMiddleware would show up only on the gate-A-only routes.
ALL_PATHS = ("/tools", "/health", *GUARDED_PATHS)


class _StubServer:
    """The slice of ``GuaipecaMCPServer`` that ``build_app`` touches here.

    Mirrors ``tests/test_mcp_sdk_http.py``'s ``StubMCPServer`` without the
    corpus/searcher machinery this file's routes never reach.
    """

    def __init__(self) -> None:
        server_config = ServerConfig()
        config = type("Config", (), {})()
        config.server = server_config
        config.corpora = []
        config.get_corpus = lambda name: None
        self.config = config

    def _tools_with_corpus_enum(self) -> list[dict]:
        return [dict(tool) for tool in TOOLS]

    def _handle_tool_call(self, params: dict) -> dict:
        return {"isError": True, "content": [{"type": "text", "text": "stub"}]}


def _client(allowed_origins: list[str] | None = None) -> TestClient:
    """The assembled app, bound to ``127.0.0.2`` (the issue's case)."""
    stub = _StubServer()
    if allowed_origins is not None:
        stub.config.server.allowed_origins = allowed_origins
    app = build_app(stub.config, stub, host=BIND, port=PORT)
    return TestClient(app, base_url=f"http://{BIND}:{PORT}")


def _initialize(client: TestClient, origin: str) -> str:
    """Legacy handshake on /mcp; returns the Mcp-Session-Id."""
    response = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": HANDSHAKE_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "1.0"},
            },
        },
        headers={"Origin": origin, "Accept": "application/json, text/event-stream"},
    )
    assert response.status_code == 200, response.text
    session_id = response.headers.get("mcp-session-id")
    assert session_id, f"no Mcp-Session-Id in {dict(response.headers)}"
    return session_id


def _request_for(client: TestClient, path: str, origin: str | None):
    """One request per route, shaped so no route answers 405 or 404."""
    headers = {"Origin": origin} if origin is not None else {}
    if path == "/mcp":
        return client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers
        )
    if path == "/messages/":
        return client.post(
            "/messages/?session_id=does-not-exist",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers=headers,
        )
    if path == "/sse":
        return client.get("/sse", headers={**headers, "Accept": "text/event-stream"})
    return client.get(path, headers=headers)


# ---- AC3: the server serves its own origin ---------------------------------


def test_same_origin_request_on_a_127_range_bind_is_served():
    """Bind ``127.0.0.2``, ``Origin == Host``: the handshake and a tool list.

    On ``bb2b151`` this answers ``403 Invalid Origin header`` on ``/mcp``
    while ``/tools`` answers 200, which is the defect.  The assertion is on a
    full handshake plus ``tools/list``, not merely on "not 403": a weaker
    assertion is satisfied by an app that answers the SDK's ``400``.
    """
    with _client() as client:
        session_id = _initialize(client, SAME_ORIGIN)

        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={"Origin": SAME_ORIGIN, "Mcp-Session-Id": session_id},
        )

    assert response.status_code == 200, response.text
    tools = response.json()["result"]["tools"]
    assert {tool["name"] for tool in tools} == {tool["name"] for tool in TOOLS}


def test_the_127_0_0_1_same_origin_control_is_unchanged():
    """The same request with a ``127.0.0.1`` Origin answers as it does today."""
    with _client() as client:
        _initialize(client, CONTROL_ORIGIN)


def test_the_echo_is_the_request_origin_not_the_canonical_spelling():
    """ACAO must be the client's value, or a browser drops the response.

    ``allow`` is computed from the pre-rewrite list, so the canonical spelling
    never appears in the header.  A rewrite placed above that computation
    answers 200 and echoes ``http://127.0.0.1:8090`` for a request whose Origin
    was ``http://127.0.0.2:8090`` -- a new false refusal in every browser.
    """
    with _client() as client:
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": HANDSHAKE_VERSION, "capabilities": {},
                             "clientInfo": {"name": "test-client", "version": "1.0"}}},
            headers={"Origin": SAME_ORIGIN, "Accept": "application/json, text/event-stream"},
        )

    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == SAME_ORIGIN


# ---- AC4: the direction does not flip --------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example:8090",
        "http://192.168.1.10:8090",
        "http://0.0.0.0:8090",
        "http://[::]:8090",
        "null",
        "http://",
        "not-an-origin",
    ],
)
@pytest.mark.parametrize("path", ALL_PATHS)
def test_a_non_loopback_origin_is_still_refused_by_gate_a(path, origin):
    """The rewrite must not move gate A. ``/tools`` and ``/health`` witness it.

    Under the wrong shape -- the rule above ``_CorsMiddleware`` -- gate A reads
    a canonical ``127.0.0.1`` and accepts, and ``/mcp`` then answers the SDK's
    ``400``, so an ``/mcp``-only assertion stays green while every route serves
    every origin.  The refusal's identity is asserted, not merely a non-200:
    gate A's own body and the absence of the echo.
    """
    with _client() as client:
        response = _request_for(client, path, origin)

    assert response.status_code == 403, (path, origin, response.status_code)
    assert response.json() == {"error": "origin not allowed"}, (path, origin)
    assert response.headers.get("access-control-allow-origin") is None, (path, origin)


def test_the_sse_routes_are_guarded_too():
    """Same-origin ``/sse`` and ``/messages/`` on a ``127.0.0.2`` bind.

    Both endpoints run gate B (``mcp/server/sse.py:145`` and ``:235``), so both
    carried the identical false refusal on ``bb2b151``: the stream answered
    ``403 Invalid Origin header`` and the POST did the same.  A GET ``/sse``
    that passes gate B opens a stream; only the status and headers are read.
    """
    with _client() as client, client.stream(
        "GET", "/sse", headers={"Origin": SAME_ORIGIN, "Accept": "text/event-stream"}
    ) as stream:
        assert stream.status_code == 200, stream.read()
        assert stream.headers["content-type"].startswith("text/event-stream")

    with _client() as client:
        response = client.post(
            "/messages/?session_id=does-not-exist",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"Origin": SAME_ORIGIN},
        )

    # The transport's own answer for an unknown session, not a gate refusal.
    assert response.status_code != 403, response.text
    assert 400 <= response.status_code < 500, response.text


def test_the_allowlist_still_replaces_the_loopback_default():
    """Rows 25 and 26 of the plan's base matrix, unchanged.

    Canonicalising under an allowlist would turn an entry gate A accepted into
    a gate-B refusal: with ``127.0.0.2`` allowlisted, gate B is built from the
    same entries and an exact string compare is what makes it agree.
    """
    allowed = [SAME_ORIGIN]
    with _client(allowed) as client:
        _initialize(client, SAME_ORIGIN)

    with _client(allowed) as client:
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": HANDSHAKE_VERSION, "capabilities": {},
                             "clientInfo": {"name": "test-client", "version": "1.0"}}},
            headers={"Origin": CONTROL_ORIGIN, "Accept": "application/json, text/event-stream"},
        )

    assert response.status_code == 403, response.text
    assert response.json() == {"error": "origin not allowed"}
    assert response.headers.get("access-control-allow-origin") is None


def test_an_unreadable_port_is_a_client_error_not_a_server_error():
    """``urlsplit('http://localhost:abc').port`` raises; a middleware must not.

    On the base this answers ``400`` (the SDK refuses the request for a missing
    session).  An unguarded ``.port`` read would answer ``500`` -- a regression
    the rule's totality prevents.
    """
    with _client() as client:
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Origin": "http://localhost:abc"},
        )

    assert response.status_code == 400, response.text
    assert response.text != "Invalid Origin header"
