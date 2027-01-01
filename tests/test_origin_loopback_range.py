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
  paths (AC4) -- an app that rewrites unconditionally above this middleware
  accepts every origin on every route, and an ``/mcp``-only assertion passes
  it because ``/mcp`` merely answers the SDK's ``400``;
* the allowlist still replaces the loopback default and is not canonicalised
  through, and a port ``urlsplit`` cannot read stays a client error (AC4).

Every app here is built with :func:`build_app`: a ``_CorsMiddleware`` built
directly defaults to today's behaviour (``guarded_paths=()``) and measures gate
A alone.

The second half is the range agreement itself (AC1, AC2, AC5): a stated
derivation replaces enumerating the block, and pins the three facts the
derivation rests on -- the canonical spelling is in the seed both SDK pattern
lists are built from, the rule is total and identity off the loopback arm, and
there is exactly one definition of it in ``src/``.
"""

from __future__ import annotations

import inspect
import re
import sys
from pathlib import Path

import pytest
from mcp.server.transport_security import TransportSecurityMiddleware
from starlette.testclient import TestClient

# Ensure project root is on sys.path (same preamble as the other HTTP tests)
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from guaipeca.config import ServerConfig
from guaipeca.mcp_sdk.http import (
    _allowed_host_patterns,
    _CorsMiddleware,
    _security_settings,
    build_app,
)
from guaipeca.mcp_server import TOOLS
from guaipeca.origin_policy import (
    CANONICAL_LOOPBACK_HOST,
    LOOPBACK,
    LOOPBACK_AUTHORITIES,
    ORIGIN_SCHEMES,
    canonicalise_origin,
    classify_bind,
    loopback_host_patterns,
    loopback_origin_patterns,
)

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

    The exposing shape is an *unconditional* rewrite above ``_CorsMiddleware``
    -- in ``_HostMiddleware``, in ``build_app``'s wrapper, or as a further ASGI
    layer: gate A then reads ``http://127.0.0.1:8090`` for any client, accepts,
    and ``/mcp`` answers the SDK's ``400``, so an ``/mcp``-only "not 403"
    assertion stays green while ``/tools`` and ``/health`` serve every origin.
    (A *conditional* loopback rewrite placed there is identity for these
    inputs and moves nothing -- measured; the guard is against the
    unconditional shape, and against gate A itself growing a mapping.)  The
    refusal's identity is asserted, not merely a non-200: gate A's own body and
    the absence of the echo.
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


# ---- AC1/AC2/AC5: the range agreement, over a stated derivation ------------

# One address from every class the predicate's loopback arm spans: the block's
# two edges, its first four addresses, a non-trivial second/third octet, and the
# other two arms (the IPv6 literal and the three loopback names).
LOOPBACK_SAMPLE = (
    "127.0.0.0",
    "127.0.0.1",
    "127.0.0.2",
    "127.0.0.3",
    "127.1.2.3",
    "127.255.255.254",
    "127.255.255.255",
    "::1",
    "localhost",
    "ip6-localhost",
    "ip6-loopback",
)

# Inputs this rule does not own: refused by the predicate, or by parse_origin.
# Each entry is identity on every supported interpreter: none of them turns on
# a predicate answer that moved between CPython versions.  The IPv4-mapped
# loopback spelling is deliberately absent -- see MAPPED_LOOPBACK_ORIGIN below
# for why it cannot be stated as a fixed premise here.
NOT_LOOPBACK = (
    "http://evil.example:3000",
    "http://192.168.1.10:3000",
    "http://0.0.0.0:3000",
    "null",
    "ftp://x",
    "http://",
    "not-an-origin",
)

# 127.0.0.1 in its IPv4-mapped IPv6 spelling -- a real input that must stay
# covered, and the one input whose classification is not ours to state.
# CPython gh-117566 made ``IPv6Address.is_loopback`` true for the whole
# ``::ffff:127.0.0.0/104`` block in 3.13, and that change was backported to 3.12
# point releases; this venv's 3.12.3 predates the backport, so ``ipaddress``
# answers False here and True on the CI interpreter.  ``classify_bind`` inherits
# that answer, so the rule owns this spelling exactly on the interpreters where
# the predicate does.  Asserting either answer as a literal would make the
# suite pass on one interpreter and fail on the other; the premise is read from
# the predicate instead, and only its consequence is pinned.
MAPPED_HOST = "::ffff:127.0.0.1"
MAPPED_LOOPBACK_ORIGIN = f"http://[{MAPPED_HOST}]:3000"


def _authority(host: str) -> str:
    """``host`` in the spelling an authority uses: an IPv6 literal in brackets."""
    return f"[{host}]" if ":" in host else host


def _origin(host: str, scheme: str = "http", port: int | None = 3000) -> str:
    authority = _authority(host)
    return f"{scheme}://{authority}" if port is None else f"{scheme}://{authority}:{port}"


def _sdk() -> TransportSecurityMiddleware:
    """The SDK matcher as a loopback-default ``build_app`` configures it."""
    return TransportSecurityMiddleware(_security_settings("127.0.0.1", None))


def test_the_canonical_spelling_is_in_the_seed_both_pattern_lists_come_from():
    """AC5: one definition, and it is a member of the tuple both lists iterate."""
    assert CANONICAL_LOOPBACK_HOST == "127.0.0.1"
    assert CANONICAL_LOOPBACK_HOST in LOOPBACK_AUTHORITIES
    # By construction, not by a second literal: both SDK lists contain it.
    assert f"http://{CANONICAL_LOOPBACK_HOST}:*" in loopback_origin_patterns()
    assert f"{CANONICAL_LOOPBACK_HOST}:*" in loopback_host_patterns()


@pytest.mark.parametrize(
    "origin",
    [_origin(host) for host in LOOPBACK_SAMPLE]
    + [
        "http://localhost:abc",
        "https://127.0.0.2:abc",
        "http://",
        "null",
        "",
        "not-an-origin",
        "ftp://127.0.0.2:3000",
        "http://127.0.0.2:3000/",
    ],
)
def test_canonicalise_origin_is_total(origin):
    """AC1: it returns a ``str`` and raises nothing, unreadable port included.

    ``urlsplit("http://localhost:abc").port`` raises ``ValueError`` and
    ``classify_bind("localhost")`` answers ``LOOPBACK``, so a naive rule
    reaches that line and would answer ``500`` from a pre-routing middleware.
    """
    assert isinstance(canonicalise_origin(origin), str)


@pytest.mark.parametrize("origin", NOT_LOOPBACK)
def test_canonicalise_origin_is_identity_off_the_loopback_arm(origin):
    """AC1/AC4: a refused origin is never rewritten, so gate B's set is unchanged."""
    assert canonicalise_origin(origin) == origin
    assert _sdk()._validate_origin(canonicalise_origin(origin)) is False


