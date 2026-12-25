"""Acceptance tests for Host validation on every route (issue #59).

The SDK's DNS-rebinding protection covers only the routes the SDK builds
itself (``POST /mcp`` and the SSE routes). The custom routes (``/health``,
``/tools``, ``/download``, ``DELETE /documents``, the ``/mcp/`` redirect)
answered any Host header, and on a wildcard bind the allowlist was
loopback-only, so a LAN/tailnet client got 421 on ``/mcp`` while
``/health`` and ``/tools`` stayed open.

These tests pin the design-gate fix: one Host allowlist built once per
``build_app``; the SDK's own matcher applied on every route; and, on a
wildcard bind, the host's own interface addresses (or an explicit
``server.allowed_hosts`` list) instead of loopback-only.

Sanitisation: only the task-list placeholders appear here
(``192.168.x.y``, ``100.x.y.z``, ``2001:db8::5``, ``192.0.2.50``,
``evil.example``, ``guaipeca.example.com``) — never a real LAN/tailnet address from the
issue body or a test host. Note ``192.168.x.y`` and ``100.x.y.z`` are not
parseable IPs on purpose: they exercise the exact-match and
non-wildcard-bind paths, which never parse; ``2001:db8::5`` (a
documentation-range address) is the parseable one the interface
enumeration returns.
"""

from __future__ import annotations

import asyncio
import importlib.abc
import io
import ipaddress
import logging
import re
import socket
import sys
import time
from contextlib import contextmanager

import pytest
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

import guaipeca.mcp_sdk.http as http_module
from guaipeca.config import GuaipecaConfig, ServerConfig
from guaipeca.mcp_sdk.http import (
    _LOOPBACK_HOST_PATTERNS,
    _TRANSPORT_LOG_FILTER,
    _allowed_host_patterns,
    _escape_control_bytes,
    _host_authority,
    _HostMiddleware,
    _interface_host_candidates,
    _is_wildcard_bind,
    _security_settings,
    _TransportLogFilter,
    _validate_allowed_hosts,
    build_app,
)

TOKEN = "tok"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
# A minimal Streamable HTTP initialize; the point of /mcp requests below is
# the status code the Host check produces, not the MCP semantics.
MCP_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "host-test", "version": "0"},
    },
}


class _Stub:
    def __init__(self, config):
        self.config = config

    def _tools_with_corpus_enum(self):
        return []


@contextmanager
def _client(host="127.0.0.1", allowed_hosts=None, auth_token=TOKEN, allowed_origins=None, **kwargs):
    """App under a TestClient with the lifespan entered (the SDK's session
    manager task group starts there, the test_mcp_sdk_http.py pattern)."""
    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.host = host
    config.server.auth_token = auth_token
    if allowed_hosts is not None:
        config.server.allowed_hosts = allowed_hosts
    if allowed_origins is not None:
        config.server.allowed_origins = allowed_origins
    config.corpora = []
    config.get_corpus = lambda name: None
    app = build_app(config, _Stub(config), host=host, **kwargs)
    with TestClient(app, base_url="http://127.0.0.1:8090") as client:
        yield client


def _fake_getaddrinfo(addresses):
    """A getaddrinfo stub reporting the given addresses under the hostname."""
    def _getaddrinfo(host, port, *args, **kwargs):
        infos = []
        for address in addresses:
            family = socket.AF_INET6 if ":" in address else socket.AF_INET
            infos.append((family, socket.SOCK_STREAM, 6, "", (address, 0)))
        return infos

    return _getaddrinfo


# ---------------------------------------------------------------------------
# #59 task 1.2: entry validation — one trailing ':*' wildcard, no scheme
# ---------------------------------------------------------------------------


def test_allowed_hosts_rejects_wildcards_cleanly(caplog):
    """Every '*' the matcher cannot use, and any scheme, is refused naming the entry."""
    for bad in (["*"], ["192.168.x.y*"], ["*:*"], ["100.x.y.z:80*90"]):
        with pytest.raises(ValueError, match="server.allowed_hosts entry"):
            _validate_allowed_hosts(bad)
    for bad in (["http://guaipeca.example.com"], ["https://100.x.y.z:8090"]):
        with pytest.raises(ValueError, match="server.allowed_hosts entry"):
            _validate_allowed_hosts(bad)

    # The one wildcard the SDK matcher understands: a trailing ':*'.
    assert _validate_allowed_hosts(
        ["192.168.x.y", "guaipeca.example.com:*", "100.x.y.z:8090"]
    ) == ["192.168.x.y", "guaipeca.example.com:*", "100.x.y.z:8090"]
    # Entries are stripped; an empty one is named and skipped (#79 precedent).
    with caplog.at_level(logging.WARNING):
        cleaned = _validate_allowed_hosts(["  ", "", " guaipeca.example.com "])
    assert cleaned == ["guaipeca.example.com"]
    assert caplog.text, "a dropped allowed_hosts entry was skipped silently"
    # No case-folding: the SDK compares exact header bytes.
    assert _validate_allowed_hosts(["Guaipeca.Example.COM"]) == ["Guaipeca.Example.COM"]
    assert _validate_allowed_hosts(None) == []
    assert _validate_allowed_hosts([]) == []


def test_allowed_hosts_key_can_name_the_ui_section(caplog):
    """The UI reuses the matcher but names its own config key in messages."""
    with pytest.raises(ValueError, match="ui.allowed_hosts entry"):
        _validate_allowed_hosts(["https://host.tailnet-name.ts.net"], key="ui.allowed_hosts")
    with caplog.at_level(logging.WARNING):
        assert _validate_allowed_hosts(["  "], key="ui.allowed_hosts") == []
    assert "ui.allowed_hosts" in caplog.text


# ---------------------------------------------------------------------------
# #59 task 1.3: pattern derivation — wildcard binds, the '::1' fix
# ---------------------------------------------------------------------------


def test_is_wildcard_bind_uses_ipaddress_not_prefixes():
    """'::1' is loopback, not a wildcard: the old startswith('::') is wrong."""
    assert _is_wildcard_bind("0.0.0.0")
    assert _is_wildcard_bind("::")
    assert not _is_wildcard_bind("::1")
    assert not _is_wildcard_bind("127.0.0.1")
    assert not _is_wildcard_bind("[::1]")
    assert not _is_wildcard_bind("localhost")
    assert not _is_wildcard_bind("192.168.x.y")
    assert not _is_wildcard_bind("")


