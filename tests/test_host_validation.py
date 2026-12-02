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
(``192.168.x.y``, ``100.x.y.z``, ``2001:db8::5``, ``evil.example``,
``guaipeca.example.com``) — never a real LAN/tailnet address from the
issue body or a test host. Note ``192.168.x.y`` and ``100.x.y.z`` are not
parseable IPs on purpose: they exercise the exact-match and
non-wildcard-bind paths, which never parse; ``2001:db8::5`` (a
documentation-range address) is the parseable one the interface
enumeration returns.
"""

from __future__ import annotations

import logging
import socket
from contextlib import contextmanager

import pytest
from starlette.testclient import TestClient

from guaipeca.config import ServerConfig
from guaipeca.mcp_sdk.http import (
    _LOOPBACK_HOST_PATTERNS,
    _allowed_host_patterns,
    _interface_host_candidates,
    _is_wildcard_bind,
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
def _client(host="127.0.0.1", allowed_hosts=None, auth_token=TOKEN, **kwargs):
    """App under a TestClient with the lifespan entered (the SDK's session
    manager task group starts there, the test_mcp_sdk_http.py pattern)."""
    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.host = host
    config.server.auth_token = auth_token
    if allowed_hosts is not None:
        config.server.allowed_hosts = allowed_hosts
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

    # No token: ::1 is loopback, so the app builds without auth and the test
    # exercises the wildcard predicate alone (a token would hit the unrelated
    # bracket-less base_url in the auth settings).
    with _client(host="::1", auth_token=None) as client:
        assert client.post("/mcp", headers={"Host": "[2001:db8::5]:8090"}, json=MCP_INITIALIZE).status_code == 421
        assert client.post("/mcp", headers={"Host": "127.0.0.1:8090"}, json=MCP_INITIALIZE).status_code != 421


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