def test_an_ipv4_mapped_loopback_origin_follows_the_predicate():
    """The mapped spelling gets the treatment its own predicate answer implies.

    On an interpreter with CPython gh-117566 (3.13, and 3.12 after the
    backport) ``classify_bind`` answers ``LOOPBACK`` for ``::ffff:127.0.0.1``,
    because ``ipaddress`` now calls the mapped block loopback.  The rule then
    canonicalises it -- which is the intended behaviour, not a leak: it is
    127.0.0.1 written another way, so it must land on the same value the plain
    spelling does, and the SDK's literal matcher must accept it.  In front of
    the backport (this venv's 3.12.3) the predicate answers ``EXPOSED`` and the
    value is identity, which is equally correct: the rule's promise is "rewrite
    what the predicate accepted", never "rewrite this literal".  Both branches
    assert that promise; only the predicate decides which one runs.
    """
    sdk = _sdk()
    canonical = canonicalise_origin(MAPPED_LOOPBACK_ORIGIN)

    if classify_bind(MAPPED_HOST) == LOOPBACK:
        # Same address as the plain spelling at the same scheme and port, so
        # the same canonical value.
        assert canonical == canonicalise_origin(_origin("127.0.0.1"))
        assert canonical == "http://127.0.0.1:3000"
        assert sdk._validate_origin(canonical) is True
    else:
        # Not owned by the rule: identity, and gate B's accept set unchanged.
        assert canonical == MAPPED_LOOPBACK_ORIGIN
        assert sdk._validate_origin(canonical) is False