def test_wildcard_bind_derives_interface_hosts(monkeypatch):
    """A wildcard bind allows the host's own addresses, not just loopback."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5", "192.168.x.y"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    patterns = _allowed_host_patterns("0.0.0.0", None)
    # The derived address, bracketed for IPv6, with and without the port arm.
    assert "[2001:db8::5]" in patterns
    assert "[2001:db8::5]:*" in patterns
    # Loopback stays allowed.
    assert set(_LOOPBACK_HOST_PATTERNS) <= set(patterns)
    # An unparseable report is dropped, never a pattern.
    assert "192.168.x.y" not in patterns

    # End to end: the derived address reaches the SDK-guarded routes.
    with _client(host="0.0.0.0") as client:
        assert client.get("/health", headers={**AUTH, "Host": "[2001:db8::5]:8090"}).status_code == 200
        assert client.post("/mcp", headers={**AUTH, "Host": "[2001:db8::5]:8090"}, json=MCP_INITIALIZE).status_code != 421
        # Loopback still answers.
        assert client.get("/health", headers={**AUTH, "Host": "127.0.0.1:8090"}).status_code == 200
        # A stranger does not.
        assert client.post("/mcp", headers={**AUTH, "Host": "evil.example"}, json=MCP_INITIALIZE).status_code == 421

    # An explicit list replaces the derived set on a wildcard bind. The
    # matcher is exact: a bare entry matches the port-less Host form, a
    # trailing ':*' matches any port (the loopback patterns use both).
    with _client(host="0.0.0.0", allowed_hosts=["100.x.y.z", "100.x.y.z:*"]) as client:
        assert client.post("/mcp", headers={**AUTH, "Host": "[2001:db8::5]:8090"}, json=MCP_INITIALIZE).status_code == 421
        assert client.post("/mcp", headers={**AUTH, "Host": "100.x.y.z"}, json=MCP_INITIALIZE).status_code != 421
        assert client.post("/mcp", headers={**AUTH, "Host": "100.x.y.z:8090"}, json=MCP_INITIALIZE).status_code != 421
        # ...and loopback survives the replacement.
        assert client.get("/health", headers={**AUTH, "Host": "127.0.0.1:8090"}).status_code == 200


def test_ipv6_loopback_bind_is_not_a_wildcard(monkeypatch):
    """A '::1' bind adds the bind form and derives nothing."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    patterns = _allowed_host_patterns("::1", None)
    assert "2001:db8::5" not in patterns and "[2001:db8::5]" not in patterns
    assert set(_LOOPBACK_HOST_PATTERNS) <= set(patterns)
    # The bind form is bracketed, so it duplicates the loopback constants
    # rather than adding two entries no Host header can match (issue #134).
    assert "::1" not in patterns and "::1:*" not in patterns

    # No token: ::1 is loopback, so the app builds without auth and the test
    # exercises the wildcard predicate alone (a token used to hit the
    # bracket-less base_url in the auth settings, fixed in #134).
    with _client(host="::1", auth_token=None) as client:
        assert client.post("/mcp", headers={"Host": "[2001:db8::5]:8090"}, json=MCP_INITIALIZE).status_code == 421
        assert client.post("/mcp", headers={"Host": "127.0.0.1:8090"}, json=MCP_INITIALIZE).status_code != 421
        # The bracketed loopback forms really are what a ::1 client sends.
        assert client.get("/health", headers={"Host": "[::1]"}).status_code == 200
        assert client.get("/health", headers={"Host": "[::1]:8090"}).status_code == 200


def test_non_wildcard_bind_host_is_allowed(monkeypatch):
    """A LAN bind keeps the bind host and its port arm; no derivation runs."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    patterns = _allowed_host_patterns("192.168.x.y", None)
    assert "192.168.x.y" in patterns
    assert "192.168.x.y:*" in patterns
    # No interface derivation on a specific bind.
    assert "[2001:db8::5]" not in patterns
    assert set(_LOOPBACK_HOST_PATTERNS) <= set(patterns)

    with _client(host="192.168.x.y") as client:
        assert client.post("/mcp", headers={**AUTH, "Host": "192.168.x.y:8090"}, json=MCP_INITIALIZE).status_code != 421
        assert client.post("/mcp", headers={**AUTH, "Host": "evil.example"}, json=MCP_INITIALIZE).status_code == 421


# ---------------------------------------------------------------------------
# #59 task 1.4: interface enumeration is best effort
# ---------------------------------------------------------------------------


def test_interface_candidates_keep_parseable_ips_and_strip_zone(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5%eth0", "192.168.x.y"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)
    assert _interface_host_candidates() == ["2001:db8::5"]


def test_build_app_survives_interface_enumeration_failure(monkeypatch):
    """A gaierror must not make the app unbuildable on a wildcard bind."""
    def _boom(host, port, *args, **kwargs):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    monkeypatch.setattr("psutil.net_if_addrs", lambda: (_ for _ in ()).throw(OSError("no /proc")))

    with _client(host="0.0.0.0") as client:
        # Loopback-only allowlist, but the app is up and serving.
        assert client.get("/health", headers={**AUTH, "Host": "127.0.0.1:8090"}).status_code == 200


def test_build_app_survives_unicode_error_from_getaddrinfo(monkeypatch):
    """An over-length hostname label raises UnicodeError, not OSError.

    Review R1: the narrow (OSError, gaierror) guard let UnicodeError escape,
    so a no-config wildcard bind aborted startup instead of warning.
    """
    def _boom(host, port, *args, **kwargs):
        raise UnicodeError("label too long")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    with _client(host="0.0.0.0") as client:
        assert client.get("/health", headers={**AUTH, "Host": "127.0.0.1:8090"}).status_code == 200


def test_build_app_survives_psutil_error(monkeypatch):
    """psutil.Error is not an OSError; it must not abort a wildcard-bind build."""
    import sys
    import types

    class _PsutilError(Exception):
        pass

    fake = types.ModuleType("psutil")
    fake.Error = _PsutilError

    def _boom():
        raise _PsutilError("access denied")

    fake.net_if_addrs = _boom
    monkeypatch.setitem(sys.modules, "psutil", fake)
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))

    with _client(host="0.0.0.0") as client:
        # The getaddrinfo candidates still reach the allowlist and /tools.
        response = client.get("/tools", headers={**AUTH, "Host": "[2001:db8::5]:8090"})
        assert response.status_code == 200


def test_interface_host_candidates_survives_non_importerror_import_failure(monkeypatch, caplog):
    """A broken psutil install must be logged, not abort build_app (#137, AC1).

    The import guard caught only ImportError, so a shadowing ``psutil.py`` on
    ``sys.path`` or an OSError from a missing shared library escaped
    ``build_app`` and killed startup. A ``sys.meta_path`` finder runs only for
    an import that is not already cached, so the cache is cleared first:
    sibling tests above import psutil via
    ``monkeypatch.setattr("psutil.net_if_addrs", ...)``.
    """

    class _RaisingFinder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "psutil":
                raise RuntimeError("broken psutil install")

    monkeypatch.delitem(sys.modules, "psutil", raising=False)
    monkeypatch.setattr(sys, "meta_path", [_RaisingFinder(), *sys.meta_path])
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))

    with caplog.at_level(logging.INFO, logger="guaipeca.mcp_sdk.http"), _client(host="0.0.0.0") as client:
        # The app builds; the getaddrinfo candidates are still enforced.
        response = client.get("/tools", headers={**AUTH, "Host": "[2001:db8::5]:8090"})
        assert response.status_code == 200

    warning = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        "RuntimeError" in r.getMessage() and "psutil" in r.getMessage() for r in warning
    ), caplog.text


def test_wildcard_bind_without_psutil_warns_loopback_only(monkeypatch, caplog):
    """Without psutil the Debian hostname mapping derives loopback only (#137, AC2/AC4).

    ``sys.modules["psutil"] = None`` makes ``import psutil`` raise
    ImportError (the issue's own block), and the ``getaddrinfo`` stub reports
    the ``127.0.1.1`` that Debian/Ubuntu put in ``/etc/hosts`` for the
    hostname. The startup warning must name the derived address, say the set
    is loopback-only, and name ``server.allowed_hosts`` in the ``addr:*``
    spelling that matches the ``Host: addr:port`` a client sends — a bare
    ``addr`` entry matches only a portless ``Host``.
    """
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["127.0.1.1"]))

    with caplog.at_level(logging.INFO, logger="guaipeca.mcp_sdk.http"), _client(host="0.0.0.0") as client:
        # A Host outside the allowlist is refused; loopback still serves. The
        # matcher reads only the Host header, never the peer: this TestClient
        # presents the literal ("testclient", 50000).
        assert client.get("/health", headers={**AUTH, "Host": "192.0.2.50:8090"}).status_code == 421
        assert client.get("/health", headers={**AUTH, "Host": "127.0.0.1:8090"}).status_code == 200

    warning = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "wildcard bind" in r.getMessage()
    ]
    assert warning, caplog.text
    message = warning[0]
    # The whole IPv6 spelling, not a ':*' substring: the invalid bare form
    # ('2001:db8::5:*') also contains ':*', so a substring check would let a
    # remedy that refuses startup pass.
    for substring in ("127.0.1.1", "only loopback", "server.allowed_hosts", "addr:*", "[addr]:*"):
        assert substring in message, caplog.text
    # Apply the remedy the message names: both spellings must be accepted
    # entries, and the bare IPv6 form must still be refused at startup.
    assert _validate_allowed_hosts(["addr:*", "[addr]:*"]) == ["addr:*", "[addr]:*"]
    assert _validate_allowed_hosts(["192.0.2.50:*", "[2001:db8::5]:*"]) == [
        "192.0.2.50:*",
        "[2001:db8::5]:*",
    ]
    with pytest.raises(ValueError, match=r"combines a port with the ':\*' wildcard"):
        _validate_allowed_hosts(["2001:db8::5:*"])


def test_wildcard_bind_loopback_warning_qualifies_allowed_origins(monkeypatch, caplog):
    """The loopback-only warning must not promise 421 when allowed_origins serves a client.

    ``_allowed_host_patterns`` appends every ``allowed_origins`` hostname to
    the same allowlist on every bind shape, so a client that sends that
    hostname is served even though the derived set is loopback only. The
    peer is not what admits it, and this fixture does not vary the peer: a
    ``TestClient`` presents ``("testclient", 50000)``, which is neither
    loopback nor a parseable address, and the matcher reads only the ``Host``
    header. The warning asserted the 421 unconditionally, and no test set
    ``allowed_origins`` on a wildcard bind, so the false claim went
    unchallenged (#137).
    """
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["127.0.1.1"]))

    with caplog.at_level(logging.INFO, logger="guaipeca.mcp_sdk.http"), _client(
        host="0.0.0.0", allowed_origins=["https://guaipeca.example.com"]
    ) as client:
        # Sending the configured origin's host as Host is served while the
        # derivation is loopback only; a bare LAN address still 421s.
        assert (
            client.get("/health", headers={**AUTH, "Host": "guaipeca.example.com:8090"}).status_code
            == 200
        )
        assert (
            client.get("/health", headers={**AUTH, "Host": "192.0.2.50:8090"}).status_code == 421
        )

    warning = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "wildcard bind" in r.getMessage()
    ]
    assert warning, caplog.text
    message = warning[0]
    # The load-bearing assertion: the scoped claim. Pinning one absent sentence
    # lets an equally false rewording through, and a bare check for the name
    # ``server.allowed_origins`` is satisfied by a false claim containing it.
    assert "A Host that is not in the allowlist gets 421" in message, (
        "the warning no longer scopes the 421 to a Host outside the allowlist, "
        "the property the matcher decides: " + message
    )
    # The exception that admits the origin host, stated as an exception to it.
    assert "unless server.allowed_origins names the host it sends" in message, (
        "the warning does not scope the 421 with the server.allowed_origins "
        "exception that admits the origin's host: " + message
    )
    # Negative, kept for its narrower point: the 421 is a Host decision, so the
    # warning must not restate it as a peer property.
    assert "connecting from another machine gets 421" not in message, (
        "the warning states a peer property the Host check never reads: " + message
    )


# ---------------------------------------------------------------------------
# #59 task 1.5: one settings object for /mcp and the SSE routes
# ---------------------------------------------------------------------------


def test_mcp_and_sse_share_the_host_allowlist(monkeypatch):
    """The explicit list reaches the SDK's /mcp route and the SSE transport."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    with _client(host="0.0.0.0", allowed_hosts=["guaipeca.example.com"]) as client:
        json_headers = {"Content-Type": "application/json"}
        # The derived address is replaced by the explicit list on both SDK routes.
        assert client.post("/mcp", headers={**AUTH, "Host": "[2001:db8::5]:8090"}, json=MCP_INITIALIZE).status_code == 421
        assert client.post(
            "/messages/", headers={**AUTH, **json_headers, "Host": "[2001:db8::5]:8090"}, json={"jsonrpc": "2.0"}
        ).status_code == 421
        # The configured host passes on both.
        assert client.post("/mcp", headers={**AUTH, "Host": "guaipeca.example.com"}, json=MCP_INITIALIZE).status_code != 421
        assert client.post(
            "/messages/", headers={**AUTH, **json_headers, "Host": "guaipeca.example.com"}, json={"jsonrpc": "2.0"}
        ).status_code != 421


# ---------------------------------------------------------------------------
# #59 task 2.1: one outer middleware, the SDK's matcher, every route
# ---------------------------------------------------------------------------


def _asgi_status(app, method, path, headers):
    """The status code one raw ASGI request gets from ``app``.

    ``headers`` is a list of (name, value) pairs so the same name may appear
    twice. httpx always fills in a Host header, so a missing-host request is
    only expressible this way: the scope carries exactly the headers given.
    """
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(key.lower().encode(), value.encode("latin-1")) for key, value in headers],
        "client": ("127.0.0.1", 41234),
        "server": ("127.0.0.1", 8090),
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    async def run():
        await app(scope, receive, send)

    asyncio.run(run())
    start = next(message for message in sent if message["type"] == "http.response.start")
    return start["status"]


def _bare_app(host="127.0.0.1", allowed_hosts=None, auth_token=TOKEN):
    """build_app() without a TestClient, for middleware-level inspection."""
    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.host = host
    config.server.auth_token = auth_token
    if allowed_hosts is not None:
        config.server.allowed_hosts = allowed_hosts
    config.corpora = []
    config.get_corpus = lambda name: None
    return build_app(config, _Stub(config), host=host)


# ---------------------------------------------------------------------------
# #59 task 2.1: one outer middleware, the SDK's matcher, every route
# ---------------------------------------------------------------------------


def test_custom_routes_answer_421_on_disallowed_host(monkeypatch):
    """Every route 421s a disallowed Host, before auth and before origin."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    with _client(host="0.0.0.0") as client:
        for method, path in (
            ("GET", "/health"),
            ("GET", "/tools"),
            ("GET", "/download/corpus_a/file.txt"),
            ("DELETE", "/documents?corpus=corpus_a&filename=file.txt"),
            ("POST", "/mcp/"),
            ("POST", "/mcp"),
            ("GET", "/sse"),
        ):
            response = client.request(
                method, path, headers={**AUTH, "Host": "evil.example"}, json=MCP_INITIALIZE
            )
            assert response.status_code == 421, (method, path, response.status_code)
            assert response.text == "Invalid Host header", (method, path, response.text)

    # 421 before auth: no Authorization header at all.
    with _client(host="0.0.0.0") as client:
        response = client.get("/health", headers={"Host": "evil.example"})
        assert response.status_code == 421
        assert response.text == "Invalid Host header"
    # 421 before origin: a disallowed Origin cannot turn it into a 403.
    with _client(host="0.0.0.0") as client:
        response = client.get(
            "/health", headers={"Host": "evil.example", "Origin": "http://evil.example"}
        )
        assert response.status_code == 421


def test_host_matrix_on_tools(monkeypatch):
    """/tools: loopback, a derived address and an explicit host pass; a stranger 421s."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    with _client(host="0.0.0.0", allowed_hosts=["guaipeca.example.com"]) as client:
        for host in ("127.0.0.1:8090", "localhost", "guaipeca.example.com"):
            response = client.get("/tools", headers={**AUTH, "Host": host})
            assert response.status_code == 200, host
        # The explicit list replaced the derived set: the derived address is out.
        assert client.get("/tools", headers={**AUTH, "Host": "[2001:db8::5]:8090"}).status_code == 421
        assert client.get("/tools", headers={**AUTH, "Host": "evil.example"}).status_code == 421

    # Review CR2: the acceptance matrix's derived-LAN-IP-on-/tools case was
    # not exercised (the explicit list above suppresses derivation).
    with _client(host="0.0.0.0") as client:
        for host in ("127.0.0.1:8090", "[2001:db8::5]:8090"):
            response = client.get("/tools", headers={**AUTH, "Host": host})
            assert response.status_code == 200, host
        assert client.get("/tools", headers={**AUTH, "Host": "evil.example"}).status_code == 421


def test_host_matrix_on_mcp(monkeypatch):
    """/mcp: the same matrix, through the SDK's own route."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    with _client(host="0.0.0.0", allowed_hosts=["guaipeca.example.com"]) as client:
        for host in ("127.0.0.1:8090", "localhost", "guaipeca.example.com"):
            response = client.post("/mcp", headers={**AUTH, "Host": host}, json=MCP_INITIALIZE)
            assert response.status_code != 421, host
        # The explicit list replaced the derived set: the derived address is out.
        assert (
            client.post("/mcp", headers={**AUTH, "Host": "[2001:db8::5]:8090"}, json=MCP_INITIALIZE).status_code
            == 421
        )
        assert (
            client.post("/mcp", headers={**AUTH, "Host": "evil.example"}, json=MCP_INITIALIZE).status_code
            == 421
        )


def test_missing_host_header_is_421(monkeypatch):
    """No Host header is a rejection, and of two, the first one wins."""
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    app = _bare_app(host="0.0.0.0")
    # httpx would fill the gap, so the request goes through raw ASGI:
    # a scope with exactly the headers named.
    assert _asgi_status(app, "GET", "/health", [("Authorization", f"Bearer {TOKEN}")]) == 421
    # First header wins, the way Headers(scope).get("host") reads it.
    assert (
        _asgi_status(
            app,
            "GET",
            "/health",
            [("Authorization", f"Bearer {TOKEN}"), ("Host", "127.0.0.1:8090")],
        )
        == 200
    )
    assert (
        _asgi_status(
            app,
            "GET",
            "/health",
            [("Authorization", f"Bearer {TOKEN}"), ("Host", "evil.example"), ("Host", "127.0.0.1:8090")],
        )
        == 421
    )


def test_host_middleware_matches_sdk_verdict(monkeypatch):
    """The app's matcher and the SDK's own agree on every candidate host.

    One settings object feeds the middleware and the SDK routes; the
    middleware must not grow a second, drifting matcher (issue #59).
    """
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    app = _bare_app(host="0.0.0.0", allowed_hosts=["guaipeca.example.com"])
    # The built app carries the one settings object (task 1.5).
    assert isinstance(app.security, TransportSecuritySettings)
    sdk_verdict = TransportSecurityMiddleware(app.security)._validate_host
    battery = [
        "127.0.0.1",
        "127.0.0.1:8090",
        "localhost:443",
        "[::1]:1234",
        "guaipeca.example.com",
        "guaipeca.example.com:8090",
        "[2001:db8::5]:8090",
        "evil.example",
        "evil.example:8090",
        "100.x.y.z",
        "100.x.y.z:*",
        "100.x.y.z:8090",
        "",
        None,
    ]
    for host in battery:
        assert app._validate_host(host) == sdk_verdict(host), host
    # And the e2e verdict on a custom route follows the same list.
    with TestClient(app, base_url="http://127.0.0.1:8090") as client:
        assert client.get("/health", headers={**AUTH, "Host": "guaipeca.example.com"}).status_code == 200
        assert client.get("/health", headers={**AUTH, "Host": "evil.example"}).status_code == 421


def test_bearer_wrapper_is_built_once_from_build_app():
    """The token is read in build_app, once: a later config change cannot
    change what a built app accepts, and all four custom routes still 401."""
    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.host = "127.0.0.1"
    config.server.auth_token = TOKEN
    config.corpora = []
    config.get_corpus = lambda name: None
    app = build_app(config, _Stub(config), host="127.0.0.1")

    loopback = {"Host": "127.0.0.1:8090"}
    with TestClient(app, base_url="http://127.0.0.1:8090") as client:
        # All four custom routes 401 without the token.
        assert client.get("/health", headers=loopback).status_code == 401
        assert client.get("/tools", headers=loopback).status_code == 401
        assert client.get("/download/corpus_a/file.txt", headers=loopback).status_code == 401
        assert client.request("DELETE", "/documents", headers=loopback).status_code == 401
        # ...and pass with it (a 404/400 past the wrapper proves the check passed).
        assert client.get("/health", headers={**AUTH, **loopback}).status_code == 200
        assert client.get("/tools", headers={**AUTH, **loopback}).status_code == 200
        assert client.get("/download/corpus_a/file.txt", headers={**AUTH, **loopback}).status_code == 404
        assert (
            client.request("DELETE", "/documents", headers={**AUTH, **loopback}).status_code == 400
        )

        # Changing the config after build_app does not change the accepted
        # token: the wrapper was built once, with the token build_app read.
        config.server.auth_token = "changed"
        assert client.get("/health", headers={**AUTH, **loopback}).status_code == 200
        assert (
            client.get(
                "/health", headers={"Authorization": "Bearer changed", **loopback}
            ).status_code
            == 401
        )


def test_wildcard_bind_logs_derived_hosts(monkeypatch, caplog):
    """A wildcard bind logs the effective allowlist and the escape hatch.

    The derived set sees only this process's own view of the machine, so the
    warning must name the derived addresses and server.allowed_hosts — and
    the app must still start and serve loopback.
    """
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo(["2001:db8::5", "192.168.x.y"]))
    monkeypatch.setattr("psutil.net_if_addrs", dict)

    with caplog.at_level(logging.INFO, logger="guaipeca.mcp_sdk.http"), _client(host="0.0.0.0") as client:
        assert client.get("/health", headers={**AUTH, "Host": "127.0.0.1:8090"}).status_code == 200

    info = [r for r in caplog.records if r.levelno == logging.INFO]
    assert any("[2001:db8::5]" in r.getMessage() for r in info), caplog.text
    warning = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        "[2001:db8::5]" in r.getMessage()
        and "server.allowed_hosts" in r.getMessage()
        and "[addr]:*" in r.getMessage()
        for r in warning
    ), caplog.text

# ---------------------------------------------------------------------------
# #59 task 2.4: `serve` exits early on a bad allowed_hosts list
# ---------------------------------------------------------------------------


def test_star_in_allowed_hosts_is_a_clean_cli_error(monkeypatch, capsys):
    """The CLI's pre-construction check refuses `*` with `Error:` and no traceback.

    Shaped on test_cors_cluster.py::test_star_in_allowed_origins_is_a_clean_error_not_a_traceback:
    the refusal must happen before the ~3s embedding-model load. The fake
    server records construction, so the negative control is explicit: on an
    unfixed CLI, cmd_serve falls through to the constructor and run (the
    fake never validates), so no SystemExit is raised and the
    construction/run asserts would fail even if it somehow exited later.
    """
    from guaipeca import cli

    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.allowed_hosts = ["*"]
    config.corpora = []
    config.server.transport = "http"

    called = {"constructed": False, "run": False}

    class _FakeServer:
        def __init__(self, *a, **k):
            called["constructed"] = True

        def run(self, **kwargs):
            called["run"] = True

    monkeypatch.setattr("guaipeca.mcp_server.GuaipecaMCPServer", _FakeServer)
    monkeypatch.setattr(cli, "_load_config", lambda _p, **_k: config)

    args = type("Args", (), {})()
    args.config = "x.yaml"
    args.transport = None
    args.port = None

    with pytest.raises(SystemExit) as exit_info:
        cli.cmd_serve(args)

    out = capsys.readouterr()
    assert exit_info.value.code == 1
    assert "Error:" in out.err
    assert "server.allowed_hosts" in out.err
    assert "Traceback" not in out.err, "the operator gets a traceback, not a message"
    assert not called["constructed"], (
        "the server was constructed: the validation ran too late to save the model load"
    )
    assert not called["run"], "the server must not start with a bad allowed_hosts"


# ---------------------------------------------------------------------------
# #135: every entry that could never match is refused, with its own reason
# ---------------------------------------------------------------------------


# One entry per refusal class. AC-1 names the first five; the rest are the
# same rules' other shapes, refused by the same predicate.
_UNMATCHABLE_ENTRIES = [
    "https:example.com",
    "https:example.com:8090",
    "http://guaipeca.example.com",
    "host/path",
    "example.com/x",
    "host:",
    "host:8090:*",
    "2001:db8::*",
    "2001:db8:*",
    "2001:db8::1",
    "fe80::1%eth0",
    "[fe80::1%eth0]",
    "192.168.x.y*",
    "*:*",
    "[bad",
    "[::1]x",
]


@pytest.mark.parametrize("entry", _UNMATCHABLE_ENTRIES)
def test_unmatchable_entry_shapes_refused(entry):
    """An entry no Host header can carry is refused, naming key and entry."""
    with pytest.raises(ValueError, match="server.allowed_hosts entry") as excinfo:
        _validate_allowed_hosts([entry])
    assert entry in str(excinfo.value), "the message does not name the entry"


@pytest.mark.parametrize(
    "entry", ["https:example.com", "host/path", "host:", "host:8090:*", "2001:db8::1"]
)
def test_unmatchable_entry_shapes_refused_for_ui_key(entry):
    """The UI's allowlist gets the same refusals, under its own key name."""
    with pytest.raises(ValueError, match="ui.allowed_hosts entry") as excinfo:
        _validate_allowed_hosts([entry], key="ui.allowed_hosts")
    message = str(excinfo.value)
    assert "server.allowed_hosts entry" not in message
    assert entry in message


def test_refusal_names_the_reason():
    """Each refusal class gets its own message; a reordering that still raises
    but sends an entry to the wrong message is a failed criterion, because the
    message is the operator's only diagnosis."""
    cases = {
        "https:example.com": "carries a scheme",
        "host/path": "carries a path",
        "host:": "empty port",
        "host:8090:*": "combines a port",
        "2001:db8::1": "bare IPv6 literal",
        "fe80::1%eth0": "zone id",
        "192.168.x.y*": "contains '*'",
        "*:*": "not a valid '<host>:*' wildcard",
        "[::1]x": "malformed brackets",
    }
    for entry, reason in cases.items():
        with pytest.raises(ValueError) as excinfo:
            _validate_allowed_hosts([entry])
        assert reason in str(excinfo.value), (entry, str(excinfo.value))
    # A scheme entry must not be diagnosed as IPv6, and vice versa.
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["https:example.com"])
    assert "IPv6" not in str(excinfo.value)


def test_host8090_star_message_names_the_two_spellings():
    """'host:8090:*' is contradictory: name both legal spellings as the fix."""
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["host:8090:*"])
    message = str(excinfo.value)
    assert "host:8090" in message
    assert "host:*" in message


def test_bare_ipv6_is_refused_with_bracketing_hint():
    """Refused, not auto-bracketed; the message shows the form that works."""
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["2001:db8::1"])
    message = str(excinfo.value)
    assert "server.allowed_hosts entry" in message
    assert "2001:db8::1" in message
    assert "[2001:db8::1]" in message


def test_ipv6_wildcard_is_a_bare_literal_not_an_empty_port():
    """'::' is the IPv6 wildcard literal, not a host with an empty port (D2).

    It ends with ':' exactly like 'host:', so the empty-port branch used to
    catch it first and send the operator to the portless 'host' form. The
    refusal stays; the repair must be the bracketed IPv6 one. 'host:' must
    keep the empty-port diagnosis and never claim to be IPv6.
    """
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["::"])
    message = str(excinfo.value)
    assert "bare IPv6 literal" in message
    assert "[::]" in message

    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["host:"])
    message = str(excinfo.value)
    assert "empty port" in message
    assert "IPv6" not in message

    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["::1"])
    assert "bare IPv6 literal" in str(excinfo.value)