@pytest.mark.parametrize("host", LOOPBACK_SAMPLE)
def test_every_loopback_address_reaches_the_sdk_matcher(host):
    """AC1/AC2: every address the predicate calls loopback is accepted by gate B.

    **The derivation, and why it is provably equivalent to enumerating the
    block.** ``classify_bind`` answers ``LOOPBACK`` for all 16,777,216
    addresses of ``127.0.0.0/8`` (``127.0.0.0`` and ``127.255.255.255``
    included), for ``::1`` and for the three loopback names. Gate B compares
    literals, so what decides its verdict is not the address but the string it
    is handed: ``canonicalise_origin`` maps *every* loopback-spelled authority
    onto ``scheme://127.0.0.1[:port]``. For a given ``(scheme, port)`` the
    per-address question therefore has exactly two answers -- the port form and
    the portless form -- and both are determined here and in the port test
    below. Enumerating the block would repeat those same two checks 16,777,216
    times; this sample covers every class instead: the block's edges, its first
    four addresses, a second/third-octet address, and the predicate's other two
    arms.

    AC1 is read at this boundary -- the value the middleware supplies to the
    matcher -- because the matcher is deliberately untouched: on this tree
    ``_validate_origin("http://127.0.0.2:3000")`` is still ``False``. Adding
    ``"127.0.0.2"`` to ``LOOPBACK_AUTHORITIES`` alone does not turn this green;
    the rest of the sample still fails, which is why the rule is a mapping and
    not an entry.
    """
    sdk = _sdk()
    origin = _origin(host)

    assert classify_bind(host) == LOOPBACK, host
    canonical = canonicalise_origin(origin)
    assert canonical == "http://127.0.0.1:3000", host
    assert sdk._validate_origin(canonical) is True, host
    # The Host leg already accepts the bind's own spelling today; it is the
    # Origin leg that refuses, which is what makes the refusal false.
    assert f"{_authority(host)}:*" in _allowed_host_patterns(host, None), host


def test_the_sdk_matcher_is_still_literal():
    """AC1's boundary reading, stated as a fact: the matcher was not widened.

    Without this, a green run cannot say whether the fix canonicalises the
    value or the SDK learned the block. It does not: the matcher is untouched
    and the range addresses are still ``False`` in their own spelling.
    """
    sdk = _sdk()
    for address in ("127.0.0.2", "127.1.2.3", "127.255.255.255"):
        assert sdk._validate_origin(_origin(address)) is False, address
        assert sdk._validate_origin(canonicalise_origin(_origin(address))) is True, address


@pytest.mark.parametrize("host", LOOPBACK_SAMPLE)
def test_the_port_and_scheme_forms_go_through_the_same_canonical_spelling(host):
    """AC2: the ``:*`` arm is exercised, not assumed, for both schemes.

    A port form matches the SDK's ``<prefix>:*`` entry only when the canonical
    authority carries the port; the portless form matches the bare entry.
    """
    sdk = _sdk()
    for scheme in ORIGIN_SCHEMES:
        for port in (None, 1, 80, 3000, 65535):
            canonical = canonicalise_origin(_origin(host, scheme, port))
            expected = (
                f"{scheme}://127.0.0.1" if port is None else f"{scheme}://127.0.0.1:{port}"
            )
            assert canonical == expected, (host, scheme, port)
            assert sdk._validate_origin(canonical) is True, (host, scheme, port)


def test_the_rule_has_exactly_one_definition_in_src():
    """AC5: a second loopback mapping is a defect this test names.

    The rule book is the only module that may define the canonical spelling,
    and the caller may not grow a mapping of its own: both are what keeps the
    SDK's accept set derived from one predicate rather than from two literals.
    """
    definition = re.compile(r"^CANONICAL_LOOPBACK_HOST\s*(?::[^=\n]*)?=", re.MULTILINE)
    src = PROJECT_ROOT / "src" / "guaipeca"
    defining = [
        path.relative_to(PROJECT_ROOT).as_posix()
        for path in sorted(src.rglob("*.py"))
        if definition.search(path.read_text(encoding="utf-8"))
    ]

    assert defining == ["src/guaipeca/origin_policy.py"]
    assert "127.0.0.1" not in inspect.getsource(_CorsMiddleware)