def test_bracketed_ipv6_entries_are_accepted():
    """The bracketed form is what a Host header carries; it passes verbatim."""
    entries = ["[::1]", "[::1]:*", "[2001:db8::1]", "[2001:db8::1]:8090"]
    assert _validate_allowed_hosts(entries) == entries


@pytest.mark.parametrize("entry", ["https:8090", "ws:80", "ssl:443", "myapp:8080"])
def test_entries_accepted_before_the_validator_stay_accepted(entry):
    """Regression: a host literally named like a scheme plus a port was
    accepted on main; the scheme rule must not turn it into a startup exit."""
    assert _validate_allowed_hosts([entry]) == [entry]


@pytest.mark.parametrize("entry", ["[foo]", "[::1]", "[::1]:*", "[::1]:8090", "[2001:db8::1]"])
def test_bracket_entries_accepted_before_the_validator_stay_accepted(entry):
    """Regression: bracket validation must not newly refuse the bracket
    shapes main accepted (including a plain bracketed name)."""
    assert _validate_allowed_hosts([entry]) == [entry]


@pytest.mark.parametrize("entry", ["*", "192.168.x.y*", "*:*"])
def test_wildcard_refusals_stay_refused(entry):
    """The wildcard rule is unchanged: only a trailing ':*' is a wildcard."""
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts([entry])
    assert entry in str(excinfo.value)


@pytest.mark.parametrize("entry", ["[::*]", "[*]"])
def test_bracketed_wildcards_are_refused_again(entry):
    """Main refused these; the bracket branch had stopped checking inner."""
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts([entry])
    message = str(excinfo.value)
    assert entry in message
    assert "contains '*'" in message


def test_extra_port_refusal_has_no_ipv6_claim_and_no_dead_repair():
    """'host:8090:8091' is not IPv6, so it gets no IPv6 wording and no
    bracketed 'repair' that would be accepted and could never match."""
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["host:8090:8091"])
    message = str(excinfo.value)
    assert "IPv6" not in message
    assert "[host:8090:8091]" not in message
    assert "more than one ':'" in message


def test_bracketed_repair_of_an_extra_port_is_refused():
    """The repair F1 used to print is now refused by the inner check."""
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts(["[host:8090:8091]"])
    assert "brackets a host that is not an IPv6 address" in str(excinfo.value)


@pytest.mark.parametrize("entry", ["host:8090:8091", "2001:db8::1"])
def test_ipv6_wording_only_follows_a_parseable_address(entry):
    """'IPv6' appears in the colon-count diagnosis only when ip_address()
    succeeds; a dead repair is never printed."""
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts([entry])
    message = str(excinfo.value)
    parseable = True
    try:
        ipaddress.ip_address(entry)
    except ValueError:
        parseable = False
    assert ("IPv6" in message) is parseable


def _quoted_forms(message: str, entry: str) -> list[str]:
    """Single-quoted tokens in a refusal message, minus the quoted entry.

    Every token left over is something the message offers the operator, so it
    must be a form the validator accepts (the G1 invariant).
    """
    return re.findall(r"'([^']*)'", message.replace(repr(entry), ""))


@pytest.mark.parametrize(
    "entry",
    ["fe80::1%eth0", "::1%eth0", "[fe80::1%eth0]", "[::1%eth0]", "[fe80::1%eth0]:8090"],
)
def test_zone_scoped_entry_is_refused_in_both_spellings(entry):
    """A zone id is not part of a Host header, bare or bracketed (#135, G1).

    ``ip_address()`` accepts a ``%zone`` suffix, so the bare form used to be
    diagnosed as a bare IPv6 literal whose repair — the bracketed entry — the
    bracket branch then accepted. Startup passed and every request 421'd,
    which is exactly the #135 failure mode. The rule now catches the suffix
    before either IPv6 branch, and offers no bracketed repair to follow.
    """
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts([entry])
    message = str(excinfo.value)
    assert "zone id" in message
    assert "Host header" in message
    assert "bare IPv6 literal" not in message
    # The only brackets in the message belong to the quoted entry: no
    # '[fe80::1%eth0]' style repair is printed.
    assert message.count("[") == entry.count("[")
    assert message.count("]") == entry.count("]")


def test_zone_scoped_entry_has_no_accepted_bracketed_form():
    """The repair the old message printed is itself refused now: it could
    never equal a Host header value, so accepting it was the defect."""
    with pytest.raises(ValueError, match="zone id"):
        _validate_allowed_hosts(["[fe80::1%eth0]"])
    # A zone-less address in brackets is still the accepted form.
    assert _validate_allowed_hosts(["[fe80::1]"]) == ["[fe80::1]"]


def test_port_wildcard_repairs_are_accepted_and_carry_no_zone():
    """G1 invariant on the 'host:port:*' message: both suggestions pass."""
    entry = "host:8090:*"
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts([entry])
    repairs = [form for form in _quoted_forms(str(excinfo.value), entry) if form != ":*"]
    assert repairs == ["host:8090", "host:*"]
    for repair in repairs:
        assert "%" not in repair
        assert _validate_allowed_hosts([repair]) == [repair]


@pytest.mark.parametrize("entry", ["2001:db8::*", "2001:db8:*", "::*", "::1:*", "fe80::*"])
def test_ipv6_shaped_port_wildcard_prints_no_circular_repair(entry):
    """An IPv6-shaped base has no 'host:port' split, so no rsplit repair.

    '2001:db8::*' used to suggest '2001:db8:*', and '::*' suggested ':*';
    both are refused, so the repair was circular. The message states the
    contradiction and the bracketed IPv6 form instead of printing a dead
    entry (G1 invariant: nothing printed here is an entry-shaped repair).
    """
    with pytest.raises(ValueError) as excinfo:
        _validate_allowed_hosts([entry])
    message = str(excinfo.value)
    assert "combines a port" in message
    assert "brackets" in message
    assert [form for form in _quoted_forms(message, entry) if form != ":*"] == []
    for dead in ("2001:db8:", "2001:db8", "::1"):
        assert f"Write {dead!r}" not in message


def test_non_string_entry_is_a_clean_error():
    """A non-string element names the key instead of raising AttributeError
    from `.strip()` — the same defect class as the null bind host (#135)."""
    for entry, type_name in ((None, "NoneType"), (8090, "int")):
        with pytest.raises(ValueError, match="server.allowed_hosts entry") as excinfo:
            _validate_allowed_hosts([entry])
        assert type_name in str(excinfo.value)


def test_is_wildcard_bind_is_total():
    """A non-string host is not a wildcard; the predicate never raises."""
    for host in (None, "", 0, []):
        assert _is_wildcard_bind(host) is False


# ---------------------------------------------------------------------------
# #135: build_app refuses a null/non-string server.host, before any helper
# ---------------------------------------------------------------------------


def _null_host_config(host=None):
    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.host = host
    config.server.auth_token = TOKEN
    config.corpora = []
    config.get_corpus = lambda name: None
    return config


def test_build_app_refuses_null_server_host():
    """Direct construction: the guard raises ValueError, not AttributeError."""
    config = _null_host_config(None)
    with pytest.raises(ValueError, match="server.host") as excinfo:
        build_app(config, _Stub(config))
    message = str(excinfo.value)
    assert "NoneType" in message
    assert "AttributeError" not in message


def test_build_app_refuses_null_host_from_unvalidated_yaml(tmp_path):
    """The path the issue names: from_yaml(validate_types=False) skips the
    loader's type gate, so build_app is the gate that must hold."""
    path = tmp_path / "null-host.yaml"
    path.write_text("server:\n  host: null\n  auth_token: tok\n")
    config = GuaipecaConfig.from_yaml(str(path), apply_env_token=False, validate_types=False)
    assert config.server.host is None
    with pytest.raises(ValueError, match="server.host"):
        build_app(config, _Stub(config))


def test_from_yaml_still_refuses_null_host(tmp_path):
    """The loader control: the production path fails here, before build_app.
    This test exists so the build_app guard is never mistaken for the only
    gate."""
    path = tmp_path / "null-host.yaml"
    path.write_text("server:\n  host: null\n  auth_token: tok\n")
    with pytest.raises(ValueError, match="server.host"):
        GuaipecaConfig.from_yaml(str(path), apply_env_token=False)


def test_build_app_accepts_explicit_host_override_for_null_server_host(monkeypatch):
    """The guard applies to the resolved bind host, so the documented host=
    override still builds a config whose server.host is null."""
    config = _null_host_config(None)
    seen = {}
    real = http_module._security_settings

    def spy(bind_host, *args, **kwargs):
        seen["bind_host"] = bind_host
        return real(bind_host, *args, **kwargs)

    monkeypatch.setattr(http_module, "_security_settings", spy)
    assert build_app(config, _Stub(config), host="127.0.0.1") is not None
    assert seen["bind_host"] == "127.0.0.1", (
        "build_app ignored the explicit host= override and derived the "
        "allowlist from the config's null host"
    )


def test_build_app_names_the_host_argument_as_the_bad_value():
    """When the config's host is fine and host= is not, blame host=, not
    server.host: the operator must know which source to fix."""
    config = _null_host_config("127.0.0.1")
    with pytest.raises(ValueError) as excinfo:
        build_app(config, _Stub(config), host=127)
    message = str(excinfo.value)
    assert "host= must be a string" in message
    assert "int" in message
    assert "server.host must be a string" not in message


@pytest.mark.parametrize("host", [0, 100])
def test_build_app_rejects_non_str_server_host(host):
    """A falsey int is not coalesced to the default: 0 reaches the guard."""
    config = _null_host_config(host)
    with pytest.raises(ValueError, match="server.host") as excinfo:
        build_app(config, _Stub(config))
    assert "int" in str(excinfo.value)


def test_null_host_is_not_reported_as_public_bind():
    """The misreport config.py describes: None must not read as a public bind."""
    config = _null_host_config(None)
    with pytest.raises(ValueError) as excinfo:
        build_app(config, _Stub(config))
    assert "unauthenticated public bind" not in str(excinfo.value)


# ---------------------------------------------------------------------------
# #134: a concrete IPv6 bind emits a bracketed Host authority
# ---------------------------------------------------------------------------


def _health_only_app():
    """A Starlette app with one route, for the matcher-level criteria."""

    async def health(request):
        return JSONResponse({"status": "ok"})

    return Starlette(routes=[Route("/health", health)])


def _guarded_by_host_allowlist(host: str):
    """``_security_settings`` applied through the production wrapper, no app build.

    The matcher is where the 421 is decided, and a token-bearing app on a
    concrete IPv6 bind could not be built at all before #134's auth-URL fix —
    which is why the AC3 verdicts are asserted here rather than through
    ``build_app``.
    """
    return _HostMiddleware(_health_only_app(), _security_settings(host, None))


@pytest.mark.parametrize("bind", ["2001:db8::1", "[2001:db8::1]"], ids=["bare", "bracketed"])
def test_concrete_ipv6_bind_emits_bracketed_host_patterns(bind):
    """The bind form is bracketed, once, in both spellings of the input."""
    assert _allowed_host_patterns(bind, None, None, None) == [
        "localhost:*",
        "localhost",
        "127.0.0.1:*",
        "127.0.0.1",
        "[::1]:*",
        "[::1]",
        "[2001:db8::1]",
        "[2001:db8::1]:*",
    ]


def test_concrete_ipv6_bind_accepts_bracketed_host_headers():
    """``Host: [2001:db8::1]`` and ``:8090`` reach the route; the bare form does not."""
    app = _guarded_by_host_allowlist("2001:db8::1")

    with TestClient(app, base_url="http://127.0.0.1:8090") as client:
        assert client.get("/health", headers={"Host": "[2001:db8::1]"}).status_code == 200
        assert client.get("/health", headers={"Host": "[2001:db8::1]:8090"}).status_code == 200
        # The decision inversion: nothing matches a bare IPv6 literal, so the
        # header a client can never legitimately send is refused.
        assert client.get("/health", headers={"Host": "2001:db8::1"}).status_code == 421
        # The loopback forms are unaffected.
        assert client.get("/health", headers={"Host": "127.0.0.1:8090"}).status_code == 200


def test_concrete_ipv6_app_with_a_token_accepts_the_bracketed_host():
    """The same verdicts through a real token-bearing app on that bind.

    Before #134 this app could not be built: the auth URL was
    ``http://2001:db8::1:8090``, which pydantic refused.
    """
    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.host = "2001:db8::1"
    config.server.auth_token = TOKEN
    config.corpora = []
    config.get_corpus = lambda name: None

    app = build_app(config, _Stub(config), host="2001:db8::1")

    with TestClient(app, base_url="http://[2001:db8::1]:8090") as client:
        assert client.get("/health", headers={**AUTH, "Host": "[2001:db8::1]:8090"}).status_code == 200
        assert client.get("/health", headers={**AUTH, "Host": "[2001:db8::1]"}).status_code == 200
        assert client.get("/health", headers={**AUTH, "Host": "2001:db8::1"}).status_code == 421


def test_ipv6_loopback_bind_emits_no_bare_patterns():
    """A ``::1`` bind's allowlist is the loopback constants, nothing appended."""
    patterns = _allowed_host_patterns("::1", None)

    assert patterns == list(_LOOPBACK_HOST_PATTERNS)
    assert "::1" not in patterns
    assert "::1:*" not in patterns
    assert patterns.count("[::1]") == 1
    assert patterns.count("[::1]:*") == 1


# ---------------------------------------------------------------------------
# #227: a zone-scoped server.host is refused at config load and in build_app
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["fe80::1%lo", "example.com%25name"])
def test_config_type_errors_refuses_percent_host(tmp_path, host):
    """A '%' in server.host is treated as a zone id, not a host name (#227).

    Deliberately any '%' rather than matching %\\w+$: a narrow pattern invites
    the next reader to widen it back into a matcher. The message must point at
    server.allowed_hosts and show at least one concrete Host form.
    """
    path = tmp_path / "zone-host.yaml"
    path.write_text(f"server:\n  host: '{host}'\n  auth_token: tok\n")
    config = GuaipecaConfig.from_yaml(str(path), apply_env_token=False, validate_types=False)

    errors = config.type_errors()
    assert errors
    message = "\n".join(errors)
    assert "server.host" in message
    assert host in message
    assert "server.allowed_hosts" in message
    assert "[fe80::1]" in message or "[fe80::1]:*" in message
    # A zone-less link-local bind fails with EINVAL on Linux; suggest a
    # zone-less address the kernel accepts (e.g. :: with auth) instead.
    assert "(e.g. fe80::1)" not in message
    assert "'::'" in message

    with pytest.raises(ValueError) as excinfo:
        GuaipecaConfig.from_yaml(str(path), apply_env_token=False)
    assert "server.host" in str(excinfo.value)
    assert host in str(excinfo.value)


def test_config_type_errors_allows_zone_scoped_server_host_for_stdio(tmp_path):
    """transport: stdio never binds server.host, so it stays loadable (#227)."""
    path = tmp_path / "zone-stdio-host.yaml"
    path.write_text(
        "server:\n  transport: stdio\n  host: 'fe80::1%lo'\n  auth_token: tok\n"
    )
    config = GuaipecaConfig.from_yaml(str(path), apply_env_token=False)
    assert config.type_errors() == []


def test_config_type_errors_zone_host_honors_transport_override(tmp_path):
    """serve --transport stdio can load a both file whose host has a zone (#227)."""
    path = tmp_path / "zone-both-host.yaml"
    path.write_text(
        "server:\n  transport: both\n  host: 'fe80::1%lo'\n  auth_token: tok\n"
    )
    with pytest.raises(ValueError, match=r"server\.host must not carry"):
        GuaipecaConfig.from_yaml(str(path), apply_env_token=False)

    config = GuaipecaConfig.from_yaml(
        str(path), apply_env_token=False, validate_types=False
    )
    assert config.type_errors("stdio") == []
    assert any("server.host" in e for e in config.type_errors("http"))
    loaded = GuaipecaConfig.from_yaml(
        str(path), apply_env_token=False, transport="stdio"
    )
    assert loaded.type_errors("stdio") == []


def test_cmd_serve_transport_stdio_allows_zone_host_override(tmp_path, monkeypatch):
    """The audit regression: serve --transport stdio starts on a both file."""
    from guaipeca import cli

    path = tmp_path / "zone-serve.yaml"
    path.write_text(
        "server:\n  transport: both\n  host: 'fe80::1%lo'\n  auth_token: tok\n"
    )
    called = {}

    class _FakeServer:
        def __init__(self, config):
            called["config"] = config

        def run(self, **kwargs):
            called["run"] = kwargs

    monkeypatch.setattr("guaipeca.mcp_server.GuaipecaMCPServer", _FakeServer)
    args = type(
        "Args", (), {"config": str(path), "transport": "stdio", "port": None}
    )()
    cli.cmd_serve(args)
    assert called["run"]["transport"] == "stdio"
    assert called["run"]["host"] == "fe80::1%lo"


def test_cmd_serve_transport_http_refuses_zone_host_from_stdio_file(
    tmp_path, monkeypatch, capsys
):
    """serve --transport http judges an stdio file as the process it starts."""
    from guaipeca import cli

    path = tmp_path / "zone-stdio-serve.yaml"
    path.write_text(
        "server:\n  transport: stdio\n  host: 'fe80::1%lo'\n  auth_token: tok\n"
    )
    monkeypatch.setattr(
        "guaipeca.mcp_server.GuaipecaMCPServer",
        lambda *a, **k: pytest.fail("server constructed"),
    )
    args = type(
        "Args", (), {"config": str(path), "transport": "http", "port": None}
    )()
    with pytest.raises(SystemExit) as excinfo:
        cli.cmd_serve(args)
    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "Error: server.host must not carry an IPv6 zone id" in err
    assert "server.allowed_hosts" in err
    assert "Traceback" not in err


def test_config_type_errors_refuses_zone_scoped_ui_host(tmp_path):
    """ui.host always binds, so stdio does not exempt it (#227)."""
    path = tmp_path / "zone-ui-host.yaml"
    path.write_text(
        "server:\n  transport: stdio\nui:\n  host: 'fe80::1%lo'\n  port: 8091\n"
    )
    config = GuaipecaConfig.from_yaml(str(path), apply_env_token=False, validate_types=False)

    errors = config.type_errors()
    assert errors
    message = "\n".join(errors)
    assert "ui.host" in message
    assert "fe80::1%lo" in message
    assert "ui.allowed_hosts" in message
    assert "server.allowed_hosts" not in message
    assert "[fe80::1]" in message or "[fe80::1]:*" in message


def test_validate_config_transport_override_applies_zone_host_refusal(tmp_path):
    """config validate --transport http reports the zone host a stdio file hides."""
    from guaipeca.config_cli import validate_config

    path = tmp_path / "zone-stdio-host.yaml"
    path.write_text(
        "server:\n  transport: stdio\n  host: 'fe80::1%lo'\n  auth_token: tok\n"
    )
    config = GuaipecaConfig.from_yaml(str(path), apply_env_token=False)
    stdio_errors, _ = validate_config(config)
    assert stdio_errors == []

    http_errors, _ = validate_config(config, transport="http")
    assert any("server.host" in e for e in http_errors), http_errors
    assert any("server.allowed_hosts" in e for e in http_errors), http_errors
    assert any("fe80::1%lo" in e for e in http_errors), http_errors


def test_ui_app_and_run_refuse_zone_scoped_host(monkeypatch):
    """UI direct callers get the same refusal before building or serving."""
    import uvicorn

    from guaipeca.ui.app import create_app, run_ui

    config = GuaipecaConfig()
    config.ui.host = "fe80::1%lo"
    with pytest.raises(ValueError) as excinfo:
        create_app(config, state=object(), token=None)
    assert "ui.host must not carry an IPv6 zone id" in str(excinfo.value)
    assert "ui.allowed_hosts" in str(excinfo.value)

    config.ui.host = "127.0.0.1"
    with pytest.raises(ValueError) as excinfo:
        create_app(config, state=object(), token=None, host="fe80::1%lo")
    message = str(excinfo.value)
    assert message.startswith("host= (overriding ui.host) must not carry")
    assert "ui.allowed_hosts" in message

    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("uvicorn ran"))
    config.ui.host = "fe80::1%lo"
    with pytest.raises(ValueError) as excinfo:
        run_ui(config)
    assert "ui.host must not carry an IPv6 zone id" in str(excinfo.value)

    config.ui.host = "127.0.0.1"
    with pytest.raises(ValueError) as excinfo:
        run_ui(config, host="fe80::1%lo")
    assert "host= (overriding ui.host) must not carry" in str(excinfo.value)


def test_build_app_refuses_zone_scoped_server_host():
    """Direct construction bypasses the loader, so build_app refuses too."""
    config = _null_host_config("fe80::1%lo")
    with pytest.raises(ValueError) as excinfo:
        build_app(config, _Stub(config))
    message = str(excinfo.value)
    assert "server.host" in message
    assert "fe80::1%lo" in message
    assert "server.allowed_hosts" in message
    assert "[fe80::1]" in message or "[fe80::1]:*" in message


def test_build_app_refuses_zone_scoped_host_override():
    """The explicit host= override is the resolved bind host and is refused."""
    config = _null_host_config("127.0.0.1")
    with pytest.raises(ValueError) as excinfo:
        build_app(config, _Stub(config), host="fe80::1%lo")
    message = str(excinfo.value)
    assert "host=" in message
    assert "server.host" in message
    assert "server.allowed_hosts" in message


def test_zone_scoped_host_refusal_adds_no_encoding_and_keeps_inert_patterns():
    """Guard: the fix refuses the host, it does not teach URLs or patterns."""
    assert _host_authority("fe80::1%lo") == "[fe80::1%lo]"
    base_url = "http://[fe80::1%lo]:8090"
    with pytest.raises(ValueError):
        AuthSettings(
            issuer_url=base_url,
            resource_server_url=base_url,
            required_scopes=None,
            validate_token_resource=False,
        )
    patterns = _allowed_host_patterns("fe80::1%lo", None, None, None)
    assert "[fe80::1%lo]" in patterns
    assert "[fe80::1%lo]:*" in patterns


# ---------------------------------------------------------------------------
# #136: sanitise and rate-limit the SDK's raw Host log
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("control", ["\x1b", "\x07", "\x7f"])
@pytest.mark.parametrize("path", ["/health", "/mcp"])
def test_host_control_bytes_are_escaped_in_logs(caplog, control, path):
    """Rejected control bytes never reach a log record raw; both routes are covered."""
    host = f"evil{control}]0;pwned.example"
    with _client(host="127.0.0.1") as client, caplog.at_level(
        logging.WARNING, logger="mcp.server.transport_security"
    ):
        response = client.request("GET", path, headers={"Host": host})

    assert response.status_code == 421
    records = [r for r in caplog.records if r.name == "mcp.server.transport_security"]
    assert records, "the rejected Host produced no log record"
    assert f"\\x{ord(control):02x}" in records[0].getMessage()
    for record in records:
        message = record.getMessage()
        assert not any(
            ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in message
        ), repr(message)


def test_repeated_invalid_host_warnings_are_rate_limited(caplog):
    """Rotating invalid Hosts cannot emit one WARNING per request."""
    with _client(host="127.0.0.1") as client, caplog.at_level(
        logging.WARNING, logger="mcp.server.transport_security"
    ):
        for index in range(25):
            response = client.get(
                "/health", headers={"Host": f"evil{index}.example"}
            )
            assert response.status_code == 421

    warnings = [
        r
        for r in caplog.records
        if r.name == "mcp.server.transport_security" and r.levelno == logging.WARNING
    ]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]


def test_escape_control_bytes_covers_c1_not_only_c0_and_del():
    """The C1 range escapes too; httpx cannot send it, so only a unit test reaches it.

    Starlette decodes header bytes as latin-1, so wire bytes 0x80-0x9F (0x9B is
    CSI, the same terminal-escape family as ESC) arrive as U+0080-U+009F and
    must be escaped; a dropped or narrowed C1 clause would be invisible to the
    HTTP tests (httpx refuses non-ASCII header values).
    """
    assert _escape_control_bytes("e\x9b\x1b") == "e\\x9b\\x1b"
    # The boundaries: 0x7F and 0x9F escape, 0x20 and 0xA0 pass through.
    assert _escape_control_bytes("\x1f\x7f\x9f") == "\\x1f\\x7f\\x9f"
    assert _escape_control_bytes(" \xa0~") == " \xa0~"


def test_transport_log_filter_reopens_after_the_window():
    """The throttle suppresses within a window but never permanently silences.

    Without the re-emission, a long-running server goes dark after the first
    warning per category — the kill-switch regression no HTTP test can see.
    """
    filter = _TransportLogFilter(interval=0.05)

    def record(message):
        return logging.LogRecord(
            "mcp.server.transport_security", logging.WARNING, "t", 1, message, (), None
        )

    # Suppression and reopen for the categories the SDK emits.
    for message in (
        "Invalid Host header: a",
        "Invalid Origin header: b",
        "Missing Host header in request",
        "something else",
    ):
        assert filter.filter(record(message)) is True, message
        assert filter.filter(record(message)) is False, message
        time.sleep(0.06)
        assert filter.filter(record(message)) is True, message


def test_building_an_app_clears_the_warning_window():
    """A build clears the process-global window, so a fresh app warns again.

    ``_HostMiddleware.__init__`` calls ``_TRANSPORT_LOG_FILTER.reset()``
    (``http.py:1043``), and the window it clears is a module-level singleton
    shared by every app in the process. Without that reset an app built while
    an earlier warning is still inside the 60 s window inherits the throttled
    state and stays silent; with it, the new app's first rejected Host is
    logged. Observed at the stream handler an operator actually reads, so this
    owns the property on its own rather than riding on another test's order:
    delete the reset and this test goes red when run alone.

    What the build buys is stated by ``reachability`` ``G3``: a build starts
    clean, and because the window is a module-level singleton a later build
    clears an earlier app's window too -- it does not isolate two apps. The
    second half is asserted as far as it is observable from here: B's build
    drops A's entry, and A's next request *re-arms* the window (suppressed
    immediately after). Whether that later emission is attributed to A is not
    observable -- the 421 is byte-identical to the SDK's on ``/mcp``, and this
    wrapper writes no log of its own -- so the test does not claim it. The
    window is restored in ``finally`` so a failure cannot leave the shared
    singleton armed for later tests.
    """
    sdk_logger = logging.getLogger("mcp.server.transport_security")
    emitted = io.StringIO()
    handler = logging.StreamHandler(emitted)
    handler.setFormatter(logging.Formatter("%(message)s"))
    previous_level = sdk_logger.level
    sdk_logger.addHandler(handler)
    sdk_logger.setLevel(logging.WARNING)
    try:
        # One app, two rejected Hosts, no build between them: the second is
        # inside the window and therefore swallowed.
        app_a = _HostMiddleware(_health_only_app(), _security_settings("127.0.0.1", None))
        _TRANSPORT_LOG_FILTER.reset()
        with TestClient(app_a, base_url="http://127.0.0.1:8090") as client_a:
            assert client_a.get("/health", headers={"Host": "evil1.example"}).status_code == 421
            assert emitted.getvalue(), "the first rejected Host was not logged"
            emitted.truncate(0)
            emitted.seek(0)
            assert client_a.get("/health", headers={"Host": "evil2.example"}).status_code == 421
            assert emitted.getvalue() == "", "the throttle did not suppress the second warning"

            # Clause 1: a second app built in the same process starts clean --
            # its first rejected Host is logged although the window was armed.
            app_b = _HostMiddleware(_health_only_app(), _security_settings("127.0.0.1", None))
            emitted.truncate(0)
            emitted.seek(0)
            with TestClient(app_b, base_url="http://127.0.0.1:8090") as client_b:
                assert client_b.get("/health", headers={"Host": "evil3.example"}).status_code == 421
                assert "evil3.example" in emitted.getvalue(), (
                    "the build did not clear the window: the new app's first "
                    "warning was throttled away"
                )

            # Clause 2: the reset is process-wide, not per-app -- A, still
            # alive, is no longer suppressed by anything its own window held.
            emitted.truncate(0)
            emitted.seek(0)
            assert client_a.get("/health", headers={"Host": "evil4.example"}).status_code == 421
            # The request went through the shared filter and re-armed it, so
            # the suppression A2 saw is gone: the next rejection is dropped.
            emitted.truncate(0)
            emitted.seek(0)
            assert client_a.get("/health", headers={"Host": "evil5.example"}).status_code == 421
            assert emitted.getvalue() == "", "A's window was not reset by B's build"
    finally:
        sdk_logger.removeHandler(handler)
        sdk_logger.setLevel(previous_level)
        _TRANSPORT_LOG_FILTER.reset()
